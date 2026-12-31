// Load the tracer, say "ready", and wait until standard input ends. Then write the steps to a file and the lost ones to standard output.
#include <bpf/bpf.h>
#include <bpf/libbpf.h>
#include <stdio.h>
#include <stdlib.h>
#include <unistd.h>
#include "trace.h"

static int keep(void *file, void *data, size_t size)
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
    if (argc != 5) { fputs("usage: trace object port process steps\n", stderr); return 2; }
    struct bpf_object *object = bpf_object__open_file(argv[1], NULL);
    if (!object) fail("open");
    size_t size;
    struct settings *settings = bpf_map__initial_value(bpf_object__find_map_by_name(object, ".rodata"), &size);
    if (!settings || size < sizeof(*settings)) fail("settings");
    settings->port = atoi(argv[2]);
    settings->server = atoi(argv[3]);
    if (bpf_object__load(object)) fail("load");
    struct bpf_program *program;
    struct bpf_link *links[32];
    int count = 0;
    bpf_object__for_each_program(program, object) {
        if (count == 32 || !(links[count++] = bpf_program__attach(program))) fail(bpf_program__name(program));
    }
    FILE *output = fopen(argv[4], "wb");
    struct ring_buffer *ring = ring_buffer__new(bpf_object__find_map_fd_by_name(object, "steps"), keep, output, NULL);
    if (!output || !ring) fail("output");
    puts("ready");
    fflush(stdout);
    char byte;
    while (read(0, &byte, 1) > 0) {}
    while (count) bpf_link__destroy(links[--count]);
    if (ring_buffer__consume(ring) < 0 || fclose(output)) fail("output");
    int cpus = libbpf_num_possible_cpus();
    __u64 *values = calloc(cpus, sizeof(*values)), sum = 0;
    __u32 zero = 0;
    if (!values || bpf_map_lookup_elem(bpf_object__find_map_fd_by_name(object, "lost"), &zero, values)) fail("lost");
    for (int cpu = 0; cpu < cpus; cpu++) sum += values[cpu];
    printf("{\"lost\": %llu}\n", sum);
    return fflush(stdout) ? 1 : 0;
}
