/* An open loop with exact times. The threads never sleep: each one sends a request when it is due and polls for the answers.
 * The schedule is that of the official client: the connections take turns at a constant rate, and the first ones are shorter.
 * A latency begins when the request is due. "own" leaves out the time by which this client was late, but not a delay by the server.
 * Arguments: port, connections, requests per connection, requests per second, requests, threads. Each thread has its own CPU. */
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

struct connection { int wire, place, left, used, is_busy, is_first, is_blocked, is_new; long asked, begun; long long due, start, sent; char data[512]; };
struct sample { long long latency, own, late, answer; int is_first; };
struct worker { pthread_t thread; int number, count; long total, done, dials, blocked; struct sample *samples; long long end; };

static struct sockaddr_in address;
static pthread_barrier_t barrier;
static int connections, batch, threads;
static long long rate, begin;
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

/* When a connection has to send its next request. The connections of one thread are far from each other in the order. */
static long long due(int place, long request) { return begin + (request * connections + place) * 1000000000LL / rate; }

static void dial(int poll, struct connection *c) {
    int on = 1;
    c->wire = socket(AF_INET, SOCK_STREAM | SOCK_CLOEXEC, 0);
    if (c->wire < 0 || connect(c->wire, (struct sockaddr *)&address, sizeof address)) fail("connect");
    if (setsockopt(c->wire, IPPROTO_TCP, TCP_NODELAY, &on, sizeof on)) fail("setsockopt");
    struct epoll_event event = {.events = EPOLLIN, .data.ptr = c};
    if (epoll_ctl(poll, EPOLL_CTL_ADD, c->wire, &event)) fail("epoll_ctl");
    /* Otherwise all connections would reach their last request together. */
    c->left = c->is_new ? batch - (int)((long)c->place * batch / connections) : batch;
    c->is_new = 0;
}

static void ask(struct worker *w, int poll, struct connection *c, int is_blocked) {
    c->due = due(c->place, c->begun++);
    c->start = now();
    c->is_blocked = is_blocked;
    c->is_first = c->wire < 0;
    if (c->is_first) { dial(poll, c); w->dials++; }
    const char *text = c->left == 1 ? LAST : KEEP;
    size_t size = c->left == 1 ? sizeof LAST - 1 : sizeof KEEP - 1;
    c->used = 0;
    c->is_busy = 1;
    if (send(c->wire, text, size, MSG_NOSIGNAL) != (ssize_t)size) fail("send");
    c->sent = now();
}

static void answered(struct worker *w, int poll, struct connection *c, long long time) {
    w->samples[w->done++] = (struct sample){
        .latency = time - c->due, .own = time - (c->is_blocked ? c->due : c->start), .late = c->is_blocked ? 0 : c->start - c->due,
        .answer = time - c->sent, .is_first = c->is_first};
    w->blocked += c->is_blocked;
    c->is_busy = 0;
    if (!--c->left) { close(c->wire); c->wire = -1; }
    if (c->begun < c->asked) ask(w, poll, c, 1);
}

static void *work(void *data) {
    struct worker *w = data;
    pin(w->number);
    int poll = epoll_create1(EPOLL_CLOEXEC);
    if (poll < 0) fail("epoll_create1");
    struct connection *all = calloc(w->count, sizeof *all);
    if (!all) fail("calloc");
    for (int i = 0; i < w->count; i++) { all[i].wire = -1; all[i].is_new = 1; all[i].place = i * threads + w->number; }
    struct epoll_event events[64];
    if (pthread_barrier_wait(&barrier) == PTHREAD_BARRIER_SERIAL_THREAD) begin = now() + 2000000;
    pthread_barrier_wait(&barrier);
    long next = 0;
    long long last = begin;
    while (w->done < w->total) {
        if (next < w->total) {
            struct connection *c = &all[next % w->count];
            if (now() >= due(c->place, next / w->count)) {
                next++;
                c->asked++;
                if (!c->is_busy) ask(w, poll, c, 0);
            }
        }
        int ready = epoll_wait(poll, events, 64, 0);
        if (ready < 0 && errno != EINTR) fail("epoll_wait");
        long long time = now();
        if (ready <= 0) {
            if (time - last > 10000000000LL) { fprintf(stderr, "no answer for ten seconds\n"); exit(1); }
            continue;
        }
        last = time;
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
            if (memcmp(c->data, "HTTP/1.1 200 ", 13)) { fprintf(stderr, "bad status\n"); exit(1); }
            answered(w, poll, c, time);
        }
    }
    w->end = now();
    for (int i = 0; i < w->count; i++) if (all[i].wire >= 0) close(all[i].wire);
    close(poll);
    free(all);
    return NULL;
}

static int order(const void *a, const void *b) { long long x = *(const long long *)a, y = *(const long long *)b; return (x > y) - (x < y); }

static double at(const long long *values, long count, double part) { long i = (long)(count * part); return count ? values[i < count ? i : count - 1] / 1e6 : 0; }

static void show(const char *name, long long *values, long count) {
    qsort(values, count, sizeof *values, order);
    printf(", \"%s_ms\": [%.6f, %.6f, %.6f, %.6f, %.6f]", name, at(values, count, 0.5), at(values, count, 0.9), at(values, count, 0.99), at(values, count, 0.999), at(values, count, 1));
}

int main(int count, char **arguments) {
    if (count != 7) return 2;
    address = (struct sockaddr_in){.sin_family = AF_INET, .sin_port = htons(atoi(arguments[1])), .sin_addr = {htonl(INADDR_LOOPBACK)}};
    connections = atoi(arguments[2]); batch = atoi(arguments[3]); rate = atoll(arguments[4]); threads = atoi(arguments[6]);
    long per = atol(arguments[5]) / connections, done = 0, dials = 0, blocked = 0;
    struct worker *workers = calloc(threads, sizeof *workers);
    if (!workers || per < 1 || connections < threads) return 2;
    pthread_barrier_init(&barrier, NULL, threads);
    for (int i = 0; i < threads; i++) {
        struct worker *w = &workers[i];
        w->number = i;
        w->count = connections / threads + (i < connections % threads);
        w->total = per * w->count;
        w->samples = malloc(w->total * sizeof *w->samples);
        if (!w->samples) fail("malloc");
        /* So that the first requests do not wait for memory. */
        memset(w->samples, 1, w->total * sizeof *w->samples);
        if (pthread_create(&w->thread, NULL, work, w)) fail("pthread_create");
    }
    long long end = 0;
    for (int i = 0; i < threads; i++) {
        pthread_join(workers[i].thread, NULL);
        done += workers[i].done; dials += workers[i].dials; blocked += workers[i].blocked;
        if (workers[i].end > end) end = workers[i].end;
    }
    long long *values = calloc(done + 1, sizeof *values);
    if (!values) fail("calloc");
    double seconds = (end - begin) / 1e9;
    printf("{\"errors\": 0, \"requests\": %ld, \"connections\": %ld, \"blocked\": %ld, \"seconds\": %.6f, \"rps\": %.0f", done, dials, blocked, seconds, done / seconds);
    for (int part = 0; part < 6; part++) {
        static const char *const names[] = {"due", "own", "late", "answer", "first", "kept"};
        long n = 0;
        for (int i = 0; i < threads; i++) for (long k = 0; k < workers[i].done; k++) {
            const struct sample *s = &workers[i].samples[k];
            if (part == 0) values[n++] = s->latency;
            else if (part == 1 || (part == 4 && s->is_first) || (part == 5 && !s->is_first)) values[n++] = s->own;
            else if (part == 2) values[n++] = s->late;
            else if (part == 3) values[n++] = s->answer;
        }
        show(names[part], values, n);
    }
    printf("}\n");
    return 0;
}
