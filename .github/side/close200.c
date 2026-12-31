// Does a thread that waits in epoll_wait delay the end of a connection that another thread closes?
//
// The client sends a request in two parts and then reads until the end of the connection. One thread of the server waits for the second part in recv,
// answers and closes. The socket also has a lasting registration in an epoll instance, in which another thread waits, like in Fang. If the client does not
// see the end within a fifth of a second, it wakes only the waiting thread, by an eventfd that has nothing to do with the connection, and looks again.
//
// Usage: close200 close|shutdown|remove seconds
#define _GNU_SOURCE
#include <arpa/inet.h>
#include <errno.h>
#include <netinet/tcp.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/epoll.h>
#include <sys/eventfd.h>
#include <sys/socket.h>
#include <sys/time.h>
#include <time.h>
#include <unistd.h>

static const char ANSWER[] = "HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nok";
static enum { CLOSE, SHUTDOWN, REMOVE } way;
static int listener, reports, bell;
static atomic_uint begun;  // How many requests the server has begun to read.
static atomic_int is_over;

static void check(int is_good, const char *what) {
    if (is_good) return;
    perror(what);
    exit(1);
}

static double now(void) {
    struct timespec time;
    clock_gettime(CLOCK_MONOTONIC, &time);
    return time.tv_sec + time.tv_nsec / 1e9;
}

static void spin(double seconds) {
    for (double end = now() + seconds; now() < end;) {}
}

static void *watch(void *unused) {
    (void)unused;
    while (!atomic_load(&is_over)) {
        struct epoll_event event;
        int count = epoll_wait(reports, &event, 1, -1);
        check(count == 1 || errno == EINTR, "epoll_wait");
        uint64_t rings;
        if (count == 1 && event.data.fd == bell) check(read(bell, &rings, sizeof rings) == sizeof rings, "read");
    }
    return NULL;
}

static void *serve(void *unused) {
    (void)unused;
    for (;;) {
        int client = accept4(listener, NULL, NULL, SOCK_CLOEXEC);
        check(client >= 0, "accept4");
        if (atomic_load(&is_over)) return NULL;
        struct epoll_event event = {.events = EPOLLIN | EPOLLRDHUP | EPOLLET, .data.fd = client};
        check(epoll_ctl(reports, EPOLL_CTL_ADD, client, &event) == 0, "epoll_ctl");
        char bytes[64];
        check(recv(client, bytes, sizeof bytes, 0) == 1, "recv");
        atomic_fetch_add(&begun, 1);
        check(recv(client, bytes, sizeof bytes, 0) == 1, "recv");
        check(send(client, ANSWER, sizeof ANSWER - 1, MSG_NOSIGNAL) == sizeof ANSWER - 1, "send");
        if (way == SHUTDOWN) check(shutdown(client, SHUT_WR) == 0, "shutdown");
        if (way == REMOVE) check(epoll_ctl(reports, EPOLL_CTL_DEL, client, &event) == 0, "epoll_ctl");
        close(client);
    }
}

int main(int count, char **words) {
    check(count == 3, "usage");
    way = !strcmp(words[1], "shutdown") ? SHUTDOWN : !strcmp(words[1], "remove") ? REMOVE : CLOSE;
    double seconds = atof(words[2]);
    struct sockaddr_in address = {.sin_family = AF_INET, .sin_addr.s_addr = htonl(INADDR_LOOPBACK)};
    socklen_t size = sizeof address;
    listener = socket(AF_INET, SOCK_STREAM | SOCK_CLOEXEC, 0);
    check(bind(listener, (struct sockaddr *)&address, size) == 0 && listen(listener, 16) == 0, "listen");
    check(getsockname(listener, (struct sockaddr *)&address, &size) == 0, "getsockname");
    reports = epoll_create1(EPOLL_CLOEXEC);
    bell = eventfd(0, EFD_CLOEXEC);
    struct epoll_event event = {.events = EPOLLIN, .data.fd = bell};
    check(reports >= 0 && epoll_ctl(reports, EPOLL_CTL_ADD, bell, &event) == 0, "epoll");
    pthread_t threads[2];
    check(pthread_create(&threads[0], NULL, watch, NULL) == 0 && pthread_create(&threads[1], NULL, serve, NULL) == 0, "pthread_create");

    unsigned long exchanges = 0, late = 0, complete = 0, ended_by_ring = 0;
    double begin = now(), end = begin + seconds, after_ring = 0;
    while (now() < end) {
        unsigned before = atomic_load(&begun);
        int client = socket(AF_INET, SOCK_STREAM | SOCK_CLOEXEC, 0);
        struct timeval timeout = {.tv_usec = 200000};
        int on = 1;
        setsockopt(client, IPPROTO_TCP, TCP_NODELAY, &on, sizeof on);
        setsockopt(client, SOL_SOCKET, SO_RCVTIMEO, &timeout, sizeof timeout);
        check(connect(client, (struct sockaddr *)&address, size) == 0, "connect");
        check(send(client, "a", 1, MSG_NOSIGNAL) == 1, "send");
        while (atomic_load(&begun) == before) usleep(1);
        // Both threads of the server wait again by then.
        spin(50e-6);
        check(send(client, "b", 1, MSG_NOSIGNAL) == 1, "send");
        char bytes[256];
        size_t got = 0;
        int has_rung = 0;
        double rung = 0;
        for (;;) {
            ssize_t part = recv(client, bytes, sizeof bytes, 0);
            if (part == 0) break;
            if (part > 0) { got += part; continue; }
            check(errno == EAGAIN && !has_rung, "recv");
            late++;
            complete += got == sizeof ANSWER - 1;
            has_rung = 1;
            rung = now();
            uint64_t one = 1;
            check(write(bell, &one, sizeof one) == sizeof one, "write");
        }
        if (has_rung) { ended_by_ring++; after_ring = now() - rung > after_ring ? now() - rung : after_ring; }
        check(got == sizeof ANSWER - 1, "the answer");
        close(client);
        exchanges++;
    }
    printf("%-8s %8lu exchanges, %4lu without an end within 200 ms (%.4f%%), %lu of them with the whole answer, "
        "%lu ended when the waiting thread came back, after at most %.3f ms\n",
        words[1], exchanges, late, exchanges ? 100.0 * late / exchanges : 0, complete, ended_by_ring, 1e3 * after_ring);
    atomic_store(&is_over, 1);
    uint64_t one = 1;
    check(write(bell, &one, sizeof one) == sizeof one, "write");
    int last = socket(AF_INET, SOCK_STREAM | SOCK_CLOEXEC, 0);
    connect(last, (struct sockaddr *)&address, size);
    pthread_join(threads[0], NULL);
    pthread_join(threads[1], NULL);
    return 0;
}
