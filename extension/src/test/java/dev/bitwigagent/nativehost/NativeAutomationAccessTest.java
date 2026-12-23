package dev.bitwigagent.nativehost;

import static org.junit.jupiter.api.Assertions.*;

import com.google.gson.JsonObject;
import dev.bitwigagent.HostBridge;
import dev.bitwigagent.HostFixture;
import dev.bitwigagent.core.HostLimits;
import dev.bitwigagent.core.Refs;
import dev.bitwigagent.device.NativeChains;
import java.lang.reflect.Proxy;
import java.util.*;
import org.junit.jupiter.api.Test;

final class NativeAutomationAccessTest {
    private static final JsonObject TRACK = Refs.track("11111111-1111-1111-1111-111111111111", "Lead");
    private static final UUID CHAIN_A = UUID.fromString("22222222-2222-2222-2222-222222222222");
    private static final UUID CHAIN_B = UUID.fromString("33333333-3333-3333-3333-333333333333");

    private static final class Device {
        final String name;
        final List<Chain> chains;
        final Map<String, Object> params = new LinkedHashMap<>();

        Device(String name, List<Chain> chains) {
            this.name = name;
            this.chains = chains;
        }
    }

    private static final class Chain {
        final UUID id;
        final String name;
        final List<Device> devices = new ArrayList<>();

        Chain(UUID id, String name) {
            this.id = id;
            this.name = name;
        }
    }

    private static NativeChains.Access fakeChains(List<Object> enumerated) {
        return (NativeChains.Access) Proxy.newProxyInstance(
                NativeChains.Access.class.getClassLoader(),
                new Class<?>[] {NativeChains.Access.class},
                (proxy, method, args) -> {
                    switch (method.getName()) {
                        case "chains":
                            return ((Device) args[0]).chains;
                        case "chainId":
                            return ((Chain) args[0]).id;
                        case "chainName":
                            return ((Chain) args[0]).name;
                        case "devices":
                            return ((Chain) args[0]).devices;
                        case "deviceName":
                            return ((Device) args[0]).name;
                        case "parameterIds":
                            Device d = (Device) args[0];
                            enumerated.add(d);
                            return d.params.keySet().toArray(new String[0]);
                        case "parameter":
                            return ((Device) args[0]).params.get(args[1]);
                        default:
                            throw new UnsupportedOperationException(method.getName());
                    }
                });
    }

    @Test
    void collectsRootChainAndNestedChainParametersWithinDeviceWindowOnlyForNeededDevices() {
        Device root = new Device("Instrument Layer", new ArrayList<>());
        Device unrequested = new Device("Untouched", null);
        Device nestedContainer = new Device("FX Layer", new ArrayList<>());
        Device deep = new Device("Filter", null);
        Device atLimit = new Device("Edge", null);
        Device pastLimit = new Device("Overflow", null);
        Object rootParam = new Object(),
                deepParam = new Object(),
                edgeParam = new Object(),
                overflowParam = new Object();
        root.params.put("CONTENTS/PID0", rootParam);
        unrequested.params.put("CONTENTS/PIDX", new Object());
        deep.params.put("CONTENTS/PID1", deepParam);
        atLimit.params.put("CONTENTS/PID15", edgeParam);
        pastLimit.params.put("CONTENTS/PID16", overflowParam);

        Chain nullIdChain = new Chain(null, "Broken");
        nullIdChain.devices.add(new Device("Ignored", null));
        Chain outer = new Chain(CHAIN_A, "Layer 1");
        outer.devices.add(unrequested);
        outer.devices.add(nestedContainer);
        while (outer.devices.size() < HostLimits.DEVICES - 1) outer.devices.add(new Device("Filler", null));
        outer.devices.add(atLimit);
        outer.devices.add(pastLimit);

        Chain inner = new Chain(CHAIN_B, "FX 1");
        inner.devices.add(deep);
        inner.devices.add(root);
        nestedContainer.chains.add(inner);

        root.chains.add(nullIdChain);
        root.chains.add(outer);

        List<Object> enumerated = new ArrayList<>();
        Set<Object> needed = Collections.newSetFromMap(new IdentityHashMap<>());
        needed.add(root);
        needed.add(deep);
        needed.add(atLimit);
        needed.add(pastLimit);
        Set<Object> visited = Collections.newSetFromMap(new IdentityHashMap<>());
        Map<Object, Object[]> out = new IdentityHashMap<>();
        JsonObject rootRef = Refs.device(TRACK, 0, "Instrument Layer");

        NativeAutomationAccess.collectDirect(fakeChains(enumerated), root, rootRef, needed, visited, out);

        assertEquals(3, out.size());
        assertEquals(rootRef, out.get(rootParam)[0]);
        assertEquals("CONTENTS/PID0", out.get(rootParam)[1]);

        JsonObject outerRef = Refs.chain(rootRef, CHAIN_A.toString(), "Layer 1");
        JsonObject nestedContainerRef = Refs.device(outerRef, 1, "FX Layer");
        JsonObject innerRef = Refs.chain(nestedContainerRef, CHAIN_B.toString(), "FX 1");
        JsonObject deepRef = Refs.device(innerRef, 0, "Filter");
        assertEquals(deepRef, out.get(deepParam)[0]);
        assertEquals("CONTENTS/PID1", out.get(deepParam)[1]);

        JsonObject edgeRef = Refs.device(outerRef, HostLimits.DEVICES - 1, "Edge");
        assertEquals(edgeRef, out.get(edgeParam)[0]);
        assertEquals("CONTENTS/PID15", out.get(edgeParam)[1]);

        assertNull(out.get(overflowParam));
        assertFalse(enumerated.contains(unrequested));
        assertFalse(enumerated.contains(nestedContainer));
        assertFalse(enumerated.contains(pastLimit));
        assertEquals(3, enumerated.size());

        for (Object[] entry : out.values()) {
            JsonObject paramRef = Refs.parameter((JsonObject) entry[0], (String) entry[1], "Param");
            HostFixture.REF_SCHEMA.apply(paramRef);
            JsonObject req = new JsonObject();
            req.add("target", paramRef);
            HostBridge.checkSchema(HostFixture.SPECS, "automation.points.get", req);
        }
    }

    @Test
    void normalizeSpreadReturnsZeroForNonPositiveOrNonFiniteSpan() {
        assertEquals(0.5, NativeAutomationAccess.normalizeSpread(1.5, 3.0), 1e-12);
        assertEquals(0.0, NativeAutomationAccess.normalizeSpread(0.0, 0.0), 1e-12);
        assertEquals(0.0, NativeAutomationAccess.normalizeSpread(2.0, 0.0), 1e-12);
        assertEquals(0.0, NativeAutomationAccess.normalizeSpread(2.0, -4.0), 1e-12);
        assertEquals(0.0, NativeAutomationAccess.normalizeSpread(2.0, Double.NaN), 1e-12);
        assertEquals(0.0, NativeAutomationAccess.normalizeSpread(2.0, Double.POSITIVE_INFINITY), 1e-12);
        assertEquals(0.0, NativeAutomationAccess.normalizeSpread(2.0, Double.NEGATIVE_INFINITY), 1e-12);
    }
}
