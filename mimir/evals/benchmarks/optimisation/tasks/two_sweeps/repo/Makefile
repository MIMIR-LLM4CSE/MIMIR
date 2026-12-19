CC ?= cc
CFLAGS = -O3 -march=native -g

relax: main.c sweeps.c sweeps.h
	$(CC) $(CFLAGS) -o $@ main.c sweeps.c -lm
