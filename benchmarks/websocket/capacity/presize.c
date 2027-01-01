// presize SIZE PROGRAM ARGUMENT...: run a program that starts with a descriptor table of at least SIZE entries.
// Linux enlarges a table that threads share only after an RCU grace period of several milliseconds. An exec keeps the
// table of a process that shares it with nobody, so the program never has to wait for that. SIZE 0 changes nothing.
#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <unistd.h>

int main(int argc, char **argv) {
    if (argc < 3) return 2;
    int size = atoi(argv[1]);
    if (size > 0) {
        int last = fcntl(STDERR_FILENO, F_DUPFD_CLOEXEC, size - 1);
        if (last < 0) { perror("descriptor table"); return 1; }
        close(last);
    }
    execv(argv[2], argv + 2);
    perror(argv[2]);
    return 1;
}
