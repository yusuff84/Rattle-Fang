#ifndef WAKE_H
#define WAKE_H
#include <linux/types.h>

struct settings { __u32 port, server; };  // The port and the process of the server.

struct request {
    __u64 sent, left;            // The client enters and leaves its send.
    __u64 arrived;               // The bytes are in the socket of the server.
    __u64 waking, running;       // This wakes a server thread, and that thread gets a CPU.
    __u64 read, answered;        // A server thread has read the request, and enters the send of the response.
    __u64 returned, received;    // The response is in the socket of the client, and the client has read it.
    __u32 port, woken, reader, writer;  // Thread ids after the port of the client.
    __u8 wakes, from_idle, client_cpu, server_cpu, unused[4];
};

enum { SENT, FINISHED, UNFINISHED, INCOMPLETE, LOST, WAKES, SERVER_WAKES_ITSELF, SERVER_SWITCHES, COUNTERS };
#endif
