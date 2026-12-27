/* What does it cost to ask whether a connection waits? Arguments: 1 to let another thread connect meanwhile. */
#define _GNU_SOURCE
#include <arpa/inet.h>
#include <errno.h>
#include <netinet/in.h>
#include <netinet/tcp.h>
#include <poll.h>
#include <pthread.h>
#include <sched.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/epoll.h>
#include <sys/socket.h>
#include <time.h>
#include <unistd.h>

static struct sockaddr_in address = {.sin_family = AF_INET};
static volatile int stop;

static double now(void) {
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return t.tv_sec * 1e9 + t.tv_nsec;
}

static void on_cpu(int cpu) {
    cpu_set_t set;
    CPU_ZERO(&set);
    CPU_SET(cpu, &set);
    sched_setaffinity(0, sizeof(set), &set);
}

static void *connects(void *unused) {
    (void)unused;
    on_cpu(2);
    while (!stop) {
        int fd = socket(AF_INET, SOCK_STREAM, 0);
        struct linger reset = {1, 0};
        setsockopt(fd, SOL_SOCKET, SO_LINGER, &reset, sizeof(reset));
        if (connect(fd, (struct sockaddr *)&address, sizeof(address)) != 0) perror("connect");
        close(fd);
        usleep(400);
    }
    return NULL;
}

int main(int count, char **arguments) {
    int busy = count > 1 && atoi(arguments[1]), one = 1;
    int listener = socket(AF_INET, SOCK_STREAM | SOCK_NONBLOCK, 0);
    address.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    socklen_t size = sizeof(address);
    setsockopt(listener, SOL_SOCKET, SO_REUSEADDR, &one, sizeof(one));
    if (bind(listener, (struct sockaddr *)&address, size) || listen(listener, 4096) || getsockname(listener, (struct sockaddr *)&address, &size)) return 1;
    int set = epoll_create1(0);
    struct epoll_event event = {.events = EPOLLIN};
    epoll_ctl(set, EPOLL_CTL_ADD, listener, &event);
    on_cpu(0);
    pthread_t thread;
    if (busy) pthread_create(&thread, NULL, connects, NULL);
    const char *names[] = {"clock", "getppid", "tcp_info512", "tcp_info32", "poll", "epoll_wait", "accept4"};
    double sum[7] = {0}, best[7];
    long found[7] = {0};
    for (int i = 0; i < 7; i++) best[i] = 1e18;
    for (int round = 0; round < 200; round++) {
        for (int kind = 0; kind < 7; kind++) {
            unsigned char info[512];
            struct pollfd wanted = {listener, POLLIN, 0};
            double start = now();
            for (int i = 0; i < 1000; i++) {
                socklen_t length = kind == 2 ? 512 : 32;
                switch (kind) {
                case 0: now(); break;
                case 1: getppid(); break;
                case 2: case 3: getsockopt(listener, IPPROTO_TCP, TCP_INFO, info, &length); found[kind] += *(unsigned *)(info + 24) != 0; break;
                case 4: found[kind] += poll(&wanted, 1, 0); break;
                case 5: found[kind] += epoll_wait(set, &event, 1, 0); break;
                case 6: { int fd = accept4(listener, NULL, NULL, SOCK_NONBLOCK); if (fd >= 0) { found[kind]++; close(fd); } }
                }
            }
            double each = (now() - start) / 1000;
            sum[kind] += each;
            if (each < best[kind]) best[kind] = each;
            for (int fd; kind != 6 && (fd = accept4(listener, NULL, NULL, SOCK_NONBLOCK)) >= 0;) close(fd);
        }
    }
    stop = 1;
    if (busy) pthread_join(thread, NULL);
    printf("PRICE {\"busy\": %d", busy);
    for (int i = 0; i < 7; i++) printf(", \"%s\": [%.0f, %.0f, %ld]", names[i], sum[i] / 200, best[i], found[i]);
    printf("}\n");
    return 0;
}
