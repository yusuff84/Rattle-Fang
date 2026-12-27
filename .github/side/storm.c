/* A closed loop of connections without a runtime between the socket and the clock. Each thread waits in epoll for its own connections.
 * A latency begins before the connect of a new connection, or before the request on one that is open, and ends when the whole response has arrived.
 * Arguments: port, connections, requests per connection, requests, threads. */
#define _GNU_SOURCE
#include <arpa/inet.h>
#include <errno.h>
#include <netinet/tcp.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/epoll.h>
#include <sys/socket.h>
#include <time.h>
#include <unistd.h>

struct connection { int wire, left, used; long long start, sent; char data[512]; };
struct worker { pthread_t thread; int count, batch; long total, done; long long *latency, *dial, *answer; long dials; long long begin, end; };

static struct sockaddr_in address;
static pthread_barrier_t barrier;
static const char KEEP[] = "GET /plaintext HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n", LAST[] = "GET /plaintext HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n", BODY[] = "Hello, World!";

static void fail(const char *what) { perror(what); exit(1); }

static long long now(void) {
    struct timespec time;
    clock_gettime(CLOCK_MONOTONIC, &time);
    return time.tv_sec * 1000000000LL + time.tv_nsec;
}

static void ask(struct connection *c) {
    const char *text = c->left == 1 ? LAST : KEEP;
    size_t size = c->left == 1 ? sizeof LAST - 1 : sizeof KEEP - 1;
    c->used = 0;
    if (send(c->wire, text, size, MSG_NOSIGNAL) != (ssize_t)size) fail("send");
    c->sent = now();
}

static void dial(struct worker *w, int poll, struct connection *c) {
    int on = 1;
    c->start = now();
    c->wire = socket(AF_INET, SOCK_STREAM | SOCK_CLOEXEC, 0);
    if (c->wire < 0 || connect(c->wire, (struct sockaddr *)&address, sizeof address)) fail("connect");
    if (setsockopt(c->wire, IPPROTO_TCP, TCP_NODELAY, &on, sizeof on)) fail("setsockopt");
    w->dial[w->dials++] = now() - c->start;
    c->left = w->batch;
    ask(c);
    struct epoll_event event = {.events = EPOLLIN, .data.ptr = c};
    if (epoll_ctl(poll, EPOLL_CTL_ADD, c->wire, &event)) fail("epoll_ctl");
}

static void *work(void *data) {
    struct worker *w = data;
    int poll = epoll_create1(EPOLL_CLOEXEC), open = 0;
    if (poll < 0) fail("epoll_create1");
    struct connection *all = calloc(w->count, sizeof *all);
    struct epoll_event events[64];
    pthread_barrier_wait(&barrier);
    w->begin = now();
    long started = 0;
    for (int i = 0; i < w->count && started < w->total; i++, open++, started += w->batch) dial(w, poll, &all[i]);
    while (open) {
        int ready = epoll_wait(poll, events, 64, 10000);
        if (ready < 0 && errno == EINTR) continue;
        if (ready <= 0) { fprintf(stderr, "no answer for ten seconds\n"); exit(1); }
        for (int i = 0; i < ready; i++) {
            struct connection *c = events[i].data.ptr;
            ssize_t size = recv(c->wire, c->data + c->used, sizeof c->data - c->used, MSG_DONTWAIT);
            if (size < 0 && errno == EAGAIN) continue;
            if (size <= 0) { fprintf(stderr, "lost a connection\n"); exit(1); }
            c->used += size;
            if (c->used < (int)sizeof BODY - 1 || memcmp(c->data + c->used - (sizeof BODY - 1), BODY, sizeof BODY - 1)) {
                if (c->used == sizeof c->data) { fprintf(stderr, "bad answer\n"); exit(1); }
                continue;
            }
            long long time = now();
            if (memcmp(c->data, "HTTP/1.1 200 ", 13)) { fprintf(stderr, "bad status\n"); exit(1); }
            w->latency[w->done] = time - c->start;
            w->answer[w->done++] = time - c->sent;
            if (--c->left) { c->start = now(); ask(c); continue; }
            close(c->wire);
            if (started < w->total) { started += w->batch; dial(w, poll, c); } else open--;
        }
    }
    w->end = now();
    close(poll);
    free(all);
    return NULL;
}

static int order(const void *a, const void *b) { long long x = *(const long long *)a, y = *(const long long *)b; return (x > y) - (x < y); }

static double at(const long long *values, long count, double part) { long i = (long)(count * part); return values[i < count ? i : count - 1] / 1e6; }

int main(int count, char **arguments) {
    if (count != 6) return 2;
    address = (struct sockaddr_in){.sin_family = AF_INET, .sin_port = htons(atoi(arguments[1])), .sin_addr = {htonl(INADDR_LOOPBACK)}};
    int connections = atoi(arguments[2]), batch = atoi(arguments[3]), threads = atoi(arguments[5]);
    long total = atol(arguments[4]);
    struct worker *workers = calloc(threads, sizeof *workers);
    pthread_barrier_init(&barrier, NULL, threads);
    for (int i = 0; i < threads; i++) {
        struct worker *w = &workers[i];
        w->count = connections / threads + (i < connections % threads);
        w->batch = batch;
        w->total = total / threads / batch * batch;
        w->latency = calloc(w->total + batch, sizeof(long long));
        w->answer = calloc(w->total + batch, sizeof(long long));
        w->dial = calloc(w->total / batch + 1, sizeof(long long));
        if (!w->latency || !w->answer || !w->dial) fail("calloc");
        if (pthread_create(&w->thread, NULL, work, w)) fail("pthread_create");
    }
    long done = 0, dials = 0;
    long long begin = 0, end = 0;
    for (int i = 0; i < threads; i++) {
        pthread_join(workers[i].thread, NULL);
        done += workers[i].done; dials += workers[i].dials;
        if (!i || workers[i].begin < begin) begin = workers[i].begin;
        if (workers[i].end > end) end = workers[i].end;
    }
    long long *latency = calloc(done, sizeof *latency), *answer = calloc(done, sizeof *answer), *dial_ = calloc(dials, sizeof *dial_);
    long a = 0, d = 0;
    for (int i = 0; i < threads; i++) {
        memcpy(latency + a, workers[i].latency, workers[i].done * sizeof *latency);
        memcpy(answer + a, workers[i].answer, workers[i].done * sizeof *answer);
        memcpy(dial_ + d, workers[i].dial, workers[i].dials * sizeof *dial_);
        a += workers[i].done; d += workers[i].dials;
    }
    qsort(latency, done, sizeof *latency, order); qsort(answer, done, sizeof *answer, order); qsort(dial_, dials, sizeof *dial_, order);
    printf("{\"errors\": 0, \"requests\": %ld, \"connections\": %ld, \"seconds\": %.6f, \"rps\": %.0f, \"p50_ms\": %.6f, \"p90_ms\": %.6f, \"p99_ms\": %.6f, \"p99.9_ms\": %.6f, \"max_ms\": %.6f, "
           "\"answer_ms\": [%.6f, %.6f, %.6f, %.6f], \"dial_ms\": [%.6f, %.6f, %.6f, %.6f]}\n",
           done, dials, (end - begin) / 1e9, done / ((end - begin) / 1e9), at(latency, done, 0.5), at(latency, done, 0.9), at(latency, done, 0.99), at(latency, done, 0.999), at(latency, done, 1),
           at(answer, done, 0.5), at(answer, done, 0.9), at(answer, done, 0.99), at(answer, done, 0.999), at(dial_, dials, 0.5), at(dial_, dials, 0.9), at(dial_, dials, 0.99), at(dial_, dials, 0.999));
    return 0;
}
