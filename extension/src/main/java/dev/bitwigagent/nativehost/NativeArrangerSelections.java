package dev.bitwigagent.nativehost;

import java.lang.reflect.Method;
import java.util.Collection;
import java.util.List;

/**
 * The bindings of the arranger editor's model selections (S2): the project's selection state ({@code
 * project.state.selections}) and its arranger editor ({@code selection.document.arranger}), whose {@code
 * selection.panel.objects} is the clip selection and {@code selection.panel.time} the time selection; their items
 * ({@code selection.base.items}), their setter ({@code selection.editable.set}) and the time range ({@code
 * selection.timeBase.setRange}, {@code from}, {@code to}).
 */
final class NativeArrangerSelections {
    final Method selections, arranger, objects, time, items, set, setRange, from, to;

    NativeArrangerSelections(NativeHost.Access a) throws ReflectiveOperationException {
        selections = a.exactMethod("project.state.selections", a.type("selection.document"), false);
        arranger = a.exactMethod("selection.document.arranger", a.type("selection.arranger"), false);
        objects = a.exactMethod("selection.panel.objects", a.type("selection.arrangerObjects"), false);
        time = a.exactMethod("selection.panel.time", a.type("selection.time"), false);
        items = a.exactMethod("selection.base.items", List.class, false);
        set = a.exactMethod("selection.editable.set", void.class, false, Collection.class);
        setRange = a.exactMethod("selection.timeBase.setRange", void.class, false, double.class, double.class);
        from = a.exactMethod("selection.timeBase.from", double.class, false);
        to = a.exactMethod("selection.timeBase.to", double.class, false);
    }
}
