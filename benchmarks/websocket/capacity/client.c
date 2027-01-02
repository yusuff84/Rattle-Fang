// Native WebSocket echo load for one server process on Linux loopback.
//
// Each session has at most one outstanding frame and belongs to one event loop.
// Without a rate, a session sends its next frame as soon as the reply is valid.
// With a rate, frame n is due at n / rate on session n % sessions. A late reply
// never moves a later due time, and latency counts from the due time.
//
// KIND+NS spends NS more nanoseconds of client CPU time on each reply. If that
// does not lower the rate, the client was not the limit.
//
// idle sends no frames. RATE@ACTIVE sends them on the first ACTIVE sessions only.
// /BATCHxCONNECTIONS adds GET /health on THREADS more threads: each connection
// carries BATCH requests, one at a time, and is then replaced. The latency of its
// first request includes the connect. Here +NS is client work for each answer.
// @RATE offers the requests at a constant rate to any free connection, and their
// latency counts from the due time.
//
// Usage: client PORT PID SESSIONS THREADS WARM_MS MEASURE_MS KIND[:RATE[@ACTIVE]|+NS][/BATCHxCONNECTIONS[@RATE|+NS]]...
#include <arpa/inet.h>
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <inttypes.h>
#include <netinet/tcp.h>
#include <pthread.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/epoll.h>
#include <sys/prctl.h>
#include <sys/socket.h>
#include <time.h>
#include <unistd.h>

#define SECOND INT64_C(1000000000)
#define TIMEOUT (5 * SECOND)
#define EVENTS 64
#define MAX_PAYLOAD 64
#define MAX_TASKS 256
#define CPUS 4
// Log-linear buckets: exact below 128 ns, then at most 1/128 wide.
#define SUB 128
#define BUCKETS (SUB * 36)

struct histogram { uint64_t count, sum, max, buckets[BUCKETS]; };

struct session {
    int fd;
    bool busy;
    int have;          // Reply bytes received so far.
    int64_t next;      // Paced: number of this session's next frame.
    int64_t due, sent;
    uint64_t serial;
    uint8_t reply[2 + MAX_PAYLOAD], expected[2 + MAX_PAYLOAD];
};

struct phase {
    const char *name;
    uint8_t opcode, answer;
    int payload;
    int64_t rate, extra;
    int active, batch, connections;
    int64_t web_rate, web_extra;
};

struct web {
    bool busy;
    int fd, left, have;
    int64_t start;
    char reply[1024];
};

struct web_loop {
    pthread_t thread;
    int index, poll, outstanding;
    int64_t cursor;    // Paced: next global request number of this loop.
    struct histogram latency, late;
    uint64_t completed, waited, missed, run;
};

struct loop {
    pthread_t thread;
    int index, poll, outstanding;
    uint64_t random;
    int64_t cursor;    // Paced: next global frame number of this loop.
    struct histogram latency, late;
    uint64_t completed, waited, missed, waits;
};

static struct session *sessions;
static struct loop *loops;
static struct web_loop *web_loops;
static int count, threads, server_port;
static struct phase phase;
static int64_t begin, from, until;
static pthread_barrier_t barrier;
static bool finished;

static void fatal(const char *what) { perror(what); exit(EXIT_FAILURE); }
static void broken(const char *what) { fprintf(stderr, "%s\n", what); exit(EXIT_FAILURE); }

static int64_t clock_ns(clockid_t clock) {
    struct timespec t;
    if (clock_gettime(clock, &t)) fatal("clock_gettime");
    return t.tv_sec * SECOND + t.tv_nsec;
}
static int64_t now(void) { return clock_ns(CLOCK_MONOTONIC); }

static void sleep_until(int64_t time) {
    struct timespec t = {.tv_sec = time / SECOND, .tv_nsec = time % SECOND};
    while (clock_nanosleep(CLOCK_MONOTONIC, TIMER_ABSTIME, &t, NULL) == EINTR) {}
}

static int bucket(uint64_t value) {
    if (value < SUB) return (int)value;
    int shift = 63 - __builtin_clzll(value) - 7;
    int index = (shift + 1) * SUB + (int)((value >> shift) - SUB);
    return index < BUCKETS ? index : BUCKETS - 1;
}

static uint64_t upper(int index) {
    if (index < SUB) return (uint64_t)index;
    int shift = index / SUB - 1;
    return ((uint64_t)(index % SUB + SUB + 1) << shift) - 1;
}

static void record(struct histogram *h, int64_t value) {
    uint64_t v = value > 0 ? (uint64_t)value : 0;
    h->count++;
    h->sum += v;
    if (v > h->max) h->max = v;
    h->buckets[bucket(v)]++;
}

static void merge(struct histogram *into, const struct histogram *h) {
    into->count += h->count;
    into->sum += h->sum;
    if (h->max > into->max) into->max = h->max;
    for (int i = 0; i < BUCKETS; ++i) into->buckets[i] += h->buckets[i];
}

static uint64_t percentile(const struct histogram *h, double p) {
    uint64_t rank = (uint64_t)(p * (double)h->count), seen = 0;
    if ((double)rank < p * (double)h->count) rank++;
    if (!h->count) return 0;
    for (int i = 0; i < BUCKETS; ++i) {
        seen += h->buckets[i];
        if (seen >= rank) return upper(i) < h->max ? upper(i) : h->max;
    }
    return h->max;
}

// The mask only has to vary here. RFC 6455 asks real clients for strong entropy.
static uint32_t next_mask(struct loop *loop) {
    loop->random ^= loop->random << 13;
    loop->random ^= loop->random >> 7;
    loop->random ^= loop->random << 17;
    return (uint32_t)(loop->random >> 16);
}

static void transmit(struct loop *loop, struct session *s, int64_t due) {
    uint8_t frame[6 + MAX_PAYLOAD];
    int size = phase.payload;
    uint8_t *payload = s->expected + 2;
    // Each frame differs, so a reply to an earlier frame cannot pass.
    uint64_t serial = ++s->serial;
    for (int i = 0; i < 16; ++i, serial >>= 4) payload[i] = (uint8_t)('a' + (serial & 15));
    s->expected[0] = 0x80 | phase.answer;
    s->expected[1] = (uint8_t)size;
    frame[0] = 0x80 | phase.opcode;
    frame[1] = 0x80 | (uint8_t)size;
    uint32_t mask = next_mask(loop);
    memcpy(frame + 2, &mask, 4);
    for (int i = 0; i < size; i += 4) {
        uint32_t word;
        memcpy(&word, payload + i, 4);
        word ^= mask;
        memcpy(frame + 6 + i, &word, 4);
    }
    int64_t start = now();
    s->sent = start;
    s->due = phase.rate ? due : start;
    s->busy = true;
    s->have = 0;
    loop->outstanding++;
    if (send(s->fd, frame, (size_t)(6 + size), MSG_NOSIGNAL) != 6 + size) fatal("send frame");
}

static int64_t due_time(int64_t number) { return begin + (int64_t)((__int128)number * SECOND / phase.rate); }

static void receive(struct loop *loop, struct session *s) {
    int size = 2 + phase.payload;
    ssize_t got = recv(s->fd, s->reply + s->have, (size_t)(size - s->have), 0);
    if (got < 0 && errno == EAGAIN) return;
    if (got <= 0) fatal("receive reply");
    if (!s->busy) broken("unexpected bytes from the server");
    s->have += (int)got;
    if (s->have < size) return;
    int64_t end = now();
    if (memcmp(s->reply, s->expected, (size_t)size)) broken("incorrect echo or pong");
    s->busy = false;
    loop->outstanding--;
    if (end >= from && end < until) loop->completed++;
    if (phase.rate ? s->due >= from && s->due < until : end >= from && end < until) record(&loop->latency, end - s->due);
    if (!phase.rate) {
        while (phase.extra && now() - end < phase.extra) {}
        if (end < until) transmit(loop, s, 0);
        return;
    }
    // A frame of this session that became due while it waited. Unsent at the end, it is missed.
    int64_t due = due_time(s->next);
    if (end < until && s->next < loop->cursor) {
        s->next += phase.active;
        loop->waited += due >= from;
        transmit(loop, s, due);
    }
}

static void pace(struct loop *loop) {
    for (;;) {
        int64_t due = due_time(loop->cursor);
        if (due >= until || due > now()) return;
        struct session *s = &sessions[loop->cursor % phase.active];
        int64_t number = loop->cursor;
        loop->cursor += threads;
        // A busy session sends this frame after its reply.
        if (s->busy || s->next != number) continue;
        s->next += phase.active;
        transmit(loop, s, due);
        // A frame that waited for its session's reply is not late because of the client, so only these count.
        if (due >= from) record(&loop->late, s->sent - due);
    }
}

static void serve_phase(struct loop *loop) {
    struct epoll_event events[EVENTS];
    loop->cursor = loop->index;
    for (int i = loop->index; i < phase.active; i += threads) {
        sessions[i].next = i;
        if (!phase.rate) transmit(loop, &sessions[i], 0);
    }
    for (;;) {
        if (phase.rate) pace(loop);
        int64_t time = now(), wait = SECOND / 10;
        if (time >= until && !loop->outstanding) break;
        if (time >= until + TIMEOUT) broken("replies are missing after the phase");
        if (phase.rate && time < until) {
            wait = due_time(loop->cursor) - time;
            if (wait > until - time) wait = until - time;
            if (wait < 0) wait = 0;
        }
        struct timespec limit = {.tv_sec = wait / SECOND, .tv_nsec = wait % SECOND};
        int ready = epoll_pwait2(loop->poll, events, EVENTS, &limit, NULL);
        if (ready < 0 && errno != EINTR) fatal("epoll_pwait2");
        loop->waits++;
        for (int i = 0; i < ready; ++i) receive(loop, events[i].data.ptr);
    }
    for (int i = loop->index; phase.rate && i < phase.active; i += threads) {
        for (; due_time(sessions[i].next) < until; sessions[i].next += phase.active) {
            loop->missed += due_time(sessions[i].next) >= from;
        }
    }
}

static void *work(void *argument) {
    struct loop *loop = argument;
    if (prctl(PR_SET_TIMERSLACK, 1UL)) fatal("timer slack");
    for (;;) {
        pthread_barrier_wait(&barrier);
        if (finished) return NULL;
        serve_phase(loop);
        pthread_barrier_wait(&barrier);
    }
}

static int dial(int port) {
    struct sockaddr_in address = {.sin_family = AF_INET, .sin_port = htons((uint16_t)port),
        .sin_addr.s_addr = htonl(INADDR_LOOPBACK)};
    int one = 1, fd = socket(AF_INET, SOCK_STREAM | SOCK_CLOEXEC, 0);
    if (fd < 0 || connect(fd, (struct sockaddr *)&address, sizeof address)) fatal("connect");
    if (setsockopt(fd, IPPROTO_TCP, TCP_NODELAY, &one, sizeof one)) fatal("TCP_NODELAY");
    return fd;
}

static void ask(struct web_loop *loop, struct web *web, int64_t due) {
    static const char request[] = "GET /health HTTP/1.1\r\nHost: localhost\r\n\r\n",
        last[] = "GET /health HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n";
    web->start = phase.web_rate ? due : now();
    web->have = 0;
    web->busy = true;
    loop->outstanding++;
    if (web->fd < 0) {
        web->fd = dial(server_port);
        web->left = phase.batch;
        struct epoll_event event = {.events = EPOLLIN, .data.ptr = web};
        if (epoll_ctl(loop->poll, EPOLL_CTL_ADD, web->fd, &event)) fatal("epoll_ctl");
    }
    const char *text = web->left == 1 ? last : request;
    size_t size = web->left == 1 ? sizeof last - 1 : sizeof request - 1;
    if (send(web->fd, text, size, MSG_NOSIGNAL) != (ssize_t)size) fatal("send request");
}

static int64_t web_due(int64_t number) { return begin + (int64_t)((__int128)number * SECOND / phase.web_rate); }

static void answer(struct web_loop *loop, struct web *web) {
    ssize_t got = recv(web->fd, web->reply + web->have, sizeof web->reply - 1 - (size_t)web->have, MSG_DONTWAIT);
    if (got < 0 && errno == EAGAIN) return;
    if (got <= 0) broken("the server closed before its answer");
    web->have += (int)got;
    web->reply[web->have] = 0;
    char *body = strstr(web->reply, "\r\n\r\n");
    if (body && strlen(body) < 6) body = NULL;
    if (!body) {
        if (web->have == sizeof web->reply - 1) broken("the HTTP answer is too long");
        return;
    }
    int64_t end = now();
    if (strncmp(web->reply, "HTTP/1.1 200 ", 13) || !strcasestr(web->reply, "\r\ncontent-length: 2\r\n") || strcmp(body + 4, "ok")) {
        broken("incorrect HTTP answer");
    }
    web->busy = false;
    loop->outstanding--;
    if (end >= from && end < until) loop->completed++;
    int64_t at = phase.web_rate ? web->start : end;
    if (at >= from && at < until) record(&loop->latency, end - web->start);
    while (phase.web_extra && now() - end < phase.web_extra) {}
    if (--web->left == 0) {
        close(web->fd);
        web->fd = -1;
    }
    if (end >= until) return;
    if (!phase.web_rate) {
        ask(loop, web, 0);
        return;
    }
    // A request that became due while every connection was busy.
    int64_t due = web_due(loop->cursor);
    if (due > end || due >= until) return;
    loop->cursor += threads;
    loop->waited += due >= from;
    ask(loop, web, due);
}

static void pace_web(struct web_loop *loop, struct web *webs, int own) {
    for (int i = 0; i < own; ++i) {
        int64_t due = web_due(loop->cursor), time = now();
        if (time >= until || due > time) return;
        if (webs[i].busy) continue;
        loop->cursor += threads;
        if (due >= from) record(&loop->late, time - due);
        ask(loop, &webs[i], due);
    }
}

static void serve_web(struct web_loop *loop) {
    struct epoll_event events[EVENTS];
    int own = phase.connections / threads;
    struct web *webs = calloc((size_t)own, sizeof *webs);
    if (!webs) fatal("allocation");
    // The sessions may warm up before the first request.
    sleep_until(begin);
    for (int i = 0; i < own; ++i) {
        webs[i].fd = -1;
        if (!phase.web_rate) ask(loop, &webs[i], 0);
    }
    loop->cursor = loop->index;
    uint64_t before = 0;
    bool counted = false;
    for (;;) {
        if (phase.web_rate) pace_web(loop, webs, own);
        int64_t time = now(), wait = SECOND / 10;
        if (!loop->outstanding && (!phase.web_rate || time >= until)) break;
        if (!counted && time >= from) {
            before = (uint64_t)clock_ns(CLOCK_THREAD_CPUTIME_ID);
            counted = true;
        }
        if (time >= until + TIMEOUT) broken("HTTP answers are missing after the phase");
        if (phase.web_rate && time < until) {
            wait = web_due(loop->cursor) - time;
            if (wait > until - time) wait = until - time;
            // Overdue with every connection busy: only an answer can help.
            if (wait <= 0) wait = loop->outstanding == own ? SECOND / 10 : 0;
        }
        struct timespec limit = {.tv_sec = wait / SECOND, .tv_nsec = wait % SECOND};
        int ready = epoll_pwait2(loop->poll, events, EVENTS, &limit, NULL);
        if (ready < 0 && errno != EINTR) fatal("epoll_pwait2");
        for (int i = 0; i < ready; ++i) answer(loop, events[i].data.ptr);
    }
    loop->run = (uint64_t)clock_ns(CLOCK_THREAD_CPUTIME_ID) - before;
    for (; phase.web_rate && web_due(loop->cursor) < until; loop->cursor += threads) loop->missed += web_due(loop->cursor) >= from;
    for (int i = 0; i < own; ++i) if (webs[i].fd >= 0) close(webs[i].fd);
    free(webs);
}

static void *web_work(void *argument) {
    struct web_loop *loop = argument;
    if (prctl(PR_SET_TIMERSLACK, 1UL)) fatal("timer slack");
    for (;;) {
        pthread_barrier_wait(&barrier);
        if (finished) return NULL;
        if (phase.batch) serve_web(loop);
        pthread_barrier_wait(&barrier);
    }
}

static void connect_session(struct session *s, int port) {
    static const char request[] = "GET /echo HTTP/1.1\r\nHost: localhost\r\nConnection: Upgrade\r\nUpgrade: websocket\r\n"
        "Sec-WebSocket-Version: 13\r\nSec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\n\r\n";
    char head[2048];
    size_t have = 0;
    s->fd = dial(port);
    if (send(s->fd, request, sizeof request - 1, MSG_NOSIGNAL) != sizeof request - 1) fatal("send upgrade");
    while (have < 4 || memcmp(head + have - 4, "\r\n\r\n", 4)) {
        if (have == sizeof head - 1 || recv(s->fd, head + have, 1, 0) != 1) broken("incomplete upgrade response");
        have++;
    }
    head[have] = 0;
    if (strncmp(head, "HTTP/1.1 101 ", 13) || !strstr(head, "s3pPLMBiTxaQ9kYGzzhZRbK+xOo=")) broken("upgrade was refused");
    if (fcntl(s->fd, F_SETFL, O_NONBLOCK)) fatal("O_NONBLOCK");
}

struct task { int id; uint64_t run, wait, slices, voluntary, forced; };
struct usage { int64_t start, end; int tasks; uint64_t rss_kib; struct task task[MAX_TASKS]; };
struct cpu_time { uint64_t busy, total; };

static size_t slurp(const char *path, char *text, size_t size) {
    int fd = open(path, O_RDONLY | O_CLOEXEC);
    if (fd < 0) return 0;
    ssize_t got = read(fd, text, size - 1);
    close(fd);
    if (got < 0) got = 0;
    text[got] = 0;
    return (size_t)got;
}

static uint64_t field(const char *text, const char *name) {
    const char *at = strstr(text, name);
    return at ? strtoull(at + strlen(name), NULL, 10) : 0;
}

static int by_id(const void *a, const void *b) { return ((const struct task *)a)->id - ((const struct task *)b)->id; }

static void observe(const char *pid, struct usage *usage) {
    char path[128], text[8192];
    usage->start = now();
    usage->tasks = 0;
    snprintf(path, sizeof path, "/proc/%s/status", pid);
    slurp(path, text, sizeof text);
    usage->rss_kib = field(text, "VmRSS:");
    snprintf(path, sizeof path, "/proc/%s/task", pid);
    DIR *directory = opendir(path);
    if (!directory) fatal("open process tasks");
    for (struct dirent *entry; (entry = readdir(directory));) {
        if (entry->d_name[0] == '.') continue;
        if (usage->tasks == MAX_TASKS) broken("too many tasks");
        struct task *task = &usage->task[usage->tasks];
        task->id = atoi(entry->d_name);
        snprintf(path, sizeof path, "/proc/%s/task/%d/schedstat", pid, task->id);
        if (!slurp(path, text, sizeof text)) continue;
        if (sscanf(text, "%" SCNu64 " %" SCNu64 " %" SCNu64, &task->run, &task->wait, &task->slices) != 3) broken("task schedstat");
        snprintf(path, sizeof path, "/proc/%s/task/%d/status", pid, task->id);
        if (!slurp(path, text, sizeof text)) continue;
        task->voluntary = field(text, "\nvoluntary_ctxt_switches:");
        task->forced = field(text, "\nnonvoluntary_ctxt_switches:");
        usage->tasks++;
    }
    closedir(directory);
    qsort(usage->task, (size_t)usage->tasks, sizeof *usage->task, by_id);
    usage->end = now();
}

static void machine(struct cpu_time cpus[CPUS]) {
    char text[16384];
    slurp("/proc/stat", text, sizeof text);
    for (int cpu = 0; cpu < CPUS; ++cpu) {
        char name[16];
        uint64_t v[8] = {0};
        snprintf(name, sizeof name, "\ncpu%d ", cpu);
        char *at = strstr(text, name);
        if (at) at += strlen(name);
        cpus[cpu] = (struct cpu_time){0};
        for (int i = 0; at && i < 8; ++i) {
            v[i] = strtoull(at, &at, 10);
            cpus[cpu].total += v[i];
        }
        cpus[cpu].busy = cpus[cpu].total - v[3] - v[4];
    }
}

static void print_usage(const char *name, const struct usage *a, const struct usage *b) {
    struct task sum = {0};
    int i = 0, j = 0, unmatched = 0;
    while (i < a->tasks || j < b->tasks) {
        if (j == b->tasks || (i < a->tasks && a->task[i].id < b->task[j].id)) { unmatched++; i++; continue; }
        // A task that started in the window counts from zero.
        struct task zero = {0};
        const struct task *old = i < a->tasks && a->task[i].id == b->task[j].id ? &a->task[i++] : &zero;
        unmatched += old == &zero;
        sum.run += b->task[j].run - old->run;
        sum.wait += b->task[j].wait - old->wait;
        sum.slices += b->task[j].slices - old->slices;
        sum.voluntary += b->task[j].voluntary - old->voluntary;
        sum.forced += b->task[j].forced - old->forced;
        j++;
    }
    printf("\"%s\":{\"run_ns\":%" PRIu64 ",\"wait_ns\":%" PRIu64 ",\"slices\":%" PRIu64 ",\"voluntary\":%" PRIu64
        ",\"forced\":%" PRIu64 ",\"tasks\":%d,\"unmatched_tasks\":%d,\"rss_kib\":%" PRIu64 ",\"window_ns\":%" PRId64
        ",\"snapshot_ns\":%" PRId64 "}", name, sum.run, sum.wait, sum.slices, sum.voluntary, sum.forced, b->tasks, unmatched,
        b->rss_kib, b->start - a->start, (a->end - a->start) + (b->end - b->start));
}

static void print_histogram(const char *name, const struct histogram *h) {
    printf("\"%s\":{\"count\":%" PRIu64 ",\"mean_ns\":%.1f,\"p50_ns\":%" PRIu64 ",\"p95_ns\":%" PRIu64 ",\"p99_ns\":%" PRIu64
        ",\"p999_ns\":%" PRIu64 ",\"max_ns\":%" PRIu64 ",\"buckets\":[", name, h->count,
        h->count ? (double)h->sum / (double)h->count : 0.0, percentile(h, .5), percentile(h, .95), percentile(h, .99),
        percentile(h, .999), h->max);
    bool first = true;
    for (int i = 0; i < BUCKETS; ++i) {
        if (!h->buckets[i]) continue;
        printf("%s[%" PRIu64 ",%" PRIu64 "]", first ? "" : ",", upper(i), h->buckets[i]);
        first = false;
    }
    printf("]}");
}

static void prepare(const char *word) {
    char name[16];
    long long rate = 0, extra = 0, web_extra = 0, web_rate = 0;
    int active = count, batch = 0, connections = 0;
    const char *web = strchr(word, '/');
    if (sscanf(word, "%15[a-z]:%lld@%d", name, &rate, &active) == 1) sscanf(word, "%15[a-z]+%lld", name, &extra);
    if (web && sscanf(web, "/%dx%d@%lld", &batch, &connections, &web_rate) < 2) broken("invalid HTTP load");
    if (web && !web_rate) sscanf(web, "/%dx%d+%lld", &batch, &connections, &web_extra);
    if (rate < 0 || extra < 0 || web_extra < 0 || web_rate < 0) broken("invalid phase");
    if (web && (batch < 1 || batch > 100 || connections < threads || connections % threads)) broken("invalid HTTP load");
    if (!strcmp(name, "text")) phase = (struct phase){.name = "text", .opcode = 1, .answer = 1, .payload = 64};
    else if (!strcmp(name, "binary")) phase = (struct phase){.name = "binary", .opcode = 2, .answer = 2, .payload = 64};
    else if (!strcmp(name, "ping")) phase = (struct phase){.name = "ping", .opcode = 9, .answer = 10, .payload = 16};
    else if (!strcmp(name, "idle")) { phase = (struct phase){.name = "idle"}; active = 0; rate = extra = 0; }
    else broken("unknown phase");
    if (phase.opcode && (active < threads || active > count || active % threads)) broken("invalid number of active sessions");
    phase.active = active;
    phase.batch = batch;
    phase.connections = connections;
    phase.web_extra = web_extra;
    phase.web_rate = web_rate;
    phase.rate = rate;
    phase.extra = extra;
}

int main(int words, char **word) {
    if (words < 8) broken("usage: client PORT PID SESSIONS THREADS WARM_MS MEASURE_MS KIND[:RATE|+NS]...");
    int port = atoi(word[1]);
    const char *pid = word[2];
    count = atoi(word[3]);
    threads = atoi(word[4]);
    int64_t warm = atoll(word[5]) * 1000000, measure = atoll(word[6]) * 1000000;
    if (port <= 0 || atoi(pid) <= 0 || threads <= 0 || count < 0 || count % threads || warm < 0 || measure <= 0) broken("invalid arguments");
    server_port = port;
    sessions = calloc((size_t)count + 1, sizeof *sessions);
    web_loops = calloc((size_t)threads, sizeof *web_loops);
    loops = calloc((size_t)threads, sizeof *loops);
    static struct usage server[2], client[2];
    if (!sessions || !loops || !web_loops) fatal("allocation");
    for (int t = 0; t < threads; ++t) {
        loops[t].index = web_loops[t].index = t;
        if ((web_loops[t].poll = epoll_create1(EPOLL_CLOEXEC)) < 0) fatal("epoll_create1");
        loops[t].random = UINT64_C(0x9e3779b97f4a7c15) * (uint64_t)(t + 1);
        if ((loops[t].poll = epoll_create1(EPOLL_CLOEXEC)) < 0) fatal("epoll_create1");
    }
    for (int i = 0; i < count; ++i) {
        connect_session(&sessions[i], port);
        memset(sessions[i].expected + 2, 'x', MAX_PAYLOAD);
        struct epoll_event event = {.events = EPOLLIN, .data.ptr = &sessions[i]};
        if (epoll_ctl(loops[i % threads].poll, EPOLL_CTL_ADD, sessions[i].fd, &event)) fatal("epoll_ctl");
    }
    if (pthread_barrier_init(&barrier, NULL, 2 * (unsigned)threads + 1)) broken("barrier");
    for (int t = 0; t < threads; ++t) if (pthread_create(&loops[t].thread, NULL, work, &loops[t]) ||
        pthread_create(&web_loops[t].thread, NULL, web_work, &web_loops[t])) broken("thread");
    for (int p = 7; p < words; ++p) {
        prepare(word[p]);
        for (int t = 0; t < threads; ++t) {
            struct loop *loop = &loops[t];
            memset(&loop->latency, 0, sizeof loop->latency);
            memset(&loop->late, 0, sizeof loop->late);
            loop->completed = loop->waited = loop->missed = loop->waits = 0;
            memset(&web_loops[t].latency, 0, sizeof web_loops[t].latency);
            memset(&web_loops[t].late, 0, sizeof web_loops[t].late);
            web_loops[t].completed = web_loops[t].waited = web_loops[t].missed = web_loops[t].run = 0;
        }
        struct cpu_time cpus[2][CPUS];
        begin = now() + 5000000;
        from = begin + warm;
        until = from + measure;
        pthread_barrier_wait(&barrier);
        sleep_until(from);
        observe(pid, &server[0]);
        observe("self", &client[0]);
        machine(cpus[0]);
        sleep_until(until);
        observe(pid, &server[1]);
        observe("self", &client[1]);
        machine(cpus[1]);
        pthread_barrier_wait(&barrier);
        static struct histogram latency, late;
        memset(&latency, 0, sizeof latency);
        memset(&late, 0, sizeof late);
        uint64_t completed = 0, waited = 0, missed = 0, waits = 0;
        for (int t = 0; t < threads; ++t) {
            merge(&latency, &loops[t].latency);
            merge(&late, &loops[t].late);
            completed += loops[t].completed;
            waited += loops[t].waited;
            missed += loops[t].missed;
            waits += loops[t].waits;
        }
        static struct histogram web, web_late;
        memset(&web, 0, sizeof web);
        memset(&web_late, 0, sizeof web_late);
        uint64_t answers = 0, web_run = 0, web_waited = 0, web_missed = 0;
        for (int t = 0; t < threads; ++t) {
            merge(&web, &web_loops[t].latency);
            merge(&web_late, &web_loops[t].late);
            answers += web_loops[t].completed;
            web_waited += web_loops[t].waited;
            web_missed += web_loops[t].missed;
            web_run += web_loops[t].run;
        }
        printf("{\"kind\":\"%s\",\"offered\":%" PRId64 ",\"extra_ns\":%" PRId64 ",\"measure_ns\":%" PRId64 ",\"completed\":%" PRIu64
            ",\"waited\":%" PRIu64 ",\"missed\":%" PRIu64 ",\"client_waits\":%" PRIu64 ",",
            phase.name, phase.rate, phase.extra, measure, completed, waited, missed, waits);
        print_usage("server", &server[0], &server[1]);
        printf(",");
        print_usage("client", &client[0], &client[1]);
        printf(",\"cpu_busy\":[");
        for (int cpu = 0; cpu < CPUS; ++cpu) {
            uint64_t total = cpus[1][cpu].total - cpus[0][cpu].total;
            printf("%s%.4f", cpu ? "," : "", total ? (double)(cpus[1][cpu].busy - cpus[0][cpu].busy) / (double)total : 0.0);
        }
        printf("],");
        print_histogram("latency", &latency);
        printf(",");
        print_histogram("late", &late);
        if (phase.batch) {
            printf(",\"http\":{\"batch\":%d,\"connections\":%d,\"extra_ns\":%" PRId64 ",\"completed\":%" PRIu64 ",\"run_ns\":%" PRIu64
                ",\"offered\":%" PRId64 ",\"waited\":%" PRIu64 ",\"missed\":%" PRIu64 ",",
                phase.batch, phase.connections, phase.web_extra, answers, web_run, phase.web_rate, web_waited, web_missed);
            print_histogram("latency", &web);
            printf(",");
            print_histogram("late", &web_late);
            printf("}");
        }
        printf(",\"active\":%d", phase.active);
        printf("}\n");
        fflush(stdout);
    }
    finished = true;
    pthread_barrier_wait(&barrier);
    for (int t = 0; t < threads; ++t) {
        pthread_join(loops[t].thread, NULL);
        pthread_join(web_loops[t].thread, NULL);
    }
    for (int i = 0; i < count; ++i) close(sessions[i].fd);
    return 0;
}
