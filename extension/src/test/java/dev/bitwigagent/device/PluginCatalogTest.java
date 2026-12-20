package dev.bitwigagent.device;

import static dev.bitwigagent.device.DeviceFixture.params;
import static org.junit.jupiter.api.Assertions.*;

import com.google.gson.*;
import java.io.ByteArrayOutputStream;
import java.io.DataOutputStream;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.Properties;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;
import org.junit.jupiter.api.parallel.ResourceLock;
import org.junit.jupiter.api.parallel.Resources;

/**
 * Plug-in rows from Bitwig's plug-in caches. The fixtures under tests/fixtures/plugin-settings/cache are records cut
 * from real Linux caches written by Bitwig 6.1.4 (lists shortened, one home directory renamed); never evidence of
 * native insertion.
 */
public final class PluginCatalogTest {
    private static final Path SETTINGS = Path.of("tests/fixtures/plugin-settings");

    private static Map<String, JsonObject> byName(JsonObject result) {
        Map<String, JsonObject> rows = new HashMap<>();
        for (JsonElement row : result.getAsJsonArray("devices"))
            rows.put(row.getAsJsonObject().get("name").getAsString(), row.getAsJsonObject());
        return rows;
    }

    private static JsonObject read(Path settings) {
        JsonObject result = new JsonObject();
        result.add("devices", new JsonArray());
        new PluginCatalog(settings.resolve("cache"), false).addRows(result);
        return result;
    }

    private static JsonObject insert(String kind, String id) {
        JsonObject insert = new JsonObject();
        insert.addProperty("kind", kind);
        insert.addProperty("id", id);
        return insert;
    }

    @Test
    void everyFormatGivesRowsDevicesInsertTakes() {
        JsonObject result = read(SETTINGS);
        Map<String, JsonObject> rows = byName(result);
        assertEquals(5, rows.size());
        assertFalse(result.has("pluginCacheUnreadable"));
        assertEquals(
                SETTINGS.resolve("cache").toString(), result.get("pluginCache").getAsString());
        JsonObject tester = rows.get("A/B Tester x2 Mono");
        assertEquals("LSP VST", tester.get("vendor").getAsString());
        assertEquals("Analysis", tester.get("category").getAsString());
        assertEquals("vst2", tester.get("format").getAsString());
        assertEquals(insert("vst2", "1633825389"), tester.get("insert"), "VST2 id as a signed decimal int32");
        assertFalse(tester.has("path"), "an insertable row carries what devices.insert needs, not the file");
        assertEquals("installed_plugin", tester.get("sourceKind").getAsString());
        assertTrue(rows.containsKey("A/B Tester x4 Mono"), "one row per plug-in of a multi-plug-in file");
        JsonObject piano = rows.get("Pianoteq 9");
        assertEquals("Modartt", piano.get("vendor").getAsString());
        assertEquals("Synth", piano.get("category").getAsString());
        assertEquals(insert("vst3", "565354507439717069616E6F74657120"), piano.get("insert"));
        JsonObject surge = rows.get("Surge XT");
        assertEquals("Surge Synth Team", surge.get("vendor").getAsString());
        assertEquals(insert("clap", "org.surge-synth-team.surge-xt"), surge.get("insert"));
        assertEquals("Delay", rows.get("Surge XT Effects").get("category").getAsString());
    }

    /**
     * A failed record laid out as Bitwig's cache reader in bitwig.jar 6.1.4 and 6.1.7 reads it (failed is true, then
     * the error). This layout comes from the jar's reader only: no real cache file with a failed record has been seen.
     */
    private static byte[] failedRecord(String path, String error) throws IOException {
        ByteArrayOutputStream bytes = new ByteArrayOutputStream();
        DataOutputStream out = new DataOutputStream(bytes);
        out.writeInt(13);
        byte[] narrow = path.getBytes(StandardCharsets.ISO_8859_1);
        out.writeInt(narrow.length);
        out.write(narrow);
        out.writeLong(1L);
        out.writeLong(2L);
        out.writeBoolean(true);
        out.writeInt(error.length() | Integer.MIN_VALUE);
        out.writeChars(error);
        return bytes.toByteArray();
    }

    @Test
    void aFileWhoseScanFailedIsShownWithItsErrorAndNoInsert() throws IOException {
        Path settings = Files.createTempDirectory("plugsearch");
        Files.createDirectories(settings.resolve("cache"));
        Files.write(
                settings.resolve("cache/clap-metadata-13"),
                failedRecord("/opt/clap/Broken.clap", "Could not load plug-in – missing library"));
        JsonObject row = read(settings).getAsJsonArray("devices").get(0).getAsJsonObject();
        assertEquals("Broken", row.get("name").getAsString());
        assertEquals("clap", row.get("format").getAsString());
        assertEquals(
                "Could not load plug-in – missing library", row.get("scanError").getAsString());
        assertFalse(row.has("insert"), "not insertable");
    }

    @Test
    void aDamagedFileIsNamedAndAddsNothingWhileTheOthersStillRead() throws IOException {
        Path settings = Files.createTempDirectory("plugsearch");
        Path cache = Files.createDirectories(settings.resolve("cache"));
        byte[] clap = Files.readAllBytes(SETTINGS.resolve("cache/clap-metadata-13"));
        Files.write(cache.resolve("clap-metadata-13"), java.util.Arrays.copyOf(clap, clap.length - 10));
        byte[] vst3 = Files.readAllBytes(SETTINGS.resolve("cache/vst3-metadata-11"));
        String text = new String(vst3, StandardCharsets.ISO_8859_1);
        int nameField = text.indexOf("\u0000\u0000\u0003\u00eb\u0008");
        vst3[nameField + 4] = 0x7f;
        Files.write(cache.resolve("vst3-metadata-11"), vst3);
        Files.copy(SETTINGS.resolve("cache/vst-metadata-27"), cache.resolve("vst-metadata-27"));
        JsonObject result = read(settings);
        assertEquals(
                List.of("vst3-metadata-11", "clap-metadata-13"),
                List.of(
                        result.getAsJsonArray("pluginCacheUnreadable").get(0).getAsString(),
                        result.getAsJsonArray("pluginCacheUnreadable").get(1).getAsString()),
                "an unknown value type and a cut file");
        assertEquals(2, result.getAsJsonArray("devices").size(), "only the VST2 rows");
    }

    @Test
    void aFailedRecordsNameComesFromThePathTextWhateverItHolds() throws IOException {
        Path settings = Files.createTempDirectory("plugsearch");
        Files.createDirectories(settings.resolve("cache"));
        for (String[] pathAndName :
                new String[][] {{"/opt/a\u0000b/Odd.clap", "Odd"}, {"/", ""}, {"C:\\clap\\Win.clap", "Win"}}) {
            Files.write(settings.resolve("cache/clap-metadata-13"), failedRecord(pathAndName[0], "error"));
            JsonObject result = read(settings);
            assertFalse(result.has("pluginCacheUnreadable"), pathAndName[0]);
            assertEquals(
                    pathAndName[1],
                    result.getAsJsonArray("devices")
                            .get(0)
                            .getAsJsonObject()
                            .get("name")
                            .getAsString());
        }
    }

    @Test
    void anUnexpectedVersionMetaEntryOrFieldTypeMakesTheFileUnreadable() throws IOException {
        Path settings = Files.createTempDirectory("plugsearch");
        Path cache = Files.createDirectories(settings.resolve("cache"));
        byte[] vst3 = Files.readAllBytes(SETTINGS.resolve("cache/vst3-metadata-11"));
        byte[] newer = vst3.clone();
        newer[3] = 12;
        Files.write(cache.resolve("vst3-metadata-11"), newer);
        byte[] stringId = vst3.clone();
        stringId[3] = 27;
        Files.write(cache.resolve("vst-metadata-27"), stringId);
        byte[] clap = Files.readAllBytes(SETTINGS.resolve("cache/clap-metadata-13"));
        int meta = new String(clap, StandardCharsets.ISO_8859_1).indexOf("meta");
        clap[meta + 7] = 1;
        Files.write(cache.resolve("clap-metadata-13"), clap);
        JsonObject result = read(settings);
        assertEquals(
                3,
                result.getAsJsonArray("pluginCacheUnreadable").size(),
                "a VST3 record under the VST2 name (string id), version 12 in a version-11 file, a meta entry");
        assertEquals(0, result.getAsJsonArray("devices").size());
    }

    @Test
    void noCacheMeansNoRowsAndNothingUnreadable() throws IOException {
        JsonObject result = read(Files.createTempDirectory("plugsearch"));
        assertEquals(0, result.getAsJsonArray("devices").size());
        assertFalse(result.has("pluginCacheUnreadable"));
    }

    @Test
    void cacheDirectoryFollowsBitwigPerPlatform() {
        Map<String, String> none = Map.of();
        assertEquals(
                Path.of("/h", ".BitwigStudio", "cache"), PluginCatalog.forPlatform(none, "Linux", "amd64", "/h").cache);
        assertEquals(
                Path.of("/h", ".BitwigBeta", "cache"),
                PluginCatalog.forPlatform(Map.of("BITWIG_USER_SETTINGS_DIR", "Bitwig Beta"), "Linux", "amd64", "/h")
                        .cache);
        assertEquals(
                Path.of("/h", ".BitwigStudio", "cache"),
                PluginCatalog.forPlatform(Map.of("BITWIG_USER_SETTINGS_DIR", ""), "Linux", "amd64", "/h").cache);
        assertEquals(
                Path.of("/local", "Bitwig Studio", "cache"),
                PluginCatalog.forPlatform(Map.of("LOCALAPPDATA", "/local"), "Windows 11", "amd64", "/h").cache);
    }

    @Test
    void macReadsOnlyItsOwnVstArchitectureAndSharesClap(@TempDir Path home) throws IOException {
        Path cache = Files.createDirectories(home.resolve("Library/Caches/Bitwig"));
        Path source = SETTINGS.resolve("cache");
        Files.copy(source.resolve("clap-metadata-13"), cache.resolve("clap-metadata-13"));
        Files.copy(source.resolve("vst-metadata-27"), cache.resolve("vst-metadata-arm64-27"));
        Files.copy(source.resolve("vst3-metadata-11"), cache.resolve("vst3-metadata-arm64-11"));
        Files.createFile(cache.resolve("vst3-metadata-11"));
        JsonObject factory = new JsonObject();
        factory.add("devices", new JsonArray());
        for (String arch : List.of("aarch64", "arm64")) {
            JsonObject arm = DeviceModule.withPlugins(
                    factory, PluginCatalog.forPlatform(Map.of(), "Mac OS X", arch, home.toString()));
            assertEquals(cache.toString(), arm.get("pluginCache").getAsString());
            assertEquals(5, arm.getAsJsonArray("devices").size());
            assertFalse(arm.has("pluginCacheUnreadable"));
        }
        JsonObject intel = DeviceModule.withPlugins(
                factory, PluginCatalog.forPlatform(Map.of(), "Mac OS X", "x86_64", home.toString()));
        assertEquals(2, intel.getAsJsonArray("devices").size());
        assertEquals(
                "vst3-metadata-11",
                intel.getAsJsonArray("pluginCacheUnreadable").get(0).getAsString());
    }

    @Test
    @ResourceLock(Resources.SYSTEM_PROPERTIES)
    void catalogDispatchReadsAnUpdatedAppleSiliconCacheWithoutReloadingTheController(@TempDir Path home)
            throws IOException {
        Path app = home.resolve("Bitwig Studio.app");
        Path devices = Files.createDirectories(app.resolve("Contents/Resources/Library/devices"));
        Files.createFile(devices.resolve("Poly Grid.bwdevice"));
        Path cache = Files.createDirectories(home.resolve("Library/Caches/Bitwig"));
        Properties original = System.getProperties();
        Properties mac = new Properties();
        mac.putAll(original);
        mac.setProperty("os.name", "Mac OS X");
        mac.setProperty("os.arch", "aarch64");
        mac.setProperty("user.home", home.toString());
        mac.setProperty("installationRoot", app.toString());
        try {
            System.setProperties(mac);
            DeviceFixture host = DeviceFixture.twins();
            DeviceModule module = host.device();
            JsonObject before = host.call(module, "devices.catalog", new JsonObject());
            assertEquals(cache.toString(), before.get("pluginCache").getAsString());
            assertEquals(List.of("Poly Grid"), List.copyOf(byName(before).keySet()));
            Files.copy(SETTINGS.resolve("cache/vst3-metadata-11"), cache.resolve("vst3-metadata-arm64-11"));
            JsonObject after = host.call(module, "devices.catalog", params("query", "Modartt"));
            assertEquals(List.of("Pianoteq 9"), List.copyOf(byName(after).keySet()));
        } finally {
            System.setProperties(original);
        }
    }

    @Test
    void catalogAddsPluginsToTheFactoryRowsAndQueryMatchesVendor() {
        JsonObject factory = new JsonObject();
        factory.addProperty("scope", "installed_bitwig_devices_and_plugins");
        JsonArray rows = new JsonArray();
        JsonObject delay = new JsonObject();
        delay.addProperty("name", "Delay+");
        delay.addProperty("category", "Delay");
        rows.add(delay);
        factory.add("devices", rows);
        JsonObject all = DeviceModule.withPlugins(factory, new PluginCatalog(SETTINGS.resolve("cache"), false));
        assertEquals(6, all.getAsJsonArray("devices").size());
        assertEquals(1, factory.getAsJsonArray("devices").size(), "the cached factory catalog is not modified");
        assertEquals(
                2,
                DeviceModule.filtered(all, params("query", "lsp"))
                        .getAsJsonArray("devices")
                        .size(),
                "vendor");
        assertEquals(
                2,
                DeviceModule.filtered(all, params("category", "delay"))
                        .getAsJsonArray("devices")
                        .size(),
                "factory and plug-in rows share the category filter");
    }
}
