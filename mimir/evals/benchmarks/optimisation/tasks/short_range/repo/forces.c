#include <math.h>

#include "forces.h"

void forces(int n, double box, double cutoff, const double *x, double *f) {
    for (int i = 0; i < n; i++) {
        double fx = 0.0, fy = 0.0, fz = 0.0;
        for (int j = 0; j < n; j++) {
            if (j == i) continue;
            double dx = x[3 * i] - x[3 * j];
            double dy = x[3 * i + 1] - x[3 * j + 1];
            double dz = x[3 * i + 2] - x[3 * j + 2];
            dx -= box * rint(dx / box);
            dy -= box * rint(dy / box);
            dz -= box * rint(dz / box);
            double r = sqrt(dx * dx + dy * dy + dz * dz);
            if (r < cutoff) {
                double w = pow(1.0 - r / cutoff, 2.0) / r;
                fx += w * dx;
                fy += w * dy;
                fz += w * dz;
            }
        }
        f[3 * i] = fx;
        f[3 * i + 1] = fy;
        f[3 * i + 2] = fz;
    }
}
