package dev.bitwigagent.nativehost;

import com.google.gson.JsonObject;
import dev.bitwigagent.project.MidiExportModule;
import java.io.File;
import java.lang.reflect.Method;
import java.nio.file.Path;

/**
 * app.exportMidi(window, File, Runnable) is what the Export MIDI dialog's fileDialogClosed callback calls with the
 * chosen file. It starts Bitwig's export job: the arranger is read into a javax.sound.midi Sequence on the document
 * thread, written by MidiSystem.write(sequence, 1, file) on a worker, and the Runnable runs on the document thread when
 * the job ends; on failure Bitwig first shows its error dialog and writes nothing (6.1.7 native probe P-D).
 */
public final class NativeMidiExportAccess implements MidiExportModule.Access {
    private final NativeHost.Access a;
    private final NativeProjectWindow windows;
    private final Method export;

    /** The exact bindings, or native_unavailable when a descriptor does not match the loaded host. */
    NativeMidiExportAccess(NativeHost.Access a) throws ReflectiveOperationException {
        this.a = a;
        windows = new NativeProjectWindow(a);
        export = a.exactMethod("app.exportMidi", void.class, false, a.type("ui.window"), File.class, Runnable.class);
    }

    @Override
    public void execute(Runnable work) {
        a.execute(work);
    }

    @Override
    public void provenance(JsonObject out) {
        a.provenance(out);
    }

    @Override
    public void export(Object projectProxy, Path file, Runnable beforeDispatch, Runnable done) {
        a.documentThread();
        NativeProjectWindow.Target project = windows.resolve(projectProxy);
        beforeDispatch.run();
        a.invoke(export, project.app, project.window, file.toFile(), done);
    }
}
