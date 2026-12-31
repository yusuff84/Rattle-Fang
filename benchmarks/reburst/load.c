// Closed-loop load for the reburst attribution of #815. Each client sends its next request
// when the previous response is complete, and opens a new connection after BATCH requests.
// The server writes the times of its handler into the body, on the same monotonic clock.
#include <arpa/inet.h>
#include <errno.h>
#include <fcntl.h>
#include <netinet/tcp.h>
#include <pthread.h>
#include <sched.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/epoll.h>
#include <sys/resource.h>
#include <sys/socket.h>
#include <time.h>
#include <unistd.h>

enum { BATCH = 16, EVENTS = 64, ROOM = 1024, BODY = 41 };

struct sample { int64_t start, connected, sent, received, entered, left; };
struct client { int fd, done, on_connection, connecting; size_t have; char data[ROOM]; struct sample *samples; };
struct loop { pthread_t thread; int index, cpu; };

static struct client *clients;
static struct sample *samples;
static int client_count, per_client, loop_count;
static struct sockaddr_in address;
static pthread_barrier_t barrier;
static int64_t base;  // The start of the server, on this clock.

static void fail(const char *what) { perror(what); exit(1); }

static int64_t now(void) {
    struct timespec t;
    if (clock_gettime(CLOCK_MONOTONIC, &t)) fail("clock_gettime");
    return t.tv_sec * INT64_C(1000000000) + t.tv_nsec;
}

static void request(struct client *c) {
    int last = c->on_connection == BATCH - 1 || c->done == per_client - 1;
    const char *text = last ? "GET /wait HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n"
                            : "GET /wait HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n";
    size_t length = strlen(text);
    c->have = 0;
    c->samples[c->done].sent = now();
    if (send(c->fd, text, length, MSG_NOSIGNAL) != (ssize_t)length) fail("send");
}

static void begin(int poll, struct client *c) {
    struct sample *s = &c->samples[c->done];
    s->start = now();
    if (c->on_connection) { s->connected = s->start; request(c); return; }
    c->fd = socket(AF_INET, SOCK_STREAM | SOCK_NONBLOCK | SOCK_CLOEXEC, 0);
    int on = 1;
    if (c->fd < 0 || setsockopt(c->fd, IPPROTO_TCP, TCP_NODELAY, &on, sizeof on)) fail("socket");
    if (connect(c->fd, (struct sockaddr *)&address, sizeof address) && errno != EINPROGRESS) fail("connect");
    c->connecting = 1;
    struct epoll_event e = {.events = EPOLLOUT, .data.ptr = c};
    if (epoll_ctl(poll, EPOLL_CTL_ADD, c->fd, &e)) fail("epoll add");
}

static int complete(struct client *c) {
    c->data[c->have] = 0;
    char *body = strstr(c->data, "\r\n\r\n");
    if (!body) return 0;
    body += 4;
    if (strncmp(c->data, "HTTP/1.1 200 ", 13) || !strstr(c->data, "Content-Length: 41\r\n")) {
        fprintf(stderr, "unexpected response: %s\n", c->data);
        exit(1);
    }
    size_t length = c->have - (size_t)(body - c->data);
    if (length < BODY) return 0;
    if (length > BODY || body[20] != ' ') { fputs("unexpected body\n", stderr); exit(1); }
    struct sample *s = &c->samples[c->done];
    s->received = now();
    s->entered = base + strtoll(body, NULL, 10);
    s->left = base + strtoll(body + 21, NULL, 10);
    if (s->sent > s->entered || s->entered > s->left || s->left > s->received) { fputs("times are out of order\n", stderr); exit(1); }
    return 1;
}

// Returns 1 when the client has finished.
static int service(int poll, struct client *c) {
    if (c->connecting) {
        int error = 0;
        socklen_t size = sizeof error;
        if (getsockopt(c->fd, SOL_SOCKET, SO_ERROR, &error, &size) || error) { errno = error; fail("connect"); }
        c->connecting = 0;
        c->samples[c->done].connected = now();
        struct epoll_event e = {.events = EPOLLIN, .data.ptr = c};
        if (epoll_ctl(poll, EPOLL_CTL_MOD, c->fd, &e)) fail("epoll modify");
        request(c);
        return 0;
    }
    ssize_t n = recv(c->fd, c->data + c->have, ROOM - 1 - c->have, 0);
    if (n < 0 && errno == EAGAIN) return 0;
    if (n <= 0) fail("receive");
    c->have += (size_t)n;
    if (!complete(c)) return 0;
    c->on_connection++;
    if (++c->done == per_client || c->on_connection == BATCH) {
        close(c->fd);
        c->on_connection = 0;
    }
    if (c->done == per_client) return 1;
    begin(poll, c);
    return 0;
}

static void *run(void *argument) {
    struct loop *loop = argument;
    cpu_set_t set;
    CPU_ZERO(&set);
    CPU_SET(loop->cpu, &set);
    if (sched_setaffinity(0, sizeof set, &set)) fail("affinity");
    int poll = epoll_create1(EPOLL_CLOEXEC), pending = 0;
    if (poll < 0) fail("epoll_create1");
    pthread_barrier_wait(&barrier);
    for (int i = loop->index; i < client_count; i += loop_count) { ++pending; begin(poll, &clients[i]); }
    struct epoll_event events[EVENTS];
    while (pending) {
        int n = epoll_wait(poll, events, EVENTS, 30000);
        if (n < 0 && errno == EINTR) continue;
        if (n <= 0) { fputs("no response for 30 seconds\n", stderr); exit(1); }
        for (int i = 0; i < n; ++i) pending -= service(poll, events[i].data.ptr);
    }
    return NULL;
}

int main(int argc, char **argv) {
    if (argc < 7) { fputs("usage: load PORT SERVER_START_NS CLIENTS REQUESTS_PER_CLIENT OUTPUT CPU...\n", stderr); return 2; }
    base = strtoll(argv[2], NULL, 10);
    client_count = atoi(argv[3]);
    per_client = atoi(argv[4]);
    loop_count = argc - 6;
    if (client_count < 1 || per_client < 1) return 2;
    address = (struct sockaddr_in){.sin_family = AF_INET, .sin_port = htons((uint16_t)atoi(argv[1])), .sin_addr.s_addr = htonl(INADDR_LOOPBACK)};
    size_t total = (size_t)client_count * (size_t)per_client;
    clients = calloc((size_t)client_count, sizeof *clients);
    samples = calloc(total, sizeof *samples);
    struct loop *loops = calloc((size_t)loop_count, sizeof *loops);
    if (!clients || !samples || !loops) fail("allocation");
    // A page fault inside the measurement would count as latency.
    memset(samples, 1, total * sizeof *samples);
    for (int i = 0; i < client_count; ++i) clients[i].samples = samples + (size_t)i * (size_t)per_client;
    // Grow the descriptor table before there are threads. Growing a shared table waits for an RCU grace period (#799).
    int high = fcntl(0, F_DUPFD_CLOEXEC, 2 * client_count + 64);
    if (high < 0 || close(high)) fail("descriptor table");
    pthread_barrier_init(&barrier, NULL, (unsigned)loop_count + 1);
    for (int i = 0; i < loop_count; ++i) {
        loops[i] = (struct loop){.index = i, .cpu = atoi(argv[6 + i])};
        if (pthread_create(&loops[i].thread, NULL, run, &loops[i])) fail("pthread_create");
    }
    struct rusage before, after;
    getrusage(RUSAGE_SELF, &before);
    int64_t start = now();
    pthread_barrier_wait(&barrier);
    for (int i = 0; i < loop_count; ++i) pthread_join(loops[i].thread, NULL);
    int64_t end = now();
    getrusage(RUSAGE_SELF, &after);
    FILE *file = fopen(argv[5], "wb");
    if (!file || fwrite(samples, sizeof *samples, total, file) != total || fclose(file)) fail("output");
    #define CPU_US(u) ((u.ru_utime.tv_sec + u.ru_stime.tv_sec) * 1000000L + u.ru_utime.tv_usec + u.ru_stime.tv_usec)
    printf("{\"start_ns\":%lld,\"end_ns\":%lld,\"client_cpu_us\":%ld}\n", (long long)start, (long long)end, CPU_US(after) - CPU_US(before));
    return 0;
}
