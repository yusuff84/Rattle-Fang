// The cost of a clock reading through the vDSO, through a system call, and of an empty system call.
#define _GNU_SOURCE
#include <stdio.h>
#include <sys/syscall.h>
#include <time.h>
#include <unistd.h>

static double nanos(struct timespec a, struct timespec b) { return (double)(b.tv_sec - a.tv_sec) * 1e9 + (double)(b.tv_nsec - a.tv_nsec); }

int main(void) {
    enum { N = 2000000 };
    struct timespec t, a, b, c, d;
    for (int round = 0; round < 3; round++) {
        clock_gettime(CLOCK_MONOTONIC, &a);
        for (int i = 0; i < N; i++) clock_gettime(CLOCK_MONOTONIC, &t);
        clock_gettime(CLOCK_MONOTONIC, &b);
        for (int i = 0; i < N; i++) syscall(SYS_clock_gettime, CLOCK_MONOTONIC, &t);
        clock_gettime(CLOCK_MONOTONIC, &c);
        for (int i = 0; i < N; i++) syscall(SYS_getppid);
        clock_gettime(CLOCK_MONOTONIC, &d);
        printf("vdso %.1f ns, system call %.1f ns, empty system call %.1f ns\n", nanos(a, b) / N, nanos(b, c) / N, nanos(c, d) / N);
    }
    return 0;
}
