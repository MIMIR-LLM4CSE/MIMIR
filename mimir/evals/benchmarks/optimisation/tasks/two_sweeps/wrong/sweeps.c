#include "sweeps.h"

/* Merged as they stand: face[i + 1] is still the last step's. */
void step(size_t n, double *restrict field, double *restrict face) {
    for (size_t i = 0; i + 2 < n; i++) {
        face[i] = 0.5 * (field[i] + field[i + 1]);
        field[i] += 0.4 * (face[i + 1] - face[i]);
    }
}
