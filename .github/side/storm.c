/* A closed loop of connections without a runtime between the socket and the clock. Each thread waits in epoll for its own connections.
 * A latency begins before the connect of a new connection, or before the request on one that is open, and ends when the whole response has arrived.
 * Arguments: port, connections, requests per connection, requests, threads, whether every second connection has one request only, whether each thread has its own CPU,
 * whether the load is staggered. Connections that start together also end together if the server is fair, so all of them reconnect at the same time. In a staggered
 * load the first connections have different lengths, which spreads the later ones evenly. The requests of the first connections are not measured then. */
#define _GNU_SOURCE
#include <arpa/inet.h>
#include <errno.h>
#include <netinet/tcp.h>
#include <pthread.h>
#include <sched.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/epoll.h>
#include <sys/socket.h>
#include <time.h>
#include <unistd.h>

struct connection { int wire, batch, left, used, early; long long start, sent; char data[512]; };
struct worker { pthread_t thread; int number, count, batch, mixed, pinned, staggered; long total, all, done, dials, firsts, keeps; long long *latency, *dial, *answer, *first, *kept; long long begin, end; };

static struct sockaddr_in address;
static pthread_barrier_t barrier;
static const char KEEP[] = "GET /plaintext HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n", LAST[] = "GET /plaintext HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n", BODY[] = "Hello, World!";

static void fail(const char *what) { perror(what); exit(1); }

static long long now(void) {
    struct timespec time;
    clock_gettime(CLOCK_MONOTONIC, &time);
    return time.tv_sec * 1000000000LL + time.tv_nsec;
}

static void pin(int number) {
    cpu_set_t all, one;
    if (sched_getaffinity(0, sizeof all, &all)) fail("sched_getaffinity");
    for (int cpu = 0; cpu < CPU_SETSIZE; cpu++) {
        if (!CPU_ISSET(cpu, &all) || number--) continue;
        CPU_ZERO(&one);
        CPU_SET(cpu, &one);
        if (pthread_setaffinity_np(pthread_self(), sizeof one, &one)) fail("pthread_setaffinity_np");
        return;
    }
    fprintf(stderr, "more threads than CPUs\n");
    exit(1);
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
    c->left = c->batch;
    ask(c);
    struct epoll_event event = {.events = EPOLLIN, .data.ptr = c};
    if (epoll_ctl(poll, EPOLL_CTL_ADD, c->wire, &event)) fail("epoll_ctl");
}

/* Every second connection of a mixed load has one request only. */
static int kind(const struct worker *w, long number) { return w->mixed && number % 2 ? 1 : w->batch; }

static void *work(void *data) {
    struct worker *w = data;
    if (w->pinned) pin(w->number);
    int poll = epoll_create1(EPOLL_CLOEXEC), open = 0;
    if (poll < 0) fail("epoll_create1");
    struct connection *all = calloc(w->count, sizeof *all);
    struct epoll_event events[64];
    pthread_barrier_wait(&barrier);
    w->begin = now();
    long started = 0;
    for (int i = 0; i < w->count && started < w->total; i++, open++) { all[i].batch = w->staggered ? 1 + (int)((long)i * w->batch / w->count) : kind(w, i); all[i].early = w->staggered; started += all[i].batch; dial(w, poll, &all[i]); }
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
            w->all++;
            if (!c->early) {
                if (c->left == c->batch) w->first[w->firsts++] = time - c->start; else w->kept[w->keeps++] = time - c->start;
                w->latency[w->done] = time - c->start;
                w->answer[w->done++] = time - c->sent;
            }
            if (--c->left) { c->start = now(); ask(c); continue; }
            close(c->wire);
            c->early = 0;
            if (started < w->total) { c->batch = kind(w, w->dials); started += c->batch; dial(w, poll, c); } else open--;
        }
    }
    w->end = now();
    close(poll);
    free(all);
    return NULL;
}

static long long *room(long count) { long long *values = calloc(count, sizeof *values); if (!values) fail("calloc"); return values; }

static int order(const void *a, const void *b) { long long x = *(const long long *)a, y = *(const long long *)b; return (x > y) - (x < y); }

static double at(const long long *values, long count, double part) { long i = (long)(count * part); return count ? values[i < count ? i : count - 1] / 1e6 : 0; }

int main(int count, char **arguments) {
    if (count != 9) return 2;
    address = (struct sockaddr_in){.sin_family = AF_INET, .sin_port = htons(atoi(arguments[1])), .sin_addr = {htonl(INADDR_LOOPBACK)}};
    int connections = atoi(arguments[2]), batch = atoi(arguments[3]), threads = atoi(arguments[5]);
    long total = atol(arguments[4]);
    struct worker *workers = calloc(threads, sizeof *workers);
    pthread_barrier_init(&barrier, NULL, threads);
    for (int i = 0; i < threads; i++) {
        struct worker *w = &workers[i];
        w->count = connections / threads + (i < connections % threads);
        w->number = i;
        w->batch = batch;
        w->mixed = atoi(arguments[6]);
        w->pinned = atoi(arguments[7]);
        w->staggered = atoi(arguments[8]);
        w->total = total / threads / batch * batch;
        w->latency = room(w->total + batch);
        w->answer = room(w->total + batch);
        w->first = room(w->total + batch);
        w->kept = room(w->total + batch);
        w->dial = room(w->total + batch);
        if (pthread_create(&w->thread, NULL, work, w)) fail("pthread_create");
    }
    long all = 0, done = 0, dials = 0, firsts = 0, keeps = 0;
    long long begin = 0, end = 0;
    for (int i = 0; i < threads; i++) {
        pthread_join(workers[i].thread, NULL);
        all += workers[i].all; done += workers[i].done; dials += workers[i].dials; firsts += workers[i].firsts; keeps += workers[i].keeps;
        if (!i || workers[i].begin < begin) begin = workers[i].begin;
        if (workers[i].end > end) end = workers[i].end;
    }
    long long *latency = room(done), *answer = room(done), *dial_ = room(dials), *first = room(firsts + 1), *kept = room(keeps + 1);
    long a = 0, d = 0, f = 0, k = 0;
    for (int i = 0; i < threads; i++) {
        memcpy(latency + a, workers[i].latency, workers[i].done * sizeof *latency);
        memcpy(answer + a, workers[i].answer, workers[i].done * sizeof *answer);
        memcpy(dial_ + d, workers[i].dial, workers[i].dials * sizeof *dial_);
        memcpy(first + f, workers[i].first, workers[i].firsts * sizeof *first);
        memcpy(kept + k, workers[i].kept, workers[i].keeps * sizeof *kept);
        a += workers[i].done; d += workers[i].dials; f += workers[i].firsts; k += workers[i].keeps;
    }
    qsort(latency, done, sizeof *latency, order); qsort(answer, done, sizeof *answer, order); qsort(dial_, dials, sizeof *dial_, order);
    qsort(first, firsts, sizeof *first, order); qsort(kept, keeps, sizeof *kept, order);
    printf("{\"errors\": 0, \"requests\": %ld, \"connections\": %ld, \"seconds\": %.6f, \"rps\": %.0f, \"p50_ms\": %.6f, \"p90_ms\": %.6f, \"p99_ms\": %.6f, \"p99.9_ms\": %.6f, \"max_ms\": %.6f, "
           "\"answer_ms\": [%.6f, %.6f, %.6f, %.6f], \"dial_ms\": [%.6f, %.6f, %.6f, %.6f], \"first_ms\": [%.6f, %.6f, %.6f, %.6f], \"kept_ms\": [%.6f, %.6f, %.6f, %.6f]}\n",
           all, dials, (end - begin) / 1e9, all / ((end - begin) / 1e9), at(latency, done, 0.5), at(latency, done, 0.9), at(latency, done, 0.99), at(latency, done, 0.999), at(latency, done, 1),
           at(answer, done, 0.5), at(answer, done, 0.9), at(answer, done, 0.99), at(answer, done, 0.999), at(dial_, dials, 0.5), at(dial_, dials, 0.9), at(dial_, dials, 0.99), at(dial_, dials, 0.999),
           at(first, firsts, 0.5), at(first, firsts, 0.9), at(first, firsts, 0.99), at(first, firsts, 0.999), at(kept, keeps, 0.5), at(kept, keeps, 0.9), at(kept, keeps, 0.99), at(kept, keeps, 0.999));
    return 0;
}
