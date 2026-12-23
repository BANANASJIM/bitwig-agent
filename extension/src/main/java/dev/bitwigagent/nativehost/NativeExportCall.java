package dev.bitwigagent.nativehost;

import dev.bitwigagent.render.RenderModule;
import java.lang.reflect.Method;
import java.util.ArrayList;
import java.util.Collections;
import java.util.List;
import java.util.Map;

/**
 * The call the export dialog makes, {@code render.exporter.export(tracks, basePaths, wav, flac, flacDepth, mp3, mp3Q,
 * vorbis, vorbisQ, opus, opusQ, start, end, tap, wavDepth, dither, realtime, sampleRate)}. 6.2 takes more formats after
 * opusQ: {@code aac, aacQ, aiff, heAac, heAacQ, heAacV2, heAacV2Q, alac, alacDepth} (6.2 Beta 3 static analysis). They
 * are always off here, with a valid quality as the dialog passes it for a format that is not ticked. The host's own
 * method decides which one applies, so a 6.2 table without the added quality keys fails the binding.
 */
final class NativeExportCall {
    private final NativeHost.Access a;
    private final Method call;
    private final List<Object> added = new ArrayList<>();
    private final Map<String, Object> wavDepths, flacDepths;
    private final Object mp3, vorbis, opus;

    NativeExportCall(NativeHost.Access a) throws ReflectiveOperationException {
        this.a = a;
        Class<?> wav = a.type("render.wavDepth"),
                flac = a.type("render.flacDepth"),
                mp3Type = a.type("render.mp3Quality"),
                vorbisType = a.type("render.vorbisQuality"),
                opusType = a.type("render.opusQuality"),
                flag = boolean.class;
        wavDepths = Map.of(
                "16", NativeHost.constant(wav, "INT16"),
                "24", NativeHost.constant(wav, "INT24"),
                "32", NativeHost.constant(wav, "FLOAT32"));
        flacDepths = Map.of("16", NativeHost.constant(flac, "BIT16"), "24", NativeHost.constant(flac, "BIT24"));
        mp3 = NativeHost.constant(mp3Type, "HIGH");
        vorbis = NativeHost.constant(vorbisType, "HIGH");
        opus = NativeHost.constant(opusType, "HIGH");
        List<Class<?>> formats =
                List.of(List.class, String[].class, flag, flag, flac, flag, mp3Type, flag, vorbisType, flag, opusType);
        List<Class<?>> rest = List.of(double.class, double.class, a.type("render.tap"), wav, flag, flag, int.class);
        Method bound;
        try {
            bound = bind(formats, List.of(), rest);
        } catch (NoSuchMethodException more) {
            Class<?> aac = a.type("render.aacQuality"),
                    heAac = a.type("render.heAacQuality"),
                    heAacV2 = a.type("render.heAacV2Quality"),
                    alac = a.type("render.alacDepth");
            bound = bind(formats, List.of(flag, aac, flag, flag, heAac, flag, heAacV2, flag, alac), rest);
            Collections.addAll(
                    added,
                    false,
                    NativeHost.constant(aac, "HIGH"),
                    false,
                    false,
                    NativeHost.constant(heAac, "HIGH"),
                    false,
                    NativeHost.constant(heAacV2, "HIGH"),
                    false,
                    NativeHost.constant(alac, "BIT24"));
        }
        call = bound;
    }

    private Method bind(List<Class<?>> formats, List<Class<?>> more, List<Class<?>> rest)
            throws ReflectiveOperationException {
        List<Class<?>> all = new ArrayList<>(formats);
        all.addAll(more);
        all.addAll(rest);
        return a.exactMethod("render.exporter.export", void.class, false, all.toArray(new Class<?>[0]));
    }

    void invoke(Object project, List<Object> channels, String[] basePaths, RenderModule.Export o, Object tap) {
        List<String> types = o.fileTypes;
        String depth = String.valueOf(o.bitDepth);
        List<Object> args = new ArrayList<>();
        Collections.addAll(
                args,
                channels,
                basePaths,
                types.contains("wav"),
                types.contains("flac"),
                flacDepths.getOrDefault(depth, flacDepths.get("24")),
                types.contains("mp3"),
                mp3,
                types.contains("ogg"),
                vorbis,
                types.contains("opus"),
                opus);
        args.addAll(added);
        // Without wav the intermediate WAV is rendered at this depth.
        Collections.addAll(args, o.start, o.end, tap, wavDepths.get(depth), o.dither, false, o.sampleRate);
        a.invoke(call, project, args.toArray());
    }
}
