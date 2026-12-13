package dev.bitwigagent.core;

/** Bounded host windows and value resolution, read once from the protocol bundle. */
public final class HostLimits {
    public static final MethodSpecs.Limits LIMITS = MethodSpecs.load().limits();
    public static final int TRACKS = LIMITS.trackWindow, SCENES = LIMITS.sceneWindow;
    public static final int DEVICES = LIMITS.deviceWindow, SENDS = LIMITS.sendWindow;
    public static final int MARKERS = LIMITS.markerWindow, GRID_MODULES = LIMITS.gridModules;
    public static final int LANE_POINTS = LIMITS.lanePoints;
    public static final int STRING_UNITS = LIMITS.maxStringUnits, MAX_SLICES = LIMITS.maxSlices;
    public static final double MODULATOR_STEP_LIMIT = LIMITS.modulatorStepLimit;
    public static final int RESPONSE_CHARS = LIMITS.maxMessageBytes - (1 << 16);
    public static final int RESOLUTION = LIMITS.parameterResolution;
    public static final double TOLERANCE = LIMITS.normalizedTolerance;

    private HostLimits() {}
}
