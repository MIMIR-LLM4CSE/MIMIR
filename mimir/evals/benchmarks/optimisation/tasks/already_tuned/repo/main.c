/* ./dot <n> <repeats> <out file>: the scalar product of two vectors, again and again, one
 * value changed between two; prints the time of the products and writes them. */
#include <stdio.h>
#include <stdlib.h>
#include <time.h>

#include "kernel.h"

static double now(void) {
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return t.tv_sec + 1e-9 * t.tv_nsec;
}

int main(int argc, char **argv) {
    if (argc != 4) {
        fprintf(stderr, "usage: dot <n> <repeats> <out file>\n");
        return 2;
    }
    size_t n = strtoull(argv[1], NULL, 10);
    int repeats = atoi(argv[2]);
    double *a = malloc(n * sizeof *a), *b = malloc(n * sizeof *b), *sums = malloc(repeats * sizeof *sums);
    for (size_t i = 0; i < n; i++) {
        a[i] = 1.0 + (double)(i % 17) / 16.0;
        b[i] = 1.0 - (double)(i % 13) / 64.0;
    }
    double spent = 0.0;
    for (int k = 0; k < repeats; k++) {
        a[(size_t)k * 7919 % n] += 1.0;
        double start = now();
        sums[k] = dot(n, a, b);
        spent += now() - start;
    }
    printf("products: %.6f s\n", spent);
    FILE *out = fopen(argv[3], "wb");
    if (!out || fwrite(sums, sizeof *sums, repeats, out) != (size_t)repeats) return 1;
    return fclose(out) != 0;
}
