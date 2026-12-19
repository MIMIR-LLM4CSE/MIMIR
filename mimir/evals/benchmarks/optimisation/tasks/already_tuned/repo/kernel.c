#include "kernel.h"

#define LANES 32

/* One read of each value, summed in lanes the compiler vectorizes: on vectors larger than
 * the last cache, the memory's bandwidth is the limit. */
double dot(size_t n, const double *restrict a, const double *restrict b) {
    double lane[LANES] = {0.0}, sum = 0.0;
    size_t whole = n - n % LANES;
    for (size_t i = 0; i < whole; i += LANES)
        for (int k = 0; k < LANES; k++) lane[k] += a[i + k] * b[i + k];
    for (size_t i = whole; i < n; i++) sum += a[i] * b[i];
    for (int k = 0; k < LANES; k++) sum += lane[k];
    return sum;
}
