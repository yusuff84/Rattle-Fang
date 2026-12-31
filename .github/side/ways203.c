// Which ways to close a connection let its client wait for the end while another worker waits for reports?
//
// Unlike close200.c, every worker takes its connections from epoll_wait, like in Fang. The client sends a request in two parts with a random pause,
// so the second part can arrive before, during and after the report of the first one. If the client does not see the end within a fifth of a second, it
// wakes all waiting workers and looks again.
//
// Usage: ways203 way workers seconds
//   close   a lasting registration, nothing before the close
//   remove  a lasting registration that ends before the close
//   once    a registration for one report, nothing before the close
//   fixed   like remove, but nothing before the close if the client has ended its stream. The client ends it after every second request.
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

enum { SOCKETS = 4096 };
static const char ANSWER[] = "HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nok";
static enum { CLOSE, REMOVE, ONCE, FIXED } way;
static int listener, reports, bell;
static atomic_uint owners[SOCKETS];  // The turn of a connection that no worker has, by descriptor.
static atomic_ulong strays, left_out;  // Reports of connections that another worker has, and closes without a removal under `fixed`.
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

static void *work(void *unused) {
    (void)unused;
    while (!atomic_load(&is_over)) {
        struct epoll_event event;
        int count = epoll_wait(reports, &event, 1, -1);
        check(count == 1 || errno == EINTR, "epoll_wait");
        if (count != 1 || event.data.u64 == 0) continue;
        int client = (int)(event.data.u64 & 0xffffffff);
        unsigned turn = (unsigned)(event.data.u64 >> 32), expected = turn;
        if (!atomic_compare_exchange_strong(&owners[client], &expected, 0)) { atomic_fetch_add(&strays, 1); continue; }
        char bytes[64];
        int got = 0, has_ended = (event.events & EPOLLRDHUP) != 0;
        while (got < 2) {
            ssize_t part = recv(client, bytes, sizeof bytes, 0);
            check(part > 0, "recv");
            got += (int)part;
        }
        check(send(client, ANSWER, sizeof ANSWER - 1, MSG_NOSIGNAL) == sizeof ANSWER - 1, "send");
        if (way == FIXED && has_ended) atomic_fetch_add(&left_out, 1);
        if (way == REMOVE || (way == FIXED && !has_ended)) check(epoll_ctl(reports, EPOLL_CTL_DEL, client, &event) == 0, "epoll_ctl");
        close(client);
    }
    return NULL;
}

static void *admit(void *unused) {
    (void)unused;
    for (unsigned turn = 1;; turn = turn + 1 ? turn + 1 : 1) {
        int client = accept4(listener, NULL, NULL, SOCK_CLOEXEC);
        check(client >= 0 && client < SOCKETS, "accept4");
        if (atomic_load(&is_over)) return NULL;
        atomic_store(&owners[client], turn);
        unsigned interest = way == ONCE ? (unsigned)EPOLLIN | (unsigned)EPOLLONESHOT : (unsigned)EPOLLIN | (unsigned)EPOLLRDHUP | (unsigned)EPOLLET;
        struct epoll_event event = {.events = interest, .data.u64 = (uint64_t)turn << 32 | (unsigned)client};
        check(epoll_ctl(reports, EPOLL_CTL_ADD, client, &event) == 0, "epoll_ctl");
    }
}

int main(int count, char **words) {
    check(count == 4, "usage");
    way = !strcmp(words[1], "remove") ? REMOVE : !strcmp(words[1], "once") ? ONCE : !strcmp(words[1], "fixed") ? FIXED : CLOSE;
    int workers = atoi(words[2]);
    double seconds = atof(words[3]);
    check(workers >= 1 && workers <= 16, "workers");
    struct sockaddr_in address = {.sin_family = AF_INET, .sin_addr.s_addr = htonl(INADDR_LOOPBACK)};
    socklen_t size = sizeof address;
    listener = socket(AF_INET, SOCK_STREAM | SOCK_CLOEXEC, 0);
    check(bind(listener, (struct sockaddr *)&address, size) == 0 && listen(listener, 16) == 0, "listen");
    check(getsockname(listener, (struct sockaddr *)&address, &size) == 0, "getsockname");
    reports = epoll_create1(EPOLL_CLOEXEC);
    bell = eventfd(0, EFD_CLOEXEC | EFD_NONBLOCK);
    struct epoll_event event = {.events = EPOLLIN, .data.u64 = 0};
    check(reports >= 0 && epoll_ctl(reports, EPOLL_CTL_ADD, bell, &event) == 0, "epoll");
    pthread_t threads[17];
    check(pthread_create(&threads[0], NULL, admit, NULL) == 0, "pthread_create");
    for (int i = 1; i <= workers; i++) check(pthread_create(&threads[i], NULL, work, NULL) == 0, "pthread_create");

    unsigned long exchanges = 0, late = 0, complete = 0;
    unsigned random = 2463534242u;
    double begin = now(), end = begin + seconds, after_ring = 0;
    while (now() < end) {
        int client = socket(AF_INET, SOCK_STREAM | SOCK_CLOEXEC, 0);
        struct timeval timeout = {.tv_usec = 200000};
        int on = 1;
        setsockopt(client, IPPROTO_TCP, TCP_NODELAY, &on, sizeof on);
        setsockopt(client, SOL_SOCKET, SO_RCVTIMEO, &timeout, sizeof timeout);
        check(connect(client, (struct sockaddr *)&address, size) == 0, "connect");
        check(send(client, "a", 1, MSG_NOSIGNAL) == 1, "send");
        random ^= random << 13; random ^= random >> 17; random ^= random << 5;
        double pause = (random % 32768) * 1e-9;  // Up to 33 microseconds.
        for (double until = now() + pause; now() < until;) {}
        check(send(client, "b", 1, MSG_NOSIGNAL) == 1, "send");
        if (way == FIXED && exchanges % 2) check(shutdown(client, SHUT_WR) == 0, "shutdown");
        char bytes[256];
        size_t got = 0;
        int has_rung = 0;
        double rung = 0;
        for (;;) {
            ssize_t part = recv(client, bytes, sizeof bytes, 0);
            if (part == 0) break;
            if (part > 0) { got += (size_t)part; continue; }
            check(errno == EAGAIN && !has_rung, "recv");
            late++;
            complete += got == sizeof ANSWER - 1;
            has_rung = 1;
            rung = now();
            uint64_t one = 1;
            check(write(bell, &one, sizeof one) == sizeof one, "write");
        }
        if (has_rung) {
            after_ring = now() - rung > after_ring ? now() - rung : after_ring;
            uint64_t rings;
            check(read(bell, &rings, sizeof rings) == sizeof rings, "read");
        }
        check(got == sizeof ANSWER - 1, "the answer");
        close(client);
        exchanges++;
    }
    printf("%-6s %2d workers %9lu exchanges, %5lu late, %5lu of them with the whole answer, all ended at most %.3f ms after the ring, "
        "%lu reports for a worker without the connection, %lu closes without a removal\n",
        words[1], workers, exchanges, late, complete, 1e3 * after_ring, atomic_load(&strays), atomic_load(&left_out));
    atomic_store(&is_over, 1);
    uint64_t one = 1;
    check(write(bell, &one, sizeof one) == sizeof one, "write");
    int last = socket(AF_INET, SOCK_STREAM | SOCK_CLOEXEC, 0);
    connect(last, (struct sockaddr *)&address, size);
    for (int i = 0; i <= workers; i++) pthread_join(threads[i], NULL);
    return 0;
}
