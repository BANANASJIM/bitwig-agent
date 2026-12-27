package dev.bitwigagent.device;

import static dev.bitwigagent.RpcAssert.*;
import static org.junit.jupiter.api.Assertions.*;

import com.bitwig.extension.callback.*;
import com.google.gson.*;
import dev.bitwigagent.FakeHost;
import dev.bitwigagent.HostFixture;
import dev.bitwigagent.ScheduledTasks;
import dev.bitwigagent.core.DisplaySolver;
import dev.bitwigagent.core.HostOperation;
import dev.bitwigagent.core.Refs;
import dev.bitwigagent.core.RpcException;
import dev.bitwigagent.host.DeviceSources;
import java.util.*;
import java.util.function.DoubleFunction;
import org.junit.jupiter.api.Test;

/** parameters.list and parameters.set on the simulated host: direct parameters by ref, display writes by bisection. */
public final class ParameterModuleTest {
    private static final String LAYER = "00000000-0000-4000-8000-0000000000aa";
    private static final JsonObject track = Refs.track(HostFixture.A, "Track 0");
    private static final JsonObject eq = Refs.device(track, 0, "EQ+");
    private static final JsonObject comp = Refs.device(track, 1, "Comp");
    private static final JsonObject rack = Refs.device(track, 2, "Instrument Layer");
    private static final JsonObject chain = Refs.chain(rack, LAYER, "Pad");
    private static final JsonObject synth = Refs.device(chain, 0, "Polysynth");

    /** A device with direct parameters whose host-side model is a value and the text the host shows for it. */
    private static final class Direct {
        final FakeHost node;
        final Map<String, Double> values = new LinkedHashMap<>();
        final Map<String, String> names = new LinkedHashMap<>();
        final Map<String, DoubleFunction<String>> displays = new HashMap<>();
        final Set<String> ignoredWrites = new HashSet<>();
        DirectParameterNormalizedValueChangedCallback valueCallback;
        DirectParameterNameChangedCallback nameCallback;
        StringArrayValueChangedCallback idCallback;
        DirectParameterDisplayedValueChangedCallback displayCallback;
        String[] observed;
        int writes;
        final List<String[]> observations = new ArrayList<>();

        Direct(FakeHost node) {
            this.node = node;
            node.on("addDirectParameterIdObserver", args -> {
                idCallback = (StringArrayValueChangedCallback) args[0];
                idCallback.valueChanged(values.keySet().toArray(new String[0]));
                return null;
            });
            node.on("addDirectParameterNameObserver", args -> {
                nameCallback = (DirectParameterNameChangedCallback) args[1];
                names.forEach(nameCallback::directParameterNameChanged);
                return null;
            });
            node.on("addDirectParameterNormalizedValueObserver", args -> {
                valueCallback = (DirectParameterNormalizedValueChangedCallback) args[0];
                values.forEach(valueCallback::directParameterNormalizedValueChanged);
                return null;
            });
            node.on("setDirectParameterValueNormalized", args -> {
                String id = (String) args[0];
                // Bitwig's DeviceProxy.doSetDirectParameterValueNormalized computes raw * (1 / (resolution - 1))
                // (6.1.4, 6.1.7, 6.1.10).
                double value = ((Number) args[1]).doubleValue() / (((Number) args[2]).doubleValue() - 1);
                writes++;
                if (ignoredWrites.contains(id)) return null;
                values.put(id, value);
                valueCallback.directParameterNormalizedValueChanged(id, value);
                showIfObserved(id);
                return null;
            });
            FakeHost observer = node.child("directDisplayObserver");
            observer.onCall = (name, args) -> {
                if (!name.equals("setObservedParameterIds")) return;
                observed = (String[]) args[0];
                observations.add(observed);
                displayCallback =
                        (DirectParameterDisplayedValueChangedCallback) node.child("directDisplayCallback").data;
                if (observed != null) for (String id : observed) showIfObserved(id);
            };
        }

        /** When set, the host reports a display this many milliseconds after the value it belongs to. */
        ScheduledTasks later;

        long delayMs;

        void showIfObserved(String id) {
            if (observed == null || !Arrays.asList(observed).contains(id) || !displays.containsKey(id)) return;
            String text = displays.get(id).apply(values.get(id));
            if (delayMs > 0)
                later.schedule(() -> displayCallback.directParameterDisplayedValueChanged(id, text), delayMs);
            else displayCallback.directParameterDisplayedValueChanged(id, text);
        }
    }

    private static final class Fixture {
        final HostFixture host;
        final FakeHost bank;
        final FakeHost eqNode, compNode, rackNode;
        final Direct eqParameters, compParameters;
        /** The root devices and the device inside the rack's chain, in the simulated native document. */
        final FakeChains.Node eqNative = new FakeChains.Node("EQ+", "audio-effect"),
                compNative = new FakeChains.Node("Comp", "audio-effect"),
                synth = new FakeChains.Node("Polysynth", "instrument");

        final FakeChains.Param gain, freq, mode, ratio;
        final ParameterModule parameters;
        final DeviceSources sources;

        Fixture() {
            this(new HostFixture());
        }

        Fixture(HostFixture host) {
            this.host = host;
            bank = host.tracks[0].child("createDeviceBank");
            eqNode = bank.item(0);
            compNode = bank.item(1);
            rackNode = bank.item(2);
            eqParameters = new Direct(eqNode);
            compParameters = new Direct(compNode);
            sources = host.services.sources;
            compParameters.later = host.tasks;
            eqParameters.later = host.tasks;
            gain = param(eqParameters, eqNative, "gain", "Gain", .5, v -> String.format("%.1f dB", -24 + 36 * v));
            freq = param(eqParameters, eqNative, "freq", "Frequency", .25, Fixture::hertz);
            mode = param(eqParameters, eqNative, "mode", "Mode", 0, v -> "LP 24");
            ratio = param(
                    compParameters, compNative, "ratio", "Ratio", .1, v -> String.format("%.2f dB", -60 + 66 * v));
            ratio.reported = v -> compParameters.values.put("ratio", v);
            device(eqNode, 0, "EQ+", "audio-effect");
            device(compNode, 1, "Comp", "audio-effect");
            device(rackNode, 2, "Instrument Layer", "instrument");
            bank.child("itemCount").emit(3);
            FakeChains chains = host.services.nativeChains;
            if (chains != null) {
                chains.root(0, 0, eqNative);
                chains.root(0, 1, compNative);
                chains.root(0, 2, FakeChains.device("Instrument Layer").layered())
                        .chain(LAYER, "Pad", synth);
            }
            synth.param("cutoff", "Cutoff", .5).display = Fixture::hertz;
            RemoteModule remotes = host.services.remote();
            parameters = host.services.parameters(remotes);
        }

        static String hertz(double v) {
            return String.format("%.0f Hz", 20 * Math.pow(1000, v));
        }

        /** One parameter as the API reports it and as the native document holds it. */
        static FakeChains.Param param(
                Direct api, FakeChains.Node node, String id, String name, double value, DoubleFunction<String> shown) {
            api.values.put(id, value);
            api.names.put(id, name);
            api.displays.put(id, shown);
            FakeChains.Param param = node.param(id, name, value);
            param.display = shown;
            return param;
        }

        /** Makes the Comp a plug-in. */
        void plugin() {
            compNode.child("isPlugin").emit(true);
        }

        static void device(FakeHost node, int position, String name, String type) {
            node.child("exists").emit(true);
            node.child("position").emit(position);
            node.child("deviceType").emit(type);
            node.child("name").emit(name);
        }

        JsonObject run(String method, JsonObject params) {
            HostOperation op = host.submit(parameters, method, params);
            while (!op.result.isDone()) host.next();
            return op.result.join();
        }

        HostOperation start(String method, JsonObject params) {
            return host.submit(parameters, method, params);
        }

        void finish(HostOperation op) {
            while (!op.result.isDone()) host.next();
        }

        /** The error a request ends in, once the host has run everything it scheduled. */
        RpcException refused(String reason, String method, JsonObject params) {
            HostOperation op = start(method, params);
            finish(op);
            return assertRpcError(reason, op);
        }

        /** Writes of either kind to the EQ: through the proxy and natively. */
        int eqWrites() {
            return eqParameters.writes + gain.writes + freq.writes + mode.writes;
        }
    }

    private static JsonObject params(JsonObject target, String value) {
        JsonObject p = new JsonObject();
        p.add("target", target);
        p.add("value", JsonParser.parseString(value));
        return p;
    }

    private static JsonObject list(JsonObject parent) {
        JsonObject p = new JsonObject();
        p.add("target", parent);
        return p;
    }

    private static JsonObject observed(JsonObject result) {
        return result.getAsJsonObject("fields").getAsJsonObject("value").getAsJsonObject("observed");
    }

    private static String solvedDisplay(JsonObject result) {
        return result.getAsJsonObject("displayWrite").get("observedDisplay").getAsString();
    }

    @Test
    void listingGivesEveryParameterItsRefNameAndValueAndNoDisplayUntilTheHostReportsOne() {
        Fixture f = new Fixture();
        f.eqParameters.displays.clear();
        JsonObject result = f.run("parameters.list", list(eq));
        assertEquals(eq, result.get("target"));
        JsonArray rows = result.getAsJsonArray("parameters");
        assertEquals(3, rows.size());
        JsonObject gain = rows.get(0).getAsJsonObject();
        assertEquals(Refs.parameter(eq, "gain", "Gain"), gain.get("ref"));
        HostFixture.REF_SCHEMA.apply(gain.getAsJsonObject("ref"));
        assertEquals("Gain", gain.get("name").getAsString());
        assertEquals(.5, gain.getAsJsonObject("value").get("value").getAsDouble());
        assertFalse(gain.getAsJsonObject("value").has("display"));
        assertNull(f.eqParameters.observed, "display observation is released after the list");
        assertEquals("not_reported", result.get("displayUnavailable").getAsString());
        List<String> silent = new java.util.ArrayList<>();
        for (JsonElement id : result.getAsJsonArray("displayUnavailableRows")) silent.add(id.getAsString());
        assertEquals(List.of("gain", "freq", "mode"), silent);
    }

    @Test
    void listingAsksTheHostForDisplaysOnlyWhileItBuildsTheRows() {
        Fixture f = new Fixture();
        JsonObject rows = f.run("parameters.list", list(eq));
        JsonObject freq = rows.getAsJsonArray("parameters").get(1).getAsJsonObject();
        assertEquals("112 Hz", freq.getAsJsonObject("value").get("display").getAsString());
        assertEquals(
                List.of("gain", "freq", "mode"), Arrays.asList(f.eqParameters.observations.get(0)), "all ids at once");
        assertNull(f.eqParameters.observations.get(1), "then none");
        assertEquals(2, f.eqParameters.observations.size());
        JsonObject again = f.run("parameters.list", list(eq));
        assertEquals(
                "112 Hz",
                again.getAsJsonArray("parameters")
                        .get(1)
                        .getAsJsonObject()
                        .getAsJsonObject("value")
                        .get("display")
                        .getAsString());
    }

    @Test
    void aListingWaitsForAnotherRequestReadingTheSameDevicesDisplaysInsteadOfReturningNone() {
        Fixture f = new Fixture();
        HostOperation first = f.start("parameters.list", list(eq));
        HostOperation second = f.start("parameters.list", list(eq));
        f.finish(first);
        f.finish(second);
        JsonObject listed = second.result.join();
        assertFalse(listed.has("displayUnavailable"));
        JsonObject freq = listed.getAsJsonArray("parameters").get(1).getAsJsonObject();
        assertEquals("112 Hz", freq.getAsJsonObject("value").get("display").getAsString());
        assertFalse(listed.has("displayUnavailableRows"));
    }

    @Test
    void aListingThatCannotGetTheDisplayClaimInTimeSaysSoOnTheResult() {
        Fixture f = new Fixture();
        f.eqParameters.delayMs = 250;
        HostOperation first = f.start("parameters.list", list(eq));
        HostOperation second = f.host.submit(f.parameters, "parameters.list", list(eq), f.host.tasks.after(160));
        f.finish(first);
        f.finish(second);
        JsonObject listed = second.result.join();
        assertEquals("claimed", listed.get("displayUnavailable").getAsString());
        for (JsonElement row : listed.getAsJsonArray("parameters"))
            assertFalse(row.getAsJsonObject().getAsJsonObject("value").has("display"));
        assertFalse(first.result.join().has("displayUnavailable"));
    }

    @Test
    void everyValueAListReturnedWritesBackAsAlreadyMatched() {
        Fixture f = new Fixture();
        for (JsonElement row : f.run("parameters.list", list(eq)).getAsJsonArray("parameters")) {
            JsonObject parameter = row.getAsJsonObject();
            JsonObject back = f.run(
                    "parameters.set",
                    params(
                            parameter.getAsJsonObject("ref"),
                            parameter.getAsJsonObject("value").get("value").toString()));
            assertEquals(
                    "already_matched",
                    back.get("outcome").getAsString(),
                    parameter.get("name").getAsString());
        }
        assertEquals(0, f.eqWrites(), "writing the read value back sends nothing");
    }

    @Test
    void anOptionParameterIsListedWithItsLabelsAndOthersWithNone() {
        Fixture f = new Fixture();
        f.mode.options = new ArrayList<>(List.of(Map.entry("Bypass", 0.0), Map.entry("Low-cut 4ᴾ", .5)));
        f.synth.params.get("cutoff").options = new ArrayList<>(List.of(Map.entry("Off", 0.0), Map.entry("On", 1.0)));
        JsonObject root = f.run("parameters.list", list(eq));
        assertFalse(root.has("optionsNote"));
        JsonArray rows = root.getAsJsonArray("parameters");
        assertEquals(
                List.of("Bypass", "Low-cut 4ᴾ"),
                labels(rows.get(2).getAsJsonObject()),
                "a root built-in device's option parameter lists its labels in the host's order");
        assertFalse(rows.get(0).getAsJsonObject().has("options"), "a continuous parameter has none");
        JsonObject nested = f.run("parameters.list", list(synth))
                .getAsJsonArray("parameters")
                .get(0)
                .getAsJsonObject();
        assertEquals(List.of("Off", "On"), labels(nested), "a device inside a chain too");
    }

    @Test
    void aListWithoutNativeAccessSaysItsOptionLabelsAreNotListed() {
        Fixture f = new Fixture(HostFixture.withoutNativeAccess());
        JsonObject root = f.run("parameters.list", list(eq));
        assertTrue(root.get("optionsNote").getAsString().contains("no native access"), root.toString());
        for (JsonElement row : root.getAsJsonArray("parameters"))
            assertFalse(row.getAsJsonObject().has("options"));
    }

    private static List<String> labels(JsonObject row) {
        List<String> out = new ArrayList<>();
        for (JsonElement label : row.getAsJsonArray("options")) out.add(label.getAsString());
        return out;
    }

    @Test
    void trueAndFalseWriteAnOnOffParameterAs1And0WithReadbackAndAnyOtherParameterRefusesThem() {
        Fixture f = new Fixture();
        f.mode.bool = true;
        JsonObject on = f.run("parameters.set", params(Refs.parameter(eq, "mode", null), "true"));
        assertEquals("applied", on.get("outcome").getAsString());
        assertEquals("native_readback", on.get("verification").getAsString());
        assertEquals(1, f.mode.value, 1e-9);
        assertEquals(1, observed(on).get("value").getAsDouble(), 1e-9);
        assertEquals(
                "already_matched",
                f.run("parameters.set", params(Refs.parameter(eq, "mode", null), "true"))
                        .get("outcome")
                        .getAsString());
        f.run("parameters.set", params(Refs.parameter(eq, "mode", null), "false"));
        assertEquals(0, f.mode.value, 1e-9);
        assertEquals(2, f.mode.writes);
        RpcException number =
                f.refused("invalid_params", "parameters.set", params(Refs.parameter(eq, "gain", null), "true"));
        assertTrue(number.getMessage().contains("not an on/off parameter"), number.getMessage());
        assertEquals(0, f.gain.writes);
    }

    @Test
    void trueIsNotWrittenWithoutNativeAccessWhereTheHostCannotSayWhichParametersAreOnOff() {
        Fixture f = new Fixture(HostFixture.withoutNativeAccess());
        RpcException refused =
                f.refused("native_unavailable", "parameters.set", params(Refs.parameter(eq, "mode", null), "true"));
        assertTrue(refused.getMessage().contains("write 0 or 1"), refused.getMessage());
        assertEquals(0, f.eqParameters.writes);
    }

    @Test
    void aDeviceInsideAChainIsListedAndWrittenLikeARootDevice() {
        Fixture f = new Fixture();
        JsonObject listed = f.run("parameters.list", list(synth));
        JsonObject row = listed.getAsJsonArray("parameters").get(0).getAsJsonObject();
        assertEquals(Refs.parameter(synth, "cutoff", "Cutoff"), row.get("ref"));
        assertEquals(.5, row.getAsJsonObject("value").get("value").getAsDouble());
        assertEquals("632 Hz", row.getAsJsonObject("value").get("display").getAsString(), "the host's own display");
        FakeChains.Param cutoff = f.synth.params.get("cutoff");
        JsonObject written = f.run("parameters.set", params(Refs.parameter(synth, "cutoff", null), "0.8"));
        assertEquals("applied", written.get("outcome").getAsString());
        assertEquals(.8, cutoff.value, 1e-4);
        JsonObject again = f.run("parameters.set", params(Refs.parameter(synth, "cutoff", "Cutoff"), "0.8"));
        assertEquals("already_matched", again.get("outcome").getAsString());
        assertEquals(1, cutoff.writes, "an equal value is not written");
        cutoff.sticks = .3;
        JsonObject stuck = f.run("parameters.set", params(Refs.parameter(synth, "cutoff", null), "0.6"));
        assertEquals("unknown", stuck.get("outcome").getAsString());
        assertEquals("readback_mismatch", stuck.get("reason").getAsString());
        cutoff.sticks = null;
        RpcException renamed =
                f.refused("target_changed", "parameters.set", params(Refs.parameter(synth, "cutoff", "Freq"), "0.1"));
        assertEquals("Cutoff", renamed.current.get("name").getAsString());
        assertEquals(
                "parameters.list",
                f.refused("target_not_found", "parameters.set", params(Refs.parameter(synth, "res", null), "0.1"))
                        .next);
        JsonObject expect = params(Refs.parameter(synth, "cutoff", null), "0.1");
        expect.add("expect", JsonParser.parseString("{\"value\":0.9}"));
        f.refused("target_changed", "parameters.set", expect);
        cutoff.writable = false;
        f.refused("invalid_target", "parameters.set", params(Refs.parameter(synth, "cutoff", null), "0.1"));
        assertEquals(2, cutoff.writes, "a refused write sends nothing");
    }

    @Test
    void aRootDeviceParameterIsWrittenNativelyOnceAndComesBackWithItsDisplay() {
        Fixture f = new Fixture();
        JsonObject result = f.run("parameters.set", params(Refs.parameter(eq, "gain", "Gain"), "0.75"));
        assertEquals("applied", result.get("outcome").getAsString());
        assertEquals("native_readback", result.get("verification").getAsString());
        assertEquals(Refs.parameter(eq, "gain", "Gain"), result.get("ref"));
        JsonObject value = result.getAsJsonObject("fields").getAsJsonObject("value");
        assertEquals(.75, value.get("requested").getAsDouble());
        assertEquals("3.0 dB", observed(result).get("display").getAsString(), "the display the write produced");
        assertEquals(.75, f.gain.value, 1e-4);
        assertEquals(0, f.eqParameters.writes, "never through the proxy");
        JsonObject again = f.run("parameters.set", params(Refs.parameter(eq, "gain", null), "0.75"));
        assertEquals("already_matched", again.get("outcome").getAsString());
        assertEquals("3.0 dB", observed(again).get("display").getAsString());
        assertEquals(1, f.gain.writes, "nothing is sent when the value is already there");
    }

    @Test
    void aWriteNeedsNoListingFirstAndAWriteTheHostDoesNotKeepIsUnknown() {
        Fixture f = new Fixture();
        f.run("parameters.list", list(comp));
        JsonObject result = f.run("parameters.set", params(Refs.parameter(eq, "gain", "Gain"), "0.25"));
        assertEquals("applied", result.get("outcome").getAsString());
        assertEquals(.25, f.gain.value, 1e-4);
        f.gain.sticks = .4;
        JsonObject lost = f.run("parameters.set", params(Refs.parameter(eq, "gain", null), "0.75"));
        assertEquals("unknown", lost.get("outcome").getAsString());
        assertEquals("readback_mismatch", lost.get("reason").getAsString());
        assertEquals(.4, observed(lost).get("value").getAsDouble());
    }

    @Test
    void aPluginParameterIsWrittenNativelyAndCarriesTheDisplayTheApiReportsAfterTheWrite() {
        Fixture f = new Fixture();
        f.plugin();
        JsonObject written = f.run("parameters.set", params(Refs.parameter(comp, "ratio", "Ratio"), "0.5"));
        assertEquals("applied", written.get("outcome").getAsString(), written.toString());
        assertEquals("native_readback", written.get("verification").getAsString());
        assertEquals(.5, f.ratio.value, 1e-4);
        assertEquals("-27.00 dB", observed(written).get("display").getAsString(), "the API's text of the new value");
        assertEquals(0, f.compParameters.writes, "the proxy, which never reports a plug-in's new value, is not used");
        assertNull(f.compParameters.observed, "the display observation ends with the request");
        JsonObject row = f.run("parameters.list", list(comp))
                .getAsJsonArray("parameters")
                .get(0)
                .getAsJsonObject();
        assertEquals(.5, row.getAsJsonObject("value").get("value").getAsDouble(), 1e-4, "listed natively: " + row);
        JsonObject again = f.run("parameters.set", params(Refs.parameter(comp, "ratio", null), "0.5"));
        assertEquals("already_matched", again.get("outcome").getAsString());
        assertEquals("-27.00 dB", observed(again).get("display").getAsString());
        f.compParameters.displays.clear();
        JsonObject unshown = f.run("parameters.set", params(Refs.parameter(comp, "ratio", null), "0.25"));
        assertEquals("applied", unshown.get("outcome").getAsString());
        assertFalse(observed(unshown).has("display"), "no display the host did not report");
    }

    @Test
    void aPluginDisplayIsSolvedOnItsNativeValueAgainstTheTextTheApiReportsEvenWhenLate() {
        Fixture f = new Fixture();
        f.plugin();
        f.compParameters.delayMs = 120;
        JsonObject result =
                f.run("parameters.set", params(Refs.parameter(comp, "ratio", null), "{\"display\":\"-3 dB\"}"));
        assertEquals("applied", result.get("outcome").getAsString(), result.toString());
        assertEquals("native_readback", result.get("verification").getAsString());
        assertEquals("-3.00 dB", solvedDisplay(result));
        assertEquals("-3.00 dB", f.ratio.display.apply(f.ratio.value), "the text belongs to the value now held");
        assertEquals(0, f.compParameters.writes);
        f = new Fixture();
        f.plugin();
        f.compParameters.displays.clear();
        f.refused("not_ready", "parameters.set", params(Refs.parameter(comp, "ratio", null), "{\"display\":\"2 dB\"}"));
        f.host.drain();
        assertNull(f.compParameters.observed, "the observation is released when the request fails");
    }

    /**
     * A track inserted above shifts another track into the observed slot; when its device has the same parameter ids,
     * names and values, the host reports none of them again (native 6.1.7 and 6.1.10: two Poly Grids).
     */
    @Test
    void aDeviceShiftedIntoTheSlotWithTheSameParametersIsListedAndWritten() {
        Fixture f = new Fixture();
        f.run("parameters.list", list(eq));
        f.host.tracks[0].child("channelId").emit(HostFixture.C);
        JsonObject shifted = Refs.device(Refs.track(HostFixture.C, "Track 0"), 0, "EQ+");
        HostOperation listing = f.host.submit(f.parameters, "parameters.list", list(shifted), f.host.tasks.after(5000));
        f.finish(listing);
        JsonObject rows = listing.result.join();
        assertEquals(shifted, rows.get("target"));
        JsonObject gain = rows.getAsJsonArray("parameters").get(0).getAsJsonObject();
        assertEquals(Refs.parameter(shifted, "gain", "Gain"), gain.get("ref"));
        assertEquals(.5, gain.getAsJsonObject("value").get("value").getAsDouble());
        JsonObject result = f.run("parameters.set", params(Refs.parameter(shifted, "gain", "Gain"), "0.25"));
        assertEquals("applied", result.get("outcome").getAsString());
    }

    /** Another device in the slot: what the host reports while the slot is empty is the new device's. */
    @Test
    void aDeviceSwappedThroughAnEmptySlotIsListedWithWhatTheHostReported() {
        Fixture f = new Fixture();
        f.run("parameters.list", list(eq));
        f.eqNode.child("exists").emit(false);
        f.eqParameters.idCallback.valueChanged(new String[] {"drive"});
        f.eqParameters.nameCallback.directParameterNameChanged("drive", "Drive");
        f.eqParameters.valueCallback.directParameterNormalizedValueChanged("drive", .8);
        f.eqNode.child("exists").emit(true);
        f.eqNode.child("name").emit("Saturator");
        JsonObject saturator = Refs.device(track, 0, "Saturator");
        JsonArray rows = f.run("parameters.list", list(saturator)).getAsJsonArray("parameters");
        assertEquals(1, rows.size());
        assertEquals(
                Refs.parameter(saturator, "drive", "Drive"),
                rows.get(0).getAsJsonObject().get("ref"));
        assertEquals(
                .8,
                rows.get(0)
                        .getAsJsonObject()
                        .getAsJsonObject("value")
                        .get("value")
                        .getAsDouble());
    }

    /** The same parameters with another value: an expect of the old value is stale and nothing is written. */
    @Test
    void aValueReportedWhileTheSlotIsEmptyIsTheOneExpectComparesWith() {
        for (Fixture f : List.of(new Fixture(), new Fixture(HostFixture.withoutNativeAccess()))) {
            f.run("parameters.list", list(eq));
            f.eqNode.child("exists").emit(false);
            f.eqParameters.values.put("gain", .9);
            f.gain.value = .9;
            f.eqParameters.valueCallback.directParameterNormalizedValueChanged("gain", .9);
            f.eqNode.child("exists").emit(true);
            JsonObject gain = f.run("parameters.list", list(eq))
                    .getAsJsonArray("parameters")
                    .get(0)
                    .getAsJsonObject();
            assertEquals(.9, gain.getAsJsonObject("value").get("value").getAsDouble());
            JsonObject p = params(Refs.parameter(eq, "gain", "Gain"), "0.25");
            p.add("expect", JsonParser.parseString("{\"value\":0.5}"));
            f.refused("target_changed", "parameters.set", p);
            assertEquals(0, f.eqWrites(), "a stale expectation writes nothing");
        }
    }

    @Test
    void aPluginWriteWhoseTextDoesNotChangeSaysItsDisplayMayBeTheOneBefore() {
        Fixture f = new Fixture();
        f.plugin();
        f.ratio.display = v -> String.format("%.0f dB", -60 + 66 * v);
        f.compParameters.displays.put("ratio", f.ratio.display);
        JsonObject same = f.run("parameters.set", params(Refs.parameter(comp, "ratio", null), "0.102"));
        assertEquals("applied", same.get("outcome").getAsString());
        assertEquals("-53 dB", observed(same).get("display").getAsString());
        assertTrue(observed(same).get("displayStale").getAsBoolean(), same.toString());
        JsonObject moved = f.run("parameters.set", params(Refs.parameter(comp, "ratio", null), "0.5"));
        assertEquals("-27 dB", observed(moved).get("display").getAsString());
        assertFalse(observed(moved).has("displayStale"));
    }

    @Test
    void aPluginDisplayWhoseAdjacentValuesShareTextIsSolvedOnlyOnTextThatFollowedAProbe() {
        Fixture f = new Fixture();
        f.plugin();
        f.ratio.display = v -> String.format("%.0f dB", -60 + 66 * v);
        f.compParameters.displays.put("ratio", f.ratio.display);
        f.compParameters.delayMs = 120;
        JsonObject result =
                f.run("parameters.set", params(Refs.parameter(comp, "ratio", null), "{\"display\":\"-3 dB\"}"));
        assertEquals("applied", result.get("outcome").getAsString(), result.toString());
        assertEquals("-3 dB", solvedDisplay(result));
        assertEquals("-3 dB", f.ratio.display.apply(f.ratio.value), "the text belongs to the value held");
    }

    @Test
    void refsThatNameNothingOrSomethingElseAreStaleAndNothingIsWritten() {
        Fixture f = new Fixture();
        assertEquals(
                "parameters.list",
                f.refused("target_not_found", "parameters.set", params(Refs.parameter(eq, "tone", null), "0.5")).next);
        RpcException renamed =
                f.refused("target_changed", "parameters.set", params(Refs.parameter(eq, "gain", "Tone"), "0.5"));
        assertEquals(Refs.parameter(eq, "gain", "Gain"), renamed.current);
        assertTrue(renamed.getMessage().contains("names \"Tone\"")
                && renamed.getMessage().contains("here is \"Gain\""));
        f.eqNode.child("name").emit("Eq-Three");
        RpcException replaced =
                f.refused("target_changed", "parameters.set", params(Refs.parameter(eq, "gain", null), "0.5"));
        assertEquals(Refs.device(track, 0, "Eq-Three"), replaced.current);
        assertEquals(0, f.eqWrites());
    }

    @Test
    void anExpectedValueThatIsNotThereWritesNothing() {
        Fixture f = new Fixture();
        JsonObject p = params(Refs.parameter(eq, "gain", null), "0.9");
        p.add("expect", HostFixture.json("{\"value\":0.4}"));
        RpcException mismatch = f.refused("target_changed", "parameters.set", p);
        assertEquals(.5, mismatch.observed.get("value").getAsDouble());
        p.add("value", HostFixture.json("{\"display\":\"6 dB\"}"));
        f.refused("target_changed", "parameters.set", p);
        assertEquals(0, f.eqWrites());
        p.add("value", JsonParser.parseString("0.9"));
        p.add("expect", HostFixture.json("{\"value\":0.5}"));
        assertEquals("applied", f.run("parameters.set", p).get("outcome").getAsString());
    }

    @Test
    void aDisplayIsSolvedAgainstTheHostsOwnTextAndTheOriginalStaysWhenItCannotBe() {
        Fixture f = new Fixture();
        JsonObject result =
                f.run("parameters.set", params(Refs.parameter(eq, "freq", null), "{\"display\":\"800 Hz\"}"));
        assertEquals("applied", result.get("outcome").getAsString());
        assertEquals("native_readback", result.get("verification").getAsString());
        JsonObject solved = result.getAsJsonObject("displayWrite");
        assertTrue(solved.get("matched").getAsBoolean());
        assertEquals("800 Hz", solved.get("observedDisplay").getAsString());
        assertEquals("bisection_on_observed_display", solved.get("method").getAsString());
        assertTrue(solved.get("probes").getAsInt() <= DisplaySolver.MAX_PROBES);
        assertEquals("800 Hz", f.freq.display.apply(f.freq.value));
        assertEquals("800 Hz", observed(result).get("display").getAsString());
        assertEquals(0, f.eqParameters.writes, "never through the proxy");
        double kept = f.freq.value;
        JsonObject far =
                f.run("parameters.set", params(Refs.parameter(eq, "freq", null), "{\"display\":\"900000 Hz\"}"));
        assertEquals("not_applied", far.get("outcome").getAsString());
        assertEquals("readback_mismatch", far.get("reason").getAsString());
        assertEquals("display_not_reachable", far.get("failure").getAsString());
        assertEquals(kept, f.freq.value, 1e-12, "the value before the probes is put back");
        assertTrue(far.getAsJsonObject("displayWrite").get("restored").getAsBoolean());
    }

    @Test
    void aDisplayNarrowerThanOneHostStepIsSolvedOnTheTextOfEachProbe() {
        for (int semitones : List.of(-20, 1, 16, 18, 20, 28)) {
            Fixture f = new Fixture();
            f.freq.display = v -> String.format("%.2f st", 192 * v - 96);
            f.freq.value = .5;
            String wanted = String.format("%.2f st", (double) semitones);
            JsonObject result = f.run(
                    "parameters.set", params(Refs.parameter(eq, "freq", null), "{\"display\":\"" + wanted + "\"}"));
            assertNotEquals("not_applied", result.get("outcome").getAsString(), wanted + ": " + result);
            assertEquals(wanted, solvedDisplay(result));
            assertEquals(wanted, f.freq.display.apply(f.freq.value), "the text belongs to the value now held");
        }
    }

    @Test
    void aDisplayShownOnlyAtAnEndOfTheScaleIsWrittenThereDirectly() {
        Fixture f = new Fixture();
        f.freq.display = v ->
                v <= 0 ? "0 %" : v >= 1 ? "100 %" : String.format("%.2f %%", Math.min(99.99, Math.max(.01, v * 100)));
        for (String end : List.of("0 %", "100 %")) {
            JsonObject result =
                    f.run("parameters.set", params(Refs.parameter(eq, "freq", null), "{\"display\":\"" + end + "\"}"));
            assertEquals("applied", result.get("outcome").getAsString(), result.toString());
            assertEquals(end, observed(result).get("display").getAsString());
            assertEquals(end.startsWith("0") ? 0 : 1, f.freq.value, 0);
        }
    }

    @Test
    void aBareValueBetweenTheStepsOfASteppedParameterIsWrittenAsTheNearestStep() {
        Fixture f = new Fixture();
        f.mode.steps = 16;
        JsonObject result = f.run("parameters.set", params(Refs.parameter(eq, "mode", null), "0.27"));
        assertEquals("applied", result.get("outcome").getAsString(), result.toString());
        JsonObject value = result.getAsJsonObject("fields").getAsJsonObject("value");
        assertEquals(.27, value.get("requested").getAsDouble());
        assertEquals(4 / 15.0, value.get("snapped").getAsDouble(), 1e-9);
        assertEquals(4 / 15.0, value.getAsJsonObject("observed").get("value").getAsDouble(), 1e-9);
        JsonObject onStep = f.run("parameters.set", params(Refs.parameter(eq, "mode", null), "0.6"));
        assertFalse(onStep.getAsJsonObject("fields").getAsJsonObject("value").has("snapped"));
        JsonObject near = f.run("parameters.set", params(Refs.parameter(eq, "mode", null), "0.26667"));
        assertEquals(
                4 / 15.0,
                near.getAsJsonObject("fields")
                        .getAsJsonObject("value")
                        .get("snapped")
                        .getAsDouble(),
                1e-9);
    }

    @Test
    void withKnownStepsAnAdjacentStepIsNeitherAlreadyMatchedNorAnExpectedValue() {
        Fixture f = new Fixture();
        f.mode.steps = 16384;
        f.mode.value = 0;
        JsonObject p = params(Refs.parameter(eq, "mode", null), "" + 1 / 16383.0);
        JsonObject moved = f.run("parameters.set", p);
        assertEquals("applied", moved.get("outcome").getAsString(), moved.toString());
        assertEquals(1, f.mode.writes);
        JsonObject next = params(Refs.parameter(eq, "mode", null), "0.5");
        next.add("expect", HostFixture.json("{\"value\":0}"));
        f.refused("target_changed", "parameters.set", next);
    }

    private static final DoubleFunction<String> TWO_DECIMALS =
            v -> v <= 0 ? "0 %" : v >= 1 ? "100 %" : String.format("%.2f %%", Math.min(99.99, Math.max(.01, v * 100)));

    @Test
    void withoutNativeAccessTheEndsOfTheScaleAreWrittenThroughTheProxy() {
        for (String end : List.of("0 %", "100 %")) {
            Fixture f = new Fixture(HostFixture.withoutNativeAccess());
            f.eqParameters.displays.put("freq", TWO_DECIMALS);
            JsonObject result =
                    f.run("parameters.set", params(Refs.parameter(eq, "freq", null), "{\"display\":\"" + end + "\"}"));
            assertEquals("applied", result.get("outcome").getAsString(), result.toString());
            assertEquals(end.startsWith("0") ? 0 : 1, f.eqParameters.values.get("freq"), 1e-12);
        }
    }

    @Test
    void aFineOrContinuousOriginalIsRestoredToItsOwnValueWhenNoEndShowsTheDisplay() {
        for (double original : List.of(65534 / 65535.0, .99999)) {
            Fixture f = new Fixture();
            f.freq.display = TWO_DECIMALS;
            f.freq.steps = original > .9999 && original < .99999 ? 65536 : 0;
            f.freq.value = original;
            JsonObject result =
                    f.run("parameters.set", params(Refs.parameter(eq, "freq", null), "{\"display\":\"110 %\"}"));
            assertEquals("not_applied", result.get("outcome").getAsString(), result.toString());
            assertEquals(original, f.freq.value, 1e-12, "the value before the probes is put back");
        }
    }

    @Test
    void aDisplayWriteKeepsTheStrictExpectOfAKnownStepGrid() {
        Fixture f = new Fixture();
        f.mode.steps = 16384;
        f.mode.value = 1 / 16383.0;
        f.mode.display = v -> String.format("%.0f %%", v * 100);
        JsonObject p = params(Refs.parameter(eq, "mode", null), "{\"display\":\"100 %\"}");
        p.add("expect", HostFixture.json("{\"value\":0}"));
        f.refused("target_changed", "parameters.set", p);
        assertEquals(0, f.mode.writes);
    }

    @Test
    void anApproximateEndNeverBeatsAnExactOneNorPassesForAnInteriorValue() {
        Fixture f = new Fixture();
        f.freq.display = v -> v <= 0 ? "0 %" : v >= 1 ? "0.4 %" : "54 %";
        JsonObject exact = f.run("parameters.set", params(Refs.parameter(eq, "freq", null), "{\"display\":\"0.4 %\"}"));
        assertEquals("applied", exact.get("outcome").getAsString(), exact.toString());
        assertEquals(1, f.freq.value, 1e-12);
        Fixture g = new Fixture();
        g.freq.display = TWO_DECIMALS;
        g.freq.value = 1;
        JsonObject kept =
                g.run("parameters.set", params(Refs.parameter(eq, "freq", null), "{\"display\":\"100.45 %\"}"));
        assertEquals("not_applied", kept.get("outcome").getAsString(), kept.toString());
        assertEquals(1, g.freq.value, 1e-12);
        Fixture h = new Fixture();
        h.freq.display = TWO_DECIMALS;
        h.freq.steps = 5;
        h.freq.value = .25;
        JsonObject snapped =
                h.run("parameters.set", params(Refs.parameter(eq, "freq", null), "{\"display\":\"100.45 %\"}"));
        assertEquals("not_applied", snapped.get("outcome").getAsString(), snapped.toString());
        assertEquals(.25, h.freq.value, 1e-12);
    }

    @Test
    void aDisplayMatchedOnlyToTheShownPrecisionSaysSo() {
        DoubleFunction<String> coarseInTheMiddle =
                v -> v > .4 && v < .6 ? String.format("%.0f %%", v * 200) : String.format("%.2f %%", v * 200);
        Fixture f = new Fixture();
        f.freq.display = coarseInTheMiddle;
        f.freq.value = .7;
        JsonObject applied =
                f.run("parameters.set", params(Refs.parameter(eq, "freq", null), "{\"display\":\"100.45 %\"}"));
        assertEquals("applied", applied.get("outcome").getAsString(), applied.toString());
        assertTrue(applied.get("approximate").getAsBoolean());
        assertEquals(1, applied.get("displayPrecision").getAsDouble(), 1e-9);
        assertTrue(applied.getAsJsonObject("displayWrite").get("approximate").getAsBoolean());
        f.freq.value = .5;
        JsonObject kept =
                f.run("parameters.set", params(Refs.parameter(eq, "freq", null), "{\"display\":\"100.45 %\"}"));
        assertEquals("already_matched", kept.get("outcome").getAsString(), kept.toString());
        assertTrue(kept.get("approximate").getAsBoolean());
        JsonObject exact =
                f.run("parameters.set", params(Refs.parameter(eq, "freq", null), "{\"display\":\"150.00 %\"}"));
        assertEquals("applied", exact.get("outcome").getAsString(), exact.toString());
        assertFalse(exact.has("approximate") || exact.has("displayPrecision"), exact.toString());
    }

    @Test
    void aDisplayAnEndShowsOverARangeIsWrittenAtTheEnd() {
        for (String end : List.of("0 %", "200 %")) {
            Fixture f = new Fixture();
            f.freq.display = v -> v <= .002 ? "0 %" : v >= .998 ? "200 %" : String.format("%.1f %%", v * 200);
            f.freq.value = .3;
            JsonObject result =
                    f.run("parameters.set", params(Refs.parameter(eq, "freq", null), "{\"display\":\"" + end + "\"}"));
            assertEquals("applied", result.get("outcome").getAsString(), result.toString());
            assertEquals(end.startsWith("0") ? 0 : 1, f.freq.value, 0, end);
        }
    }

    @Test
    void anEndTriedAndMissedNeverLeavesTheValueItWrote() {
        for (String target : List.of("-1 %", "110 %", "100.45 %")) {
            Fixture f = new Fixture();
            f.freq.display = v -> v <= 0
                    ? "0 %"
                    : v >= 1 ? "100 %" : String.format("%.2f %%", Math.min(99.99, Math.max(.01, v * 100)));
            double original = 16382 / 16383.0;
            f.freq.value = original;
            JsonObject result = f.run(
                    "parameters.set", params(Refs.parameter(eq, "freq", null), "{\"display\":\"" + target + "\"}"));
            assertEquals("not_applied", result.get("outcome").getAsString(), target + result);
            assertEquals("display_not_reachable", result.get("failure").getAsString());
            assertEquals(original, f.freq.value, 1e-12, target);
            JsonObject solved = result.getAsJsonObject("displayWrite");
            assertEquals(
                    target.startsWith("-") ? "0 %" : "100 %",
                    solved.get("observedDisplay").getAsString(),
                    target);
            assertEquals(
                    target.startsWith("-") ? 0.0 : 1.0, solved.get("normalized").getAsDouble(), 1e-12, target);
        }
    }

    @Test
    void nativeDisplaySolverHitsSubTickTargetAndReportsNearestOutOfRangeEndpoint() {
        Fixture fine = new Fixture();
        fine.freq.display = v -> {
            double hz = (v - 0.5) * 2000.0;
            return Math.abs(hz) >= 1000.0
                    ? String.format(java.util.Locale.ROOT, "%+.2f kHz", hz / 1000.0)
                    : String.format(java.util.Locale.ROOT, "%+.2f Hz", hz);
        };
        fine.freq.value = 0.25;
        JsonObject hit =
                fine.run("parameters.set", params(Refs.parameter(eq, "freq", null), "{\"display\":\"+1.20 Hz\"}"));
        assertEquals("applied", hit.get("outcome").getAsString(), hit.toString());
        assertEquals("+1.20 Hz", solvedDisplay(hit));
        assertEquals(0.5006, fine.freq.value, 2.5e-6);

        Fixture range = new Fixture();
        range.freq.display = v -> {
            double ms = 31.6 * Math.pow(10.0, v);
            return ms >= 100.0
                    ? String.format(java.util.Locale.ROOT, "%.0f ms", ms)
                    : String.format(java.util.Locale.ROOT, "%.1f ms", ms);
        };
        range.freq.value = 0.5;
        JsonObject low =
                range.run("parameters.set", params(Refs.parameter(eq, "freq", null), "{\"display\":\"22 ms\"}"));
        assertEquals("not_applied", low.get("outcome").getAsString(), low.toString());
        assertEquals("display_not_reachable", low.get("failure").getAsString());
        JsonObject solved = low.getAsJsonObject("displayWrite");
        assertEquals("31.6 ms", solved.get("observedDisplay").getAsString());
        assertEquals(0.0, solved.get("normalized").getAsDouble(), 1e-12);
        assertEquals(0.5, range.freq.value, 1e-12);
        assertEquals(0.5, observed(low).get("value").getAsDouble(), 1e-12);
        assertEquals(
                "99.9 ms",
                observed(low).get("display").getAsString(),
                "fields.value.observed pairs the restored value with its own display, not the unreachable endpoint's");
    }

    @Test
    void failedDisplaySolveOmitsStaleAsyncDisplayWhileKeepingNearestProbeInDisplayWrite() {
        Fixture plugin = new Fixture();
        plugin.plugin();
        JsonObject pluginLow =
                plugin.run("parameters.set", params(Refs.parameter(comp, "ratio", null), "{\"display\":\"20 dB\"}"));
        assertEquals("not_applied", pluginLow.get("outcome").getAsString(), pluginLow.toString());
        assertEquals("display_not_reachable", pluginLow.get("failure").getAsString());
        assertEquals(0.1, plugin.ratio.value, 1e-12);
        assertEquals(0.1, observed(pluginLow).get("value").getAsDouble(), 1e-12);
        assertFalse(observed(pluginLow).has("display"), "async plugin display has not followed restore: " + pluginLow);
        assertEquals("6.00 dB", solvedDisplay(pluginLow));
        assertEquals(
                1.0, pluginLow.getAsJsonObject("displayWrite").get("normalized").getAsDouble(), 1e-12);

        Fixture pub = new Fixture(HostFixture.withoutNativeAccess());
        JsonObject pubHigh =
                pub.run("parameters.set", params(Refs.parameter(eq, "freq", null), "{\"display\":\"900000 Hz\"}"));
        assertEquals("not_applied", pubHigh.get("outcome").getAsString(), pubHigh.toString());
        assertEquals("display_not_reachable", pubHigh.get("failure").getAsString());
        assertEquals(0.25, observed(pubHigh).get("value").getAsDouble(), 1e-4);
        assertFalse(observed(pubHigh).has("display"), "async proxy display has not followed restore: " + pubHigh);
        assertEquals("20000 Hz", solvedDisplay(pubHigh));
    }

    @Test
    void aPluginDisplaySharedWithAnEndpointConfirmsTheEndpointAndStillRejectsDifferentOrDeadEndpoints() {
        Fixture shared = new Fixture();
        shared.plugin();
        shared.ratio.display = v -> String.format(Locale.ROOT, "%.0f dB", -60 + 66 * v);
        shared.compParameters.displays.put("ratio", shared.ratio.display);
        shared.compParameters.delayMs = 120;
        JsonObject top =
                shared.run("parameters.set", params(Refs.parameter(comp, "ratio", null), "{\"display\":\"6 dB\"}"));
        assertEquals("applied", top.get("outcome").getAsString(), top.toString());
        assertEquals("6 dB", solvedDisplay(top));
        assertEquals("6 dB", observed(top).get("display").getAsString());
        assertEquals(1.0, shared.ratio.value, 1e-12);

        JsonObject bottom =
                shared.run("parameters.set", params(Refs.parameter(comp, "ratio", null), "{\"display\":\"-60 dB\"}"));
        assertEquals("applied", bottom.get("outcome").getAsString(), bottom.toString());
        assertEquals("-60 dB", solvedDisplay(bottom));
        assertEquals(0.0, shared.ratio.value, 1e-12);

        Fixture differentEnd = new Fixture();
        differentEnd.plugin();
        differentEnd.ratio.display = v -> v >= 0.9999 ? "7 dB" : String.format(Locale.ROOT, "%.0f dB", -60 + 66 * v);
        differentEnd.compParameters.displays.put("ratio", differentEnd.ratio.display);
        differentEnd.compParameters.delayMs = 120;
        JsonObject interior = differentEnd.run(
                "parameters.set", params(Refs.parameter(comp, "ratio", null), "{\"display\":\"6 dB\"}"));
        assertEquals("applied", interior.get("outcome").getAsString(), interior.toString());
        assertEquals("6 dB", solvedDisplay(interior));
        assertTrue(differentEnd.ratio.value < 0.9999, "must return to interior match when endpoint differs");
        assertEquals("6 dB", differentEnd.ratio.display.apply(differentEnd.ratio.value));

        Fixture dead = new Fixture();
        dead.plugin();
        dead.ratio.display = v -> String.format(Locale.ROOT, "%.0f dB", -60 + 66 * v);
        dead.compParameters.displays.put("ratio", dead.ratio.display);
        dead.ratio.reported = v -> {
            dead.compParameters.values.put("ratio", v);
            if (v >= 0.9999) dead.compParameters.displays.clear();
        };
        JsonObject failed =
                dead.run("parameters.set", params(Refs.parameter(comp, "ratio", null), "{\"display\":\"6 dB\"}"));
        assertEquals("not_applied", failed.get("outcome").getAsString(), failed.toString());
        assertEquals("display_not_reachable", failed.get("failure").getAsString());
        assertEquals(0.1, dead.ratio.value, 1e-12);

        Fixture delayedDead = new Fixture();
        delayedDead.plugin();
        delayedDead.compParameters.delayMs = 120;
        delayedDead.ratio.display = v -> v >= 0.9999 ? "7 dB" : String.format(Locale.ROOT, "%.0f dB", -60 + 66 * v);
        delayedDead.compParameters.displays.put("ratio", delayedDead.ratio.display);
        delayedDead.ratio.reported = v -> {
            delayedDead.compParameters.values.put("ratio", v);
            if (v >= 0.9999) delayedDead.compParameters.displays.clear();
        };
        JsonObject delayedFailed = delayedDead.run(
                "parameters.set", params(Refs.parameter(comp, "ratio", null), "{\"display\":\"6 dB\"}"));
        assertEquals("not_applied", delayedFailed.get("outcome").getAsString(), delayedFailed.toString());
        assertEquals("display_not_reachable", delayedFailed.get("failure").getAsString());
        assertEquals(0.1, delayedDead.ratio.value, 1e-12);
    }

    @Test
    void optionLookupFallbackPreservesParameterIdentityAcrossSameNameDeviceReplacement() {
        Fixture rootSwap = new Fixture();
        HostOperation rootOp =
                rootSwap.start("parameters.set", params(Refs.parameter(eq, "freq", null), "{\"display\":\"800 Hz\"}"));
        rootSwap.host.next();
        FakeChains.Node replacementEq = new FakeChains.Node("EQ+", "audio-effect");
        FakeChains.Param replacementFreq = replacementEq.param("freq", "Frequency", 0.25);
        replacementFreq.display = Fixture::hertz;
        rootSwap.eqNode.child("exists").emit(false);
        rootSwap.host.services.nativeChains.root(0, 0, replacementEq);
        rootSwap.eqNode.child("exists").emit(true);
        rootSwap.finish(rootOp);
        assertRpcError("target_changed", rootOp);
        assertEquals(0, rootSwap.freq.writes);
        assertEquals(0, replacementFreq.writes);

        Fixture nestedSwap = new Fixture();
        HostOperation nestedOp = nestedSwap.start(
                "parameters.set", params(Refs.parameter(synth, "cutoff", null), "{\"display\":\"800 Hz\"}"));
        nestedSwap.host.next();
        FakeChains.Node replacementSynth = new FakeChains.Node("Polysynth", "instrument");
        FakeChains.Param replacementCutoff = replacementSynth.param("cutoff", "Cutoff", 0.5);
        replacementCutoff.display = Fixture::hertz;
        FakeChains.Node rackNode =
                (FakeChains.Node) nestedSwap.host.services.nativeChains.root(nestedSwap.sources.roots[0][2], () -> {});
        rackNode.chains.get(0).devices.set(0, replacementSynth);
        nestedSwap.finish(nestedOp);
        JsonObject nestedResult = nestedOp.result.join();
        assertEquals("target_changed", nestedResult.get("reason").getAsString(), nestedResult.toString());
        assertEquals(0, nestedSwap.synth.params.get("cutoff").writes);
        assertEquals(0, replacementCutoff.writes);
    }

    @Test
    void publicDisplaySolveNeverAcceptsEndpointWhenAsyncDisplayStopsReporting() {
        Fixture f = new Fixture(HostFixture.withoutNativeAccess());
        f.eqParameters.values.put("freq", 0.2);
        f.eqParameters.valueCallback.directParameterNormalizedValueChanged("freq", 0.2);
        f.eqParameters.displays.put("freq", v -> {
            if (v >= 0.9999) {
                f.eqParameters.displays.remove("freq");
                return null;
            }
            return String.format(Locale.ROOT, "%.0f Hz", v * 100.0);
        });
        f.eqNode.on("setDirectParameterValueNormalized", args -> {
            String id = (String) args[0];
            double value = ((Number) args[1]).doubleValue() / (((Number) args[2]).doubleValue() - 1);
            f.eqParameters.writes++;
            f.eqParameters.values.put(id, value);
            f.eqParameters.valueCallback.directParameterNormalizedValueChanged(id, value);
            if (value >= 0.9999) f.eqParameters.displays.remove(id);
            else f.eqParameters.showIfObserved(id);
            return null;
        });
        JsonObject result =
                f.run("parameters.set", params(Refs.parameter(eq, "freq", null), "{\"display\":\"50 Hz\"}"));
        assertEquals("not_applied", result.get("outcome").getAsString(), result.toString());
        assertEquals("display_not_reachable", result.get("failure").getAsString());
        assertEquals(0.2, f.eqParameters.values.get("freq"), 1e-4);
    }

    @Test
    void numericLookingOptionLabelsWriteDirectlyFromOffWhilePlayingAndEvenWhenNonMonotonic() {
        Fixture f = new Fixture();
        f.mode.options = new ArrayList<>(List.of(
                Map.entry("Off", 0.0),
                Map.entry("2x", 0.2),
                Map.entry("4x", 0.4),
                Map.entry("12 dB", 0.6),
                Map.entry("1:2", 0.8),
                Map.entry("4", 1.0)));
        f.mode.steps = 6;
        f.mode.display = v -> f.mode.options.stream()
                .filter(e -> Math.abs(e.getValue() - v) < 1e-4)
                .findFirst()
                .orElseThrow()
                .getKey();
        f.mode.value = 0.0;

        JsonObject fromOff = f.run("parameters.set", params(Refs.parameter(eq, "mode", null), "{\"display\":\"2x\"}"));
        assertEquals("applied", fromOff.get("outcome").getAsString(), fromOff.toString());
        assertEquals(0.2, f.mode.value, 1e-9);
        assertEquals("2x", observed(fromOff).get("display").getAsString());
        assertFalse(fromOff.has("displayWrite"), "resolved directly via options, not DisplaySolver");
        assertEquals(1, f.mode.writes);

        f.host.transport.child("isPlaying").emit(true);
        for (Map.Entry<String, Double> target :
                List.of(Map.entry("12 dB", 0.6), Map.entry("1:2", 0.8), Map.entry("4", 1.0), Map.entry("4x", 0.4))) {
            JsonObject written = f.run(
                    "parameters.set",
                    params(Refs.parameter(eq, "mode", null), "{\"display\":\"" + target.getKey() + "\"}"));
            assertEquals("applied", written.get("outcome").getAsString(), target + ": " + written);
            assertEquals(target.getValue(), f.mode.value, 1e-9, target.getKey());
            assertEquals(target.getKey(), observed(written).get("display").getAsString());
            assertFalse(written.has("displayWrite"));
        }
        JsonObject foldedSame =
                f.run("parameters.set", params(Refs.parameter(eq, "mode", null), "{\"display\":\" 4X \"}"));
        assertEquals("already_matched", foldedSame.get("outcome").getAsString(), foldedSame.toString());
        assertEquals(5, f.mode.writes);

        f.mode.options =
                new ArrayList<>(List.of(Map.entry("200 Hz", 0.0), Map.entry("50 Hz", 0.5), Map.entry("100 Hz", 1.0)));
        f.mode.steps = 3;
        f.mode.value = 0.0;
        JsonObject nonMono =
                f.run("parameters.set", params(Refs.parameter(eq, "mode", null), "{\"display\":\"50 Hz\"}"));
        assertEquals("applied", nonMono.get("outcome").getAsString(), nonMono.toString());
        assertEquals(0.5, f.mode.value, 1e-9);

        f.mode.options = new ArrayList<>(List.of(Map.entry("2x", 0.0), Map.entry("2x", 1.0)));
        RpcException ambiguous = f.refused(
                "unsupported_unit", "parameters.set", params(Refs.parameter(eq, "mode", null), "{\"display\":\"2x\"}"));
        assertTrue(ambiguous.getMessage().startsWith("Several options match"), ambiguous.getMessage());

        FakeChains.Param nested = f.synth.params.get("cutoff");
        nested.options = new ArrayList<>(List.of(Map.entry("Off", 0.0), Map.entry("2x", 0.5), Map.entry("4x", 1.0)));
        nested.steps = 3;
        nested.display = v -> nested.options.stream()
                .filter(e -> Math.abs(e.getValue() - v) < 1e-4)
                .findFirst()
                .orElseThrow()
                .getKey();
        nested.value = 0.0;
        JsonObject nestedWrite =
                f.run("parameters.set", params(Refs.parameter(synth, "cutoff", null), "{\"display\":\"2x\"}"));
        assertEquals("applied", nestedWrite.get("outcome").getAsString(), nestedWrite.toString());
        assertEquals(0.5, nested.value, 1e-9);
        assertEquals(1, nested.writes);

        f.mode.options =
                new ArrayList<>(List.of(Map.entry("100 Hz", 0.0), Map.entry("1.0 kHz", 0.5), Map.entry("10 kHz", 1.0)));
        f.mode.steps = 3;
        f.mode.value = 0.0;
        f.refused(
                "unsafe_state",
                "parameters.set",
                params(Refs.parameter(eq, "mode", null), "{\"display\":\"1000 Hz\"}"));
        f.host.transport.child("isPlaying").emit(false);
        JsonObject fallback =
                f.run("parameters.set", params(Refs.parameter(eq, "mode", null), "{\"display\":\"1000 Hz\"}"));
        assertEquals("applied", fallback.get("outcome").getAsString(), fallback.toString());
        assertEquals(0.5, f.mode.value, 1e-9);
        assertEquals("1.0 kHz", solvedDisplay(fallback));
    }

    @Test
    void aDisplayWriteIsAlreadyMatchedWithoutAWriteWhenTheParameterShowsIt() {
        Fixture f = new Fixture();
        f.freq.value = .5;
        int shown = (int) Math.round(20 * Math.pow(1000, .5));
        JsonObject result =
                f.run("parameters.set", params(Refs.parameter(eq, "freq", null), "{\"display\":\"" + shown + " Hz\"}"));
        assertEquals("already_matched", result.get("outcome").getAsString());
        assertEquals(0, result.getAsJsonObject("displayWrite").get("probes").getAsInt());
        assertEquals(0, f.eqWrites());
    }

    @Test
    void aParameterWhoseDisplayFallsAsItsValueRisesIsSolvedToo() {
        Fixture f = new Fixture();
        f.freq.display = v -> String.format("%.0f Hz", 20000 - 15000 * v);
        JsonObject result =
                f.run("parameters.set", params(Refs.parameter(eq, "freq", null), "{\"display\":\"8000 Hz\"}"));
        assertEquals("applied", result.get("outcome").getAsString());
        assertEquals("8000 Hz", f.freq.display.apply(f.freq.value));
    }

    @Test
    void aKiloHertzDisplayMeansTheSameFrequencyAsHertz() {
        Fixture f = new Fixture();
        f.freq.display = v -> String.format("%.2f kHz", 0.02 * Math.pow(1000, v));
        JsonObject result =
                f.run("parameters.set", params(Refs.parameter(eq, "freq", null), "{\"display\":\"800 Hz\"}"));
        assertEquals("applied", result.get("outcome").getAsString());
        assertEquals("0.80 kHz", solvedDisplay(result));
    }

    @Test
    void aPlainNumberIsSolvedOnAParameterThatShowsOne() {
        Fixture f = new Fixture();
        FakeChains.Param pitch = Fixture.param(
                f.eqParameters, f.eqNative, "pitch", "Pitch", .5, v -> String.format("%.2f", (v - .5) * 72));
        f.eqParameters.idCallback.valueChanged(f.eqParameters.values.keySet().toArray(new String[0]));
        f.eqParameters.nameCallback.directParameterNameChanged("pitch", "Pitch");
        JsonObject result =
                f.run("parameters.set", params(Refs.parameter(eq, "pitch", null), "{\"display\":\"-4.00\"}"));
        assertEquals("applied", result.get("outcome").getAsString(), result.toString());
        assertEquals("-4.00", solvedDisplay(result));
        assertEquals("-4.00", pitch.display.apply(pitch.value));
        f.refused(
                "unsupported_unit",
                "parameters.set",
                params(Refs.parameter(eq, "pitch", null), "{\"display\":\"-4 st\"}"));
    }

    @Test
    void aSteppedParametersDisplayIsSolvedOnTheStepTheHostSnapsTo() {
        Fixture f = new Fixture();
        f.mode.steps = 4;
        f.mode.display = v -> Math.round(v * 3 + 1) + " oct";
        for (String target : List.of("2 oct", "4 oct", "3 oct", "1 oct", "3 oct")) {
            JsonObject result = f.run(
                    "parameters.set", params(Refs.parameter(eq, "mode", null), "{\"display\":\"" + target + "\"}"));
            assertEquals("applied", result.get("outcome").getAsString(), target + ": " + result);
            assertEquals(target, solvedDisplay(result));
            assertEquals(target, observed(result).get("display").getAsString());
            assertEquals(
                    f.mode.value,
                    result.getAsJsonObject("displayWrite").get("normalized").getAsDouble(),
                    1e-9,
                    "the step the host holds, not the probe written");
        }
    }

    @Test
    void anOptionParametersLabelIsWrittenAsItsValueInOneWrite() {
        Fixture f = new Fixture();
        f.mode.options = new ArrayList<>();
        for (String label : List.of("Off", "Low-cut 1ᴾ", "Low-cut 2ᴾ", "Low-cut 4ᴾ", "Low-cut 6ᴾ"))
            f.mode.options.add(Map.entry(label, f.mode.options.size() / 14.0));
        f.mode.display = v -> f.mode.options.stream()
                .filter(e -> Math.abs(e.getValue() - v) < 1e-4)
                .findFirst()
                .orElseThrow()
                .getKey();
        f.host.transport.child("isPlaying").emit(true);
        for (String text : List.of("Low-cut 4ᴾ", " low-cut  4p", "Low-cut 4P")) {
            int before = f.mode.writes;
            JsonObject result =
                    f.run("parameters.set", params(Refs.parameter(eq, "mode", null), "{\"display\":\"" + text + "\"}"));
            assertEquals(
                    before == 0 ? "applied" : "already_matched",
                    result.get("outcome").getAsString());
            assertEquals("Low-cut 4ᴾ", observed(result).get("display").getAsString(), text);
            assertEquals(
                    text,
                    result.getAsJsonObject("fields")
                            .getAsJsonObject("value")
                            .getAsJsonObject("requested")
                            .get("display")
                            .getAsString());
        }
        assertEquals(1, f.mode.writes, "one write, also while playing: nothing is probed");
        RpcException none = f.refused(
                "unsupported_unit",
                "parameters.set",
                params(Refs.parameter(eq, "mode", null), "{\"display\":\"Low-cut 3\"}"));
        assertTrue(none.getMessage().contains("[Off, Low-cut 1ᴾ"), none.getMessage());
        f.mode.options.add(Map.entry("LOW-CUT 4P", 1.0));
        RpcException several = f.refused(
                "unsupported_unit",
                "parameters.set",
                params(Refs.parameter(eq, "mode", null), "{\"display\":\"low-cut 4p\"}"));
        assertTrue(several.getMessage().startsWith("Several options match"), several.getMessage());
        f.mode.options.add(Map.entry("Low-cut 1ᴾ", 2 / 14.0));
        RpcException shared = f.refused(
                "unsupported_unit",
                "parameters.set",
                params(Refs.parameter(eq, "mode", null), "{\"display\":\"Low-cut 1ᴾ\"}"));
        assertTrue(
                shared.getMessage().startsWith("Several options match")
                        && shared.getMessage().contains("Low-cut 6ᴾ, LOW-CUT 4P, Low-cut 1ᴾ]"),
                "a label two options share is ambiguous, and both are listed: " + shared.getMessage());
        assertEquals(1, f.mode.writes);
    }

    @Test
    void aDisplayThatIsNotANumberInTheParametersUnitIsRefusedBeforeAnyWrite() {
        Fixture f = new Fixture();
        for (String text : List.of("LP 12", "800", "800 ms", "loud", "-6 dB")) {
            f.refused(
                    "unsupported_unit",
                    "parameters.set",
                    params(Refs.parameter(eq, "mode", null), "{\"display\":\"" + text + "\"}"));
        }
        for (String text : List.of("6 dB", "Hz", "800"))
            f.refused(
                    "unsupported_unit",
                    "parameters.set",
                    params(Refs.parameter(eq, "freq", null), "{\"display\":\"" + text + "\"}"));
        assertEquals(0, f.eqWrites());
    }

    @Test
    void anUnsupportedUnitRefusalShowsTheParametersValueAndDisplay() {
        Fixture f = new Fixture();
        RpcException error = f.refused(
                "unsupported_unit",
                "parameters.set",
                params(Refs.parameter(eq, "mode", null), "{\"display\":\"800 Hz\"}"));
        assertTrue(error.getMessage().contains("displaying \"LP 24\""), error.getMessage());
        RpcException word = f.refused(
                "unsupported_unit",
                "parameters.set",
                params(Refs.parameter(eq, "mode", null), "{\"display\":\"Random\"}"));
        assertTrue(word.getMessage().contains("a plain number where the parameter shows one"), word.getMessage());
    }

    @Test
    void aDisplayWriteNeedsAStoppedTransport() {
        Fixture f = new Fixture();
        f.host.transport.child("isPlaying").emit(true);
        f.refused(
                "unsafe_state", "parameters.set", params(Refs.parameter(eq, "freq", null), "{\"display\":\"800 Hz\"}"));
        assertEquals(0, f.eqWrites());
        JsonObject bare = f.run("parameters.set", params(Refs.parameter(eq, "freq", null), "0.6"));
        assertEquals("applied", bare.get("outcome").getAsString(), "a bare value may be written while playing");
    }

    @Test
    void aDisplayWriteInAChainDeviceIsSolvedTheSameWay() {
        Fixture f = new Fixture();
        JsonObject chained =
                f.run("parameters.set", params(Refs.parameter(synth, "cutoff", null), "{\"display\":\"800 Hz\"}"));
        assertEquals("applied", chained.get("outcome").getAsString());
        assertEquals("800 Hz", solvedDisplay(chained));
        assertEquals("800 Hz", f.synth.params.get("cutoff").display.apply(f.synth.params.get("cutoff").value));
    }

    @Test
    void aSolveThatTheTargetInterruptsIsUnknownAndSaysWhyAfterTheProbesWereWritten() {
        Fixture f = new Fixture();
        f.plugin();
        f.compParameters.delayMs = 60;
        HostOperation op =
                f.start("parameters.set", params(Refs.parameter(comp, "ratio", null), "{\"display\":\"-3 dB\"}"));
        while (f.ratio.writes < 1) f.host.next();
        f.compNode.child("name").emit("Comp-Two");
        f.finish(op);
        JsonObject result = op.result.join();
        assertEquals("unknown", result.get("outcome").getAsString(), result.toString());
        assertEquals("target_changed", result.get("reason").getAsString());
        JsonObject solved = result.getAsJsonObject("displayWrite");
        assertNotNull(solved, result.toString());
        assertFalse(solved.get("matched").getAsBoolean());
        assertEquals("target_changed", solved.get("failure").getAsString());
        assertEquals(1, f.ratio.writes, "nothing is written once the target is no longer the one asked for");
    }

    @Test
    void anEndOfTheScaleThatReadsOffIsOutOfRangeNotAFailure() {
        Fixture f = new Fixture();
        f.freq.value = .5;
        f.freq.display = v -> v < 0.3 ? "Off" : Fixture.hertz(v);
        JsonObject result =
                f.run("parameters.set", params(Refs.parameter(eq, "freq", null), "{\"display\":\"300 Hz\"}"));
        assertEquals("applied", result.get("outcome").getAsString());
        assertEquals("300 Hz", solvedDisplay(result));
    }

    @Test
    void withoutNativeAccessARootParameterIsWrittenThroughTheProxyAndComesBackWithTheApisDisplay() {
        Fixture f = new Fixture(HostFixture.withoutNativeAccess());
        JsonObject result = f.run("parameters.set", params(Refs.parameter(eq, "gain", "Gain"), "0.75"));
        assertEquals("applied", result.get("outcome").getAsString(), result.toString());
        assertEquals("api_readback", result.get("verification").getAsString());
        assertEquals("3.0 dB", observed(result).get("display").getAsString());
        assertEquals(1, f.eqParameters.writes);
        assertEquals(0, f.gain.writes, "nothing native");
        assertNull(f.eqParameters.observed, "the display observation ends with the request");
        JsonObject again = f.run("parameters.set", params(Refs.parameter(eq, "gain", null), "0.75"));
        assertEquals("already_matched", again.get("outcome").getAsString());
        assertEquals("3.0 dB", observed(again).get("display").getAsString());
        f.eqParameters.ignoredWrites.add("gain");
        JsonObject lost = f.run("parameters.set", params(Refs.parameter(eq, "gain", null), "0.25"));
        assertEquals("unknown", lost.get("outcome").getAsString());
        assertEquals("not_observed", lost.get("reason").getAsString());
        f.eqParameters.ignoredWrites.clear();
        JsonObject p = params(Refs.parameter(eq, "gain", null), "0.9");
        p.add("expect", HostFixture.json("{\"value\":0.4}"));
        f.refused("target_changed", "parameters.set", p);
        f.compParameters.values.put("ratio", .1);
        f.plugin();
        f.refused("host_mismatch", "parameters.set", params(Refs.parameter(comp, "ratio", null), "0.5"));
    }

    @Test
    void withoutNativeAccessARootDisplayIsSolvedOnTheProxysValueAndText() {
        Fixture f = new Fixture(HostFixture.withoutNativeAccess());
        f.eqParameters.delayMs = 40;
        JsonObject result =
                f.run("parameters.set", params(Refs.parameter(eq, "freq", null), "{\"display\":\"800 Hz\"}"));
        assertEquals("applied", result.get("outcome").getAsString(), result.toString());
        assertEquals("api_readback", result.get("verification").getAsString());
        assertEquals("800 Hz", solvedDisplay(result));
        assertEquals("800 Hz", f.eqParameters.displays.get("freq").apply(f.eqParameters.values.get("freq")));
        JsonObject again =
                f.run("parameters.set", params(Refs.parameter(eq, "freq", null), "{\"display\":\"800 Hz\"}"));
        assertEquals("already_matched", again.get("outcome").getAsString());
        f.refused(
                "unsupported_unit",
                "parameters.set",
                params(Refs.parameter(eq, "mode", null), "{\"display\":\"LP 12\"}"));
        f.eqParameters.displays.remove("freq");
        f.refused("not_ready", "parameters.set", params(Refs.parameter(eq, "freq", null), "{\"display\":\"900 Hz\"}"));
        f.host.transport.child("isPlaying").emit(true);
        f.refused(
                "unsafe_state", "parameters.set", params(Refs.parameter(eq, "freq", null), "{\"display\":\"800 Hz\"}"));
    }

    @Test
    void withoutNativeAccessARootDisplayIsSolvedEvenWhenItsTextComesLate() {
        Fixture f = new Fixture(HostFixture.withoutNativeAccess());
        f.eqParameters.delayMs = 120;
        JsonObject result =
                f.run("parameters.set", params(Refs.parameter(eq, "freq", null), "{\"display\":\"800 Hz\"}"));
        assertEquals("applied", result.get("outcome").getAsString(), result.toString());
        assertEquals("800 Hz", solvedDisplay(result));
        assertEquals("800 Hz", f.eqParameters.displays.get("freq").apply(f.eqParameters.values.get("freq")));
    }

    @Test
    void pluginAndPublicDisplaySolvesReleaseDisplaysSynchronouslyForImmediateFollowUp() {
        Fixture plugin = new Fixture();
        plugin.plugin();
        HostOperation pluginSolve =
                plugin.start("parameters.set", params(Refs.parameter(comp, "ratio", null), "{\"display\":\"-3 dB\"}"));
        plugin.finish(pluginSolve);
        assertEquals("applied", pluginSolve.result.join().get("outcome").getAsString());
        assertNull(plugin.compParameters.observed);
        HostOperation pluginFollow = new HostOperation(plugin.host.tasks.after(5000));
        plugin.parameters.dispatch(
                pluginFollow,
                "parameters.set",
                params(Refs.parameter(comp, "ratio", null), "{\"display\":\"-12 dB\"}"));
        plugin.finish(pluginFollow);
        assertEquals("applied", pluginFollow.result.join().get("outcome").getAsString());
        assertEquals("-12.00 dB", solvedDisplay(pluginFollow.result.join()));

        Fixture pluginSilent = new Fixture();
        pluginSilent.plugin();
        DoubleFunction<String> ratioDisplay = pluginSilent.compParameters.displays.remove("ratio");
        HostOperation pluginMissing = pluginSilent.start(
                "parameters.set", params(Refs.parameter(comp, "ratio", null), "{\"display\":\"-3 dB\"}"));
        pluginSilent.finish(pluginMissing);
        assertRpcError("not_ready", pluginMissing);
        assertNull(pluginSilent.compParameters.observed);
        pluginSilent.compParameters.displays.put("ratio", ratioDisplay);
        HostOperation pluginRetry = new HostOperation(pluginSilent.host.tasks.after(5000));
        pluginSilent.parameters.dispatch(
                pluginRetry, "parameters.set", params(Refs.parameter(comp, "ratio", null), "{\"display\":\"-6 dB\"}"));
        pluginSilent.finish(pluginRetry);
        assertEquals("applied", pluginRetry.result.join().get("outcome").getAsString());

        Fixture pub = new Fixture(HostFixture.withoutNativeAccess());
        HostOperation publicSolve =
                pub.start("parameters.set", params(Refs.parameter(eq, "freq", null), "{\"display\":\"800 Hz\"}"));
        pub.finish(publicSolve);
        assertEquals("applied", publicSolve.result.join().get("outcome").getAsString());
        assertNull(pub.eqParameters.observed);
        HostOperation publicFollow = new HostOperation(pub.host.tasks.after(5000));
        pub.parameters.dispatch(
                publicFollow, "parameters.set", params(Refs.parameter(eq, "freq", null), "{\"display\":\"400 Hz\"}"));
        pub.finish(publicFollow);
        assertEquals("applied", publicFollow.result.join().get("outcome").getAsString());
        assertEquals("400 Hz", solvedDisplay(publicFollow.result.join()));

        Fixture pubSilent = new Fixture(HostFixture.withoutNativeAccess());
        DoubleFunction<String> freqDisplay = pubSilent.eqParameters.displays.remove("freq");
        HostOperation publicMissing =
                pubSilent.start("parameters.set", params(Refs.parameter(eq, "freq", null), "{\"display\":\"800 Hz\"}"));
        pubSilent.finish(publicMissing);
        assertRpcError("not_ready", publicMissing);
        assertNull(pubSilent.eqParameters.observed);
        pubSilent.eqParameters.displays.put("freq", freqDisplay);
        HostOperation publicRetry = new HostOperation(pubSilent.host.tasks.after(5000));
        pubSilent.parameters.dispatch(
                publicRetry, "parameters.set", params(Refs.parameter(eq, "freq", null), "{\"display\":\"500 Hz\"}"));
        pubSilent.finish(publicRetry);
        assertEquals("applied", publicRetry.result.join().get("outcome").getAsString());
    }

    @Test
    void aTrackVolumeAndAGridParameterAreNotWrittenHere() {
        Fixture f = new Fixture();
        RpcException wrongOwner = assertThrows(
                RpcException.class,
                () -> f.parameters.dispatch(
                        new HostOperation(Long.MAX_VALUE),
                        "parameters.set",
                        params(Refs.parameter(Refs.gridModule(eq, LAYER, "F"), "CUTOFF", null), "0.5")));
        assertEquals("unsupported_scope", wrongOwner.reason.wire());
        assertEquals("grid.apply", wrongOwner.next);
    }
}
