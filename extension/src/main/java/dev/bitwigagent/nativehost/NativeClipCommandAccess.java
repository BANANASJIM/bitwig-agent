package dev.bitwigagent.nativehost;

import dev.bitwigagent.launcher.ClipCommands;
import java.lang.reflect.Method;
import java.util.List;
import java.util.function.BiPredicate;
import java.util.function.Predicate;
import java.util.function.UnaryOperator;

/**
 * Exact bindings for Bitwig's clip commands (H1 route A): the kind of a launcher clip, and the main window's keyboard
 * focus: read, moved to the Clip Launcher, and moved back.
 *
 * <p>An Action runs on the selection of the panel holding keyboard focus: {@code ActionImpl.doInvoke} starts from the
 * main window's deepest focused widget ({@code ui.windowRoot.focusedWidget}) and walks its parents to a handler. The
 * Clip Launcher is a sub-widget of the Arrange panel ({@code ui.mainView.panel} of the arranger panel kind, then
 * {@code ui.arrangerPanel.widget} and {@code ui.arrangerWidget.launcher}); {@code ui.widget.requestFocus} moves focus
 * to it synchronously without changing selection, showing a panel or adding an Undo step (H1 probe, 6.1.7, 20/20). It
 * is silently ineffective while the widget is not shown, so focus is read back afterwards: the launcher's own focus
 * state ({@code ui.focusable.focusState}, an enum whose constant names are kept) and the deepest focused widget, which
 * a modal dialog keeps. The arranger timeline is reached the same way ({@code ui.arrangerWidget.timeline}, then {@code
 * ui.timelinePanel.timeline}); whether Bitwig's clip commands run on the arranger clip selection under that focus is
 * proven only natively.
 */
public final class NativeClipCommandAccess implements ClipCommands.Access {
    private static final String FOCUSED = "FOCUSED";
    private final NativeHost.Access a;
    private final NativeLauncherClip launcher;
    private final Class<?> instrumentClip, audioClip, arrangerPanel, arrangerKind;
    private final Method application, mainWindow, view, panel, arrangerWidget, launcherWidget;
    /** The arranger timeline's widget links, bound on first use so launcher commands never depend on them. */
    private final LazyBinding<Method[]> timeline =
            new LazyBinding<>("Exact arranger timeline focus bindings unavailable: ");
    /** The project's top-level tracks, bound on first use so commands that make no track never depend on them. */
    private final LazyBinding<NativeTrackList> tracks =
            new LazyBinding<>("Exact top-level track list bindings unavailable: ");

    private final Method requestFocus, focusState, focusedWidget, isInside;

    public NativeClipCommandAccess(NativeHost.Access a) throws ReflectiveOperationException {
        this.a = a;
        launcher = new NativeLauncherClip(a);
        instrumentClip = a.type("clip.instrument");
        audioClip = a.type("clip.audio");
        arrangerPanel = a.type("ui.arrangerPanel");
        arrangerKind = a.type("ui.arrangerPanelKind");
        Class<?> widget = a.type("ui.widget");
        application = a.exactMethod("application.singleton", a.type("application"), true);
        mainWindow = a.exactMethod("application.mainWindow", a.type("ui.mainWindow"), false);
        view = a.exactMethod("ui.mainWindow.view", a.type("ui.mainView"), false);
        panel = a.exactMethod("ui.mainView.panel", a.type("ui.panel"), false, Class.class);
        arrangerWidget = a.exactMethod("ui.arrangerPanel.widget", a.type("ui.arrangerWidget"), false);
        launcherWidget = a.exactMethod("ui.arrangerWidget.launcher", a.type("ui.launcherWidget"), false);
        requestFocus = a.exactMethod("ui.widget.requestFocus", void.class, false);
        focusState = a.exactMethod("ui.focusable.focusState", a.type("ui.focusState"), false);
        focusedWidget = a.exactMethod("ui.windowRoot.focusedWidget", widget, false);
        isInside = a.exactMethod("ui.widget.isInside", boolean.class, false, widget);
    }

    @Override
    public void execute(Runnable work) {
        a.execute(work);
    }

    @Override
    public ClipCommands.Kind kind(Object slot, String trackId, String expectedName, Runnable check) {
        Object clip = launcher.clip(slot, trackId, expectedName, check).clip;
        return instrumentClip.isInstance(clip)
                ? ClipCommands.Kind.NOTES
                : audioClip.isInstance(clip) ? ClipCommands.Kind.AUDIO : null;
    }

    @Override
    public List<String> tracks(Object slot, String trackId, String expectedName, Runnable check) {
        return trackList().ids(launcher.clip(slot, trackId, expectedName, check).project);
    }

    /** The top-level track list, bound on first use. */
    NativeTrackList trackList() {
        return tracks.get(() -> new NativeTrackList(a, launcher.resolver));
    }

    @Override
    public Object focused(Runnable check) {
        a.documentThread();
        check.run();
        return follow(window(), w -> a.invoke(focusedWidget, w));
    }

    @Override
    public boolean focusLauncher(Runnable check) {
        return focusInArranger(check, w -> a.invoke(launcherWidget, w));
    }

    /**
     * The arranger timeline is the timeline panel's own timeline widget: the panel's focus request forwards to it, so
     * focus is requested on it and read back on it.
     */
    @Override
    public boolean focusArranger(Runnable check) {
        Method[] links = timeline();
        return focusInArranger(check, w -> a.invoke(links[0], w), p -> a.invoke(links[1], p));
    }

    /** The timeline widget links, bound on first use. */
    Method[] timeline() {
        return timeline.get(() -> new Method[] {
            a.exactMethod("ui.arrangerWidget.timeline", a.type("ui.timelinePanel"), false),
            a.exactMethod("ui.timelinePanel.timeline", a.type("ui.timeline"), false)
        });
    }

    /** Focuses the Arrange panel's sub-widget the links reach from its arranger widget, and reads it back. */
    @SafeVarargs
    private boolean focusInArranger(Runnable check, UnaryOperator<Object>... links) {
        a.documentThread();
        check.run();
        Object window = window();
        // Every link can be null: no Arrange panel in the layout, or (6.1.4) a sub-widget field not bound yet.
        Object widget = follow(
                follow(
                        window,
                        w -> a.invoke(view, w),
                        v -> a.invoke(panel, v, arrangerKind),
                        p -> arrangerPanel.isInstance(p) ? a.invoke(arrangerWidget, p) : null),
                links);
        return focusIfPresent(widget, w -> focus(w, window));
    }

    @Override
    public boolean refocus(Object widget, Runnable check) {
        a.documentThread();
        check.run();
        return focusIfPresent(widget, w -> focus(w, window()));
    }

    private Object window() {
        return follow(a.invoke(application, null), app -> a.invoke(mainWindow, app));
    }

    /** Requests focus for {@code widget} and reads it back. */
    private boolean focus(Object widget, Object window) {
        a.invoke(requestFocus, widget);
        Object focused = follow(window, w -> a.invoke(focusedWidget, w));
        return holds(
                widget, a.invoke(focusState, widget), focused, (f, w) -> Boolean.TRUE.equals(a.invoke(isInside, f, w)));
    }

    /** Whether {@code focus} moved focus to {@code widget}; false without asking it when there is no widget. */
    static boolean focusIfPresent(Object widget, Predicate<Object> focus) {
        return widget != null && focus.test(widget);
    }

    /** {@code start} through each link in turn; null as soon as a link gives null, without calling the rest. */
    @SafeVarargs
    static Object follow(Object start, UnaryOperator<Object>... links) {
        Object at = start;
        for (UnaryOperator<Object> link : links) {
            if (at == null) return null;
            at = link.apply(at);
        }
        return at;
    }

    /**
     * Whether {@code widget} holds keyboard focus: its own focus state (an enum whose constant names are kept) is
     * FOCUSED and the window's deepest focused widget is it or inside it.
     */
    static boolean holds(Object widget, Object state, Object focused, BiPredicate<Object, Object> inside) {
        return state instanceof Enum
                && FOCUSED.equals(((Enum<?>) state).name())
                && (focused == widget || focused != null && inside.test(focused, widget));
    }
}
