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

/**
 * The VST2, VST3 and CLAP plug-ins Bitwig found in its last scan, read from the plug-in metadata caches it keeps in
 * its user settings directory ({@code cache/vst-metadata-27}, {@code vst3-metadata-11}, {@code clap-metadata-13}).
 *
 * <p>The format is Bitwig's own and unpublished. The record layout, the serialization field ids and their names were
 * read from bitwig.jar 6.1.4 and 6.1.7, and the scanned-record branch parses every cache file found on a Linux x64
 * machine. The failed-record branch (scan error string) comes from the jar's reader only; no real file with a failed
 * record has been seen. The file names are the Linux x64 ones: on Apple Silicon Bitwig names the VST caches
 * {@code vst-metadata-arm64-27} and {@code vst3-metadata-arm64-11}, which are not read (only CLAP rows appear there),
 * and the Windows {@code *-dpi-aware-cache} files are not read either. A file whose header version differs from the
 * number in its name is not read.
 *
 * <ul>
 *   <li>file: u32 cache format version, then records to the end of the file;
 *   <li>record: string path, i64 last modified, i64 size, bool failed, then the scan error string when failed, else
 *       a u32-length {@code BtWg} object blob;
 *   <li>string: u32 count; with the high bit set, count UTF-16 big-endian units, else count bytes of one char each;
 *   <li>blob: 44-byte header ({@code BtWg}, 36 hex digits, u32 4), string {@code meta}, u32 0 (no meta entries in
 *       any observed cache), one separator byte, then the root object: u32 class id, fields (u32 id, type byte,
 *       value) up to u32 0.
 * </ul>
 */
final class PluginCatalog {
    /** Insert kind, Bitwig's cache file for it and the cache format version in its name and header. */
    private static final Object[][] CACHES = {
        {"vst2", "vst-metadata-27", 27}, {"vst3", "vst3-metadata-11", 11}, {"clap", "clap-metadata-13", 13}
    };

    private static final int PLUGINS = 4727,
            DEVICE_CATEGORY = 995,
            DEVICE_NAME = 996,
            DEVICE_MANUFACTURER = 998,
            VST_DEVICE_ID = 994,
            CLAP_DEVICE_ID = 11972;
    private static final int BLOB_HEADER = 44, LIST_END = 3;

    private PluginCatalog() {}

    /**
     * Bitwig's user settings directory, as bitwig.jar resolves it: the name is {@code BITWIG_USER_SETTINGS_DIR} or
     * "Bitwig Studio", under ~/Library/Application Support/Bitwig on macOS, under Local AppData on Windows (Bitwig
     * reads the "Local AppData" shell folder from the registry; {@code LOCALAPPDATA} names the same folder), and
     * ~/.name without spaces on Linux.
     */
    static Path settings(Map<String, String> env, String os, String home) {
        String name = env.getOrDefault("BITWIG_USER_SETTINGS_DIR", "");
        if (name.isEmpty()) name = "Bitwig Studio";
        if (os.startsWith("Mac")) return Path.of(home, "Library", "Application Support", "Bitwig", name);
        if (os.startsWith("Windows")) return Path.of(env.get("LOCALAPPDATA"), name);
        return Path.of(home, "." + name.replace(" ", ""));
    }

    static Path settings() {
        return settings(System.getenv(), System.getProperty("os.name"), System.getProperty("user.home"));
    }

    /**
     * Adds a row per scanned plug-in to {@code devices} ({@code insert} as devices.insert takes it) and a row without
     * {@code insert} per file whose scan failed; names the cache files that could not be read in {@code result}.
     */
    static void addRows(Path settings, JsonObject result) {
        Path cache = settings.resolve("cache");
        result.addProperty("pluginCache", cache.toString());
        JsonArray unreadable = new JsonArray();
        for (Object[] format : CACHES) {
            String file = (String) format[1];
            try {
                result.getAsJsonArray("devices").addAll(read(cache.resolve(file), (String) format[0], (int) format[2]));
            } catch (NoSuchFileException error) {
                // Bitwig has not scanned any plug-in of this format
            } catch (IOException error) {
                unreadable.add(file);
            }
        }
        if (unreadable.size() > 0) result.add("pluginCacheUnreadable", unreadable);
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
