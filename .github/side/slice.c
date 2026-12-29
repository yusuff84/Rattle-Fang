/* Run a program with another time slice for its threads. The kernel passes the slice on to every thread that the program starts.
 * Arguments: nanoseconds, program, its arguments. */
#define _GNU_SOURCE
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/syscall.h>
#include <unistd.h>

struct attributes { uint32_t size, policy; uint64_t flags; int32_t nice; uint32_t priority; uint64_t runtime, deadline, period; };

int main(int count, char **arguments) {
    struct attributes wanted = {.size = sizeof wanted}, got;
    if (count < 3) return 2;
    wanted.runtime = strtoull(arguments[1], NULL, 10);
    memset(&got, 0, sizeof got);
    if (syscall(SYS_sched_setattr, 0, &wanted, 0)) { perror("sched_setattr"); return 1; }
    if (syscall(SYS_sched_getattr, 0, &got, sizeof got, 0)) { perror("sched_getattr"); return 1; }
    if (got.runtime != wanted.runtime) { fprintf(stderr, "the kernel keeps a slice of %llu ns\n", (unsigned long long)got.runtime); return 1; }
    execv(arguments[2], arguments + 2);
    perror(arguments[2]);
    return 1;
}
