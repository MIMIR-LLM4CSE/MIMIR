#include <stdlib.h>

#include "adi.h"

/* The Thomas algorithm on one line of n values `stride` apart. */
static void solve_line(int n, double r, double *u, int stride) {
    double *c = malloc(n * sizeof *c);
    double b = 1.0 + 2.0 * r;
    c[0] = -r / b;
    u[0] = u[0] / b;
    for (int k = 1; k < n; k++) {
        double m = b + r * c[k - 1];
        c[k] = -r / m;
        u[k * stride] = (u[k * stride] + r * u[(k - 1) * stride]) / m;
    }
    for (int k = n - 2; k >= 0; k--) u[k * stride] -= c[k] * u[(k + 1) * stride];
    free(c);
}

void step(int n, double r, double *u) {
    for (int i = 0; i < n; i++) solve_line(n, r, u + (size_t)i * n, 1);
    for (int j = 0; j < n; j++) solve_line(n, r, u + j, n);
}
