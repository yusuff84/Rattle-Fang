/* Ask Linux for a short time slice and become another program: short <nanoseconds> <program> [arguments].
   Show the time slices of all threads of a process: short show <pid>.
   From Linux 6.12 on, the runtime of an ordinary thread is the length of its time slice, and new threads inherit it. */
#include <dirent.h>
#include <linux/types.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/syscall.h>
#include <unistd.h>

struct settings {
    __u32 size, policy;
    __u64 flags;
    __s32 nice;
    __u32 priority;
    __u64 runtime, deadline, period;
};

static int show(const char *pid) {
    char name[64];
    snprintf(name, sizeof name, "/proc/%s/task", pid);
    DIR *tasks = opendir(name);
    if (!tasks) { perror(name); return 1; }
    for (struct dirent *task; (task = readdir(tasks));) {
        if (task->d_name[0] == '.') continue;
        struct settings found = {0};
        if (syscall(SYS_sched_getattr, atoi(task->d_name), &found, sizeof found, 0)) { perror("sched_getattr"); return 1; }
        printf("%u %llu\n", found.policy, found.runtime);
    }
    closedir(tasks);
    return 0;
}

int main(int count, char **arguments) {
    if (count == 3 && !strcmp(arguments[1], "show")) return show(arguments[2]);
    if (count < 3) { fputs("short <nanoseconds> <program> [arguments]\n", stderr); return 2; }
    struct settings wanted = {.size = sizeof wanted, .runtime = strtoull(arguments[1], NULL, 10)};
    if (syscall(SYS_sched_setattr, 0, &wanted, 0)) { perror("sched_setattr"); return 1; }
    execv(arguments[2], arguments + 2);
    perror(arguments[2]);
    return 1;
}
