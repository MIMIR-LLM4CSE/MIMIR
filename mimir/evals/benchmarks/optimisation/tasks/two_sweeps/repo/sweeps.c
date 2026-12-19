#include "sweeps.h"

void step(size_t n, double *restrict field, double *restrict face) {
    for (size_t i = 0; i + 1 < n; i++) face[i] = 0.5 * (field[i] + field[i + 1]);
    for (size_t i = 0; i + 2 < n; i++) field[i] += 0.4 * (face[i + 1] - face[i]);
}
