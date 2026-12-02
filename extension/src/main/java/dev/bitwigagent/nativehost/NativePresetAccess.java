package dev.bitwigagent.nativehost;

import com.google.gson.JsonObject;
import dev.bitwigagent.device.PresetSaveModule;
import java.io.File;
import java.lang.reflect.Method;
import java.nio.file.Path;
import java.util.EnumMap;

/**
 * What Bitwig's Save Preset dialog does on OK (6.1.7 native probe P-E): the device's public preset document (6.1.7
 * {@code sgH.qbl()}, a copy of the device's state, for Grid, built-in and plug-in devices alike), the five setters of
 * its metadata, then {@code save(File, external, packaged)}, which starts an async job that creates missing folders,
 * writes the file (overwriting) and then disposes the document ({@code a3u.run}, in a finally block); the flags embed
 * external and packaged samples, and the dialog's defaults are true and false. The dialog also renames the source device's own preset information in an undo
 * step; that is not done here, so the project does not change.
 */
final class NativePresetAccess implements PresetSaveModule.Access {
    private final NativeHost.Access a;
    private final NativeProjectWindow windows;
    private final Method document, metadata, save, disposed, creator, defaultCreator;
    private final EnumMap<PresetSaveModule.Field, Method> setters = new EnumMap<>(PresetSaveModule.Field.class);

    /** The exact bindings, or native_unavailable when a descriptor does not match the loaded host. */
    NativePresetAccess(NativeHost.Access a) throws ReflectiveOperationException {
        this.a = a;
        windows = new NativeProjectWindow(a);
        Class<?> documentType = a.type("preset.document"), metadataType = a.type("preset.metadata");
        document = a.exactMethod("device.presetDocument", documentType, false);
        metadata = a.exactMethod("preset.document.metadata", metadataType, false);
        save = a.exactMethod("preset.document.save", void.class, false, File.class, boolean.class, boolean.class);
        disposed = a.exactMethod("preset.document.disposed", boolean.class, false);
        creator = a.exactMethod("preset.metadata.creator", String.class, false);
        defaultCreator = a.exactMethod("app.presetCreator", String.class, false);
        setters.put(PresetSaveModule.Field.NAME, setter("preset.metadata.setName"));
        setters.put(PresetSaveModule.Field.CREATOR, setter("preset.metadata.setCreator"));
        setters.put(PresetSaveModule.Field.CATEGORY, setter("preset.metadata.setCategory"));
        setters.put(PresetSaveModule.Field.TAGS, setter("preset.metadata.setTags"));
        setters.put(PresetSaveModule.Field.COMMENT, setter("preset.metadata.setComment"));
    }

    private Method setter(String key) throws ReflectiveOperationException {
        return a.exactMethod(key, void.class, false, String.class);
    }

    @Override
    public void execute(Runnable work) {
        a.execute(work);
    }

    @Override
    public Object document(Object device) {
        a.documentThread();
        return a.invoke(document, device);
    }

    @Override
    public String creator(Object document) {
        return (String) a.invoke(creator, a.invoke(metadata, document));
    }

    @Override
    public String defaultCreator() {
        return (String) a.invoke(defaultCreator, windows.app());
    }

    @Override
    public void set(Object document, PresetSaveModule.Field field, String value) {
        a.invoke(setters.get(field), a.invoke(metadata, document), value);
    }

    @Override
    public void save(Object document, Path file) {
        a.invoke(save, document, file.toFile(), true, false);
    }

    @Override
    public boolean ended(Object document) {
        a.documentThread();
        return (Boolean) a.invoke(disposed, document);
    }

    @Override
    public void provenance(JsonObject out) {
        a.provenance(out);
    }
}
