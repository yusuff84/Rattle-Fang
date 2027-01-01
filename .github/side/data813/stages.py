import gzip,json,sys,glob,collections,statistics as st
SYS=[("timerfd_create","timer create"),("timerfd_settime","timer arm"),("epoll_ctl",None),("epoll_wait","wait"),("epoll_pwait","wait"),("futex","futex"),("recvfrom","receive"),("sendto","send"),("write","write"),("read","timer read"),("close","close"),("accept","accept"),("shutdown","close"),("setsockopt","socket setup"),("ioctl","socket setup"),("fcntl","socket setup"),("poll","accept")]
def stage(stack):
    f=[x for x in stack.split(";") if x]
    if not f: return "unknown"
    if f[0].startswith("u:"): return "user: "+("libc/alloc" if any(k in f[0] for k in("alloc","free","mem")) else "code")
    i_irq=next((i for i,x in enumerate(f) if x.startswith(("asm_sysvec","sysvec_","asm_common_interrupt","common_interrupt"))),None)
    i_sys=next((i for i,x in enumerate(f) if x.startswith("__x64_sys_") or x.startswith("__do_sys_")),None)
    if i_irq is not None and (i_sys is None or i_irq<i_sys):
        return "interrupt: timer expiry" if any("timerfd" in x for x in f) else "interrupt"
    j=" ".join(f)
    if i_sys is None: return "syscall entry/exit" if "syscall" in j.lower() else "kernel other"
    s=f[i_sys]
    if "epoll_ctl" in s:
        return "epoll add" if "ep_insert" in j else "epoll mod" if "ep_modify" in j else "epoll del" if "ep_remove" in j else "epoll ctl other"
    if "close" in s: return "socket close" if any(k in j for k in("sock_close","tcp_","inet_","__sock_release")) else "timer close"
    if "epoll" in s: return "wait: sleep/switch" if any("schedule" in x for x in f) else "wait: collect"
    for k,n in SYS:
        if k in s: return n
    return s
rows=[json.loads(l) for p in sorted(glob.glob(sys.argv[1]+"/**/*.jsonl.gz",recursive=True)) for l in gzip.open(p,"rt")]
def cpu(r):
    w=r["measurement"]["server_cpu_window"]; return 1e6*w["delta_ticks"]/w["ticks_per_second"]/r["measurement"]["successes"]
if __name__=="__main__":
    for r in rows:
        if r["status"]!="passed": print("FAILED",r["cell"],r["framework"],r["observer"],r["reason"])
    arms=sorted({r["framework"] for r in rows})
    for cell in ("wait1","wait20","none"):
        print("=====",cell)
        for m in ("plain","sampled","counted"):
            for a in arms:
                g=[r for r in rows if (r["cell"],r["observer"],r["framework"])==(cell,m,a) and r["status"]=="passed"]
                if g: print(f"{m:8} {a:10} n={len(g)} cpu={st.median(map(cpu,g)):.2f} rps={st.median(r['measurement']['requests_per_second'] for r in g):.0f} p99={st.median(r['measurement']['latency_ms']['p99'] for r in g):.3f} rss={st.median((r['server_peak_rss_bytes'].get('value') or 0)/2**20 for r in g):.2f}")
        tab={}
        for a in arms:
            per=[]
            for r in rows:
                if r["cell"]==cell and r["framework"]==a and "stacks" in r:
                    c=collections.Counter()
                    for o,s,n in r["stacks"]:
                        if o=="server": c[stage(s)]+=n
                    t=sum(c.values()); per.append({k:v/t*cpu(r) for k,v in c.items()})
            if per: tab[a]={k:st.mean(p.get(k,0) for p in per) for k in set().union(*per)}
        ks=sorted(set().union(*tab.values()),key=lambda k:-max(t.get(k,0) for t in tab.values()))
        print(f"{'stage':28}"+"".join(f"{a:>10}" for a in tab))
        for k in ks: print(f"{k:28}"+"".join(f"{t.get(k,0):10.2f}" for t in tab.values()))
        for a in arms:
            cs=[ (r["calls"],r["measurement"]["successes"]) for r in rows if r["cell"]==cell and r["framework"]==a and "calls" in r]
            if cs: print("calls",a,{k:round(st.mean((c.get(k) or 0)/n for c,n in cs),2) for k in cs[0][0] if any((c.get(k) or 0)/n>.005 for c,n in cs)})
