package dev.bitwigagent.core;

import static org.junit.jupiter.api.Assertions.*;

import org.junit.jupiter.api.Test;

class StepGridTest {
    @Test
    void anIntegerRangeHasOnePositionPerIntegerFromZeroToOne() {
        StepGrid grid = StepGrid.evenly(1, 16);
        assertEquals(4 / 15.0, grid.nearest(4 / 15.0), 1e-12);
        assertEquals(1, grid.nearest(2));
        assertEquals(0, grid.nearest(-1));
    }

    @Test
    void aMidpointGoesToTheLowerStepWhateverTheFloatNoise() {
        assertEquals(1 / 3.0, StepGrid.evenly(0, 3).nearest(.5), 0);
        assertEquals(1 / 15.0, StepGrid.evenly(1, 16).nearest(.1), 0);
        assertEquals(2 / 3.0, StepGrid.evenly(0, 3).nearest(.5 + 1e-6), 0);
        assertEquals(1 / 3.0, StepGrid.evenly(0, 3).nearest(.5 - 1e-6), 0);
        assertEquals(2 / 15.0, StepGrid.evenly(1, 16).nearest(.1 + 1e-6), 0);
        assertEquals(1 / 15.0, StepGrid.evenly(1, 16).nearest(.1 - 1e-6), 0);
    }

    @Test
    void aSpanBeyondIntRangeNeedsNoArrayAndASingleIntegerIsPositionZero() {
        StepGrid wide = StepGrid.evenly(Integer.MIN_VALUE, Integer.MAX_VALUE);
        assertEquals(.5, wide.nearest(.5), 1e-9);
        assertEquals(0, StepGrid.evenly(7, 7).nearest(.9));
        assertThrows(RpcException.class, () -> StepGrid.evenly(3, 2));
    }

    @Test
    void listedPositionsSplitAtTheirMidpointsAndATieGoesLower() {
        StepGrid grid = StepGrid.of(new double[] {0, .25, .5, 1});
        assertEquals(.25, grid.nearest(.27));
        assertEquals(1, grid.nearest(.9));
        assertEquals(0, grid.nearest(-.1));
        assertEquals(.25, grid.nearest(.375));
        assertEquals(.5, grid.nearest(.375 + 1e-6));
        assertEquals(.5, grid.nearest(.75));
        assertEquals(1, grid.nearest(.75 + 1e-6));
        assertThrows(RpcException.class, () -> StepGrid.of(new double[0]));
    }
}
