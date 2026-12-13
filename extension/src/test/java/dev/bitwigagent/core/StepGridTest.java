package dev.bitwigagent.core;

import static org.junit.jupiter.api.Assertions.*;

import org.junit.jupiter.api.Test;

class StepGridTest {
    @Test
    void anIntegerRangeHasOnePositionPerIntegerFromZeroToOne() {
        double[] grid = StepGrid.evenly(1, 16);
        assertEquals(16, grid.length);
        assertEquals(0, grid[0]);
        assertEquals(4 / 15.0, grid[4], 1e-12);
        assertEquals(1, grid[15]);
        assertNull(StepGrid.evenly(3, 3));
    }

    @Test
    void aValueMovesToTheNearestPositionAndATieToTheLowerOne() {
        double[] grid = {0, .25, .5, 1};
        assertEquals(.25, StepGrid.nearest(grid, .27));
        assertEquals(1, StepGrid.nearest(grid, .9));
        assertEquals(0, StepGrid.nearest(grid, -.1));
        assertEquals(.25, StepGrid.nearest(grid, .375));
        assertEquals(.5, StepGrid.nearest(grid, .5));
    }
}
