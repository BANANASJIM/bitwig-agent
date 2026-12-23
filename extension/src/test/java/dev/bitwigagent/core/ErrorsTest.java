package dev.bitwigagent.core;

import static org.junit.jupiter.api.Assertions.*;

import com.google.gson.JsonObject;
import com.google.gson.JsonParser;
import dev.bitwigagent.rpc.RpcServer;
import java.io.StringReader;
import java.util.concurrent.CompletionException;
import org.junit.jupiter.api.Test;

/** The wire vocabulary and the one place failures become errors or unknown results. */
public final class ErrorsTest {
    @Test
    void javaVocabularyEqualsTheBundle() {
        MethodSpecs.Vocabulary vocabulary = MethodSpecs.load().vocabulary();
        assertDoesNotThrow(() -> Reason.check(vocabulary));
        assertEquals(ErrorCode.STALE, Reason.TARGET_CHANGED.code());
        assertEquals(ErrorCode.PENDING, Reason.UNRESOLVED.code());
        assertEquals(ErrorCode.INCOMPATIBLE, Reason.PROTOCOL_MISMATCH.code());
    }

    @Test
    void aBundleThatDisagreesFailsTheCheck() {
        JsonObject bundle = bundleJson();
        bundle.getAsJsonObject("reasons").remove("busy");
        assertThrows(IllegalStateException.class, () -> Reason.check(parse(bundle)), "a missing reason");
        bundle.getAsJsonObject("reasons").addProperty("idle", "pending");
        assertThrows(IllegalStateException.class, () -> Reason.check(parse(bundle)), "a renamed reason");
        JsonObject reordered = bundleJson();
        reordered.add(
                "outcomes",
                JsonParser.parseString("[\"applied\",\"already_matched\",\"sent\",\"not_applied\",\"unknown\"]"));
        assertThrows(IllegalStateException.class, () -> Reason.check(parse(reordered)), "severity order matters");
        JsonObject verifications = bundleJson();
        verifications.add("verifications", JsonParser.parseString("[\"native_readback\",\"api_readback\"]"));
        assertThrows(IllegalStateException.class, () -> Reason.check(parse(verifications)), "a missing verification");
    }

    private static JsonObject bundleJson() {
        try (java.io.InputStream in = MethodSpecs.class.getResourceAsStream(MethodSpecs.RESOURCE)) {
            return JsonParser.parseReader(new java.io.InputStreamReader(in, java.nio.charset.StandardCharsets.UTF_8))
                    .getAsJsonObject();
        } catch (java.io.IOException e) {
            throw new AssertionError(e);
        }
    }

    private static MethodSpecs.Vocabulary parse(JsonObject bundle) {
        return MethodSpecs.parse(new StringReader(bundle.toString())).vocabulary();
    }

    @Test
    void outcomesRiseInSeverity() {
        assertEquals(Outcome.UNKNOWN, Outcome.APPLIED.worst(Outcome.UNKNOWN));
        assertEquals(Outcome.APPLIED, Outcome.ALREADY_MATCHED.worst(Outcome.APPLIED));
        assertEquals(Outcome.NOT_APPLIED, Outcome.NOT_APPLIED.worst(Outcome.SENT));
        assertTrue(Outcome.SENT.succeeded() && Outcome.ALREADY_MATCHED.succeeded());
        assertFalse(Outcome.NOT_APPLIED.succeeded() || Outcome.UNKNOWN.succeeded());
        assertEquals("already_matched", Outcome.ALREADY_MATCHED.wire());
    }

    @Test
    void errorsSerializeCodeReasonMessageAndNext() {
        JsonObject plain = Errors.error(Errors.notApplied(Reason.BUSY, "m"));
        assertEquals("{\"code\":\"pending\",\"reason\":\"busy\",\"message\":\"m\"}", plain.toString());
        JsonObject next = Errors.error(Errors.notApplied(Reason.UNRESOLVED, "m", "ack x"));
        assertEquals("ack x", next.get("next").getAsString());
        RpcException invalid = Errors.invalid("bad");
        assertTrue(invalid.is(Reason.INVALID_PARAMS)
                && !invalid.unknown
                && invalid.code().equals("invalid_params"));
        assertTrue(Errors.notApplied(Reason.NATIVE_UNAVAILABLE, "u").isBindingUnavailable());
        assertTrue(Errors.notApplied(Reason.HOST_MISMATCH, "m").isBindingUnavailable());
        assertFalse(invalid.isBindingUnavailable());
    }

    @Test
    void nativeFailurePreservesRpcAndMapsLinkageAndOtherThrowables() {
        RpcException existing = Errors.notApplied(Reason.BUSY, "busy");
        assertSame(existing, Errors.nativeFailure("Grid operation", existing));
        RpcException linkage = Errors.nativeFailure("Grid operation", new LinkageError("boom"));
        assertTrue(linkage.is(Reason.NATIVE_UNAVAILABLE) && !linkage.unknown);
        assertEquals(
                "Native Grid operation failed; inspect the loaded host binding and current state.",
                linkage.getMessage());
        RpcException other = Errors.nativeFailure("modulator read", new IllegalStateException("oops"));
        assertTrue(other.is(Reason.NATIVE_UNAVAILABLE) && !other.unknown);
        assertEquals(
                "Modulator read failed: IllegalStateException; inspect the exact host binding.", other.getMessage());
    }

    @Test
    void unknownFailuresSerializeAsResults() {
        RpcException unknown = Errors.unknown(Reason.NOT_OBSERVED, "m");
        assertTrue(unknown.unknown && Errors.of(Reason.DEADLINE, "m", true).unknown);
        assertFalse(Errors.of(Reason.DEADLINE, "m", false).unknown);
        assertEquals(
                "{\"outcome\":\"unknown\",\"reason\":\"not_observed\",\"message\":\"m\"}",
                Errors.unknownResult(unknown).toString());
        assertEquals(
                "n",
                Errors.unknownResult(Errors.notApplied(Reason.BUSY, "m", "n"))
                        .get("next")
                        .getAsString());
    }

    @Test
    void aFailureBeforeDispatchIsAnErrorAndAfterItAnUnknownResult() {
        HostOperation before = new HostOperation(Long.MAX_VALUE);
        before.fail(Errors.notApplied(Reason.TARGET_CHANGED, "moved"));
        CompletionException error = assertThrows(CompletionException.class, before.result::join);
        assertTrue(((RpcException) error.getCause()).is(Reason.TARGET_CHANGED));

        HostOperation internal = new HostOperation(Long.MAX_VALUE);
        internal.fail(new IllegalStateException("boom"));
        assertTrue(((RpcException) assertThrows(CompletionException.class, internal.result::join)
                        .getCause())
                .is(Reason.INTERNAL));

        HostOperation after = new HostOperation(Long.MAX_VALUE);
        after.markDispatched();
        after.fail(new IllegalStateException("boom"));
        JsonObject result = after.result.join();
        assertEquals("unknown", result.get("outcome").getAsString());
        assertEquals("internal", result.get("reason").getAsString());

        HostOperation job = new HostOperation(Long.MAX_VALUE);
        job.markDispatched();
        job.job = dev.bitwigagent.recovery.JobsModule.job("render:1", "export.audio", "unknown");
        job.fail(Errors.notApplied(Reason.DEADLINE, "late"));
        assertEquals(
                "render:1",
                job.result.join().getAsJsonObject("job").get("id").getAsString(),
                "an unknown result names its job");

        HostOperation pending = new HostOperation(Long.MAX_VALUE);
        pending.markDispatched();
        JsonObject handle = new JsonObject();
        handle.addProperty("next", "Follow it with jobs.get.");
        pending.pending = () -> handle;
        pending.fail(Errors.notApplied(Reason.DEADLINE, "late"));
        assertEquals(handle, pending.result.join(), "a deadline after the native job exists is its running handle");

        HostOperation expiring = new HostOperation(Long.MAX_VALUE);
        assertTrue(((RpcServer.Expiring) expiring.result).expire(), "an undispatched operation expires");
        assertTrue(((RpcException) assertThrows(CompletionException.class, expiring.result::join)
                        .getCause())
                .is(Reason.DEADLINE));
        assertThrows(RpcException.class, expiring::markDispatched, "an expired operation never dispatches");
        assertFalse(expiring.dispatched());
        assertFalse(((RpcServer.Expiring) job.result).expire(), "a dispatched operation does not expire");

        HostOperation flagged = new HostOperation(Long.MAX_VALUE);
        flagged.fail(Errors.unknown(Reason.READBACK_MISMATCH, "differs"));
        assertEquals("readback_mismatch", flagged.result.join().get("reason").getAsString());
    }

    @Test
    void anUnknownResultAfterDispatchNamesTheReadOfItsMethod() {
        HostOperation after = new HostOperation(Long.MAX_VALUE, "transport.get");
        after.markDispatched();
        after.fail(Errors.notApplied(Reason.UNSAFE_STATE, "state changed while the write was running"));
        JsonObject result = after.result.join();
        assertEquals("unknown", result.get("outcome").getAsString());
        assertEquals("transport.get", result.get("next").getAsString());

        HostOperation own = new HostOperation(Long.MAX_VALUE, "transport.get");
        own.markDispatched();
        own.fail(Errors.notApplied(Reason.BUSY, "m", "tracks.list"));
        assertEquals("tracks.list", own.result.join().get("next").getAsString(), "a module's own next wins");

        HostOperation before = new HostOperation(Long.MAX_VALUE, "transport.get");
        before.fail(Errors.notApplied(Reason.BUSY, "m"));
        assertNull(((RpcException) assertThrows(CompletionException.class, before.result::join)
                        .getCause())
                .next);

        HostOperation none = new HostOperation(Long.MAX_VALUE);
        none.markDispatched();
        none.fail(Errors.notApplied(Reason.BUSY, "m"));
        assertFalse(none.result.join().has("next"), "a request without a method spec names no read");
    }

    @Test
    void everyHostWriteNamesAnExistingReadAndReadsNone() {
        MethodSpecs specs = MethodSpecs.load();
        for (String method : specs.methods()) {
            MethodSpecs.Spec spec = specs.get(method);
            if (spec.readOnly) assertNull(spec.inspect, method);
            else {
                assertNotNull(spec.inspect, method + " names a read");
                assertTrue(specs.contains(spec.inspect), method + " points at a host method");
                assertTrue(specs.get(spec.inspect).readOnly, method + " points at a read");
            }
        }
    }
}
