#include <stdlib.h>

#include "adi.h"

/* Every line shares its coefficients: they are computed once, and the solves along the
 * columns go through the field row by row, all the columns at a time. */
void step(int n, double r, double *u) {
    double *c = malloc(n * sizeof *c), *w = malloc(n * sizeof *w);
    double b = 1.0 + 2.0 * r;
    w[0] = 1.0 / b;
    c[0] = -r * w[0];
    for (int k = 1; k < n; k++) {
        w[k] = 1.0 / (b + r * c[k - 1]);
        c[k] = -r * w[k];
    }
    for (int i = 0; i < n; i++) {
        double *v = u + (size_t)i * n;
        v[0] *= w[0];
        for (int k = 1; k < n; k++) v[k] = (v[k] + r * v[k - 1]) * w[k];
        for (int k = n - 2; k >= 0; k--) v[k] -= c[k] * v[k + 1];
    }
    for (int j = 0; j < n; j++) u[j] *= w[0];
    for (int k = 1; k < n; k++) {
        double *v = u + (size_t)k * n, *above = v - n;
        for (int j = 0; j < n; j++) v[j] = (v[j] + r * above[j]) * w[k];
    }
    for (int k = n - 2; k >= 0; k--) {
        double *v = u + (size_t)k * n, *below = v + n;
        for (int j = 0; j < n; j++) v[j] -= c[k] * below[j];
    }
    free(c);
    free(w);
}
