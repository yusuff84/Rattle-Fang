// The least that a server has to do for the requests of the benchmark: no parser, no router, no timeouts.
// Its latency shows how much of the tail comes from the client and the machine. Argument: "shared" for one
// epoll instance that all threads wait for, or "own" for one listener and one epoll instance per thread.
#define _GNU_SOURCE
#include <arpa/inet.h>
#include <netinet/tcp.h>
#include <pthread.h>
#include <sched.h>
#include <stdio.h>
#include <string.h>
#include <sys/epoll.h>
#include <unistd.h>

#define HEAD "HTTP/1.1 200 OK\r\nContent-Type: text/plain; charset=utf-8\r\nContent-Length: 13\r\n"
static const char kept[] = HEAD "Connection: keep-alive\r\n\r\nHello, World!", last[] = HEAD "Connection: close\r\n\r\nHello, World!";
static struct sockaddr_in address = {.sin_family = AF_INET};
struct source { int poll, listener; };

static int open_listener(void) {
    int listener = socket(AF_INET, SOCK_STREAM | SOCK_NONBLOCK, 0), on = 1;
    socklen_t size = sizeof address;
    if (setsockopt(listener, SOL_SOCKET, SO_REUSEPORT, &on, sizeof on) || bind(listener, (struct sockaddr *)&address, size)
        || listen(listener, 4096) || getsockname(listener, (struct sockaddr *)&address, &size)) _exit(1);
    return listener;
}

static struct source open_source(void) {
    struct source source = {epoll_create1(0), open_listener()};
    struct epoll_event event = {.events = EPOLLIN | EPOLLET, .data.fd = source.listener};
    if (epoll_ctl(source.poll, EPOLL_CTL_ADD, source.listener, &event)) _exit(1);
    return source;
}

static void *serve(void *data) {
    struct source source = *(struct source *)data;
    char bytes[1024];
    for (;;) {
        struct epoll_event event;
        if (epoll_wait(source.poll, &event, 1, -1) != 1) continue;
        int fd = event.data.fd, on = 1;
        if (fd == source.listener) {
            while ((fd = accept4(source.listener, NULL, NULL, SOCK_NONBLOCK)) >= 0) {
                struct epoll_event added = {.events = EPOLLIN | EPOLLET | EPOLLRDHUP, .data.fd = fd};
                setsockopt(fd, IPPROTO_TCP, TCP_NODELAY, &on, sizeof on);
                if (epoll_ctl(source.poll, EPOLL_CTL_ADD, fd, &added)) close(fd);
            }
            continue;
        }
        ssize_t count = recv(fd, bytes, sizeof bytes - 1, 0);
        // Only the thread that sends the last response closes the socket, so no late event can close its successor.
        if (count <= 0) continue;
        bytes[count] = 0;
        int is_last = strstr(bytes, "Connection: close") != NULL;
        const char *answer = is_last ? last : kept;
        size_t size = is_last ? sizeof last - 1 : sizeof kept - 1;
        if (send(fd, answer, size, MSG_NOSIGNAL) != (ssize_t)size || is_last) close(fd);
    }
    return NULL;
}

int main(int count, char **options) {
    int is_shared = count > 1 && !strcmp(options[1], "shared");
    address.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    cpu_set_t cpus;
    if (sched_getaffinity(0, sizeof cpus, &cpus)) return 1;
    static struct source sources[256];
    int threads = CPU_COUNT(&cpus);
    for (int i = 0; i < threads && i < 256; i++) sources[i] = is_shared && i ? sources[0] : open_source();
    for (int i = 0; i < threads && i < 256; i++) {
        pthread_t thread;
        if (pthread_create(&thread, NULL, serve, &sources[i])) return 1;
    }
    printf("READY %d\n", ntohs(address.sin_port));
    fflush(stdout);
    char byte;
    while (read(0, &byte, 1) > 0) {}
    return 0;
}
