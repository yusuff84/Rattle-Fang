// Connect to one loopback port from every CPU, starting before the server listens, and send one request on each connection.
// Usage: ready port connections-per-thread. Writes one JSON object when every connection has ended.
#define _GNU_SOURCE
#include <arpa/inet.h>
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <pthread.h>
#include <sched.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <time.h>
#include <unistd.h>

#define SECOND 1000000000LL
enum { MAX_THREADS = 64, FIRST_PORT = 10000, STEP = 1000 };

struct attempt { long long start, connected, answered; int fd, port, pending; };
struct side { pthread_t thread; int index, cpu, count; long long refused; struct attempt *attempts; const char *error; };

static struct sockaddr_in server = {.sin_family = AF_INET};

static long long now(void)
{
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return t.tv_sec * SECOND + t.tv_nsec;
}

static void *work(void *argument)
{
    struct side *side = argument;
    static const char request[] = "GET /plaintext HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n";
    cpu_set_t set;
    CPU_ZERO(&set);
    CPU_SET(side->cpu, &set);
    sched_setaffinity(0, sizeof(set), &set);
    // Each thread has its own source address, so the ports never collide and none comes from the range of the kernel.
    struct sockaddr_in local = {.sin_family = AF_INET, .sin_addr.s_addr = htonl(INADDR_LOOPBACK + 1 + side->index)};
    long long limit = now() + 10 * SECOND;
    for (int i = 0; i < side->count;) {
        struct attempt *a = &side->attempts[i];
        int enabled = 1, fd = socket(AF_INET, SOCK_STREAM | SOCK_CLOEXEC | SOCK_NONBLOCK, 0);
        if (fd < 0) { side->error = "socket"; return NULL; }
        setsockopt(fd, SOL_SOCKET, SO_REUSEADDR, &enabled, sizeof(enabled));
        local.sin_port = htons(a->port = FIRST_PORT + side->index * STEP + i);
        if (bind(fd, (struct sockaddr *)&local, sizeof(local))) { side->error = "bind"; return NULL; }
        a->start = now();
        if (a->start > limit) { side->error = "the server did not listen in time"; return NULL; }
        int answer = connect(fd, (struct sockaddr *)&server, sizeof(server));
        if (answer && errno != EINPROGRESS) {
            if (errno != ECONNREFUSED) { side->error = "connect"; return NULL; }
            side->refused++;
            close(fd);
            continue;
        }
        // On loopback a handshake ends inside connect. A connection that is still pending lost a packet.
        struct pollfd ready = {.fd = fd, .events = POLLOUT};
        a->fd = fd;
        int state = poll(&ready, 1, 0), error = 0;
        socklen_t size = sizeof(error);
        if (state == 1 && !getsockopt(fd, SOL_SOCKET, SO_ERROR, &error, &size) && error == ECONNREFUSED) {
            side->refused++;
            close(fd);
            continue;
        }
        if (error) { side->error = strerror(error); return NULL; }
        a->pending = state == 0;
        if (state == 1) {
            a->connected = now();
            if (send(fd, request, sizeof(request) - 1, MSG_NOSIGNAL) != sizeof(request) - 1) side->error = "send";
        }
        i++;
    }
    for (int left = side->count; left && now() < limit;) {
        for (int i = 0; i < side->count; i++) {
            struct attempt *a = &side->attempts[i];
            if (a->answered) continue;
            if (!a->connected) {
                struct pollfd ready = {.fd = a->fd, .events = POLLOUT};
                if (poll(&ready, 1, 0) != 1) continue;
                a->connected = now();
                if (send(a->fd, request, sizeof(request) - 1, MSG_NOSIGNAL) != sizeof(request) - 1) side->error = "send";
            }
            char data[4096];
            ssize_t count = recv(a->fd, data, sizeof(data), 0);
            if (count > 0) {
                if (count < 15 || memcmp(data, "HTTP/1.1 200 OK", 15)) side->error = "unexpected response";
                a->answered = now();
                left--;
                close(a->fd);
            } else if (!count || errno != EAGAIN) {
                side->error = "closed without a response";
                return NULL;
            }
        }
    }
    return NULL;
}

int main(int argc, char **argv)
{
    if (argc != 3) return 2;
    int count = atoi(argv[2]), threads = 0;
    server.sin_port = htons(atoi(argv[1]));
    server.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    if (count < 1 || count > STEP) return 2;
    static struct side sides[MAX_THREADS];
    // Enlarge the descriptor table while only one thread uses it. Later every thread would wait for it.
    int last = fcntl(STDOUT_FILENO, F_DUPFD_CLOEXEC, count * CPU_SETSIZE < 4096 ? count * CPU_SETSIZE : 4096);
    if (last < 0) return 1;
    close(last);
    cpu_set_t allowed;
    if (sched_getaffinity(0, sizeof(allowed), &allowed)) return 1;
    for (int cpu = 0; cpu < CPU_SETSIZE && threads < MAX_THREADS && threads < 29; cpu++) {
        if (!CPU_ISSET(cpu, &allowed)) continue;
        sides[threads] = (struct side){.index = threads, .cpu = cpu, .count = count, .attempts = calloc(count, sizeof(struct attempt))};
        if (!sides[threads].attempts || pthread_create(&sides[threads].thread, NULL, work, &sides[threads])) return 1;
        threads++;
    }
    int failed = 0;
    for (int i = 0; i < threads; i++) pthread_join(sides[i].thread, NULL);
    printf("{\"threads\":[");
    for (int i = 0; i < threads; i++) {
        failed |= sides[i].error != NULL;
        printf("%s{\"error\":\"%s\",\"refused\":%lld,\"attempts\":[", i ? "," : "", sides[i].error ? sides[i].error : "", sides[i].refused);
        for (int j = 0; j < count; j++) {
            struct attempt *a = &sides[i].attempts[j];
            printf("%s[%d,%lld,%lld,%lld,%d]", j ? "," : "", a->port, a->start, a->connected, a->answered, a->pending);
        }
        printf("]}");
    }
    puts("]}");
    return failed;
}
