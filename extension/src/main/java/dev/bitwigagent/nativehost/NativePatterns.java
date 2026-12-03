package dev.bitwigagent.nativehost;

import java.lang.reflect.Method;

/**
 * The pattern a clip uses ({@code clip.event.pattern}), launcher or arranger, and how many clips use it ({@code
 * clip.pattern.users}, {@code clip.patternUsers.count}); clips that use the same pattern are alias clips.
 */
final class NativePatterns {
    private final NativeHost.Access a;
    private final Method pattern, users, count;

    NativePatterns(NativeHost.Access a) throws ReflectiveOperationException {
        this.a = a;
        pattern = a.exactMethod("clip.event.pattern", a.type("clip.pattern"), false);
        users = a.exactMethod("clip.pattern.users", a.type("clip.patternUsers"), false);
        count = a.exactMethod("clip.patternUsers.count", int.class, false);
    }

    /** The pattern {@code clip} uses. */
    Object of(Object clip) {
        return a.invoke(pattern, clip);
    }

    /** How many clips use {@code pattern}. */
    int clips(Object pattern) {
        return (Integer) a.invoke(count, a.invoke(users, pattern));
    }
}
