package dev.bitwigagent.rpc;

import com.google.gson.*;
import com.google.gson.stream.JsonReader;
import com.google.gson.stream.JsonToken;
import dev.bitwigagent.core.Errors;
import dev.bitwigagent.core.HostLimits;
import dev.bitwigagent.core.MethodSpecs;
import dev.bitwigagent.core.Reason;
import dev.bitwigagent.core.RpcException;
import dev.bitwigagent.core.SchemaValidator;
import java.io.*;
import java.net.*;
import java.nio.ByteBuffer;
import java.nio.charset.*;
import java.util.*;
import java.util.concurrent.*;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicReference;

/** Bounded local transport. The handler enqueues host work; this class never calls host APIs. */
public final class RpcServer implements AutoCloseable {
    public interface Handler {
        CompletableFuture<JsonObject> handle(String method, JsonObject params, long deadlineNanos);
    }

    /** A pending answer that can be refused for good at the deadline if its operation never dispatched. */
    public interface Expiring {
        /** True when the operation had not dispatched and now never will; false when it already dispatched. */
        boolean expire();

        /**
         * Called when the grace period after the deadline ends and the transport delivers {@code error} itself;
         * settles the operation's future so holds and leases wired to it transition with the wire response. Returns
         * the unknown result to send on the wire when the operation carries recovery metadata (such as a job
         * descriptor), or null to send {@code error}'s default envelope.
         */
        default JsonObject abandon(RpcException error) {
            return null;
        }
    }

    /** One cap for requests and responses (protocol limits.py). */
    public static final int MAX_MESSAGE_BYTES = HostLimits.LIMITS.maxMessageBytes;

    private static final Set<String> FIELDS = Collections.unmodifiableSet(
            new HashSet<>(Arrays.asList("id", "method", "params", "timeoutMs", "protocol")));
    private static final Gson GSON = new GsonBuilder().serializeNulls().create();
    static final int MAX_IN_FLIGHT = 16;
    private final int port;
    private final MethodSpecs specs;
    private final Handler handler;
    private final ThreadPoolExecutor workers = new ThreadPoolExecutor(
            4,
            4,
            0,
            TimeUnit.SECONDS,
            new ArrayBlockingQueue<Runnable>(MAX_IN_FLIGHT),
            daemonFactory("bitwig-agent-rpc-worker"));
    private final ThreadPoolExecutor replies = new ThreadPoolExecutor(
            4,
            4,
            0,
            TimeUnit.SECONDS,
            new ArrayBlockingQueue<Runnable>(MAX_IN_FLIGHT),
            daemonFactory("bitwig-agent-rpc-reply"));
    private final ScheduledThreadPoolExecutor timer =
            new ScheduledThreadPoolExecutor(1, daemonFactory("bitwig-agent-rpc-timeout"));
    private final Semaphore inFlight = new Semaphore(MAX_IN_FLIGHT);
    private final Set<Socket> clients = ConcurrentHashMap.newKeySet();
    private volatile boolean closed;
    private ServerSocket listener;
    private Thread acceptThread;

    public RpcServer(int port, MethodSpecs specs, Handler handler) {
        if (port < 0 || port > 65535) throw new IllegalArgumentException("Invalid port");
        this.port = port;
        this.specs = Objects.requireNonNull(specs);
        this.handler = Objects.requireNonNull(handler);
        timer.setRemoveOnCancelPolicy(true);
    }

    private static ThreadFactory daemonFactory(String name) {
        return task -> {
            Thread t = new Thread(task, name);
            t.setDaemon(true);
            return t;
        };
    }

    public synchronized void start() throws IOException {
        if (closed || listener != null) throw new IllegalStateException("Server already started or closed");
        ServerSocket socket = new ServerSocket();
        try {
            socket.bind(new InetSocketAddress(InetAddress.getByName("127.0.0.1"), port), 16);
        } catch (IOException e) {
            socket.close();
            throw e;
        }
        listener = socket;
        acceptThread = daemonFactory("bitwig-agent-rpc-accept").newThread(this::acceptLoop);
        acceptThread.start();
    }

    public synchronized int getPort() {
        return listener == null ? port : listener.getLocalPort();
    }

    private void acceptLoop() {
        while (!closed) {
            Socket socket = null;
            Connection conn = null;
            try {
                socket = listener.accept();
                long acceptedAt = System.nanoTime();
                if (closed || !inFlight.tryAcquire()) {
                    closeSocket(socket);
                    if (closed) break;
                    continue;
                }
                conn = new Connection(socket, acceptedAt);
                clients.add(socket);
                socket.setSoTimeout(1000);
                conn.armExpiry();
                Connection accepted = conn;
                workers.execute(() -> serve(accepted));
            } catch (IOException | RejectedExecutionException e) {
                if (conn != null) conn.cleanup();
                else if (socket != null) closeSocket(socket);
                if (!closed && listener.isClosed()) break;
            }
        }
    }

    private void serve(Connection conn) {
        String id = null;
        boolean dispatched = false;
        boolean handedOff = false;
        MethodSpecs.Spec spec = null;
        try {
            JsonObject request = readRequest(conn.socket);
            String candidateId = string(request, "id");
            if (candidateId.isEmpty() || candidateId.codePointCount(0, candidateId.length()) > 128)
                throw invalid("id must have 1-128 characters");
            id = candidateId;
            for (String key : request.keySet())
                if (!FIELDS.contains(key)) throw invalid("Unknown request field: " + key);
            String protocol = specs.vocabulary().protocol;
            if (!request.has("protocol") || !protocol.equals(string(request, "protocol")))
                throw Errors.notApplied(
                        Reason.PROTOCOL_MISMATCH,
                        "This extension speaks protocol " + protocol + "; install the matching client and extension.");
            String method = string(request, "method");
            if (!specs.contains(method)) throw Errors.notApplied(Reason.UNKNOWN_METHOD, "Unknown method");
            if (!request.has("params") || !request.get("params").isJsonObject())
                throw invalid("params must be an object");
            spec = specs.get(method);
            int timeout = spec.defaultTimeoutMs;
            if (request.has("timeoutMs")) {
                JsonObject envelope = new JsonObject();
                envelope.add("timeoutMs", request.get("timeoutMs"));
                try {
                    timeout = spec.timeout.apply(envelope).get("timeoutMs").getAsInt();
                } catch (SchemaValidator.Violation violation) {
                    throw invalid(violation.getMessage() + " (" + method + ")");
                }
            }
            conn.extendExpiry(timeout);
            long deadline = conn.acceptedAt + TimeUnit.MILLISECONDS.toNanos(timeout);
            if (deadline - System.nanoTime() <= 0)
                throw Errors.notApplied(
                        Reason.DEADLINE, "Request expired before dispatch; no host operation was scheduled.");
            dispatched = true;
            CompletableFuture<JsonObject> pending = handler.handle(method, request.getAsJsonObject("params"), deadline);
            if (pending == null) throw new IllegalStateException("Handler returned no future");
            handedOff = true;
            conn.await(pending, id, spec, deadline);
        } catch (Exception e) {
            if (!handedOff) {
                boolean write = dispatched && !spec.readOnly;
                RpcException error = failureFor(e, dispatched, write);
                sendBounded(conn.socket, id, errorEnvelope(id, error, spec), write, spec);
            }
        } finally {
            if (!handedOff) conn.cleanup();
        }
    }

    static final int SOCKET_EXPIRY_MS = 15000, SOCKET_GRACE_MS = 5000;
    /** Half the client's wait past the deadline, so a dispatched operation's own answer still reaches it. */
    static final int ANSWER_GRACE_MS = HostLimits.LIMITS.responseGraceMs / 2;

    private final class Connection {
        final Socket socket;
        final long acceptedAt;
        final AtomicBoolean delivered = new AtomicBoolean();
        final AtomicBoolean cleaned = new AtomicBoolean();
        final AtomicReference<ScheduledFuture<?>> expiry = new AtomicReference<>();
        final AtomicReference<ScheduledFuture<?>> deadlineTask = new AtomicReference<>();
        final AtomicReference<ScheduledFuture<?>> graceTask = new AtomicReference<>();

        Connection(Socket socket, long acceptedAt) {
            this.socket = socket;
            this.acceptedAt = acceptedAt;
        }

        void armExpiry() {
            scheduleExpiry(SOCKET_EXPIRY_MS);
        }

        void extendExpiry(int timeoutMs) {
            if (timeoutMs + SOCKET_GRACE_MS > SOCKET_EXPIRY_MS) {
                ScheduledFuture<?> current = expiry.get();
                if (current != null && current.cancel(false)) scheduleExpiry((long) timeoutMs + SOCKET_GRACE_MS);
            }
        }

        private void scheduleExpiry(long delayMs) {
            expiry.set(timer.schedule(() -> closeSocket(socket), delayMs, TimeUnit.MILLISECONDS));
        }

        void await(CompletableFuture<JsonObject> pending, String id, MethodSpecs.Spec spec, long deadline) {
            pending.whenComplete((result, error) -> onComplete(id, spec, result, error));
            schedule(
                    deadlineTask,
                    () -> onDeadline(pending, id, spec),
                    Math.max(0L, deadline - System.nanoTime()),
                    TimeUnit.NANOSECONDS);
        }

        private void onComplete(String id, MethodSpecs.Spec spec, JsonObject result, Throwable error) {
            if (!delivered.compareAndSet(false, true)) return;
            cancel(deadlineTask);
            cancel(graceTask);
            submitReply(() -> writeCompleted(id, spec, result, error));
        }

        private void onDeadline(CompletableFuture<JsonObject> pending, String id, MethodSpecs.Spec spec) {
            if (delivered.get()) return;
            if (pending instanceof Expiring && ((Expiring) pending).expire()) {
                deliverError(
                        null,
                        id,
                        spec,
                        Errors.notApplied(
                                Reason.DEADLINE, "Nothing was dispatched before the deadline; nothing changed."));
                return;
            }
            if (delivered.get()) return;
            schedule(
                    graceTask,
                    () -> deliverError(
                            pending,
                            id,
                            spec,
                            Errors.of(
                                    Reason.DEADLINE,
                                    "No answer before the deadline; inspect state (status.holds lists any job it started) before another write.",
                                    !spec.readOnly)),
                    ANSWER_GRACE_MS,
                    TimeUnit.MILLISECONDS);
        }

        private void deliverError(
                CompletableFuture<JsonObject> abandon, String id, MethodSpecs.Spec spec, RpcException error) {
            if (!delivered.compareAndSet(false, true)) return;
            cancel(deadlineTask);
            cancel(graceTask);
            JsonObject abandoned = null;
            try {
                if (abandon instanceof Expiring) abandoned = ((Expiring) abandon).abandon(error);
            } finally {
                JsonObject payload =
                        abandoned != null ? resultEnvelope(id, abandoned, spec) : errorEnvelope(id, error, spec);
                submitReply(() -> sendBounded(socket, id, payload, !spec.readOnly, spec));
            }
        }

        private void writeCompleted(String id, MethodSpecs.Spec spec, JsonObject result, Throwable error) {
            boolean write = !spec.readOnly;
            if (error != null) {
                sendBounded(socket, id, errorEnvelope(id, failureFor(error, true, write), spec), write, spec);
                return;
            }
            if (result == null) {
                sendBounded(
                        socket,
                        id,
                        errorEnvelope(
                                id,
                                failureFor(new IllegalStateException("Handler returned no result"), true, write),
                                spec),
                        write,
                        spec);
                return;
            }
            sendBounded(socket, id, resultEnvelope(id, result, spec), write, spec);
        }

        private void submitReply(Runnable task) {
            try {
                replies.execute(() -> {
                    try {
                        task.run();
                    } finally {
                        cleanup();
                    }
                });
            } catch (RejectedExecutionException e) {
                cleanup();
            }
        }

        private void schedule(AtomicReference<ScheduledFuture<?>> slot, Runnable task, long delay, TimeUnit unit) {
            if (delivered.get()) return;
            try {
                ScheduledFuture<?> future = timer.schedule(task, delay, unit);
                slot.set(future);
                if (delivered.get()) future.cancel(false);
            } catch (RejectedExecutionException e) {
                if (delivered.compareAndSet(false, true)) cleanup();
            }
        }

        void cleanup() {
            if (!cleaned.compareAndSet(false, true)) return;
            cancel(expiry);
            cancel(deadlineTask);
            cancel(graceTask);
            clients.remove(socket);
            closeSocket(socket);
            inFlight.release();
        }
    }

    private static void cancel(AtomicReference<ScheduledFuture<?>> slot) {
        ScheduledFuture<?> future = slot.getAndSet(null);
        if (future != null) future.cancel(false);
    }

    private static RpcException failureFor(Throwable error, boolean dispatched, boolean write) {
        Throwable cause = (error instanceof CompletionException || error instanceof ExecutionException)
                        && error.getCause() != null
                ? error.getCause()
                : error;
        if (cause instanceof RpcException) return (RpcException) cause;
        if (!dispatched) return invalid("Invalid or incomplete UTF-8 JSON request");
        return Errors.of(Reason.INTERNAL, "Internal failure; inspect state before another write.", write);
    }

    private static RpcException oversizedError(boolean write) {
        String message = write
                ? "Response exceeds " + mebibytes(MAX_MESSAGE_BYTES) + "; inspect state before another write."
                : "Response exceeds " + mebibytes(MAX_MESSAGE_BYTES) + "; narrow or page the query.";
        return Errors.of(Reason.OUT_OF_BOUNDS, message, write);
    }

    private static JsonObject resultEnvelope(String id, JsonObject result, MethodSpecs.Spec spec) {
        JsonObject response = envelope(id);
        response.add("result", Errors.withInspect(result, spec.inspect));
        return response;
    }

    private static JsonObject errorEnvelope(String id, RpcException error, MethodSpecs.Spec spec) {
        JsonObject response = envelope(id);
        if (error.unknown) response.add("result", Errors.unknownResult(error, spec == null ? null : spec.inspect));
        else response.add("error", Errors.error(error));
        return response;
    }

    private static JsonObject envelope(String id) {
        JsonObject response = new JsonObject();
        if (id == null) response.add("id", JsonNull.INSTANCE);
        else response.addProperty("id", id);
        return response;
    }

    private static RpcException invalid(String message) {
        return Errors.notApplied(Reason.INVALID_REQUEST, message);
    }

    private static String string(JsonObject object, String key) {
        JsonElement value = object.get(key);
        if (value == null
                || !value.isJsonPrimitive()
                || !value.getAsJsonPrimitive().isString()) throw invalid(key + " must be a string");
        return value.getAsString();
    }

    private static JsonObject readRequest(Socket socket) throws IOException {
        InputStream input = new BufferedInputStream(socket.getInputStream());
        ByteArrayOutputStream bytes = new ByteArrayOutputStream();
        long deadline = System.nanoTime() + TimeUnit.SECONDS.toNanos(3);
        while (true) {
            if (deadline - System.nanoTime() <= 0) throw invalid("Request read deadline exceeded");
            int b = input.read();
            if (b == -1) throw invalid("Request must end with newline");
            if (b == '\n') break;
            if (bytes.size() >= MAX_MESSAGE_BYTES) throw invalid("Request exceeds " + mebibytes(MAX_MESSAGE_BYTES));
            bytes.write(b);
        }
        String text = StandardCharsets.UTF_8
                .newDecoder()
                .onMalformedInput(CodingErrorAction.REPORT)
                .onUnmappableCharacter(CodingErrorAction.REPORT)
                .decode(ByteBuffer.wrap(bytes.toByteArray()))
                .toString();
        try (JsonReader reader = new JsonReader(new StringReader(text))) {
            reader.setLenient(false);
            JsonElement result = readJson(reader, 0);
            if (reader.peek() != JsonToken.END_DOCUMENT || !result.isJsonObject())
                throw invalid("Expected one JSON object");
            return result.getAsJsonObject();
        }
    }

    /** Gson's convenience parser enables leniency; use strict tokens and reject duplicate names. */
    private static JsonElement readJson(JsonReader reader, int depth) throws IOException {
        if (depth > 64) throw invalid("JSON nesting exceeds 64");
        switch (reader.peek()) {
            case BEGIN_OBJECT:
                JsonObject object = new JsonObject();
                reader.beginObject();
                while (reader.hasNext()) {
                    String name = reader.nextName();
                    if (object.has(name)) throw invalid("Duplicate JSON field");
                    object.add(name, readJson(reader, depth + 1));
                }
                reader.endObject();
                return object;
            case BEGIN_ARRAY:
                JsonArray array = new JsonArray();
                reader.beginArray();
                while (reader.hasNext()) array.add(readJson(reader, depth + 1));
                reader.endArray();
                return array;
            case STRING:
                return new JsonPrimitive(reader.nextString());
            case NUMBER:
                return new JsonPrimitive(ToNumberPolicy.LAZILY_PARSED_NUMBER.readNumber(reader));
            case BOOLEAN:
                return new JsonPrimitive(reader.nextBoolean());
            case NULL:
                reader.nextNull();
                return JsonNull.INSTANCE;
            default:
                throw invalid("Invalid JSON token");
        }
    }

    private static String mebibytes(int bytes) {
        return (bytes >> 20) + " MiB";
    }

    private static final class ResponseTooLarge extends RuntimeException {
        private static final long serialVersionUID = 1L;
    }

    private static void sendBounded(
            Socket socket, String id, JsonObject response, boolean write, MethodSpecs.Spec spec) {
        try {
            ByteArrayOutputStream bytes;
            try {
                bytes = encode(response);
            } catch (ResponseTooLarge oversized) {
                bytes = encode(errorEnvelope(id, oversizedError(write), spec));
            }
            bytes.writeTo(socket.getOutputStream());
            socket.getOutputStream().flush();
        } catch (IOException | RuntimeException ignored) {
        }
    }

    private static ByteArrayOutputStream encode(JsonObject response) throws IOException {
        ByteArrayOutputStream bytes = new ByteArrayOutputStream() {
            @Override
            public void write(int b) {
                if ((long) count + 1 > MAX_MESSAGE_BYTES) throw new ResponseTooLarge();
                super.write(b);
            }

            @Override
            public void write(byte[] b, int off, int len) {
                if ((long) count + len > MAX_MESSAGE_BYTES) throw new ResponseTooLarge();
                super.write(b, off, len);
            }
        };
        Writer writer = new OutputStreamWriter(bytes, StandardCharsets.UTF_8);
        GSON.toJson(response, writer);
        writer.flush();
        bytes.write('\n');
        return bytes;
    }

    private static void closeSocket(Socket socket) {
        try {
            socket.close();
        } catch (IOException ignored) {
        }
    }

    /** Returns once the port is released: the blocked accept call holds the listening socket until it returns. */
    @Override
    public synchronized void close() {
        if (closed) return;
        closed = true;
        if (listener != null)
            try {
                listener.close();
            } catch (IOException ignored) {
            }
        boolean interrupted = false;
        while (acceptThread != null && acceptThread.isAlive())
            try {
                acceptThread.join();
            } catch (InterruptedException e) {
                interrupted = true;
            }
        if (interrupted) Thread.currentThread().interrupt();
        for (Socket socket : clients) closeSocket(socket);
        clients.clear();
        workers.shutdownNow();
        replies.shutdownNow();
        timer.shutdownNow();
    }
}
