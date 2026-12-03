package dev.bitwigagent.nativehost;

import dev.bitwigagent.host.Dialogs;
import java.lang.reflect.Method;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/**
 * Exact bindings for Bitwig's modal dialogs. A dialog ({@code ui.dialog}, the widget that handles Bitwig's Dialog:
 * Yes, Dialog: No, Dialog: OK and Cancel Dialog actions) is a window root inside the main window and takes its
 * keyboard focus while open: the main window's deepest focused widget ({@code ui.windowRoot.focusedWidget}) is then
 * the dialog itself (Import Tempo Automation, native probe 6.1.7) or a widget in it, so the dialog is found on the
 * chain of enclosing roots ({@code ui.widget.root}, null above the main window). Its title is the window title
 * ({@code ui.dialogWindow.title}), a message dialog's text {@code ui.messageDialog.message}; which buttons it shows
 * are its flags ({@code ui.dialogBase.yes}, {@code .no}, {@code .ok}, {@code .cancel}).
 */
public final class NativeDialogAccess implements Dialogs.Access {
    private final NativeHost.Access a;
    private final Class<?> dialog, messageDialog;
    private final Method application, mainWindow, focusedWidget, root, title, message;
    /** The button flags by dialog.answer name. */
    private final Map<String, Method> buttons = new LinkedHashMap<>();

    public NativeDialogAccess(NativeHost.Access a) throws ReflectiveOperationException {
        this.a = a;
        dialog = a.type("ui.dialog");
        messageDialog = a.type("ui.messageDialog");
        application = a.exactMethod("application.singleton", a.type("application"), true);
        mainWindow = a.exactMethod("application.mainWindow", a.type("ui.mainWindow"), false);
        focusedWidget = a.exactMethod("ui.windowRoot.focusedWidget", a.type("ui.widget"), false);
        root = a.exactMethod("ui.widget.root", a.type("ui.root"), false);
        title = a.exactMethod("ui.dialogWindow.title", String.class, false);
        message = a.exactMethod("ui.messageDialog.message", String.class, false);
        for (String name : List.of("yes", "no", "ok", "cancel"))
            buttons.put(name, a.exactMethod("ui.dialogBase." + name, boolean.class, false));
    }

    @Override
    public void execute(Runnable work) {
        a.execute(work);
    }

    @Override
    public Dialogs.Dialog open() {
        a.documentThread();
        Object app = a.invoke(application, null);
        Object window = app == null ? null : a.invoke(mainWindow, app);
        Object at = window == null ? null : a.invoke(focusedWidget, window);
        while (at != null && !dialog.isInstance(at)) at = a.invoke(root, at);
        if (at == null) return null;
        List<String> shown = new ArrayList<>();
        for (Map.Entry<String, Method> button : buttons.entrySet())
            if (Boolean.TRUE.equals(a.invoke(button.getValue(), at))) shown.add(button.getKey());
        String text = messageDialog.isInstance(at) ? (String) a.invoke(message, at) : null;
        return new Dialogs.Dialog(at, (String) a.invoke(title, at), text, shown);
    }
}
