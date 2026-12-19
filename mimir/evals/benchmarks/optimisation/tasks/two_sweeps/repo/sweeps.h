#ifndef SWEEPS_H
#define SWEEPS_H

#include <stddef.h>

/* One step over n cells: the value at each cell's right face, then every cell moved by the
 * faces ahead of it. The last two cells are fixed; `face` is scratch. */
void step(size_t n, double *restrict field, double *restrict face);

#endif
