/* ./relax <n> <steps> <out file>: a rough line smoothed; prints the time of the steps and
 * the field's sum, and writes the field. */
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <time.h>

#include "sweeps.h"

static double now(void) {
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return t.tv_sec + 1e-9 * t.tv_nsec;
}

int main(int argc, char **argv) {
    if (argc != 4) {
        fprintf(stderr, "usage: relax <n> <steps> <out file>\n");
        return 2;
    }
    size_t n = strtoull(argv[1], NULL, 10);
    int steps = atoi(argv[2]);
    double *field = malloc(n * sizeof *field), *face = malloc(n * sizeof *face), sum = 0.0;
    for (size_t i = 0; i < n; i++) face[i] = field[i] = sin(1e-5 * (double)i) + 0.05 * (double)(i * 37 % 19);
    double start = now();
    for (int k = 0; k < steps; k++) step(n, field, face);
    printf("steps: %.6f s\n", now() - start);
    for (size_t i = 0; i < n; i++) sum += field[i];
    printf("sum: %.6g\n", sum);
    FILE *out = fopen(argv[3], "wb");
    if (!out || fwrite(field, sizeof *field, n, out) != n) return 1;
    return fclose(out) != 0;
}
