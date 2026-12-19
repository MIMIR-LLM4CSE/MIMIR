#ifndef ADI_H
#define ADI_H

/* One step of implicit diffusion on the n x n field u (row by row): a solve of
 * -r v[k-1] + (1 + 2r) v[k] - r v[k+1] = u[k] along every row, then along every column. */
void step(int n, double r, double *u);

#endif
