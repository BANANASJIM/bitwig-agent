package dev.bitwigagent.mix;

import static org.junit.jupiter.api.Assertions.*;

import com.google.gson.JsonObject;
import dev.bitwigagent.FakeHost;
import dev.bitwigagent.HostFixture;
import dev.bitwigagent.core.Refs;
import org.junit.jupiter.api.Test;

public final class MixFieldTableTest {

    @Test
    void soloWritesVerifyAndRoundTripIdempotently() {
        HostFixture f = new HostFixture();
        MixModule module = f.services.mix();
        JsonObject p = HostFixture.json("{\"solo\":true}");
        p.add("target", HostFixture.track(HostFixture.B));
        JsonObject first = f.call(module, "tracks.set", p);
        assertEquals("applied", first.get("outcome").getAsString());
        assertEquals(1, f.tracks[1].child("solo").writes);
        assertEquals(0, f.tracks[0].child("solo").writes);
        JsonObject again = f.call(module, "tracks.set", p);
        assertEquals("already_matched", again.get("outcome").getAsString());
        assertEquals(1, f.tracks[1].child("solo").writes);
        assertTrue(f.call(module, "tracks.get", HostFixture.targeting(HostFixture.B))
                .get("solo")
                .getAsBoolean());
    }

    @Test
    void sendChangeMidWriteStopsRemainingFieldsAndReportsUnknown() {
        HostFixture f = new HostFixture();
        MixModule module = f.services.mix();
        FakeHost send = f.tracks[0].child("sendBank").item(0);
        send.child("value").afterWrite = () -> f.tracks[0].child("channelId").emit(HostFixture.C);
        JsonObject p = HostFixture.json("{\"value\":0.6,\"enabled\":false}");
        p.add("target", Refs.send(HostFixture.track(HostFixture.A), 0, "Reverb"));
        JsonObject result = f.call(module, "tracks.sends.set", p);
        assertEquals("unknown", result.get("outcome").getAsString());
        assertEquals("target_changed", result.get("reason").getAsString());
        assertEquals(1, send.child("value").writes);
        assertEquals(0, send.child("isEnabled").writes);
    }

    @Test
    void unobservedSendNameMarksSendObservationsIncomplete() {
        HostFixture f = new HostFixture();
        f.tracks[0].child("sendBank").item(0).child("name").notifyInitial = false;
        MixModule module = f.services.mix();
        JsonObject result = f.call(module, "tracks.get", HostFixture.targeting(HostFixture.A));
        assertFalse(result.get("sendObservationsComplete").getAsBoolean());
        assertFalse(result.get("observationsComplete").getAsBoolean());
        JsonObject send = result.getAsJsonArray("sends").get(0).getAsJsonObject();
        assertFalse(send.has("ref"));
        assertTrue(send.get("name").isJsonNull());
    }
}
