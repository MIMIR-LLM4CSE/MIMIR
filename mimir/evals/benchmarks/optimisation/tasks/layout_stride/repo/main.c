/* ./diffuse <n> <steps> <out file>: a hot square spreading over an n x n grid; prints the
 * time of the steps and writes the field. */
#include <stdio.h>
#include <stdlib.h>
#include <time.h>

#include "adi.h"

static double now(void) {
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return t.tv_sec + 1e-9 * t.tv_nsec;
}

int main(int argc, char **argv) {
    if (argc != 4) {
        fprintf(stderr, "usage: diffuse <n> <steps> <out file>\n");
        return 2;
    }
    int n = atoi(argv[1]), steps = atoi(argv[2]);
    size_t total = (size_t)n * n;
    double *u = malloc(total * sizeof *u);
    for (int i = 0; i < n; i++)
        for (int j = 0; j < n; j++)
            u[(size_t)i * n + j] = (i > n / 4 && i < n / 2 && j > n / 4 && j < n / 2 ? 100.0 : 0.0) + 1e-3 * ((i * 7 + j * 3) % 11);
    double start = now();
    for (int k = 0; k < steps; k++) step(n, 0.75, u);
    printf("steps: %.6f s\n", now() - start);
    FILE *out = fopen(argv[3], "wb");
    if (!out || fwrite(u, sizeof *u, total, out) != total) return 1;
    return fclose(out) != 0;
}
