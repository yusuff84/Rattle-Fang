#ifndef TRACE_H
#define TRACE_H
#include <linux/types.h>

struct settings { __u32 port, server; };  // The port of the server and its process.

// One step of a connection or of the scheduler. `port` is the port of the client. All times are CLOCK_MONOTONIC in ns.
struct step { __u64 time; __u32 thread, a, b; __u16 port; __u8 cpu, kind; };

enum {
    CONNECT = 1,  // The client has left connect. a: how long it took in ns.
    QUEUED,       // The handshake is complete, so the connection waits in the queue of the listener.
    ACCEPTED,     // The server has taken it from there.
    REGISTERED,   // The server thread has added a descriptor to epoll. a: the descriptor.
    SEND,         // The client enters its send.
    ARRIVED,      // The request is in the socket of the server.
    READ,         // The server has read bytes. a: how many.
    READ_EMPTY,   // The server found nothing to read.
    ANSWER,       // The server enters its send.
    RETURNED,     // The response is in the socket of the client.
    RECEIVED,     // The client has read it.
    SWITCH,       // A CPU changes from thread a to thread b. port: SWITCH_* flags.
    WAKING,       // Thread b wakes the server thread a.
    LISTEN,       // The server enters listen. a: the backlog.
    LISTENING,    // The server has left listen.
    GRACE,        // A thread has waited for an RCU grace period. a: how long in ns, at most 4 s.
};
enum { FROM_SERVER = 1, TO_SERVER = 2, STILL_READY = 4 };
#endif
