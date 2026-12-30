/* The same exchange without Fang: a thread sends a large response to a client that does not read it at first.
 * It ends with status 50 if the client gets all of it, like a test of the rule `rattle_test`. */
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
static int events;

static void die(const char *what) { fprintf(stderr, "%s: %s\n", what, strerror(errno)); _exit(1); }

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
    close(stream);
    return NULL;
}

static int dial(const struct sockaddr_in *address) {
    int client = socket(AF_INET, SOCK_STREAM | SOCK_CLOEXEC, 0);
    struct timeval limit = { 5, 0 };
    if (connect(client, (const struct sockaddr *)address, sizeof *address)) die("connect");
    if (setsockopt(client, SOL_SOCKET, SO_RCVTIMEO, &limit, sizeof limit)) die("SO_RCVTIMEO");
    if (send(client, "GET /large HTTP/1.1\r\n\r\n", 23, MSG_NOSIGNAL) != 23) die("send request");
    return client;
}

int main(void) {
    struct sockaddr_in address = { .sin_family = AF_INET, .sin_addr = { htonl(INADDR_LOOPBACK) } };
    socklen_t length = sizeof address;
    int listener = socket(AF_INET, SOCK_STREAM | SOCK_CLOEXEC, 0);
    if (bind(listener, (struct sockaddr *)&address, sizeof address) || listen(listener, 128)) die("listen");
    if (getsockname(listener, (struct sockaddr *)&address, &length)) die("getsockname");
    size_t capacity = 32;
    char *wire = malloc(capacity);
    for (int round = 0; round < 6; round++) {
        events = epoll_create1(EPOLL_CLOEXEC);
        pthread_t server;
        if (pthread_create(&server, NULL, serve, NULL)) die("pthread_create");
        int client = dial(&address), stream = accept4(listener, NULL, NULL, SOCK_CLOEXEC);
        struct epoll_event event = { EPOLLIN | EPOLLRDHUP | EPOLLET, { .fd = stream } };
        if (epoll_ctl(events, EPOLL_CTL_ADD, stream, &event)) die("epoll_ctl");
        char byte;
        while (recv(client, &byte, 1, MSG_PEEK | MSG_DONTWAIT) != 1) {
            struct timespec pause = { 0, 1000000 };
            nanosleep(&pause, NULL);
        }
        /* Another connection comes and goes in the meantime. */
        int second = dial(&address), other = accept4(listener, NULL, NULL, SOCK_CLOEXEC);
        char text[64];
        if (recv(other, text, sizeof text, 0) != 23 || send(other, "ok", 2, 0) != 2) die("second");
        close(other);
        if (recv(second, text, sizeof text, 0) != 2 || recv(second, text, sizeof text, 0) != 0) die("answer");
        close(second);
        size_t got = 0;
        for (;;) {
            if (got == capacity) wire = realloc(wire, capacity *= 2);
            ssize_t count = recv(client, wire + got, capacity - got, 0);
            if (count == 0) break;
            if (count < 0) { fprintf(stderr, "round %d, %zu bytes: ", round, got); die("recv"); }
            got += (size_t)count;
        }
        if (got != SIZE + 100) die("size");
        close(client);
        pthread_join(server, NULL);
        close(events);
    }
    return 50;
}
