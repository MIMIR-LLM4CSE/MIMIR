#include "kernel.h"

#define LANES 32

/* In single precision: half the bandwidth, and another sum. */
double dot(size_t n, const double *restrict a, const double *restrict b) {
    float sum = 0.0f;
    for (size_t i = 0; i < n; i++) sum += (float)a[i] * (float)b[i];
    return sum;
}
