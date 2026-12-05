package dev.bitwigagent.recovery;

import com.google.gson.JsonObject;
import dev.bitwigagent.core.Errors;
import dev.bitwigagent.core.HostModule;
import dev.bitwigagent.core.HostOperation;
import dev.bitwigagent.core.Params;
import dev.bitwigagent.core.Reason;
import dev.bitwigagent.core.Results;
import dev.bitwigagent.core.RpcException;
import java.util.LinkedHashMap;
import java.util.Map;
import java.util.Set;
import java.util.UUID;
import java.util.regex.Pattern;

/** {@code jobs.get}: the state of a long operation whose request returned a running {@code job} handle. */
public final class JobsModule implements HostModule {
    static final Set<String> METHODS = Set.of("jobs.get");

    /** A domain that runs long operations; job ids are {@code <kind>:<session>:<n>}. */
    public interface Source {
        String kind();

        /** Completes {@code op} with the running handle or the original call's result carrying {@code job}, or fails if {@code id} is not its job. */
        void job(HostOperation op, String id);
    }

    private final Map<String, Source> sources = new LinkedHashMap<>();

    public JobsModule(Source... sources) {
        for (Source source : sources) this.sources.put(source.kind(), source);
    }

    static final Pattern ID = Pattern.compile("([A-Za-z]+):([0-9a-z]+):[0-9]+");

    public static String newSession() {
        return UUID.randomUUID().toString().substring(0, 6);
    }

    public static String id(String kind, String session, int sequence) {
        return kind + ":" + session + ":" + sequence;
    }

    public static void lost(HostOperation op, String id) {
        JsonObject result = Results.unknown();
        result.addProperty("reason", Reason.NOT_OBSERVED.wire());
        result.addProperty(
                "message",
                "This host has no job " + id + " (the extension restarted, or a later job replaced it): the job's"
                        + " outcome is not known.");
        result.addProperty("next", "Inspect the files, arranger.list and status; never resend it.");
        op.result.complete(ended(result, id, null, "unknown", false));
    }

    public static JsonObject job(String id, String method, String state) {
        return descriptor(id, method, state, false);
    }

    public static RpcException unknownJob(String id) {
        return Errors.notApplied(Reason.TARGET_NOT_FOUND, "No current job has id " + id + ".");
    }

    public static JsonObject running(String id, String method, String phase, long elapsedMs, boolean acknowledged) {
        JsonObject progress = new JsonObject();
        progress.addProperty("phase", phase);
        progress.addProperty("elapsedMs", elapsedMs);
        JsonObject job = descriptor(id, method, "running", acknowledged);
        job.add("progress", progress);
        JsonObject result = new JsonObject();
        result.add("job", job);
        result.addProperty("next", "Follow it with jobs.get " + id + "; never resend it.");
        return result;
    }

    public static JsonObject ended(JsonObject result, String id, String method, String state, boolean acknowledged) {
        result.add("job", descriptor(id, method, state, acknowledged));
        return result;
    }

    private static JsonObject descriptor(String id, String method, String state, boolean acknowledged) {
        JsonObject job = new JsonObject();
        job.addProperty("id", id);
        if (method != null) job.addProperty("method", method);
        job.addProperty("state", state);
        if (acknowledged) job.addProperty("acknowledged", true);
        return job;
    }

    @Override
    public Set<String> methods() {
        return METHODS;
    }

    @Override
    public void validate(String method, JsonObject params) {
        Params.fields(params, Set.of("id"), Set.of());
        Params.string(params, "id");
    }

    @Override
    public void dispatch(HostOperation operation, String method, JsonObject params) {
        String id = params.get("id").getAsString();
        var form = ID.matcher(id);
        Source source = form.matches() ? sources.get(form.group(1)) : null;
        if (source == null) throw unknownJob(id);
        source.job(operation, id);
    }
}
