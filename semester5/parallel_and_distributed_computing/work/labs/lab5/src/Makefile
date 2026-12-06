CC = mpicc
CFLAGS = -O3 -std=c17 -Wall -Wextra -Wpedantic

../build/lab5: lab5.c
	mkdir -p ../build
	$(CC) $(CFLAGS) $< -o $@
