import glob,gzip,json,statistics as st,sys
from stages import cpu
D={}
for d in("run3","run4"):
    for p in glob.glob(d+"/**/*.gz",recursive=True):
        x=[json.loads(l) for l in gzip.open(p,"rt")]
        kind="0,2" if x[0]["diagnostic"]["cpus"]["server"]==[0,2] else "0,1"
        for c in("wait1","wait20"):
            v={a:st.median(cpu(r) for r in x if (r["cell"],r["observer"],r["framework"])==(c,"plain",a)) for a in("fang","shared","axum")}
            D.setdefault((d,c,kind),[]).append([v["fang"],v["shared"],v["axum"],100*(v["shared"]/v["fang"]-1)])
for k,v in sorted(D.items()): print(k,len(v),"fang/shared/axum",[round(st.median(q),2) for q in zip(*v)][:3],"diff",[round(q[3],1) for q in v])
