CC ?= cc
CFLAGS = -O2 -g

md: main.c forces.c forces.h
	$(CC) $(CFLAGS) -o $@ main.c forces.c -lm
