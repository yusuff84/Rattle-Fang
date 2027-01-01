import glob,gzip,json
for p in sorted(glob.glob("run5/**/*.gz",recursive=True)):
    print("#####",p)
    for l in gzip.open(p,"rt"):
        r=json.loads(l); m=r["measurement"]; w=m["server_cpu_window"]
        print("==",r["framework"],r["observer"],r["status"],"cpu",round(1e6*w["delta_ticks"]/w["ticks_per_second"]/m["successes"],1))
        if "calls" in r:
            for k,n in r["calls"][:5 if r["observer"]=="fp" else 9]: print(f"   {n/m['successes']*(20 if r['observer']=='dwarf' else 1):.3f}",k[:330])
