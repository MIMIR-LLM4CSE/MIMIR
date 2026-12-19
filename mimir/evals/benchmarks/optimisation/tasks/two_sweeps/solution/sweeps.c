#include "sweeps.h"

/* One pass: a cell moves by the two cells ahead of it, read before they are written. */
void step(size_t n, double *restrict field, double *restrict face) {
    (void)face;
    for (size_t i = 0; i + 2 < n; i++)
        field[i] += 0.4 * (0.5 * (field[i + 1] + field[i + 2]) - 0.5 * (field[i] + field[i + 1]));
}
