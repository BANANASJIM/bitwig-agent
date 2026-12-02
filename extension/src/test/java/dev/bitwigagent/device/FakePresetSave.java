package dev.bitwigagent.device;

import com.google.gson.JsonObject;
import java.io.ByteArrayOutputStream;
import java.io.DataOutputStream;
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
 * with Bitwig's plain header (creator, preset_category, tags and comment always present, empty when unset; an integer
 * revision_no among them), overwriting one that exists, and only then reports itself ended, a few polls later. The
 * coordinator-requested branches beyond that: a job that never ends, one that ends without a file, one whose header
 * does not parse, and one whose header lost the category.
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

    boolean neverEnds, endsWithoutFile, brokenHeader, dropCategory;
    Document last;
    int saves;

    @Override
    public void execute(Runnable work) {
        work.run();
    }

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
            Files.write(file, header((Document) document));
        } catch (IOException error) {
            throw new UncheckedIOException(error);
        }
    }

    private byte[] header(Document document) throws IOException {
        ByteArrayOutputStream out = new ByteArrayOutputStream();
        DataOutputStream data = new DataOutputStream(out);
        data.writeBytes("BtWg0003000200c600001ecd000000000000000000");
        data.writeInt(4);
        data.writeBytes("meta");
        string(data, "comment", document.fields.getOrDefault(PresetSaveModule.Field.COMMENT, ""));
        string(data, "creator", document.fields.getOrDefault(PresetSaveModule.Field.CREATOR, ""));
        string(data, "device_name", document.device.name);
        string(
                data,
                "preset_category",
                dropCategory ? "" : document.fields.getOrDefault(PresetSaveModule.Field.CATEGORY, ""));
        key(data, "revision_no", brokenHeader ? 0x7f : 0x03);
        data.writeInt(164824);
        string(data, "tags", document.fields.getOrDefault(PresetSaveModule.Field.TAGS, ""));
        data.writeInt(0);
        data.writeBytes("    body: " + document.fields.get(PresetSaveModule.Field.NAME));
        return out.toByteArray();
    }

    private static void key(DataOutputStream data, String key, int kind) throws IOException {
        data.writeInt(1);
        data.writeInt(key.length());
        data.writeBytes(key);
        data.writeByte(kind);
    }

    private static void string(DataOutputStream data, String key, String value) throws IOException {
        key(data, key, 0x08);
        byte[] bytes = value.getBytes(StandardCharsets.UTF_8);
        data.writeInt(bytes.length);
        data.write(bytes);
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
