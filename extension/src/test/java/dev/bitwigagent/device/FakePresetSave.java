package dev.bitwigagent.device;

import com.google.gson.JsonObject;
import java.io.IOException;
import java.io.UncheckedIOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.EnumMap;
import java.util.Map;

/**
 * Bitwig's Save Preset calls as observed natively (6.1.7 probe P-E): a preset document per call, copied from the
 * device; metadata setters that store what they are given; a save job that creates missing folders, writes a file
 * starting with Bitwig's magic (overwriting one that exists) and only then reports itself ended, a few polls later.
 * The coordinator-requested branches beyond that: a job that never ends, and one that ends without a file.
 */
final class FakePresetSave implements PresetSaveModule.Access {
    static final String DEFAULT_CREATOR = "Bitwig User";

    /** One preset document: the device it was copied from and the metadata set on it. */
    static final class Document {
        final FakeChains.Node device;
        final Map<PresetSaveModule.Field, String> fields = new EnumMap<>(PresetSaveModule.Field.class);
        int pollsToEnd = 2;
        boolean saved;

        Document(FakeChains.Node device) {
            this.device = device;
        }
    }

    /** The creator a device's preset already names; empty for a device not loaded from a preset. */
    String existingCreator = "";

    boolean neverEnds, endsWithoutFile;
    Document last;
    int saves;

    @Override
    public Object document(Object device) {
        last = new Document((FakeChains.Node) device);
        if (!existingCreator.isEmpty()) last.fields.put(PresetSaveModule.Field.CREATOR, existingCreator);
        return last;
    }

    @Override
    public String creator(Object document) {
        return ((Document) document).fields.getOrDefault(PresetSaveModule.Field.CREATOR, "");
    }

    @Override
    public String defaultCreator() {
        return DEFAULT_CREATOR;
    }

    @Override
    public void set(Object document, PresetSaveModule.Field field, String value) {
        ((Document) document).fields.put(field, value);
    }

    @Override
    public void save(Object document, Path file) {
        saves++;
        ((Document) document).saved = true;
        if (endsWithoutFile) return;
        try {
            Files.createDirectories(file.getParent());
            Files.write(file, ("BtWg" + ((Document) document).device.name).getBytes(StandardCharsets.US_ASCII));
        } catch (IOException error) {
            throw new UncheckedIOException(error);
        }
    }

    @Override
    public boolean ended(Object document) {
        Document saved = (Document) document;
        return !neverEnds && saved.saved && saved.pollsToEnd-- <= 0;
    }

    @Override
    public void provenance(JsonObject out) {
        out.addProperty("nativeVersion", "fake");
    }
}
