#ifndef WAKE_H
#define WAKE_H
#include <linux/types.h>

struct settings { __u64 cpus; __u32 port, server; };  // The CPUs of the server as a mask, its port and its process.

struct request {
    __u64 sent, left;            // The client enters and leaves its send.
    __u64 arrived;               // The bytes are in the socket of the server.
    __u64 waking, running;       // This wakes a server thread, and that thread gets a CPU.
    __u64 read, answered;        // A server thread has read the request, and enters the send of the response.
    __u64 returned, received;    // The response is in the socket of the client, and the client has read it.
    __u32 port, woken, reader, writer;  // Thread ids after the port of the client.
    __u8 wakes, from_idle, client_cpu, server_cpu, answer_cpu, unused[3];
};

// Everything that the CPUs of the server start to run, and every wake of a server thread.
enum { RUNS, WOKEN_BY_CLIENT, WOKEN_BY_SERVER, WOKEN_BY_OTHERS };
enum { IDLE = 0, OTHERS = 1 };  // In place of a thread id. The first process of a system never runs on the CPUs of the server.
struct step { __u64 time; __u32 thread, before; __u8 cpu, kind, ready, unused[5]; };  // Ready: the thread `before` could continue.

enum { SENT, FINISHED, UNFINISHED, INCOMPLETE, LOST, WAKES, SERVER_WAKES_ITSELF, SERVER_SWITCHES, COUNTERS };
#endif
