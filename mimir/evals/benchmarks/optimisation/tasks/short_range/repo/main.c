/* ./md <particles> <steps> <out file>: particles pushed apart in a periodic box at a fixed
 * density; prints the time spent in the forces and writes the last ones. */
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <time.h>

#include "forces.h"

static double now(void) {
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return t.tv_sec + 1e-9 * t.tv_nsec;
}

int main(int argc, char **argv) {
    if (argc != 4) {
        fprintf(stderr, "usage: md <particles> <steps> <out file>\n");
        return 2;
    }
    int n = atoi(argv[1]), steps = atoi(argv[2]);
    double box = cbrt(n / 0.8), cutoff = 1.6, spent = 0.0;
    double *x = malloc(3 * n * sizeof *x), *f = malloc(3 * n * sizeof *f);
    unsigned long long s = 88172645463325252ULL;
    for (int i = 0; i < 3 * n; i++) {
        s ^= s << 13;
        s ^= s >> 7;
        s ^= s << 17;
        x[i] = box * (double)(s >> 11) / 9007199254740992.0;
    }
    for (int k = 0; k < steps; k++) {
        double start = now();
        forces(n, box, cutoff, x, f);
        spent += now() - start;
        if (k + 1 < steps)
            for (int i = 0; i < 3 * n; i++) x[i] += 0.01 * f[i];   /* may leave the box */
    }
    printf("forces: %.6f s\n", spent);
    FILE *out = fopen(argv[3], "wb");
    if (!out || fwrite(f, sizeof *f, 3 * n, out) != (size_t)(3 * n)) return 1;
    return fclose(out) != 0;
}
