// Follow the connections of one server through the kernel, and what the CPUs run meanwhile. Nothing here changes the server or the client.
#include <linux/bpf.h>
#include <linux/types.h>
#include <stdbool.h>
#include <bpf/bpf_helpers.h>
#include <bpf/bpf_core_read.h>
#include <bpf/bpf_tracing.h>
#include <bpf/bpf_endian.h>
#include "trace.h"

// Only the fields that are read. The loader finds them in the types of the running kernel.
struct sock_common { __be16 skc_dport; __u16 skc_num; } __attribute__((preserve_access_index));
struct sock { struct sock_common __sk_common; } __attribute__((preserve_access_index));
struct task_struct { int pid; int tgid; } __attribute__((preserve_access_index));
struct sys_exit { __u64 common; __s64 nr, ret; };
struct sys_enter_epoll_ctl { __u64 common; __s64 nr, epfd, op, fd; };
struct sys_enter_listen { __u64 common; __s64 nr, fd, backlog; };

enum { TCP_ESTABLISHED = 1, TCP_SYN_RECV = 3, EPOLL_ADD = 1 };

char LICENSE[] SEC("license") = "GPL";
const volatile struct settings settings = {};

struct { __uint(type, BPF_MAP_TYPE_RINGBUF); __uint(max_entries, 256 * 1024 * 1024); } steps SEC(".maps");
struct { __uint(type, BPF_MAP_TYPE_PERCPU_ARRAY); __uint(max_entries, 1); __type(key, __u32); __type(value, __u64); } lost SEC(".maps");
// The start of a connect and the descriptor of an epoll_ctl, by thread.
struct { __uint(type, BPF_MAP_TYPE_HASH); __uint(max_entries, 4096); __type(key, __u32); __type(value, __u64); } begun SEC(".maps");

static __always_inline void note(__u8 kind, __u64 time, __u32 port, __u32 a, __u32 b)
{
    struct step step = {.time = time, .thread = (__u32)bpf_get_current_pid_tgid(), .a = a, .b = b, .port = port,
                        .cpu = bpf_get_smp_processor_id(), .kind = kind};
    if (bpf_ringbuf_output(&steps, &step, sizeof(step), BPF_RB_NO_WAKEUP)) {
        __u32 zero = 0;
        __u64 *value = bpf_map_lookup_elem(&lost, &zero);
        if (value) ++*value;
    }
}

static __always_inline bool in_server(void)
{
    return bpf_get_current_pid_tgid() >> 32 == settings.server;
}

static __always_inline __u32 near(struct sock *sk) { return sk->__sk_common.skc_num; }
static __always_inline __u32 far(struct sock *sk) { return bpf_ntohs(sk->__sk_common.skc_dport); }

SEC("fentry/tcp_v4_connect")
int BPF_PROG(connect_begins)
{
    __u32 id = (__u32)bpf_get_current_pid_tgid();
    __u64 time = bpf_ktime_get_ns();
    bpf_map_update_elem(&begun, &id, &time, BPF_ANY);
    return 0;
}

SEC("fexit/tcp_v4_connect")
int BPF_PROG(connect_ends, struct sock *sk)
{
    if (far(sk) != settings.port) return 0;
    __u32 id = (__u32)bpf_get_current_pid_tgid();
    __u64 now = bpf_ktime_get_ns(), *start = bpf_map_lookup_elem(&begun, &id);
    if (start) note(CONNECT, now, near(sk), now - *start, 0);
    return 0;
}

SEC("tp_btf/inet_sock_set_state")
int BPF_PROG(state, struct sock *sk, int before, int after)
{
    if (before == TCP_SYN_RECV && after == TCP_ESTABLISHED && near(sk) == settings.port)
        note(QUEUED, bpf_ktime_get_ns(), far(sk), 0, 0);
    return 0;
}

SEC("fexit/inet_csk_accept")
int BPF_PROG(accepted)
{
    __u64 result = 0;
    // The number of arguments differs between kernels, so take the result this way.
    if (!in_server() || bpf_get_func_ret(ctx, &result) || !result) return 0;
    struct sock *sk = (void *)result;
    note(ACCEPTED, bpf_ktime_get_ns(), bpf_ntohs(BPF_CORE_READ(sk, __sk_common.skc_dport)), 0, 0);
    return 0;
}

SEC("tracepoint/syscalls/sys_enter_epoll_ctl")
int add_begins(struct sys_enter_epoll_ctl *call)
{
    if (!in_server() || call->op != EPOLL_ADD) return 0;
    __u32 id = (__u32)bpf_get_current_pid_tgid();
    __u64 fd = call->fd + 1;
    bpf_map_update_elem(&begun, &id, &fd, BPF_ANY);
    return 0;
}

SEC("tracepoint/syscalls/sys_exit_epoll_ctl")
int add_ends(struct sys_exit *call)
{
    if (!in_server()) return 0;
    __u32 id = (__u32)bpf_get_current_pid_tgid();
    __u64 *fd = bpf_map_lookup_elem(&begun, &id);
    if (!fd) return 0;
    note(REGISTERED, bpf_ktime_get_ns(), 0, *fd - 1, 0);
    bpf_map_delete_elem(&begun, &id);
    return 0;
}

SEC("fentry/tcp_sendmsg")
int BPF_PROG(send_begins, struct sock *sk)
{
    if (far(sk) == settings.port) note(SEND, bpf_ktime_get_ns(), near(sk), 0, 0);
    else if (near(sk) == settings.port) note(ANSWER, bpf_ktime_get_ns(), far(sk), 0, 0);
    return 0;
}

SEC("fentry/sock_def_readable")
int BPF_PROG(bytes_come, struct sock *sk)
{
    // The listener itself has no peer. Its wake is the QUEUED step.
    if (near(sk) == settings.port && far(sk)) note(ARRIVED, bpf_ktime_get_ns(), far(sk), 0, 0);
    else if (far(sk) == settings.port) note(RETURNED, bpf_ktime_get_ns(), near(sk), 0, 0);
    return 0;
}

SEC("fexit/tcp_recvmsg")
int BPF_PROG(have_read, struct sock *sk)
{
    __u64 result = 0;
    if (near(sk) != settings.port && far(sk) != settings.port) return 0;
    if (bpf_get_func_ret(ctx, &result)) return 0;
    int count = (int)result;
    if (near(sk) == settings.port) note(count > 0 ? READ : READ_EMPTY, bpf_ktime_get_ns(), far(sk), count > 0 ? count : 0, 0);
    else if (count > 0) note(RECEIVED, bpf_ktime_get_ns(), near(sk), count, 0);
    return 0;
}

SEC("tp_btf/sched_waking")
int BPF_PROG(waking, struct task_struct *thread)
{
    if (thread->tgid == settings.server) note(WAKING, bpf_ktime_get_ns(), 0, thread->pid, (__u32)bpf_get_current_pid_tgid());
    return 0;
}

SEC("tp_btf/sched_switch")
int BPF_PROG(switches, bool preempted, struct task_struct *before, struct task_struct *next, unsigned int left)
{
    __u32 flags = (before->tgid == settings.server ? FROM_SERVER : 0) | (next->tgid == settings.server ? TO_SERVER : 0) |
                  (preempted || !left ? STILL_READY : 0);
    note(SWITCH, bpf_ktime_get_ns(), flags, before->pid, next->pid);
    return 0;
}

SEC("fentry/synchronize_rcu")
int BPF_PROG(grace_begins)
{
    __u32 id = (__u32)bpf_get_current_pid_tgid();
    __u64 time = bpf_ktime_get_ns();
    bpf_map_update_elem(&begun, &id, &time, BPF_ANY);
    return 0;
}

SEC("fexit/synchronize_rcu")
int BPF_PROG(grace_ends)
{
    __u32 id = (__u32)bpf_get_current_pid_tgid();
    __u64 now = bpf_ktime_get_ns(), *start = bpf_map_lookup_elem(&begun, &id);
    if (start) note(GRACE, now, 0, now - *start, 0);
    return 0;
}

SEC("tracepoint/syscalls/sys_enter_listen")
int listen_begins(struct sys_enter_listen *call)
{
    if (!settings.server || in_server()) note(LISTEN, bpf_ktime_get_ns(), 0, call->backlog, 0);
    return 0;
}

SEC("tracepoint/syscalls/sys_exit_listen")
int listen_ends(struct sys_exit *call)
{
    if (!settings.server || in_server()) note(LISTENING, bpf_ktime_get_ns(), 0, (__u32)call->ret, 0);
    return 0;
}
