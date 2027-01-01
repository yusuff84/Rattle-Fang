"""Paired check of the pre-declared rule. Each file is one runner."""
import sys,glob,gzip,json,statistics as st
from stages import cpu
M={"cpu":cpu,"p99":lambda r:r["measurement"]["latency_ms"]["p99"],"rps":lambda r:r["measurement"]["requests_per_second"],
   "rss":lambda r:(r["server_peak_rss_bytes"].get("value") or 0)/2**20}
runs=[]
for p in sorted(glob.glob(sys.argv[1]+"/**/*.jsonl.gz",recursive=True)):
    runs.append([json.loads(l) for l in gzip.open(p,"rt")])
print("runners",len(runs),"failed",sum(r["status"]!="passed" for x in runs for r in x))
for cell in("wait1","wait20","none"):
    for m,f in M.items():
        for a in("same","shared","axum"):
            d=[]
            for x in runs:
                v={k:[f(r) for r in x if (r["cell"],r["observer"],r["framework"],r["status"])==(cell,"plain",k,"passed")] for k in("fang",a)}
                if all(v.values()): d.append(100*(st.median(v[a])/st.median(v["fang"])-1))
            if d: print(f"{cell:7}{m:4}{a:7} median {st.median(d):+7.2f}%  lower {sum(q<0 for q in d)}/{len(d)}  range {min(d):+.2f}..{max(d):+.2f}")
