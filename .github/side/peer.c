/* A client that delays a worker of the server. It opens a connection for each request.
 * late:  it sends the request in two parts, this many microseconds apart.
 * large: it asks for a response that does not fit the buffers of a new connection.
 * Arguments: port, kind, microseconds, requests per second. It ends when its input ends, and prints its requests. */
#include <arpa/inet.h>
#include <errno.h>
#include <netinet/tcp.h>
#include <poll.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <time.h>
#include <unistd.h>

static void fail(const char *what) { perror(what); exit(1); }

static long long now(void) {
    struct timespec time;
    clock_gettime(CLOCK_MONOTONIC, &time);
    return time.tv_sec * 1000000000LL + time.tv_nsec;
}

static void sleep_until(long long moment) {
    struct timespec time = {moment / 1000000000, moment % 1000000000};
    while (clock_nanosleep(CLOCK_MONOTONIC, TIMER_ABSTIME, &time, NULL) == EINTR) {}
}

static void put(int wire, const char *text) {
    if (send(wire, text, strlen(text), MSG_NOSIGNAL) != (ssize_t)strlen(text)) fail("send");
}

int main(int count, char **arguments) {
    if (count != 5) return 2;
    struct sockaddr_in address = {.sin_family = AF_INET, .sin_port = htons(atoi(arguments[1]))};
    address.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    int is_large = !strcmp(arguments[2], "large");
    long long gap = atoll(arguments[3]) * 1000, step = 1000000000LL / atoll(arguments[4]), next = now();
    static char buffer[1 << 16];
    long done = 0;
    struct pollfd input = {.fd = 0, .events = POLLIN};
    while (poll(&input, 1, 0) == 0) {
        int wire = socket(AF_INET, SOCK_STREAM, 0), on = 1;
        if (wire < 0 || connect(wire, (struct sockaddr *)&address, sizeof address)) fail("connect");
        setsockopt(wire, IPPROTO_TCP, TCP_NODELAY, &on, sizeof on);
        if (is_large) {
            put(wire, "GET /large HTTP/1.0\r\n\r\n");
        } else {
            put(wire, "GET /plaintext HTTP/1.0\r\n");
            sleep_until(now() + gap);
            put(wire, "\r\n");
        }
        ssize_t size;
        long total = 0;
        while ((size = read(wire, buffer, sizeof buffer)) > 0) {
            if (total == 0 && (size < 13 || memcmp(buffer, "HTTP/1.0 200 ", 13))) { fprintf(stderr, "bad answer\n"); return 1; }
            total += size;
        }
        if (size < 0) fail("read");
        if (total < (is_large ? 262144 : 13)) { fprintf(stderr, "short answer %ld\n", total); return 1; }
        close(wire);
        done++;
        /* A late client does not hurry to make up for lost time. */
        next += step;
        if (next < now()) next = now();
        sleep_until(next);
    }
    printf("%ld\n", done);
    return 0;
}
