"""Independent native 4h signal/exit experiments over genuine Bitget candles.

No changes to real/PAPER weights and no simulated order fills. All returns
are reference marks. Short and reverse scenarios are counterfactual controls,
not spot short availability. Compact rolling rank cursor+one pending per rank.
"""
import math
import hashlib
from itertools import combinations
from functools import reduce
from operator import mul
import pandas as pd
import numpy as np
try:
    from .independent_marks import BAR, WINDOWS
except ImportError:
    from independent_marks import BAR, WINDOWS

VERSION="bitget_native_challenger_v1"
FACTORS=("pct","zscore","mean_reference","vwap_reference","volume_confirm")
GROUPS=tuple((f,) for f in FACTORS)+tuple(combinations(FACTORS,2))
THRESHOLDS=(.5,1.0)
SIDES=("both","reverse","long","short_reference")
EXITS=("hold1","hold3","hold6","stop_target3")
AXES=(WINDOWS,GROUPS,THRESHOLDS,SIDES,EXITS)
COUNT=reduce(mul,map(len,AXES))
SLOTS=16
COST=(.003,.006)

def unrank(rank):
    if not 0<=rank<COUNT:raise ValueError("Invalid rank")
    result=[]
    for axis in reversed(AXES):
        rank,i=divmod(rank,len(axis))
        result.append(axis[i])
    return tuple(reversed(result))

def sign(x,cut=0):
    return int(x>cut)-int(x< -cut)

def clean(frame,now):
    if frame.empty or frame.ts.duplicated().any():return frame.iloc[:0].set_index("ts")
    g=frame.sort_values("ts").set_index("ts")[["o","h","l","c","v"]].apply(pd.to_numeric,errors="coerce")
    valid=np.isfinite(g).all(axis=1)&(g[["o","h","l","c"]]>0).all(axis=1)&(g.v>=0)
    valid&=(g.h>=g[["o","c","l"]].max(axis=1))&(g.l<=g[["o","c","h"]].min(axis=1))
    return g.loc[valid&(g.index%BAR==0)&(g.index+BAR<=now)]

def features(g,last,n,t):
    idx=range(last-n*BAR,last+BAR,BAR)
    if not all(i in g.index for i in idx):return {}
    x=g.loc[list(idx)];p,c=x.iloc[:-1],x.iloc[-1];pct=float(c.c/p.c.iloc[0]-1)
    out={"pct":sign(pct,.01*t),"mean_reference":sign(float(c.c/p.c.mean()-1),.005*t)}
    sd=float(p.c.std(ddof=0))
    if sd>0:out["zscore"]=sign(float((c.c-p.c.mean())/sd),t)
    if p.v.sum()>0:
        ref=float((((p.h+p.l+p.c)/3)*p.v).sum()/p.v.sum())
        if ref>0:out["vwap_reference"]=sign(float(c.c/ref-1),.005*t)
    vs=float(p.v.std(ddof=0))
    if vs>0:out["volume_confirm"]=sign(pct,.01*t) if (float(c.v-p.v.mean())/vs)>=t else 0
    return out

def side_for(vals,group,policy):
    if not all(f in vals for f in group):return None
    side=vals[group[0]] if all(vals[g]==vals[group[0]] for g in group) else 0
    if policy=="reverse":return -side
    if policy=="long":return max(side,0)
    if policy=="short_reference":return min(side,0)
    return side

def settle(g,pending,now):
    entry=pending["target_ms"];side=pending["side"];exit_=pending["exit"]
    bars={"hold1":1,"hold3":3,"hold6":6,"stop_target3":3}[exit_]
    times=[entry+i*BAR for i in range(bars)]
    if now<times[-1]+BAR:return None
    if not all(t in g.index for t in times):
        if g.empty or g.index[-1]<=times[-1]:return None
        return {"missing":True}
    rows=g.loc[times];op=float(rows.iloc[0].o);ref=float(rows.iloc[-1].c)
    if side and exit_=="stop_target3":
        # Conservative close-based exit after a 2% adverse or 4% favourable
        # excursion, not a claim that the trigger price was executable.
        for _,r in rows.iterrows():
            adverse=side*(float(r.c)/op-1)
            if adverse<=-.02 or adverse>=.04:
                ref=float(r.c);break
    gross=side*(ref/op-1)
    return {"missing":False,"active":bool(side),"gross":gross,
            "base":gross-COST[0]*abs(side),"stress":gross-COST[1]*abs(side)}

def observe(state,symbol,frame,now):
    book=state.setdefault(VERSION,{}).setdefault(symbol,{"next":0,"last_feature":None,"pending":{},"stats":{},"blocked_checks":0})
    g=clean(frame,now)
    for rank,pending in list(book["pending"].items()):
        result=settle(g,pending,now)
        # Missing exact endpoints cannot hold all future ranks forever.
        end=pending["target_ms"]+6*BAR
        if result is None and now>=end+2*BAR:result={"missing":True}
        if result is None:continue
        row=book["stats"].setdefault(rank,[0,0,0,0.,0.,0.])
        if result["missing"]:row[2]+=1
        else:
            row[0]+=1;row[1]+=int(result["active"])
            for i,k in enumerate(("gross","base","stress"),3):row[i]+=result[k]
        del book["pending"][rank]
    if g.empty:return
    last=int(g.index[-1])
    if not 0<=now-last-BAR<BAR or book["last_feature"]==last:return
    cache={}
    for _ in range(SLOTS):
        pos=book["next"];book["next"]=(pos+1)%COUNT
        rank=str((pos*137+int(hashlib.sha256(symbol.encode()).hexdigest()[:12],16))%COUNT)
        if rank in book["pending"]:continue
        n,group,threshold,policy,exit_=unrank(int(rank))
        key=(n,threshold)
        if key not in cache:cache[key]=features(g,last,n,threshold)
        side=side_for(cache[key],group,policy)
        if side is None:book["blocked_checks"]+=1;continue
        book["pending"][rank]={"registered_ms":now,"target_ms":((now//BAR)+1)*BAR,"side":side,"exit":exit_,"feature_ms":last}
    book["last_feature"]=last

# Independent version: all V1 ranks and mature marks remain unchanged.
DYNAMIC_VERSION="bitget_native_dynamic_exit_v1"
DYNAMIC_POLICIES=(("fixed_atr",1.,2.),("fixed_atr",2.,4.),
                  ("trailing_atr",1.,2.),("trailing_atr",2.,4.))
DYNAMIC_HOLDS=(6,12)
DYNAMIC_AXES=(WINDOWS,GROUPS,THRESHOLDS,SIDES,DYNAMIC_HOLDS,DYNAMIC_POLICIES)
DYNAMIC_COUNT=reduce(mul,map(len,DYNAMIC_AXES))


def dynamic_unrank(rank):
    if not 0<=rank<DYNAMIC_COUNT:raise ValueError("Invalid dynamic rank")
    result=[]
    for axis in reversed(DYNAMIC_AXES):
        rank,i=divmod(rank,len(axis))
        result.append(axis[i])
    return tuple(reversed(result))


def frozen_atr(g,last):
    times=list(range(last-14*BAR,last+BAR,BAR))
    if not all(t in g.index for t in times):return None
    x=g.loc[times]
    prev=x.c.shift()
    tr=pd.concat([x.h-x.l,(x.h-prev).abs(),(x.l-prev).abs()],axis=1).max(axis=1)
    atr=float(tr.iloc[1:].mean())
    return atr if math.isfinite(atr) and atr>0 else None


def dynamic_settle(g,pending,now):
    """Mark at completed close only; compare the identical entry/side & horizon."""
    entry=pending["target_ms"];side=pending["side"];hold=pending["hold"]
    times=[entry+i*BAR for i in range(hold)]
    if now<times[-1]+BAR:return None
    if not all(t in g.index for t in times):
        if g.empty or g.index[-1]<=times[-1]:return None
        return {"missing":True}
    rows=g.loc[times];op=float(rows.iloc[0].o);baseline=float(rows.iloc[-1].c)
    method,stop,target=pending["policy"];atr=pending["atr"]
    exit_price=baseline;reason="HORIZON";peak=0.;elapsed=hold
    # Frozen absolute ATR from before entry. Check completed closes in order;
    # neither intrabar ordering nor guaranteed execution price is inferred.
    if side:
        for elapsed,(_,r) in enumerate(rows.iterrows(),1):
            close=float(r.c);move=(close-op)*side
            if move>=target*atr:
                exit_price=close;reason="ATR_TARGET";break
            if move<=-stop*atr or (method=="trailing_atr" and move<=peak-stop*atr):
                exit_price=close;reason="ATR_TRAIL" if method=="trailing_atr" and peak>0 else "ATR_STOP";break
            peak=max(peak,move)
    gross=side*(exit_price/op-1);control=side*(baseline/op-1)
    path=[0.]+[side*(float(c)/op-1) for c in rows.c]
    return {"missing":False,"active":bool(side),"exit_reason":reason,
            "elapsed_bars":elapsed if side else 0,"control_bars":hold if side else 0,
            "adverse_close":-min(path[:elapsed+1]) if side else 0.,
            "control_adverse_close":-min(path),
            "gross":gross,"stress":gross-COST[1]*abs(side),
            "hold_control_stress":control-COST[1]*abs(side),
            "paired_excess":gross-control}


def observe_dynamic(state,symbol,frame,now):
    b=state.setdefault(DYNAMIC_VERSION,{}).setdefault(symbol,
        {"next":0,"last_feature":None,"pending":{},"stats":{},"blocked_checks":0})
    g=clean(frame,now)
    for rank,pending in list(b["pending"].items()):
        result=dynamic_settle(g,pending,now)
        if result is None and now>=pending["target_ms"]+(pending["hold"]+2)*BAR:
            result={"missing":True}
        if result is None:continue
        row=b["stats"].setdefault(rank,{"exact":0,"active":0,"missing":0,
                "gross":0.,"stress":0.,"hold_control_stress":0.,"paired_excess":0.,"exit_reasons":{}})
        if result["missing"]:row["missing"]+=1
        else:
            row["exact"]+=1;row["active"]+=int(result["active"])
            for name in ("gross","stress","hold_control_stress","paired_excess"):row[name]+=result[name]
            reason=result["exit_reason"];row["exit_reasons"][reason]=row["exit_reasons"].get(reason,0)+1
            if result["active"]:
                path=row.setdefault("close_path_v1",{"n":0,"elapsed_bars":0,"control_bars":0,"adverse_close":0.,"control_adverse_close":0.})
                path["n"]+=1
                for field in ("elapsed_bars","control_bars","adverse_close","control_adverse_close"):path[field]+=result[field]
        del b["pending"][rank]
    if g.empty:return
    last=int(g.index[-1])
    if not 0<=now-last-BAR<BAR or b["last_feature"]==last:return
    atr=frozen_atr(g,last);cache={}
    for _ in range(SLOTS):
        pos=b["next"];b["next"]=(pos+1)%DYNAMIC_COUNT
        rank=str((pos*137+int(hashlib.sha256(symbol.encode()).hexdigest()[:12],16))%DYNAMIC_COUNT)
        if rank in b["pending"]:continue
        n,group,threshold,policy,hold,exit_=dynamic_unrank(int(rank))
        key=(n,threshold)
        if key not in cache:cache[key]=features(g,last,n,threshold)
        side=side_for(cache[key],group,policy)
        if side is None or atr is None:
            b["blocked_checks"]+=1
            causes=b.setdefault("blocked_reasons_v1",{})
            reason="ATR_AND_FEATURES" if atr is None and side is None else "ATR" if atr is None else "FEATURES"
            causes[reason]=causes.get(reason,0)+1
            continue
        b["pending"][rank]={"registered_ms":now,"target_ms":((now//BAR)+1)*BAR,
            "side":side,"hold":hold,"policy":list(exit_),"atr":atr,"feature_ms":last}
    b["last_feature"]=last


def dynamic_symbol_summary(b):
    rows=list(b["stats"].values())
    active=[r for r in rows if r["active"]]
    paths=[r["close_path_v1"] for r in rows if "close_path_v1" in r]
    n=sum(r["n"] for r in paths)
    return {"pending":len(b["pending"]),"rank_receipts":len(rows),
            "blocked_reasons_v1":b.get("blocked_reasons_v1",{}),
            "close_path_v1":{"active_marks":n,"mean_elapsed_bars":sum(r["elapsed_bars"] for r in paths)/n if n else None,
                             "mean_control_bars":sum(r["control_bars"] for r in paths)/n if n else None,
                             "mean_adverse_close":sum(r["adverse_close"] for r in paths)/n if n else None,
                             "mean_control_adverse_close":sum(r["control_adverse_close"] for r in paths)/n if n else None,
                             "new_marks_only":True,"not_intrabar_drawdown_or_fills":True},
            "exact_marks":sum(r["exact"] for r in rows),
            "active_marks":sum(r["active"] for r in rows),
            "missing_marks":sum(r["missing"] for r in rows),
            "blocked_checks":b["blocked_checks"],
            "evaluated_active_ranks":len(active),
            "positive_paired_ranks":sum(r["paired_excess"]>1e-12 for r in active),
            "negative_paired_ranks":sum(r["paired_excess"]<-1e-12 for r in active),
            "tied_paired_ranks":sum(abs(r["paired_excess"])<=1e-12 for r in active),
            "max_active_marks_per_rank":max((r["active"] for r in active),default=0),
            "rank_counts_descriptive_not_independent_or_selection_adjusted":True}


def dynamic_summary(state):
    return {"schema":DYNAMIC_VERSION,"catalog_size_per_symbol":DYNAMIC_COUNT,
            "comparison":"SAME_ENTRY_SIDE_HORIZON_2X_COST_CLOSE_MARKS",
            "symbols":{sym:dynamic_symbol_summary(b)
                       for sym,b in state.get(DYNAMIC_VERSION,{}).items()},
            "paper_approved":False,"live_allowed":False}


def summary(state):
    return {"schema":VERSION,"catalog_size_per_symbol":COUNT,"no_orders":True,
            "symbols":{sym:{"pending":len(b["pending"]),"rank_receipts":len(b["stats"]),
                             "exact_marks":sum(r[0] for r in b["stats"].values()),
                             "active_marks":sum(r[1] for r in b["stats"].values()),
                             "missing_marks":sum(r[2] for r in b["stats"].values()),
                             "blocked_checks":b["blocked_checks"]} for sym,b in state.get(VERSION,{}).items()},
            "paper_approved":False,"live_allowed":False}

def recover_native_gaps(ex, sym, frame, now, fetch, max_requests=3):
    """Recover exact missing Bitget 4h opens only, prioritizing the newest gaps.

    No interpolation or symbol substitution. One failed page does not discard
    the valid short-window evidence. Keep a separate bounded source receipt.
    """
    end=(now//BAR)*BAR;start=end-(max(WINDOWS)+16)*BAR
    expected=set(range(start,end,BAR))
    g=clean(frame,now)
    g=g.loc[g.index.isin(expected)]
    original=set(g.index)
    blocked=set();failures=[];attempts=0
    for _ in range(max_requests):
        missing=expected-set(g.index)-blocked
        if not missing:break
        hi=max(missing);lo=hi
        while lo-BAR in missing and (hi-lo)//BAR<196:lo-=BAR
        target=set(range(lo,hi+BAR,BAR))
        blocked.update(target);attempts+=1
        try:
            rows=fetch(ex.fetch_ohlcv,sym,"4h",since=lo-BAR,
                       limit=min(200,len(target)+3),params={"useHistoryEndpoint":True})
            batch=pd.DataFrame(rows,columns=["ts","o","h","l","c","v"])
            candidate=clean(batch,now)
            candidate=candidate.loc[candidate.index.isin(target-set(g.index))]
            if not candidate.empty:g=pd.concat([g,candidate]).sort_index()
        except Exception as exc:failures.append(type(exc).__name__)
    contiguous=0
    while end-(contiguous+1)*BAR in g.index:contiguous+=1
    health={"requested_bars":len(expected),"exact_bars":len(g),"recovered_bars":len(set(g.index)-original),
            "missing_bars":len(expected)-len(g),"latest_contiguous_bars":contiguous,
            "repair_requests":attempts,"repair_errors":failures,"source":"BITGET_4H_ONLY"}
    return g.reset_index(),health


def fetch_native_window(ex,sym,now,fetch):
    """Overlapping cursor covers providers that exclude the since boundary."""
    end=(now//BAR)*BAR;cursor=end-(max(WINDOWS)+16)*BAR
    rows=[];error=None
    for _ in range(10):
        try:batch=fetch(ex.fetch_ohlcv,sym,"4h",since=cursor-BAR,limit=200)
        except Exception as exc:
            error="INITIAL_PAGE_"+type(exc).__name__;break
        new=[r for r in batch if cursor<=int(r[0])<end]
        if not new:break
        rows.extend(new);cursor=max(int(r[0]) for r in new)+BAR
        if cursor>=end:break
    return pd.DataFrame(rows,columns=["ts","o","h","l","c","v"]),error


def main():
    import argparse,json,time
    from pathlib import Path
    import ccxt
    try:
        from .paper import SYMBOLS,_fetch_retry
    except ImportError:
        from paper import SYMBOLS,_fetch_retry
    ap=argparse.ArgumentParser();ap.add_argument("--state",required=True,type=Path);ap.add_argument("--out",required=True,type=Path);a=ap.parse_args()
    state=json.loads(a.state.read_text()) if a.state.exists() else {}
    now=int(time.time()*1000);end=(now//BAR)*BAR;errors={};coverage={}
    ex=ccxt.bitget({"enableRateLimit":True,"timeout":20000})
    for sym in SYMBOLS:
        try:
            # One original source, bounded window. Do not copy the whole history
            # or import the incumbent simulated orders/positions.
            frame,error=fetch_native_window(ex,sym,now,_fetch_retry)
            if error:errors[sym]=error
            frame,coverage[sym]=recover_native_gaps(ex,sym,frame,now,lambda fn,*a,**k:fn(*a,**k))
            observe(state,sym,frame,now)
            observe_dynamic(state,sym,frame,now)
            if frame.empty or frame.ts.max()+BAR!=end:errors[sym]="WAITING_FRESH_CLOSED_CANDLE"
        except Exception as exc:errors[sym]=type(exc).__name__
    report=summary(state)|{"dynamic_exit_research":dynamic_summary(state),"source_errors":errors,"source_coverage_v1":coverage,"observed_ms":now}
    a.state.parent.mkdir(parents=True,exist_ok=True)
    a.state.write_text(json.dumps(state,separators=(",",":"),allow_nan=False))
    a.out.parent.mkdir(parents=True,exist_ok=True)
    a.out.write_text(json.dumps(report,indent=2,allow_nan=False))
    print(json.dumps(report))
if __name__=="__main__":main()
