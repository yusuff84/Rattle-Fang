/* A thread sends 16 MiB to a client that reads nothing for a while, again and again, without Fang.
 * Arguments: the shortest and the longest pause in microseconds, and the number of exchanges.
 * Prints every wait of the client for more bytes that takes longer than 100 ms. After each second without bytes it
 * prints the state of both sockets. Ends with status 50 if every response arrives. */
#define _GNU_SOURCE
#include <arpa/inet.h>
#include <errno.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/epoll.h>
#include <sys/socket.h>
#include <sys/time.h>
#include <time.h>
#include <unistd.h>

enum { SIZE = 16 << 20 };
static int events, other_events;

static void die(const char *what) { fprintf(stderr, "%s: %s\n", what, strerror(errno)); _exit(1); }

static double now(void) {
    struct timespec time;
    clock_gettime(CLOCK_MONOTONIC, &time);
    return (double)time.tv_sec + (double)time.tv_nsec * 1e-9;
}

static void rest(long micros) {
    struct timespec pause = { micros / 1000000, micros % 1000000 * 1000 };
    nanosleep(&pause, NULL);
}

static void *serve(void *unused) {
    (void)unused;
    char *response = calloc(1, SIZE + 100), request[1024];
    struct epoll_event event;
    if (epoll_wait(events, &event, 1, -1) != 1) die("epoll_wait");
    int stream = event.data.fd;
    if (recv(stream, request, sizeof request, MSG_DONTWAIT) <= 0) die("recv");
    size_t sent = 0;
    ssize_t count = send(stream, response, SIZE + 100, MSG_DONTWAIT | MSG_NOSIGNAL);
    if (count > 0) sent = (size_t)count;
    while (sent < SIZE + 100) {
        struct timeval limit = { 60, 0 };
        if (setsockopt(stream, SOL_SOCKET, SO_SNDTIMEO, &limit, sizeof limit)) die("SO_SNDTIMEO");
        count = send(stream, response + sent, SIZE + 100 - sent, MSG_NOSIGNAL);
        if (count <= 0) die("send");
        sent += (size_t)count;
    }
    free(response);
    close(stream);
    return NULL;
}

/* Another thread waits on the same epoll instance, like the second worker. */
static void *watch(void *unused) {
    (void)unused;
    struct epoll_event event;
    while (epoll_wait(other_events, &event, 1, -1) == 1) {
        if (event.data.fd < 0) return NULL;
        char text[64];
        if (recv(event.data.fd, text, sizeof text, MSG_DONTWAIT) == 23) {
            if (send(event.data.fd, "ok", 2, MSG_NOSIGNAL) != 2) die("second");
            shutdown(event.data.fd, SHUT_WR);
        }
    }
    return NULL;
}

static int dial(const struct sockaddr_in *address, long seconds) {
    int client = socket(AF_INET, SOCK_STREAM | SOCK_CLOEXEC, 0);
    struct timeval limit = { seconds, 0 };
    if (connect(client, (const struct sockaddr *)address, sizeof *address)) die("connect");
    if (setsockopt(client, SOL_SOCKET, SO_RCVTIMEO, &limit, sizeof limit)) die("SO_RCVTIMEO");
    if (send(client, "GET /large HTTP/1.1\r\n\r\n", 23, MSG_NOSIGNAL) != 23) die("send request");
    return client;
}

int main(int count, char **words) {
    if (count != 4) return 2;
    long shortest = atol(words[1]), longest = atol(words[2]), rounds = atol(words[3]);
    struct sockaddr_in address = { .sin_family = AF_INET, .sin_addr = { htonl(INADDR_LOOPBACK) } };
    socklen_t length = sizeof address;
    int listener = socket(AF_INET, SOCK_STREAM | SOCK_CLOEXEC, 0);
    if (bind(listener, (struct sockaddr *)&address, sizeof address) || listen(listener, 128)) die("listen");
    if (getsockname(listener, (struct sockaddr *)&address, &length)) die("getsockname");
    unsigned seed = (unsigned)getpid() ^ (unsigned)(now() * 1e6);
    int failed = 0;
    for (long round = 0; round < rounds; round++) {
        size_t capacity = 32;
        char *wire = malloc(capacity);
        events = other_events = epoll_create1(EPOLL_CLOEXEC);
        pthread_t server, watcher;
        if (pthread_create(&server, NULL, serve, NULL)) die("pthread_create");
        int client = dial(&address, 1), stream = accept4(listener, NULL, NULL, SOCK_CLOEXEC);
        struct sockaddr_in name;
        socklen_t size = sizeof name;
        getsockname(client, (struct sockaddr *)&name, &size);
        struct epoll_event event = { EPOLLIN | EPOLLRDHUP | EPOLLET, { .fd = stream } };
        if (epoll_ctl(events, EPOLL_CTL_ADD, stream, &event)) die("epoll_ctl");
        char byte;
        while (recv(client, &byte, 1, MSG_PEEK | MSG_DONTWAIT) != 1) rest(1000);
        if (pthread_create(&watcher, NULL, watch, NULL)) die("pthread_create");
        /* Another connection comes and goes in the meantime. */
        int second = dial(&address, 5), other = accept4(listener, NULL, NULL, SOCK_CLOEXEC);
        struct epoll_event third = { EPOLLIN | EPOLLRDHUP | EPOLLET, { .fd = other } };
        if (epoll_ctl(events, EPOLL_CTL_ADD, other, &third)) die("epoll_ctl");
        char text[64];
        if (recv(second, text, sizeof text, 0) != 2 || recv(second, text, sizeof text, 0) != 0) die("answer");
        close(second);
        long pause = shortest + (long)((double)(longest - shortest) * rand_r(&seed) / RAND_MAX);
        if (pause > 0) rest(pause);
        size_t got = 0;
        double last = now();
        int silent = 0;
        for (;;) {
            if (got == capacity) wire = realloc(wire, capacity *= 2);
            ssize_t part = recv(client, wire + got, capacity - got, 0);
            double time = now();
            if (part < 0 && errno != EAGAIN) die("recv");
            if (part < 0) {
                char command[200];
                printf("silent for %.2f s: round %ld, pause %ld us, %zu bytes so far\n", time - last, round, pause, got);
                snprintf(command, sizeof command, "ss -tinmoeO '( sport = :%d or dport = :%d )' | tail -n +2", ntohs(name.sin_port), ntohs(name.sin_port));
                fflush(stdout);
                if (system(command) != 0) printf("no state\n");
                if (++silent == 7) { failed = 1; break; }
                continue;
            }
            if (time - last > 0.1) printf("gap %.3f s: round %ld, pause %ld us, after %zu bytes\n", time - last, round, pause, got);
            last = time;
            if (part == 0) break;
            got += (size_t)part;
        }
        if (failed) { fflush(stdout); return 3; }
        if (got != SIZE + 100) die("size");
        close(client);
        pthread_join(server, NULL);
        /* A report without a socket ends the watcher. */
        int bell[2];
        if (pipe(bell)) die("pipe");
        struct epoll_event end = { EPOLLIN, { .fd = -1 } };
        if (epoll_ctl(events, EPOLL_CTL_ADD, bell[0], &end) || write(bell[1], "x", 1) != 1) die("bell");
        pthread_join(watcher, NULL);
        close(bell[0]); close(bell[1]);
        close(other);
        close(events);
        free(wire);
    }
    fflush(stdout);
    return 50;
}
