/* An open loop with exact times. The threads never sleep: each one sends a request when it is due and polls for the answers.
 * The schedule is that of the official client: the connections take turns at a constant rate, and the first ones are shorter.
 * "server" counts from the send of a request until the kernel puts its response into the socket of this client, as in benchmarks/apart.py.
 * "due" counts to the same time, but from the time when the request was due. "seen" counts from the send until this client has the response.
 * "scheduled" is the time since the due time for a client without any delay of its own, again as in benchmarks/apart.py.
 * "late" is the time by which this client itself sent too late. A request that waited for the previous response is not late.
 * Arguments: port, connections, requests per connection, requests per second, requests, threads, 1 for receive times or 0 without them,
 * 0 for the first connections of the official client or 1 to spread the later ones evenly.
 * Each thread has its own CPU. */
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

struct connection { int wire, place, left, used, is_busy, is_first, is_blocked, is_new; long asked, begun; long long due, start, sent, done; char data[512]; };
struct sample { long long due, scheduled, server, seen, late, dial; int is_first; };
struct worker { pthread_t thread; int number, count; long total, done, dials, blocked; struct sample *samples; long long end; };

static struct sockaddr_in address;
static pthread_barrier_t barrier;
static int connections, batch, threads, is_stamped, is_even;
static long long rate, begin, wall;
static const char KEEP[] = "GET /plaintext HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n", LAST[] = "GET /plaintext HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n", BODY[] = "Hello, World!";

static void fail(const char *what) { perror(what); exit(1); }

static long long now(void) {
    struct timespec time;
    clock_gettime(CLOCK_MONOTONIC, &time);
    return time.tv_sec * 1000000000LL + time.tv_nsec;
}

/* The wall clock minus the monotonic clock: the middle of the closest of several readings. */
static long long offset(void) {
    long long best = 0, width = 1LL << 62;
    for (int i = 0; i < 200; i++) {
        struct timespec time;
        long long before = now();
        clock_gettime(CLOCK_REALTIME, &time);
        long long after = now();
        if (after - before < width) { width = after - before; best = time.tv_sec * 1000000000LL + time.tv_nsec - (before + after) / 2; }
    }
    return best;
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

/* The requests on the first connection. The official rule gives connections / batch neighbors the same number, so they reconnect one after another.
 * The even rule gives neighbors different numbers. Both give the same numbers up to the batch size. */
static int first(int place) {
    if (is_even) return batch - place * batch / (connections < batch ? connections : batch) % batch;
    return batch - (int)((long)place * batch / connections);
}

static void dial(int poll, struct connection *c) {
    int on = 1;
    c->wire = socket(AF_INET, SOCK_STREAM | SOCK_CLOEXEC, 0);
    if (c->wire < 0 || connect(c->wire, (struct sockaddr *)&address, sizeof address)) fail("connect");
    if (setsockopt(c->wire, IPPROTO_TCP, TCP_NODELAY, &on, sizeof on)) fail("setsockopt");
    if (is_stamped && setsockopt(c->wire, SOL_SOCKET, SO_TIMESTAMPNS, &on, sizeof on)) fail("SO_TIMESTAMPNS");
    struct epoll_event event = {.events = EPOLLIN, .data.ptr = c};
    if (epoll_ctl(poll, EPOLL_CTL_ADD, c->wire, &event)) fail("epoll_ctl");
    /* Otherwise all connections would reach their last request together. */
    c->left = c->is_new ? first(c->place) : batch;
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
    c->sent = now();
    if (send(c->wire, text, size, MSG_NOSIGNAL) != (ssize_t)size) fail("send");
}

/* Read what is there. The receive time is that of the last part of the data, on the monotonic clock. */
static ssize_t take(struct connection *c, long long time, long long *arrival) {
    _Alignas(struct cmsghdr) char control[CMSG_SPACE(sizeof(struct timespec))];
    struct iovec data = {.iov_base = c->data + c->used, .iov_len = sizeof c->data - c->used};
    struct msghdr message = {.msg_iov = &data, .msg_iovlen = 1, .msg_control = is_stamped ? control : NULL, .msg_controllen = is_stamped ? sizeof control : 0};
    ssize_t size = recvmsg(c->wire, &message, MSG_DONTWAIT);
    *arrival = time;
    if (size <= 0 || !is_stamped) return size;
    struct cmsghdr *part = CMSG_FIRSTHDR(&message);
    if (!part || part->cmsg_level != SOL_SOCKET || part->cmsg_type != SCM_TIMESTAMPNS) { fprintf(stderr, "no receive time\n"); exit(1); }
    struct timespec stamp;
    memcpy(&stamp, CMSG_DATA(part), sizeof stamp);
    *arrival = stamp.tv_sec * 1000000000LL + stamp.tv_nsec - wall;
    return size;
}

static void answered(struct worker *w, int poll, struct connection *c, long long time, long long arrival) {
    long long connect = c->is_first ? c->sent - c->start : 0;
    c->done = (c->done > c->due ? c->done : c->due) + connect + arrival - c->sent;
    w->samples[w->done++] = (struct sample){
        .due = arrival - c->due, .scheduled = c->done - c->due, .server = arrival - c->sent, .seen = time - c->sent, .late = c->is_blocked ? 0 : c->start - c->due,
        .dial = connect, .is_first = c->is_first};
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
    if (batch > 1) for (int i = 0; i < w->count; i++) { dial(poll, &all[i]); w->dials++; }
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
            long long arrival;
            ssize_t size = take(c, time, &arrival);
            if (size < 0 && errno == EAGAIN) continue;
            if (size <= 0) { fprintf(stderr, "lost a connection\n"); exit(1); }
            c->used += size;
            if (c->used < (int)sizeof BODY - 1 || memcmp(c->data + c->used - (sizeof BODY - 1), BODY, sizeof BODY - 1)) {
                if (c->used == sizeof c->data) { fprintf(stderr, "bad answer\n"); exit(1); }
                continue;
            }
            if (memcmp(c->data, "HTTP/1.1 200 ", 13)) { fprintf(stderr, "bad status\n"); exit(1); }
            answered(w, poll, c, time, arrival);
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
    if (count != 9) return 2;
    address = (struct sockaddr_in){.sin_family = AF_INET, .sin_port = htons(atoi(arguments[1])), .sin_addr = {htonl(INADDR_LOOPBACK)}};
    connections = atoi(arguments[2]); batch = atoi(arguments[3]); rate = atoll(arguments[4]); threads = atoi(arguments[6]); is_stamped = atoi(arguments[7]); is_even = atoi(arguments[8]);
    long per = atol(arguments[5]) / connections, done = 0, dials = 0, blocked = 0;
    struct worker *workers = calloc(threads, sizeof *workers);
    if (!workers || per < 1 || connections < threads) return 2;
    pthread_barrier_init(&barrier, NULL, threads);
    if (is_stamped) {
        /* The kernel takes receive times only while a socket asks for them. It switches them on a moment after the first request. */
        int on = 1, holder = socket(AF_INET, SOCK_DGRAM | SOCK_CLOEXEC, 0);
        if (holder < 0 || setsockopt(holder, SOL_SOCKET, SO_TIMESTAMPNS, &on, sizeof on)) fail("SO_TIMESTAMPNS");
    }
    /* This also gives the server time to notice that the previous run has closed its connections. */
    usleep(20000);
    if (is_stamped) wall = offset();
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
    long long drift = is_stamped ? offset() - wall : 0;
    printf("{\"errors\": 0, \"requests\": %ld, \"connections\": %ld, \"blocked\": %ld, \"seconds\": %.6f, \"rps\": %.0f, \"drift_ns\": %lld", done, dials, blocked, seconds, done / seconds, drift);
    for (int part = 0; part < 8; part++) {
        static const char *const names[] = {"due", "scheduled", "server", "seen", "late", "dial", "first", "kept"};
        long n = 0;
        for (int i = 0; i < threads; i++) for (long k = 0; k < workers[i].done; k++) {
            const struct sample *s = &workers[i].samples[k];
            if (part == 0) values[n++] = s->due;
            else if (part == 1) values[n++] = s->scheduled;
            else if (part == 2 || (part == 6 && s->is_first) || (part == 7 && !s->is_first)) values[n++] = s->server;
            else if (part == 3) values[n++] = s->seen;
            else if (part == 4) values[n++] = s->late;
            else if (part == 5 && s->is_first) values[n++] = s->dial;
        }
        show(names[part], values, n);
    }
    printf("}\n");
    return 0;
}
