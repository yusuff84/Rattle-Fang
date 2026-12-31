// Load the object of wake_bpf.c, say "ready", and wait until standard input ends. Then write the finished requests and the steps of the server to two
// files, and the counters to standard output.
#include <bpf/bpf.h>
#include <bpf/libbpf.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include "wake.h"

static int keep_request(void *file, void *data, size_t size)
{
    return size == sizeof(struct request) && fwrite(data, size, 1, file) == 1 ? 0 : -1;
}

static int keep_step(void *file, void *data, size_t size)
{
    return size == sizeof(struct step) && fwrite(data, size, 1, file) == 1 ? 0 : -1;
}

static void fail(const char *what)
{
    perror(what);
    exit(1);
}

int main(int argc, char **argv)
{
    if (argc != 7) { fputs("usage: wake object port process cpu-mask requests steps\n", stderr); return 2; }
    struct bpf_object *object = bpf_object__open_file(argv[1], NULL);
    if (!object) fail("open");
    struct bpf_program *program;
    struct bpf_link *links[16];
    int count = 0;
    size_t size;
    struct settings *settings = bpf_map__initial_value(bpf_object__find_map_by_name(object, ".rodata"), &size);
    if (!settings || size < sizeof(*settings)) fail("settings");
    settings->port = atoi(argv[2]);
    settings->server = atoi(argv[3]);
    settings->cpus = strtoull(argv[4], NULL, 0);
    if (bpf_object__load(object)) fail("load");
    bpf_object__for_each_program(program, object) {
        links[count] = bpf_program__attach(program);
        if (!links[count++]) fail(bpf_program__name(program));
    }
    FILE *output = fopen(argv[5], "wb"), *steps = fopen(argv[6], "wb");
    if (!output || !steps) fail("output");
    struct ring_buffer *ring = ring_buffer__new(bpf_object__find_map_fd_by_name(object, "finished"), keep_request, output, NULL);
    if (!ring || ring_buffer__add(ring, bpf_object__find_map_fd_by_name(object, "steps"), keep_step, steps)) fail("ring buffer");
    puts("ready");
    fflush(stdout);
    char byte;
    while (read(0, &byte, 1) > 0) {}
    while (count) bpf_link__destroy(links[--count]);
    if (ring_buffer__consume(ring) < 0 || fclose(output) || fclose(steps)) fail("output");
    int cpus = libbpf_num_possible_cpus(), counters = bpf_object__find_map_fd_by_name(object, "counters");
    int requests = bpf_object__find_map_fd_by_name(object, "requests");
    static const char *const names[] = {"sent", "finished", "unfinished", "incomplete", "lost", "wakes", "server_wakes_itself", "server_switches"};
    _Static_assert(sizeof(names) / sizeof(*names) == COUNTERS, "a name for each counter");
    __u64 *values = calloc(cpus, sizeof(*values));
    printf("{");
    for (__u32 i = 0; i < COUNTERS; i++) {
        __u64 sum = 0;
        if (bpf_map_lookup_elem(counters, &i, values)) fail("counters");
        for (int cpu = 0; cpu < cpus; cpu++) sum += values[cpu];
        printf("\"%s\": %llu, ", names[i], sum);
    }
    struct request start;
    __u32 zero = 0;
    if (bpf_map_lookup_elem(requests, &zero, &start)) fail("start");
    printf("\"begin_ns\": %llu, \"record_bytes\": %zu}\n", start.sent, sizeof(struct request));
    return fflush(stdout) ? 1 : 0;
}
