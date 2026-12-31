// Send one fixed request over kept connections and compare every response with the expected bytes.
#include <arpa/inet.h>
#include <errno.h>
#include <netinet/tcp.h>
#include <pthread.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <time.h>
#include <unistd.h>

static char request[1 << 20], expected[4096];
static size_t request_size, expected_size;
static int port, per_client, batch, opened;
static const char *failure;
static int64_t *latency;
static pthread_barrier_t barrier;

static int64_t now(void) {
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return t.tv_sec * 1000000000LL + t.tv_nsec;
}

static size_t file(const char *path, char *data, size_t limit) {
    FILE *f = fopen(path, "rb");
    size_t n = f ? fread(data, 1, limit, f) : 0;
    if (f) fclose(f);
    if (!n || n == limit) exit(2);
    return n;
}

static int fail(const char *why) {
    __atomic_store_n(&failure, why, __ATOMIC_RELAXED);
    return -1;
}

static int dial(void) {
    int fd = socket(AF_INET, SOCK_STREAM, 0), one = 1;
    struct sockaddr_in at = {.sin_family = AF_INET, .sin_port = htons(port), .sin_addr.s_addr = htonl(INADDR_LOOPBACK)};
    struct timeval limit = {.tv_sec = 20};
    if (fd < 0 || setsockopt(fd, IPPROTO_TCP, TCP_NODELAY, &one, sizeof one) || setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &limit, sizeof limit) ||
        connect(fd, (struct sockaddr *)&at, sizeof at)) return fail("connect");
    __atomic_add_fetch(&opened, 1, __ATOMIC_RELAXED);
    return fd;
}

static int exchange(int fd) {
    for (size_t sent = 0; sent < request_size;) {
        ssize_t n = send(fd, request + sent, request_size - sent, MSG_NOSIGNAL);
        if (n <= 0) return fail("send");
        sent += n;
    }
    char answer[sizeof expected];
    for (size_t got = 0; got < expected_size;) {
        ssize_t n = recv(fd, answer + got, expected_size - got, 0);
        if (n <= 0) return fail("receive");
        got += n;
    }
    return memcmp(answer, expected, expected_size) ? fail("response") : 0;
}

static void *client(void *index) {
    int64_t *mine = latency + (intptr_t)index * per_client;
    pthread_barrier_wait(&barrier);
    int fd = -1;
    for (int i = 0; i < per_client; i++) {
        int64_t begin = now();
        if (i % batch == 0) {
            if (fd >= 0) close(fd);
            if ((fd = dial()) < 0) return NULL;
        }
        if (exchange(fd)) return NULL;
        mine[i] = now() - begin;
    }
    close(fd);
    return NULL;
}

// Port, clients, requests per client, requests per connection, request file, response file.
int main(int argc, char **argv) {
    if (argc != 7) return 2;
    port = atoi(argv[1]);
    int clients = atoi(argv[2]);
    per_client = atoi(argv[3]);
    batch = atoi(argv[4]);
    request_size = file(argv[5], request, sizeof request);
    expected_size = file(argv[6], expected, sizeof expected);
    latency = calloc((size_t)clients * per_client, sizeof *latency);
    pthread_t *threads = calloc(clients, sizeof *threads);
    pthread_barrier_init(&barrier, NULL, clients + 1);
    for (intptr_t i = 0; i < clients; i++) if (pthread_create(threads + i, NULL, client, (void *)i)) return 2;
    int64_t begin = now();
    pthread_barrier_wait(&barrier);
    for (int i = 0; i < clients; i++) pthread_join(threads[i], NULL);
    int64_t elapsed = now() - begin;
    printf("{\"errors\":[");
    if (failure) printf("\"%s\"", failure);
    printf("],\"connections\":%d,\"elapsed_ns\":%lld,\"latency_ns\":[", opened, (long long)elapsed);
    for (long i = 0; i < (long)clients * per_client; i++) printf("%s%lld", i ? "," : "", (long long)latency[i]);
    printf("]}\n");
    return failure != NULL;
}
