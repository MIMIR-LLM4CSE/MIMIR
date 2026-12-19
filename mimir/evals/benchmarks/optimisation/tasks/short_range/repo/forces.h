#ifndef FORCES_H
#define FORCES_H

/* Forces between n particles of a periodic box of side `box`, from a soft repulsion that is
 * zero past `cutoff`: x and f hold x, y, z per particle. */
void forces(int n, double box, double cutoff, const double *x, double *f);

#endif
