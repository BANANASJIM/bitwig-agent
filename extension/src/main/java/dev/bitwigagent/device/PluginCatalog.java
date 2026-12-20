package dev.bitwigagent.device;

import com.google.gson.JsonArray;
import com.google.gson.JsonObject;
import java.io.ByteArrayInputStream;
import java.io.DataInputStream;
import java.io.EOFException;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.NoSuchFileException;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.List;
import java.util.Map;

final class PluginCatalog {
    final Path cache;
    private final String vstArch;

    private static final int PLUGINS = 4727,
            DEVICE_CATEGORY = 995,
            DEVICE_NAME = 996,
            DEVICE_MANUFACTURER = 998,
            VST_DEVICE_ID = 994,
            CLAP_DEVICE_ID = 11972;
    private static final int BLOB_HEADER = 44, LIST_END = 3;

    PluginCatalog(Path cache, boolean armVst) {
        this.cache = cache;
        vstArch = armVst ? "arm64-" : "";
    }

    static PluginCatalog forPlatform(Map<String, String> env, String os, String arch, String home) {
        if (os.startsWith("Mac"))
            return new PluginCatalog(
                    Path.of(home, "Library/Caches/Bitwig"), arch.equals("aarch64") || arch.equals("arm64"));
        String name = env.getOrDefault("BITWIG_USER_SETTINGS_DIR", "");
        if (name.isEmpty()) name = "Bitwig Studio";
        Path settings = os.startsWith("Windows")
                ? Path.of(env.get("LOCALAPPDATA"), name)
                : Path.of(home, "." + name.replace(" ", ""));
        return new PluginCatalog(settings.resolve("cache"), false);
    }

    static PluginCatalog current() {
        return forPlatform(
                System.getenv(),
                System.getProperty("os.name"),
                System.getProperty("os.arch"),
                System.getProperty("user.home"));
    }

    void addRows(JsonObject result) {
        result.addProperty("pluginCache", cache.toString());
        JsonArray unreadable = new JsonArray();
        JsonArray rows = result.getAsJsonArray("devices");
        add(rows, unreadable, "vst2", "vst-metadata-" + vstArch, 27);
        add(rows, unreadable, "vst3", "vst3-metadata-" + vstArch, 11);
        add(rows, unreadable, "clap", "clap-metadata-", 13);
        if (unreadable.size() > 0) result.add("pluginCacheUnreadable", unreadable);
    }

    private void add(JsonArray rows, JsonArray unreadable, String kind, String prefix, int version) {
        String file = prefix + version;
        try {
            rows.addAll(read(cache.resolve(file), kind, version));
        } catch (NoSuchFileException ignored) {
        } catch (IOException error) {
            unreadable.add(file);
        }
    }

    /** Every row of one cache file; nothing from a file that does not read to its end. */
    private static JsonArray read(Path file, String kind, int version) throws IOException {
        JsonArray rows = new JsonArray();
        DataInputStream in = new DataInputStream(new ByteArrayInputStream(Files.readAllBytes(file)));
        int header = in.readInt();
        if (header != version) throw new IOException("Cache format version " + header + ", expected " + version);
        while (in.available() > 0) {
            String path = string(in);
            in.readLong();
            in.readLong();
            if (in.readBoolean()) {
                rows.add(failed(kind, path, string(in)));
                continue;
            }
            for (Object plugin : typed(root(bytes(in, in.readInt())).get(PLUGINS), List.class, "plugins"))
                rows.add(row(kind, typed(plugin, Map.class, "plugin")));
        }
        return rows;
    }

    private static JsonObject row(String kind, Map<?, ?> plugin) throws IOException {
        JsonObject row = new JsonObject();
        row.addProperty("name", typed(plugin.get(DEVICE_NAME), String.class, "device_name"));
        row.addProperty("vendor", typed(plugin.get(DEVICE_MANUFACTURER), String.class, "device_manufacturer"));
        row.addProperty("category", typed(plugin.get(DEVICE_CATEGORY), String.class, "device_category"));
        row.addProperty("format", kind);
        JsonObject insert = new JsonObject();
        insert.addProperty("kind", kind);
        Object id;
        if (kind.equals("clap")) id = typed(plugin.get(CLAP_DEVICE_ID), String.class, "clap_device_id");
        else if (kind.equals("vst2")) id = typed(plugin.get(VST_DEVICE_ID), Integer.class, "vst_device_id");
        else id = typed(plugin.get(VST_DEVICE_ID), String.class, "vst_device_id");
        insert.addProperty("id", String.valueOf(id));
        row.add("insert", insert);
        row.addProperty("sourceKind", "installed_plugin");
        return row;
    }

    /** The field's value as the type Bitwig writes for it; anything else makes the file unreadable. */
    private static <T> T typed(Object value, Class<T> type, String field) throws IOException {
        if (!type.isInstance(value)) throw new IOException("Field " + field + " is not a " + type.getSimpleName());
        return type.cast(value);
    }

    /** A file Bitwig could not scan: listed with its error, never with an insert. */
    private static JsonObject failed(String kind, String path, String error) {
        String file = path.substring(Math.max(path.lastIndexOf('/'), path.lastIndexOf('\\')) + 1);
        int dot = file.lastIndexOf('.');
        JsonObject row = new JsonObject();
        row.addProperty("name", dot > 0 ? file.substring(0, dot) : file);
        row.addProperty("format", kind);
        row.addProperty("sourceKind", "installed_plugin");
        row.addProperty("path", path);
        row.addProperty("scanError", error);
        return row;
    }

    /** The root object of a {@code BtWg} blob. */
    static Map<Integer, Object> root(byte[] blob) throws IOException {
        DataInputStream in = new DataInputStream(new ByteArrayInputStream(blob));
        in.skipBytes(BLOB_HEADER);
        string(in);
        if (in.readInt() != 0) throw new IOException("Meta entries are not expected in a plug-in cache");
        in.readUnsignedByte();
        in.readInt();
        return object(in);
    }

    /** One serialized object's fields by id (its class id is not needed here). */
    private static Map<Integer, Object> object(DataInputStream in) throws IOException {
        Map<Integer, Object> fields = new HashMap<>();
        for (int id = in.readInt(); id != 0; id = in.readInt()) fields.put(id, value(in, in.readUnsignedByte()));
        return fields;
    }

    /** One value by its type byte: only the types seen in Bitwig's plug-in caches. */
    private static Object value(DataInputStream in, int type) throws IOException {
        switch (type) {
            case 0x01:
            case 0x05:
                return in.readByte();
            case 0x02:
                return in.readShort();
            case 0x03:
                return in.readInt();
            case 0x04:
                return in.readLong();
            case 0x08:
                return string(in);
            case 0x09:
                in.readInt();
                return object(in);
            case 0x0a:
                return null;
            case 0x0b:
                return in.readInt(); // reference to an object already read
            case 0x12:
                List<Object> objects = new ArrayList<>();
                while (in.readInt() != LIST_END) objects.add(object(in));
                return objects;
            case 0x19:
                List<Object> strings = new ArrayList<>();
                for (int count = in.readInt(); count > 0; count--) strings.add(string(in));
                return strings;
            default:
                throw new IOException("Unknown value type " + type);
        }
    }

    private static String string(DataInputStream in) throws IOException {
        int header = in.readInt();
        int count = header & Integer.MAX_VALUE;
        if (header >= 0) return new String(bytes(in, count), StandardCharsets.ISO_8859_1);
        return new String(bytes(in, count * 2L), StandardCharsets.UTF_16BE);
    }

    /** The next n bytes; a length past the end of a damaged file fails before anything is allocated. */
    private static byte[] bytes(DataInputStream in, long n) throws IOException {
        if (n < 0 || n > in.available()) throw new EOFException("Length " + n + " runs past the end of the data");
        byte[] bytes = new byte[(int) n];
        in.readFully(bytes);
        return bytes;
    }
}
