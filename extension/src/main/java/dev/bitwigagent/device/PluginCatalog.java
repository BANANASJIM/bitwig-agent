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
 * <p>The format is Bitwig's own and unpublished. Everything here was read from bitwig.jar 6.1.4 and 6.1.7 (file
 * names, record layout, serialization field ids and their names) and checked against every cache file on a Linux
 * x64 machine:
 *
 * <ul>
 *   <li>file: u32 cache format version, then records to the end of the file;
 *   <li>record: string path, i64 last modified, i64 size, bool failed, then the scan error string when failed, else
 *       a u32-length {@code BtWg} object blob;
 *   <li>string: u32 count; with the high bit set, count UTF-16 big-endian units, else count bytes of one char each;
 *   <li>blob: 44-byte header ({@code BtWg}, 36 hex digits, u32 4), string {@code meta}, meta entries (u32 1, string key, value) up to u32 0,
 *       one separator byte, then the root object: u32 class id, fields (u32 id, type byte, value) up to u32 0.
 * </ul>
 */
final class PluginCatalog {
    /** Insert kind and Bitwig's cache file for it; the number is the cache format version both jars write. */
    private static final String[][] CACHES = {
        {"vst2", "vst-metadata-27"}, {"vst3", "vst3-metadata-11"}, {"clap", "clap-metadata-13"}
    };

    private static final int PLUGINS = 4727,
            DEVICE_CATEGORY = 995,
            DEVICE_NAME = 996,
            DEVICE_MANUFACTURER = 998,
            VST_DEVICE_ID = 994,
            CLAP_DEVICE_ID = 11972;
    private static final int BLOB_HEADER = 44, LIST_END = 3, META_ENTRY = 1;

    private PluginCatalog() {}

    /**
     * Bitwig's user settings directory, as bitwig.jar resolves it: the name is {@code BITWIG_USER_SETTINGS_DIR} or
     * "Bitwig Studio", under ~/Library/Application Support/Bitwig on macOS, under Local AppData on Windows, and
     * ~/.name without spaces on Linux.
     */
    static Path settings(Map<String, String> env, String os, String home) {
        String name = env.getOrDefault("BITWIG_USER_SETTINGS_DIR", "");
        if (name.isEmpty()) name = "Bitwig Studio";
        if (os.startsWith("Mac")) return Path.of(home, "Library", "Application Support", "Bitwig", name);
        if (os.startsWith("Windows")) return Path.of(env.getOrDefault("LOCALAPPDATA", home), name);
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
        for (String[] format : CACHES) {
            try {
                result.getAsJsonArray("devices").addAll(read(cache.resolve(format[1]), format[0]));
            } catch (NoSuchFileException error) {
                // Bitwig has not scanned any plug-in of this format
            } catch (IOException | RuntimeException error) {
                unreadable.add(format[1]);
            }
        }
        if (unreadable.size() > 0) result.add("pluginCacheUnreadable", unreadable);
    }

    /** Every row of one cache file; nothing from a file that does not read to its end. */
    private static JsonArray read(Path file, String kind) throws IOException {
        JsonArray rows = new JsonArray();
        DataInputStream in = new DataInputStream(new ByteArrayInputStream(Files.readAllBytes(file)));
        in.readInt();
        while (in.available() > 0) {
            String path = string(in);
            in.readLong();
            in.readLong();
            if (in.readBoolean()) {
                rows.add(failed(kind, path, string(in)));
                continue;
            }
            for (Object plugin : (List<?>) root(bytes(in, in.readInt())).get(PLUGINS))
                rows.add(row(kind, (Map<?, ?>) plugin));
        }
        return rows;
    }

    private static JsonObject row(String kind, Map<?, ?> plugin) {
        JsonObject row = new JsonObject();
        row.addProperty("name", (String) plugin.get(DEVICE_NAME));
        row.addProperty("vendor", (String) plugin.get(DEVICE_MANUFACTURER));
        row.addProperty("category", (String) plugin.get(DEVICE_CATEGORY));
        row.addProperty("format", kind);
        JsonObject insert = new JsonObject();
        insert.addProperty("kind", kind);
        insert.addProperty("id", String.valueOf(plugin.get(kind.equals("clap") ? CLAP_DEVICE_ID : VST_DEVICE_ID)));
        row.add("insert", insert);
        row.addProperty("sourceKind", "installed_plugin");
        return row;
    }

    /** A file Bitwig could not scan: listed with its error, never with an insert. */
    private static JsonObject failed(String kind, String path, String error) {
        String file = Path.of(path).getFileName().toString();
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
        while (in.readInt() == META_ENTRY) {
            string(in);
            value(in, in.readUnsignedByte());
        }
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
