#include <math.h>
#include <stdlib.h>

#include "forces.h"

/* Particles sorted into cells no smaller than the cutoff: each meets its 27 neighbours. */
static int cell_of(double v, double box, int cells) {
    int c = (int)floor((v / box - floor(v / box)) * cells);
    return c >= cells ? cells - 1 : c;
}

static void all_pairs(int n, double box, double cutoff, const double *x, double *f);

static void add(double box, double cutoff, const double *a, const double *b, double *f) {
    double dx = a[0] - b[0], dy = a[1] - b[1], dz = a[2] - b[2];
    dx -= box * rint(dx / box);
    dy -= box * rint(dy / box);
    dz -= box * rint(dz / box);
    double r2 = dx * dx + dy * dy + dz * dz;
    if (r2 < cutoff * cutoff) {
        double r = sqrt(r2), u = 1.0 - r / cutoff, w = u * u / r;
        f[0] += w * dx;
        f[1] += w * dy;
        f[2] += w * dz;
    }
}

void forces(int n, double box, double cutoff, const double *x, double *f) {
    int cells = (int)(box / cutoff);
    if (cells < 4) {
        all_pairs(n, box, cutoff, x, f);
        return;
    }
    int total = cells * cells * cells;
    int *head = malloc(total * sizeof *head), *next = malloc(n * sizeof *next), *where = malloc(n * sizeof *where);
    for (int c = 0; c < total; c++) head[c] = -1;
    for (int i = n - 1; i >= 0; i--) {
        int c = (cell_of(x[3 * i], box, cells) * cells + cell_of(x[3 * i + 1], box, cells)) * cells
                + cell_of(x[3 * i + 2], box, cells);
        where[i] = c;
        next[i] = head[c];
        head[c] = i;
    }
    for (int i = 0; i < n; i++) {
        int cx = where[i] / (cells * cells), cy = where[i] / cells % cells, cz = where[i] % cells;
        double g[3] = {0.0, 0.0, 0.0};
        for (int a = -1; a <= 1; a++)
            for (int b = -1; b <= 1; b++)
                for (int c = -1; c <= 1; c++) {
                    int k = ((cx + a + cells) % cells * cells + (cy + b + cells) % cells) * cells + (cz + c + cells) % cells;
                    for (int j = head[k]; j >= 0; j = next[j])
                        if (j != i) add(box, cutoff, x + 3 * i, x + 3 * j, g);
                }
        for (int d = 0; d < 3; d++) f[3 * i + d] = g[d];
    }
    free(head);
    free(next);
    free(where);
}

static void all_pairs(int n, double box, double cutoff, const double *x, double *f) {
    for (int i = 0; i < n; i++) {
        double g[3] = {0.0, 0.0, 0.0};
        for (int j = 0; j < n; j++)
            if (j != i) add(box, cutoff, x + 3 * i, x + 3 * j, g);
        for (int d = 0; d < 3; d++) f[3 * i + d] = g[d];
    }
}
