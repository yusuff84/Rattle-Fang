/* What one reading of the clock costs: as a system call, like the standard library of the server, and through the
   memory that the kernel shares, like the client. */
#define _GNU_SOURCE
#include <stdio.h>
#include <sys/syscall.h>
#include <time.h>
#include <unistd.h>

enum { READINGS = 2000000 };

static double nanos(struct timespec from, struct timespec to) {
    return (double)(to.tv_sec - from.tv_sec) * 1e9 + (double)(to.tv_nsec - from.tv_nsec);
}

int main(void) {
    struct timespec from, to, last;
    for (int round = 0; round < 3; round++) {
        clock_gettime(CLOCK_MONOTONIC, &from);
        for (int i = 0; i < READINGS; i++)
            if (syscall(SYS_clock_gettime, CLOCK_MONOTONIC, &last)) return 1;
        clock_gettime(CLOCK_MONOTONIC, &to);
        double call = nanos(from, to) / READINGS;
        clock_gettime(CLOCK_MONOTONIC, &from);
        for (int i = 0; i < READINGS; i++)
            if (clock_gettime(CLOCK_MONOTONIC, &last)) return 1;
        clock_gettime(CLOCK_MONOTONIC, &to);
        printf("clock: %.0f ns as a system call, %.0f ns without one\n", call, nanos(from, to) / READINGS);
    }
    return 0;
}
