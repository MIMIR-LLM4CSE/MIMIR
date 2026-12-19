CC ?= cc
CFLAGS = -O3 -march=native -ffast-math -funroll-loops -g

dot: main.c kernel.c kernel.h
	$(CC) $(CFLAGS) -o $@ main.c kernel.c -lm
