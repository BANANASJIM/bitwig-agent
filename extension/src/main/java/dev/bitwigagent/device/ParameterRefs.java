package dev.bitwigagent.device;

import com.google.gson.JsonElement;
import com.google.gson.JsonObject;
import dev.bitwigagent.core.Errors;
import dev.bitwigagent.core.HostLimits;
import dev.bitwigagent.core.MethodSpecs;
import dev.bitwigagent.core.Refs;
import java.util.List;
import java.util.Set;
import java.util.UUID;

/** The owner kinds of a parameter ref, from the protocol bundle, and how each owner's id names its parameter. */
final class ParameterRefs {
    static final String DEVICE = "device",
            REMOTE_PAGE = "remotePage",
            MODULATOR = "modulator",
            GRID_MODULE = "gridModule",
            TRACK = "track",
            TRANSPORT = "transport",
            SEND = "send";
    static final List<String> OWNERS = MethodSpecs.load().parameterOwners();

    static {
        check(OWNERS);
    }

    private ParameterRefs() {}

    /** At load: the owner kinds resolved here must be exactly the bundle's. */
    static void check(List<String> owners) {
        if (!Set.copyOf(owners).equals(Set.of(DEVICE, REMOTE_PAGE, MODULATOR, GRID_MODULE, TRACK, TRANSPORT, SEND)))
            throw new IllegalStateException("Parameter owner kinds differ from the protocol bundle: " + owners);
    }

    /** The owner kind of a parameter ref; anything else is invalid_params. */
    static String owner(JsonObject ref) {
        JsonElement owner = ref.get("owner");
        String kind = owner != null && owner.isJsonObject() && "parameter".equals(Refs.kind(ref))
                ? Refs.kind(owner.getAsJsonObject())
                : null;
        if (kind == null || !OWNERS.contains(kind))
            throw Errors.invalid("A parameter ref needs an owner of kind " + OWNERS + ".");
        return kind;
    }

    /** The Remote Control slot a remotePage-owned parameter names by its id. */
    static int control(JsonObject ref) {
        String id = ref.get("id").getAsString();
        for (int slot = 0; slot < HostLimits.LIMITS.remotePageSlots; slot++)
            if (id.equals(Integer.toString(slot))) return slot;
        throw Errors.invalid("A Remote Control id is its slot, 0.." + (HostLimits.LIMITS.remotePageSlots - 1) + ".");
    }

    /** The UUID a modulator or Grid module owner is located by. */
    static UUID ownerId(JsonObject ref) {
        return UUID.fromString(ref.getAsJsonObject("owner").get("id").getAsString());
    }
}
