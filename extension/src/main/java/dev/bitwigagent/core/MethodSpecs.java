package dev.bitwigagent.core;

import com.google.gson.JsonArray;
import com.google.gson.JsonElement;
import com.google.gson.JsonObject;
import com.google.gson.JsonParser;
import java.io.IOException;
import java.io.InputStream;
import java.io.InputStreamReader;
import java.io.Reader;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.Collections;
import java.util.HashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.TreeMap;

/** Host method metadata read from the protocol bundle generated from the Python protocol at build time. */
public final class MethodSpecs {
    public static final String RESOURCE = "/protocol.json";
    private static final Set<String> REQUIREMENTS = Set.of("projectReady", "engine", "notRecording", "stopped");

    /** The transport state a write declares it needs (its spec's requires): nothing, recording off, or also stopped. */
    public enum Transport {
        ANY,
        NOT_RECORDING,
        STOPPED
    }

    public static final class Spec {
        public final boolean readOnly, trackParents, projectWrite, engineRequired;
        public final Transport transport;
        public final int defaultTimeoutMs, maxTimeoutMs;
        public final SchemaValidator params, timeout;
        /** The read method an unknown result of this write points at; null for a read. */
        public final String inspect;

        private Spec(
                boolean readOnly,
                boolean trackParents,
                Set<String> requires,
                int defaultTimeoutMs,
                int maxTimeoutMs,
                SchemaValidator params,
                SchemaValidator timeout,
                String inspect) {
            this.inspect = inspect;
            this.readOnly = readOnly;
            this.trackParents = trackParents;
            this.projectWrite = requires.contains("projectReady");
            this.engineRequired = requires.contains("engine");
            this.transport = requires.contains("stopped")
                    ? Transport.STOPPED
                    : requires.contains("notRecording") ? Transport.NOT_RECORDING : Transport.ANY;
            this.defaultTimeoutMs = defaultTimeoutMs;
            this.maxTimeoutMs = maxTimeoutMs;
            this.params = params;
            this.timeout = timeout;
        }
    }

    public static final class Limits {
        public final int trackWindow,
                sceneWindow,
                deviceWindow,
                sendWindow,
                markerWindow,
                gridModules,
                lanePoints,
                remotePageSlots,
                parameterResolution,
                minTimeoutMs,
                maxMessageBytes,
                defaultPort,
                maxClipLength,
                responseGraceMs,
                pointBeatDivisor,
                maxStringUnits,
                maxSlices;
        public final double beatGrid, durationResolution, normalizedTolerance, maxCurve, modulatorStepLimit;

        private Limits(JsonObject object) {
            trackWindow = integer(object, "trackWindow");
            sceneWindow = integer(object, "sceneWindow");
            deviceWindow = integer(object, "deviceWindow");
            sendWindow = integer(object, "sendWindow");
            markerWindow = integer(object, "markerWindow");
            gridModules = integer(object, "gridModules");
            lanePoints = integer(object, "lanePoints");
            remotePageSlots = integer(object, "remotePageSlots");
            parameterResolution = integer(object, "parameterResolution");
            minTimeoutMs = integer(object, "minTimeoutMs");
            maxMessageBytes = integer(object, "maxMessageBytes");
            defaultPort = integer(object, "defaultPort");
            maxClipLength = integer(object, "maxClipLength");
            responseGraceMs = integer(object, "responseGraceMs");
            pointBeatDivisor = integer(object, "pointBeatDivisor");
            maxStringUnits = integer(object, "maxStringUnits");
            maxSlices = integer(object, "maxSlices");
            beatGrid = object.get("beatGrid").getAsDouble();
            durationResolution = object.get("durationResolution").getAsDouble();
            normalizedTolerance = object.get("normalizedTolerance").getAsDouble();
            maxCurve = object.get("maxCurve").getAsDouble();
            modulatorStepLimit = object.get("modulatorStepLimit").getAsDouble();
            if (Math.min(Math.min(trackWindow, sceneWindow), Math.min(deviceWindow, sendWindow)) < 1
                    || Math.min(
                                    Math.min(markerWindow, gridModules),
                                    Math.min(lanePoints, Math.min(remotePageSlots, minTimeoutMs)))
                            < 1
                    || parameterResolution < 2
                    || maxMessageBytes < 1
                    || defaultPort < 1
                    || defaultPort > 65535
                    || maxClipLength < 1
                    || responseGraceMs < 2
                    || pointBeatDivisor < 1
                    || maxStringUnits < 1
                    || maxSlices < 1
                    || !(beatGrid > 0)
                    || !(durationResolution > 0)
                    || !(normalizedTolerance > 0)
                    || !(maxCurve > 0)
                    || !(modulatorStepLimit > 0)) throw new IllegalStateException("limits must be positive");
        }
    }

    /** The wire vocabulary: protocol version, outcomes in rising severity, error codes, verifications, reason to code. */
    public static final class Vocabulary {
        public final String protocol;
        public final List<String> outcomes, errorCodes, verifications;
        public final Map<String, String> reasons;

        private Vocabulary(JsonObject root) {
            protocol = root.get("protocol").getAsString();
            outcomes = strings(root.getAsJsonArray("outcomes"));
            errorCodes = strings(root.getAsJsonArray("errorCodes"));
            verifications = strings(root.getAsJsonArray("verifications"));
            Map<String, String> map = new TreeMap<>();
            for (Map.Entry<String, JsonElement> entry :
                    root.getAsJsonObject("reasons").entrySet()) {
                String code = entry.getValue().getAsString();
                if (!errorCodes.contains(code))
                    throw new IllegalStateException("reason " + entry.getKey() + " has unknown code " + code);
                map.put(entry.getKey(), code);
            }
            reasons = Collections.unmodifiableMap(map);
            if (protocol.isEmpty() || outcomes.isEmpty() || reasons.isEmpty())
                throw new IllegalStateException("vocabulary must not be empty");
        }

        private static List<String> strings(JsonArray array) {
            List<String> out = new ArrayList<>();
            for (JsonElement item : array) out.add(item.getAsString());
            return Collections.unmodifiableList(out);
        }
    }

    /**
     * How a ref kind's fields are used: locate finds the object, compared must match, targetOnly when written. A kind
     * without fields (the transport) is a singleton its kind alone names.
     */
    public static final class RefRoles {
        public final List<String> locate, compared, targetOnly;

        private RefRoles(JsonObject object) {
            locate = Vocabulary.strings(object.getAsJsonArray("locate"));
            compared = Vocabulary.strings(object.getAsJsonArray("compared"));
            targetOnly = Vocabulary.strings(object.getAsJsonArray("targetOnly"));
            if (locate.isEmpty() && !(compared.isEmpty() && targetOnly.isEmpty()))
                throw new IllegalStateException("a ref kind with fields needs a locating field");
        }
    }

    /** A clips.transform op Bitwig runs as its own command: the action id and, by clip kind, how it is verified. */
    public static final class ClipOp {
        public final String action;
        public final Map<String, String> verifiedBy;
        /** Whether it also takes arranger clips, under arranger focus. */
        public final boolean arranger;
        /** Whether it takes arranger clips through a native call on the clip instead (no focus, nothing selected). */
        public final boolean arrangerNative;

        private ClipOp(JsonObject object) {
            action = object.get("action").getAsString();
            arranger = object.get("arranger").getAsBoolean();
            arrangerNative = object.get("arrangerNative").getAsBoolean();
            Map<String, String> map = new TreeMap<>();
            for (Map.Entry<String, JsonElement> entry :
                    object.getAsJsonObject("verifiedBy").entrySet())
                map.put(entry.getKey(), entry.getValue().getAsString());
            verifiedBy = Collections.unmodifiableMap(map);
        }
    }

    private final Map<String, Spec> hostMethods;
    private final Map<String, ClipOp> clipOps;
    private final Limits limits;
    private final Vocabulary vocabulary;
    private final Map<String, RefRoles> refRoles;
    private final Map<String, String> refReads;
    private final List<String> parameterOwners;
    private final List<String> nextActions;

    private MethodSpecs(
            Map<String, Spec> hostMethods,
            Limits limits,
            Vocabulary vocabulary,
            JsonObject refs,
            JsonObject clipOps,
            JsonArray nextActions) {
        this.hostMethods = Collections.unmodifiableMap(hostMethods);
        Map<String, ClipOp> ops = new TreeMap<>();
        for (Map.Entry<String, JsonElement> entry : clipOps.entrySet())
            ops.put(entry.getKey(), new ClipOp(entry.getValue().getAsJsonObject()));
        this.clipOps = Collections.unmodifiableMap(ops);
        this.limits = limits;
        this.vocabulary = vocabulary;
        Map<String, RefRoles> roles = new TreeMap<>();
        for (Map.Entry<String, JsonElement> entry :
                refs.getAsJsonObject("roles").entrySet())
            roles.put(entry.getKey(), new RefRoles(entry.getValue().getAsJsonObject()));
        Map<String, String> reads = new TreeMap<>();
        for (Map.Entry<String, JsonElement> entry :
                refs.getAsJsonObject("reads").entrySet())
            reads.put(entry.getKey(), entry.getValue().getAsString());
        if (roles.isEmpty() || reads.isEmpty()) throw new IllegalStateException("no ref kinds");
        this.refRoles = Collections.unmodifiableMap(roles);
        this.refReads = Collections.unmodifiableMap(reads);
        this.parameterOwners = Vocabulary.strings(refs.getAsJsonArray("parameterOwners"));
        this.nextActions = Vocabulary.strings(nextActions);
    }

    public static MethodSpecs load() {
        try (InputStream in = MethodSpecs.class.getResourceAsStream(RESOURCE)) {
            if (in == null) throw new IllegalStateException("Protocol bundle " + RESOURCE + " is missing");
            return parse(new InputStreamReader(in, StandardCharsets.UTF_8));
        } catch (IOException e) {
            throw new IllegalStateException("Protocol bundle " + RESOURCE + " is unreadable", e);
        }
    }

    public static MethodSpecs parse(Reader bundle) {
        try {
            Map<String, Spec> specs = new TreeMap<>();
            JsonObject root = JsonParser.parseReader(bundle).getAsJsonObject();
            Limits limits = new Limits(root.getAsJsonObject("limits"));
            Vocabulary vocabulary = new Vocabulary(root);
            for (Map.Entry<String, JsonElement> entry :
                    root.getAsJsonObject("methods").entrySet()) {
                JsonObject method = entry.getValue().getAsJsonObject();
                if (flag(method, "host")) specs.put(entry.getKey(), spec(entry.getKey(), method, limits.minTimeoutMs));
            }
            if (specs.isEmpty()) throw new IllegalStateException("no host methods");
            return new MethodSpecs(
                    specs,
                    limits,
                    vocabulary,
                    root.getAsJsonObject("refs"),
                    root.getAsJsonObject("clipOps"),
                    root.getAsJsonArray("nextActions"));
        } catch (RuntimeException e) {
            throw new IllegalStateException("Protocol bundle " + RESOURCE + " is malformed: " + e.getMessage(), e);
        }
    }

    private static Spec spec(String name, JsonObject method, int minTimeoutMs) {
        Set<String> requires = new HashSet<>();
        for (JsonElement item : method.getAsJsonArray("requires")) {
            String requirement = item.getAsString();
            if (!REQUIREMENTS.contains(requirement))
                throw new IllegalStateException(name + " requires unknown " + requirement);
            requires.add(requirement);
        }
        int def = integer(method, "defaultTimeoutMs"), max = integer(method, "maxTimeoutMs");
        if (def < minTimeoutMs || def > max) throw new IllegalStateException(name + " has an invalid timeout range");
        JsonElement inspect = method.get("inspect");
        return new Spec(
                flag(method, "readOnly"),
                flag(method, "trackParents"),
                requires,
                def,
                max,
                paramsSchema(name, method),
                timeoutSchema(name, method),
                inspect == null || inspect.isJsonNull() ? null : inspect.getAsString());
    }

    private static JsonObject properties(String name, JsonObject method) {
        JsonObject schema = method.getAsJsonObject("inputSchema");
        if (schema == null
                || !schema.has("properties")
                || !schema.get("properties").isJsonObject())
            throw new IllegalStateException(name + " inputSchema has no properties");
        return schema.getAsJsonObject("properties");
    }

    private static SchemaValidator compileSchema(String name, JsonObject schema, String label) {
        try {
            return SchemaValidator.compile(schema, label);
        } catch (IllegalStateException e) {
            throw new IllegalStateException(name + " inputSchema: " + e.getMessage(), e);
        }
    }

    /** timeoutMs travels in the request envelope, so it is not part of the params schema. */
    private static SchemaValidator paramsSchema(String name, JsonObject method) {
        properties(name, method);
        JsonObject schema = method.getAsJsonObject("inputSchema").deepCopy();
        schema.getAsJsonObject("properties").remove("timeoutMs");
        return compileSchema(name, schema, "params");
    }

    /** The envelope's timeoutMs is checked by the schema's own node for it. */
    private static SchemaValidator timeoutSchema(String name, JsonObject method) {
        JsonElement node = properties(name, method).get("timeoutMs");
        if (node == null) throw new IllegalStateException(name + " inputSchema has no timeoutMs");
        JsonObject properties = new JsonObject();
        properties.add("timeoutMs", node.deepCopy());
        JsonObject schema = new JsonObject();
        schema.addProperty("type", "object");
        schema.addProperty("additionalProperties", false);
        schema.add("properties", properties);
        return compileSchema(name, schema, "request");
    }

    private static boolean flag(JsonObject object, String key) {
        JsonElement value = object.get(key);
        if (value == null
                || !value.isJsonPrimitive()
                || !value.getAsJsonPrimitive().isBoolean()) throw new IllegalStateException(key + " must be a boolean");
        return value.getAsBoolean();
    }

    private static int integer(JsonObject object, String key) {
        JsonElement value = object.get(key);
        if (value == null
                || !value.isJsonPrimitive()
                || !value.getAsJsonPrimitive().isNumber()) throw new IllegalStateException(key + " must be an integer");
        return value.getAsBigDecimal().intValueExact();
    }

    public Limits limits() {
        return limits;
    }

    public Vocabulary vocabulary() {
        return vocabulary;
    }

    public Set<String> methods() {
        return hostMethods.keySet();
    }

    public Map<String, RefRoles> refRoles() {
        return refRoles;
    }

    /** By variant tag (see {@link Refs#tag}), the read method that returns refs of that variant. */
    public Map<String, String> refReads() {
        return refReads;
    }

    public List<String> parameterOwners() {
        return parameterOwners;
    }

    /** Bitwig's Next Action functions by their host wire names, as clips.set nextAction takes them. */
    public List<String> nextActions() {
        return nextActions;
    }

    /** By op name, the clips.transform ops Bitwig runs as its own commands. */
    public Map<String, ClipOp> clipOps() {
        return clipOps;
    }

    public boolean contains(String method) {
        return hostMethods.containsKey(method);
    }

    public Spec get(String method) {
        Spec spec = hostMethods.get(method);
        if (spec == null) throw new IllegalArgumentException("Unknown host method: " + method);
        return spec;
    }
}
