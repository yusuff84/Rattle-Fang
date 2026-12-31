// Follow every request of the load generator through the kernel: the send of the client, the arrival at the socket of the server, the server
// thread that this arrival wakes, the read, the response, its arrival at the socket of the client, and the read of the client.
// All times are CLOCK_MONOTONIC in ns, like those of the client. Nothing here changes the servers or the client.
#include <linux/bpf.h>
#include <linux/types.h>
#include <stdbool.h>
#include <bpf/bpf_helpers.h>
#include <bpf/bpf_tracing.h>
#include <bpf/bpf_endian.h>
#include "wake.h"

// Only the fields that are read. The loader finds them in the types of the running kernel.
struct sock_common { __be16 skc_dport; __u16 skc_num; } __attribute__((preserve_access_index));
struct sock { struct sock_common __sk_common; } __attribute__((preserve_access_index));
struct task_struct { int pid; int tgid; } __attribute__((preserve_access_index));
struct timer_call { __u64 common; __s64 nr, ufd, flags; const void *setting, *old; };
struct timer_setting { __s64 interval_sec, interval_ns, first_sec, first_ns; };

char LICENSE[] SEC("license") = "GPL";
const volatile struct settings settings = {};

// One entry for each port of the client. A connection has at most one request in flight.
struct { __uint(type, BPF_MAP_TYPE_ARRAY); __uint(max_entries, 65536); __type(key, __u32); __type(value, struct request); } requests SEC(".maps");
// The port whose arrival this CPU is handling, plus one entry of padding.
struct { __uint(type, BPF_MAP_TYPE_PERCPU_ARRAY); __uint(max_entries, 1); __type(key, __u32); __type(value, __u32); } arriving SEC(".maps");
// The request that woke a server thread, until this thread runs.
struct { __uint(type, BPF_MAP_TYPE_HASH); __uint(max_entries, 4096); __type(key, __u32); __type(value, __u32); } woken SEC(".maps");
struct { __uint(type, BPF_MAP_TYPE_PERCPU_ARRAY); __uint(max_entries, COUNTERS); __type(key, __u32); __type(value, __u64); } counters SEC(".maps");
struct { __uint(type, BPF_MAP_TYPE_RINGBUF); __uint(max_entries, 64 * 1024 * 1024); } finished SEC(".maps");
struct { __uint(type, BPF_MAP_TYPE_RINGBUF); __uint(max_entries, 64 * 1024 * 1024); } steps SEC(".maps");

static __always_inline void count(__u32 name)
{
    __u64 *value = bpf_map_lookup_elem(&counters, &name);
    if (value) ++*value;
}

static __always_inline void note(__u8 kind, __u32 thread, __u32 before, __u8 ready)
{
    struct step step = {.time = bpf_ktime_get_ns(), .thread = thread, .before = before, .cpu = bpf_get_smp_processor_id(), .kind = kind, .ready = ready};
    if (bpf_ringbuf_output(&steps, &step, sizeof(step), BPF_RB_NO_WAKEUP)) count(LOST);
}

static __always_inline struct request *at(__u32 port)
{
    return bpf_map_lookup_elem(&requests, &port);
}

SEC("fentry/tcp_sendmsg")
int BPF_PROG(send_begins, struct sock *sk)
{
    __u32 near = sk->__sk_common.skc_num, far = bpf_ntohs(sk->__sk_common.skc_dport);
    if (far == settings.port) {
        struct request *r = at(near);
        if (!r) return 0;
        if (r->sent) count(UNFINISHED);
        __builtin_memset(r, 0, sizeof(*r));
        r->port = near;
        r->client_cpu = bpf_get_smp_processor_id();
        r->sent = bpf_ktime_get_ns();
        count(SENT);
    } else if (near == settings.port) {
        struct request *r = at(far);
        if (r && r->read && !r->answered) {
            r->writer = (__u32)bpf_get_current_pid_tgid();
            r->answer_cpu = bpf_get_smp_processor_id();
            r->answered = bpf_ktime_get_ns();
        }
    }
    return 0;
}

SEC("fexit/tcp_sendmsg")
int BPF_PROG(send_ends, struct sock *sk)
{
    if (bpf_ntohs(sk->__sk_common.skc_dport) != settings.port) return 0;
    struct request *r = at(sk->__sk_common.skc_num);
    if (r && r->sent && !r->left) r->left = bpf_ktime_get_ns();
    return 0;
}

// The kernel calls this when bytes have come into a socket. It then wakes who waits for them, before it returns.
SEC("fentry/sock_def_readable")
int BPF_PROG(bytes_come, struct sock *sk)
{
    __u32 near = sk->__sk_common.skc_num, far = bpf_ntohs(sk->__sk_common.skc_dport), zero = 0;
    if (near == settings.port) {
        struct request *r = at(far);
        if (r && r->sent && !r->arrived) {
            __u32 *port = bpf_map_lookup_elem(&arriving, &zero);
            if (port) *port = far;
            r->arrived = bpf_ktime_get_ns();
        }
    } else if (far == settings.port) {
        struct request *r = at(near);
        if (r && r->answered && !r->returned) r->returned = bpf_ktime_get_ns();
    }
    return 0;
}

SEC("fexit/sock_def_readable")
int BPF_PROG(bytes_have_come, struct sock *sk)
{
    __u32 zero = 0, *port = bpf_map_lookup_elem(&arriving, &zero);
    if (port) *port = 0;
    return 0;
}

SEC("tp_btf/sched_waking")
int BPF_PROG(waking, struct task_struct *thread)
{
    __u32 zero = 0;
    if (thread->tgid != settings.server) return 0;
    bool itself = bpf_get_current_pid_tgid() >> 32 == settings.server;
    if (itself) count(SERVER_WAKES_ITSELF);
    __u32 *port = bpf_map_lookup_elem(&arriving, &zero);
    bool arrival = port && *port;
    note(arrival ? WOKEN_BY_CLIENT : itself ? WOKEN_BY_SERVER : WOKEN_BY_OTHERS, thread->pid, 0, 0);
    if (!arrival) return 0;
    struct request *r = at(*port);
    if (!r) return 0;
    if (r->wakes < 255) ++r->wakes;
    if (r->woken) return 0;
    __u32 id = thread->pid, from = *port;
    r->woken = id;
    r->waking = bpf_ktime_get_ns();
    bpf_map_update_elem(&woken, &id, &from, BPF_ANY);
    count(WAKES);
    return 0;
}

SEC("tp_btf/sched_switch")
int BPF_PROG(switches, bool preempted, struct task_struct *before, struct task_struct *next, unsigned int state)
{
    __u32 cpu = bpf_get_smp_processor_id();
    if (cpu > 63 || !(settings.cpus >> cpu & 1)) return 0;
    bool from = before->tgid == settings.server, to = next->tgid == settings.server;
    note(RUNS, to ? next->pid : next->pid ? OTHERS : IDLE, from ? before->pid : before->pid ? OTHERS : IDLE, from && (preempted || !state));
    if (!to) return 0;
    count(SERVER_SWITCHES);
    __u32 id = next->pid, *port = bpf_map_lookup_elem(&woken, &id);
    if (!port) return 0;
    struct request *r = at(*port);
    if (r && r->woken == id && !r->running) {
        r->from_idle = before->pid == 0;
        r->running = bpf_ktime_get_ns();
    }
    bpf_map_delete_elem(&woken, &id);
    return 0;
}

SEC("fexit/tcp_recvmsg")
int BPF_PROG(have_read, struct sock *sk)
{
    __u64 result = 0;
    // The number of arguments of this function differs between kernels. The result does not depend on it here.
    if (bpf_get_func_ret(ctx, &result) || (int)result <= 0) return 0;
    __u32 near = sk->__sk_common.skc_num, far = bpf_ntohs(sk->__sk_common.skc_dport);
    if (near == settings.port) {
        struct request *r = at(far);
        if (r && r->arrived && !r->read) {
            r->reader = (__u32)bpf_get_current_pid_tgid();
            r->server_cpu = bpf_get_smp_processor_id();
            r->read = bpf_ktime_get_ns();
        }
    } else if (far == settings.port) {
        struct request *r = at(near);
        if (!r || !r->sent) return 0;
        if (!r->returned) { count(INCOMPLETE); r->sent = 0; return 0; }
        r->received = bpf_ktime_get_ns();
        // The reader of this buffer waits for the end of the sample.
        if (bpf_ringbuf_output(&finished, r, sizeof(*r), BPF_RB_NO_WAKEUP)) count(LOST);
        else count(FINISHED);
        r->sent = 0;
    }
    return 0;
}

// The client arms its heartbeat for the start of the schedule plus one interval, in absolute time.
SEC("tracepoint/syscalls/sys_enter_timerfd_settime")
int heartbeat(struct timer_call *call)
{
    struct timer_setting setting;
    __u32 zero = 0;
    if (bpf_probe_read_user(&setting, sizeof(setting), call->setting)) return 0;
    if (setting.interval_sec || setting.interval_ns != 100000) return 0;
    struct request *r = at(zero);  // No connection has port zero.
    if (r) r->sent = setting.first_sec * 1000000000ULL + setting.first_ns - setting.interval_ns;
    return 0;
}
