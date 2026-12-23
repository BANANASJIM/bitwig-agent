package dev.bitwigagent.nativehost;

import static org.junit.jupiter.api.Assertions.*;

import com.google.gson.JsonArray;
import com.google.gson.JsonPrimitive;
import dev.bitwigagent.core.RpcException;
import dev.bitwigagent.render.RenderModule;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;
import org.junit.jupiter.api.Test;

/** The arguments of both export signatures, in order, on a stand-in host jar. */
public final class NativeExportCallTest {
    private static final String[] PATHS = {"/tmp/a"};

    @Test
    void theShorterSignatureTakesTheFiveFormats() throws Exception {
        host(Exporter.class)
                .run(access -> assertEquals(
                        "[[], 1, true, true, BIT16, false, HIGH, true, HIGH, false, HIGH,"
                                + " 4.0, 8.0, POST, INT16, true, false, 48000]",
                        export(access, 16, "wav", "flac", "ogg")));
    }

    @Test
    void theLongerSignatureKeepsTheAddedFormatsOff() throws Exception {
        added(host(LongExporter.class))
                .run(access -> assertEquals(
                        "[[], 1, false, false, BIT24, true, HIGH, false, HIGH, true, HIGH,"
                                + " false, HIGH, false, false, HIGH, false, HIGH, false, BIT24,"
                                + " 4.0, 8.0, POST, FLOAT32, true, false, 48000]",
                        export(access, 32, "mp3", "opus")));
    }

    @Test
    void theLongerSignatureWithoutItsKeysFailsTheBinding() throws Exception {
        StandInHost host = host(LongExporter.class).unnamed(Aac.class, HeAac.class, HeAacV2.class, Alac.class);
        host.run(access -> {
            RpcException error = assertThrows(RpcException.class, () -> new NativeExportCall(access));
            assertEquals("native_unavailable", error.reason.wire());
            assertTrue(error.getMessage().contains("render.aacQuality"), error.getMessage());
        });
    }

    private static String export(NativeHost.Access access, int depth, String... types) throws Exception {
        JsonArray list = new JsonArray();
        for (String type : types) list.add(new JsonPrimitive(type));
        Object exporter = access.exactConstructor("render.exporter").newInstance();
        Object tap = NativeHost.constant(access.type("render.tap"), "POST");
        new NativeExportCall(access)
                .invoke(
                        exporter,
                        new ArrayList<>(),
                        PATHS,
                        new RenderModule.Export(list, depth, 48000, "post_fader", true, false, 4, 8),
                        tap);
        return exporter.getClass().getField("got").get(exporter).toString();
    }

    private static StandInHost host(Class<?> exporter) {
        return new StandInHost()
                .type("render.exporter", exporter)
                .type("render.wavDepth", Wav.class)
                .type("render.flacDepth", Flac.class)
                .type("render.mp3Quality", Mp3.class)
                .type("render.vorbisQuality", Vorbis.class)
                .type("render.opusQuality", Opus.class)
                .type("render.tap", Tap.class)
                .member("render.exporter.export", "render.exporter", "export");
    }

    private static StandInHost added(StandInHost host) {
        return host.type("render.aacQuality", Aac.class)
                .type("render.heAacQuality", HeAac.class)
                .type("render.heAacV2Quality", HeAacV2.class)
                .type("render.alacDepth", Alac.class);
    }

    public enum Wav {
        INT16,
        INT24,
        FLOAT32
    }

    public enum Flac {
        BIT16,
        BIT24
    }

    public enum Alac {
        BIT16,
        BIT24
    }

    public enum Mp3 {
        HIGH
    }

    public enum Vorbis {
        HIGH
    }

    public enum Opus {
        HIGH
    }

    public enum Aac {
        HIGH
    }

    public enum HeAac {
        HIGH
    }

    public enum HeAacV2 {
        HIGH
    }

    public enum Tap {
        POST
    }

    public static class Exporter {
        public List<Object> got;

        public void export(
                List<?> tracks,
                String[] paths,
                boolean wav,
                boolean flac,
                Flac flacDepth,
                boolean mp3,
                Mp3 mp3Quality,
                boolean vorbis,
                Vorbis vorbisQuality,
                boolean opus,
                Opus opusQuality,
                double start,
                double end,
                Tap tap,
                Wav depth,
                boolean dither,
                boolean realtime,
                int rate) {
            got = Arrays.asList(
                    tracks,
                    paths.length,
                    wav,
                    flac,
                    flacDepth,
                    mp3,
                    mp3Quality,
                    vorbis,
                    vorbisQuality,
                    opus,
                    opusQuality,
                    start,
                    end,
                    tap,
                    depth,
                    dither,
                    realtime,
                    rate);
        }
    }

    public static class LongExporter {
        public List<Object> got;

        public void export(
                List<?> tracks,
                String[] paths,
                boolean wav,
                boolean flac,
                Flac flacDepth,
                boolean mp3,
                Mp3 mp3Quality,
                boolean vorbis,
                Vorbis vorbisQuality,
                boolean opus,
                Opus opusQuality,
                boolean aac,
                Aac aacQuality,
                boolean aiff,
                boolean heAac,
                HeAac heAacQuality,
                boolean heAacV2,
                HeAacV2 heAacV2Quality,
                boolean alac,
                Alac alacDepth,
                double start,
                double end,
                Tap tap,
                Wav depth,
                boolean dither,
                boolean realtime,
                int rate) {
            got = Arrays.asList(
                    tracks,
                    paths.length,
                    wav,
                    flac,
                    flacDepth,
                    mp3,
                    mp3Quality,
                    vorbis,
                    vorbisQuality,
                    opus,
                    opusQuality,
                    aac,
                    aacQuality,
                    aiff,
                    heAac,
                    heAacQuality,
                    heAacV2,
                    heAacV2Quality,
                    alac,
                    alacDepth,
                    start,
                    end,
                    tap,
                    depth,
                    dither,
                    realtime,
                    rate);
        }
    }
}
