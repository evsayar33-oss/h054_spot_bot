"""Per-symbol research-only 4h marks; no shared portfolio warm-up or fill."""
import math
import pandas as pd
BAR=4*3600000
WINDOWS=(30,90,180,360,540,1080,1200)

def observe(state,symbol,frame,now):
    reg=state.setdefault("independent_marks",{})
    track=reg.setdefault(symbol,{"last_checked":None,"rules":{}})
    if frame.empty:return
    g=frame.sort_values("ts").set_index("ts")
    if g.index.has_duplicates:return
    clean=g[["o","h","l","c","v"]].apply(pd.to_numeric,errors="coerce")
    valid=clean.apply(lambda col:col.map(math.isfinite)).all(axis=1)&(clean[["o","h","l","c"]]>0).all(axis=1)&(clean.v>=0)&(clean.h>=clean[["o","c","l"]].max(axis=1))&(clean.l<=clean[["o","c","h"]].min(axis=1))
    g=clean[valid]
    if g.empty:return
    last=int(g.index[-1])
    track["last_checked"]=now;track["bars"]=len(g)
    for n in WINDOWS:
        for mode in ("momentum","reverse","mean"):
            key=f"{mode}_{n}"
            cell=track["rules"].setdefault(key,{"n":0,"missing":0,"sum_signed_gross":0.0,"pending":None,"status":"WAITING_WARMUP"})
            pending=cell["pending"]
            if pending:
                target=pending["target_ms"]
                if now<target+BAR:continue
                if target in g.index:
                    a,b=float(g.loc[target,"o"]),float(g.loc[target,"c"])
                    if math.isfinite(a) and math.isfinite(b) and min(a,b)>0:
                        cell["n"]+=1;cell["sum_signed_gross"]+=pending["side"]*(b/a-1)
                    else:cell["missing"]+=1
                elif last>=target+BAR:cell["missing"]+=1
                else:continue
                cell["pending"]=None
            if now-(last+BAR)>=BAR or cell.get("feature_ms")==last:continue
            needed=list(range(last-n*BAR,last+BAR,BAR))
            if not all(t in g.index for t in needed):continue
            x=g.loc[needed,"c"]
            if not (x.map(lambda v:math.isfinite(float(v)) and v>0).all()):continue
            ref=float(x.iloc[:-1].mean()) if mode=="mean" else float(x.iloc[0])
            diff=float(x.iloc[-1])-ref;side=int(diff>0)-int(diff<0)
            cell["pending"]={"registered_ms":now,"target_ms":((now//BAR)+1)*BAR,"side":-side if mode=="reverse" else side}
            cell["feature_ms"]=last;cell["status"]="OBSERVING"
