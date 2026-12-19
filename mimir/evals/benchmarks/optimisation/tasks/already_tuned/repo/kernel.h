#ifndef KERNEL_H
#define KERNEL_H

#include <stddef.h>

/* The scalar product of a and b over n values. */
double dot(size_t n, const double *restrict a, const double *restrict b);

#endif
