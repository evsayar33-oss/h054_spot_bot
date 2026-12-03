"""Read-only Bitget 4h Regime Band-30 forward PAPER. Never calls bot.main or live."""
from __future__ import annotations
import argparse
import copy
import json
import math
import time
import random
from pathlib import Path
import numpy as np
import pandas as pd

SYMBOLS=("BTC/USDT","ETH/USDT","SOL/USDT","BNB/USDT")
BAR=4*3600000
SCHEMA="h054.regime_band30.bitget.paper.v1"
COST=0.0015
INITIAL=10000.0


def weights(closes: pd.DataFrame) -> dict:
    """Port of quant_superlab H116 top2_btc_regime + H117 wide_band(0.30).

    Warm up with complete history so the band state is path dependent.
    """
    if len(closes)<1201 or closes.isna().any().any() or (closes<=0).any().any():
        raise ValueError("INSUFFICIENT_OR_GAPPED_WARMUP")
    returns=closes.pct_change(fill_method=None)
    vol=returns.rolling(180,min_periods=90).std()*math.sqrt(365.25*6)
    score=closes.pct_change(540,fill_method=None)
    above=closes>closes.rolling(1200,min_periods=1200).mean()
    votes=sum((closes>closes.shift(h*6)).astype(int) for h in (30,90,180))
    valid=(vol>1e-8)&above&(votes>=2)&score.notna()
    rank=score.where(valid).rank(axis=1,ascending=False,method="first")
    chosen=rank<=2
    regime=above["BTC/USDT"]&(score["BTC/USDT"]>0)
    raw=(0.40/vol).clip(upper=1).where(chosen,0).fillna(0)/2
    raw=raw.where(regime,0.)
    raw=raw.clip(lower=0,upper=1)
    # H116 banded first applies its original 10% band; H117 then applies 30%.
    def band(data,threshold):
        current=np.zeros(len(SYMBOLS))
        out=[]
        for row in data.to_numpy(dtype=float):
            change=(np.abs(row-current)>threshold)|((row==0)&(current!=0))
            current=np.where(change,row,current)
            out.append(current.copy())
        return pd.DataFrame(out,index=data.index,columns=data.columns)
    target=band(band(raw,0.10),0.30).iloc[-1].to_dict()
    if any(not math.isfinite(v) or v<0 for v in target.values()) or sum(target.values())>1.000001:
        raise ValueError("INVALID_TARGET")
    return {k:float(v) for k,v in target.items()}


def _fetch_retry(fn, *args, **kwargs):
    import ccxt
    for attempt in range(6):
        try:
            return fn(*args, **kwargs)
        except (ccxt.RateLimitExceeded, ccxt.DDoSProtection, ccxt.RequestTimeout, ccxt.NetworkError):
            if attempt == 5:
                raise
            time.sleep(min(45, 3 * 2**attempt) + random.uniform(0, 1))


def _repair_missing_candles(ex, sym, df):
    """Refetch only missing 4h timestamps from Bitget; never interpolate or substitute."""
    if df.empty or df.ts.duplicated().any():
        raise ValueError("DUPLICATE_OR_EMPTY_CANDLES:" + sym)
    missing = []
    timestamps = df.ts.to_numpy(dtype="int64")
    for left, right in zip(timestamps[:-1], timestamps[1:]):
        if right <= left or (right-left) % BAR:
            raise ValueError("UNALIGNED_CANDLE_GRID:" + sym)
        missing.extend(range(int(left)+BAR,int(right),BAR))
        if len(missing)>40:
            raise ValueError("TOO_MANY_MISSING_CANDLES:" + sym)
    if not missing:
        return df
    recovered={}
    for ts in missing:
        # Look around each missing candle. Bitget may exclude since boundary.
        for params in ({"useHistoryEndpoint":True}, {}):
            batch=_fetch_retry(ex.fetch_ohlcv,sym,"4h",
                               since=ts-3*BAR,limit=12,params=params)
            for row in batch:
                if int(row[0])==ts:
                    recovered[ts]=row
            if ts in recovered:
                break
            time.sleep(0.5)
    if set(recovered)!=set(missing):
        missing_left=sorted(set(missing)-set(recovered))
        raise ValueError(f"UNRECOVERABLE_BITGET_GAPS:{sym}:count={len(missing_left)}:first={missing_left[:4]}")
    repaired=pd.concat([df,pd.DataFrame(list(recovered.values()),columns=df.columns)],ignore_index=True)
    repaired=repaired.sort_values("ts").reset_index(drop=True)
    if repaired.ts.duplicated().any() or np.any(np.diff(repaired.ts.to_numpy(dtype="int64"))!=BAR):
        raise ValueError("REPAIR_FAILED_VALIDATION:"+sym)
    return repaired


def _fresh_orderbook_quotes(ex, symbols, clock_ms=None):
    """Fresh spot order-book top levels, gathered together AFTER the historical scan.

    Reject missing, crossed, stale, or delayed books. Never substitute candle close
    for executable bid/ask. A book lacking an exchange timestamp is conservatively
    rejected rather than mislabelled as fresh.
    """
    clock_ms=clock_ms or (lambda: int(time.time()*1000))
    result={}
    for sym in symbols:
        # A transient stale / missing book is not a valid fill price. Refresh
        # the *same* exchange order book up to three times; never replace it
        # with last candle close, another venue's price, or a synthetic quote.
        for attempt in range(3):
            started=clock_ms()
            book=_fetch_retry(ex.fetch_order_book,sym,limit=5)
            received=clock_ms()
            bids,asks=book.get("bids") or [],book.get("asks") or []
            stamp=book.get("timestamp")
            reason="MISSING_ORDERBOOK_QUOTE" if not bids or not asks or stamp is None else None
            if reason is None:
                bid,ask=float(bids[0][0]),float(asks[0][0])
                stamp=int(stamp)
                if (not math.isfinite(bid) or not math.isfinite(ask)
                    or bid<=0 or ask<bid or ask/bid>1.05
                    or received<started or received-started>60000
                    or received-stamp>120000 or stamp>received+30000):
                    reason="STALE_ORDERBOOK_QUOTE"
            if reason is None:
                # Archive observed quote sizes as evidence for FUTURE
                # capacity checks. Never backfill historical books, infer
                # an actual fill, or change the existing PAPER fill price.
                quote={"bid":bid,"ask":ask,"ts":stamp,"received_ms":received,
                       "source":"bitget_spot_orderbook"}
                try:
                    bid_qty=float(bids[0][1])
                    ask_qty=float(asks[0][1])
                    if (math.isfinite(bid_qty) and bid_qty>0
                            and math.isfinite(ask_qty) and ask_qty>0):
                        quote["bid_size"]=bid_qty
                        quote["ask_size"]=ask_qty
                        quote["top_bid_notional_usdt"]=round(bid*bid_qty,6)
                        quote["top_ask_notional_usdt"]=round(ask*ask_qty,6)
                except (IndexError,TypeError,ValueError,OverflowError):
                    # Missing size must remain UNKNOWN rather than setting
                    # zero liquidity or invalidating an otherwise real quote.
                    pass
                result[sym]=quote
                break
            if attempt==2:
                raise ValueError(reason+":"+sym)
            time.sleep(1.5)
    # No artificial synchronous valuation from quotes taken minutes apart.
    if max(v["received_ms"] for v in result.values())-min(v["received_ms"] for v in result.values())>120000:
        raise ValueError("DESYNCHRONIZED_ORDERBOOKS")
    return result


def snapshot(now_ms, research_state=None):
    import ccxt
    ex=ccxt.bitget({"enableRateLimit":True,"timeout":20000})
    frames={}
    anchor=int(pd.Timestamp("2025-01-01",tz="UTC").timestamp()*1000)
    research_errors=[]
    for sym in SYMBOLS:
        try:
            cursor=anchor
            rows=[]
            for _ in range(300):
                batch=_fetch_retry(ex.fetch_ohlcv,sym,"4h",since=cursor,limit=200)
                # Avoid bursts across four full-history Bitget spot requests.
                time.sleep(1.5)
                if not batch:break
                next_rows=[r for r in batch if int(r[0])>=cursor]
                if not next_rows:raise ValueError("NON_PROGRESSING_SOURCE:"+sym)
                rows.extend(next_rows)
                cursor=int(next_rows[-1][0])+BAR
                if cursor>now_ms-BAR:break
            else:raise ValueError("SOURCE_PAGE_LIMIT:"+sym)
            df=pd.DataFrame(rows,columns=["ts","o","h","l","c","v"])
            df=df.loc[df.ts+BAR<=now_ms].copy()
            # Short listings may still produce independent marks. The full
            # portfolio warmup is checked after gathering all symbols.
            if len(df)<1201:
                research_errors.append(f"INSUFFICIENT_WARMUP:{sym}:{len(df)}")
            if research_state is not None and len(df) and not df.ts.duplicated().any():
                try:
                    from independent_marks import observe
                except ImportError:
                    from .independent_marks import observe
                observe(research_state,sym,df,now_ms)
                # Reuse the already loaded native frame; no new API requests.
                # This lane's error cannot change the existing orders or marks.
                try:
                    try:
                        from costed_factors import observe as factor_observe
                    except ImportError:
                        from .costed_factors import observe as factor_observe
                    factor_observe(research_state,sym,df,now_ms)
                    research_state.get("costed_factor_errors",{}).pop(sym,None)
                except Exception as exc:
                    research_state.setdefault("costed_factor_errors",{})[sym]=type(exc).__name__
            if len(df)<1201:continue
            df=_repair_missing_candles(ex,sym,df)
            if not np.isfinite(df[["o","h","l","c","v"]].to_numpy(float)).all() or (df.c<=0).any():
                raise ValueError("BAD_PRICES:"+sym)
            df.index=pd.to_datetime(df.pop("ts"),unit="ms",utc=True)
            frames[sym]=df
        except Exception as exc:
            research_errors.append(f"{sym}:{type(exc).__name__}:{str(exc)[:100]}")
    if research_errors:raise ValueError(";".join(research_errors))
    if any(not frames[s].index.equals(frames[SYMBOLS[0]].index) for s in SYMBOLS):
        raise ValueError("MISALIGNED_CANDLES")
    last=int(frames[SYMBOLS[0]].index[-1].timestamp()*1000)
    if now_ms-(last+BAR)>BAR*2:raise ValueError("STALE_LAST_CANDLE")
    closes=pd.DataFrame({s:frames[s].c for s in SYMBOLS})
    target=weights(closes)
    # Diagnostics use the same closed candles, never change weights or fills.
    # Diagnostics failure is visible, but never blocks a genuine PAPER tick.
    try:
        from diagnostics import explain
        decision_trace=explain(closes,target)
        if not decision_trace["actual_signal_parity"]:
            print("SIGNAL_TRACE_MISMATCH: independent decision reconstruction disagrees")
    except Exception as exc:
        decision_trace={"version":1,"signal_only":True,"reason":"TRACE_UNAVAILABLE",
                        "error_type":type(exc).__name__}
        print("SIGNAL_TRACE_UNAVAILABLE: "+type(exc).__name__)
    quotes=_fresh_orderbook_quotes(ex,SYMBOLS)
    return {"candle_ms":last,"quotes":quotes,"weights":target,
            "decision_trace":decision_trace}


def seed(now):
    return {"schema":SCHEMA,"start_ms":now,"end_ms":now+90*86400000,
            "last_candle_ms":None,"cash":INITIAL,"qty":{s:0. for s in SYMBOLS},
            "trades":[],"ticks":[],"outages":[],"finalized":False}


def tick(state,now,ob):
    if state["schema"]!=SCHEMA:raise ValueError("STATE_SCHEMA")
    if state["finalized"]:return False
    candle=ob["candle_ms"]
    if candle+BAR>now:raise ValueError("UNCLOSED_CANDLE")
    if state["last_candle_ms"] is not None and candle<=state["last_candle_ms"]:
        return False
    previous = state["last_candle_ms"]
    if previous is not None and candle - previous > BAR:
        if (candle - previous) % BAR:
            raise ValueError("UNALIGNED_OBSERVATION_GRID")
        # This is an audit finding, not a synthetic historical trade or outage.
        state.setdefault("continuity_gaps", []).append({
            "detected_ms": now,
            "first_missed_candle_ms": previous + BAR,
            "last_missed_candle_ms": candle - BAR,
            "count": (candle - previous) // BAR - 1,
        })
    quotes=ob["quotes"];target=ob["weights"]
    if set(target)!=set(SYMBOLS) or any(v<0 or not math.isfinite(v) for v in target.values()) or sum(target.values())>1+1e-8:
        raise ValueError("INVALID_EXPOSURE")
    cash=float(state["cash"]);qty=dict(state["qty"]);trades=[]
    nav=cash+sum(qty[s]*quotes[s]["bid"] for s in SYMBOLS)
    if nav<=0:raise ValueError("NONPOSITIVE_NAV")
    for s in SYMBOLS:
        bid=quotes[s]["bid"]
        current=qty[s]*bid;desired=nav*target[s]
        if current>desired+1e-7:
            notional=current-desired
            qty[s]-=notional/bid
            cash+=notional*(1-COST)
            trades.append({"asset":s,"side":"sell","usdt":notional,"px":bid})
    for s in SYMBOLS:
        bid,ask=quotes[s]["bid"],quotes[s]["ask"]
        desired=nav*target[s];current=qty[s]*bid
        spend=min(max(0.,desired-current),cash/(1+COST))
        if spend>1e-7:
            qty[s]+=spend/ask
            cash-=spend*(1+COST)
            trades.append({"asset":s,"side":"buy","usdt":spend,"px":ask})
    if cash< -1e-6:raise ValueError("NEGATIVE_CASH")
    nav=cash+sum(qty[s]*quotes[s]["bid"] for s in SYMBOLS)
    state.update(cash=cash,qty=qty,last_candle_ms=candle)
    state["trades"].extend({"observed_ms":now,**t} for t in trades)
    observed_tick={"observed_ms":now,"candle_ms":candle,
                   "nav":nav,"weights":target,"quotes":quotes,"trades":len(trades)}
    if isinstance(ob.get("decision_trace"),dict):
        # Prospective append-only metadata, never rewritten for earlier ticks.
        observed_tick["decision_trace"]=ob["decision_trace"]
    state["ticks"].append(observed_tick)
    if now>=state["end_ms"]:state["finalized"]=True
    return True


SHADOW_SCHEMA="h054.band_challenger.first_seen.v1"

def advance_research_shadows(state,now,ob):
    """Equal-start, quote-costed 20/25/30pp comparison. Never mutate PAPER books.
    
    A new cohort starts on its first successful parity-checked observation.
    No historical fills, no new exchange calls, no production promotion.
    """
    trace=ob.get("decision_trace") or {}
    cohort=state.get("research_shadows")
    if not trace.get("actual_signal_parity") or trace.get("candle_ms")!=ob["candle_ms"]:
        if cohort:
            cohort.setdefault("skipped",[]).append({"observed_ms":now,"reason":"TRACE_UNAVAILABLE_OR_MISMATCH"})
        return
    targets=trace.get("shadow_alternative_signals_not_pnl") or {}
    targets={"30pp":ob["weights"],"20pp":targets.get("20pp"),"25pp":targets.get("25pp")}
    if any(not isinstance(t,dict) for t in targets.values()):
        if cohort:
            cohort.setdefault("skipped",[]).append({"observed_ms":now,"reason":"ALTERNATIVE_TARGET_MISSING"})
        return
    candidate=copy.deepcopy(cohort) if cohort else {
        "schema":SHADOW_SCHEMA,"started_ms":now,"ends_ms":state["end_ms"],
        "research_only":True,"paper_approved":False,"live_approved":False,
        "books":{name:seed(now) for name in targets},"skipped":[]}
    if candidate["schema"]!=SHADOW_SCHEMA:
        raise ValueError("SHADOW_SCHEMA")
    for name,book in candidate["books"].items():
        book["end_ms"]=candidate["ends_ms"]
        shadow_ob={"candle_ms":ob["candle_ms"],"quotes":ob["quotes"],"weights":targets[name]}
        tick(book,now,shadow_ob)
    # Atomic with respect to all matched research books.
    state["research_shadows"]=candidate


def research_shadow_summary(state):
    cohort=state.get("research_shadows")
    if not cohort:
        return {"status":"WAITING_FIRST_PARITY_OBSERVATION","research_only":True}
    books={}
    for name,book in cohort["books"].items():
        last=book["ticks"][-1] if book["ticks"] else {}
        nav=last.get("nav",INITIAL)
        books[name]={"observations":len(book["ticks"]),"trades":len(book["trades"]),
                     "nav":nav,"return_pct":100*(nav/INITIAL-1),
                     "gap_count":sum(g["count"] for g in book.get("continuity_gaps",[]))}
    return {"schema":SHADOW_SCHEMA,"status":"OBSERVED_RESEARCH_ONLY",
            "research_only":True,"paper_approved":False,"live_approved":False,
            "fill_assumption":"OBSERVED_TOP_OF_BOOK_PLUS_SAME_FEES_NOT_EXECUTABLE_DEPTH",
            "started_ms":cohort["started_ms"],"ends_ms":cohort["ends_ms"],
            "skipped":len(cohort["skipped"]),"books":books,
            "errors":state.get("research_shadow_errors",[])}


def run(mode,state_path,out,now=None,snapshot_fn=snapshot):
    now=int(time.time()*1000) if now is None else now
    if mode=="start":
        if state_path.exists():
            state=json.loads(state_path.read_text())  # idempotent start; never reset the ledger
        else:
            state=seed(now)
    elif mode=="tick":
        if not state_path.exists():return None
        state=json.loads(state_path.read_text())
    else:raise ValueError("INVALID_MODE")
    if state["schema"]!=SCHEMA:raise ValueError("STATE_SCHEMA")
    if state["finalized"]:return state
    try:
        ob=snapshot_fn(now,research_state=state) if snapshot_fn is snapshot else snapshot_fn(now)
        updated=tick(state,now,ob)
        if updated:
            try:
                advance_research_shadows(state,now,ob)
            except Exception as exc:
                # A challenger error never rolls back the original observation.
                state.setdefault("research_shadow_errors",[]).append(
                    {"observed_ms":now,"error":type(exc).__name__,"message":str(exc)[:150]})
    except Exception as exc:
        state["outages"].append({"observed_ms":now,"error":type(exc).__name__,
                                 "message":str(exc)[:150]})
    state_path.parent.mkdir(parents=True,exist_ok=True)
    state_path.write_text(json.dumps(state,indent=2,sort_keys=True,allow_nan=False)+"\n")
    out.mkdir(parents=True,exist_ok=True)
    nav=state["ticks"][-1]["nav"] if state["ticks"] else INITIAL
    current_candle = state["last_candle_ms"]
    expected_candle = (now // BAR) * BAR - BAR
    lag_bars = max(0, (expected_candle - current_candle) // BAR) if current_candle is not None else None
    new_gaps = [g for g in state.get("continuity_gaps", []) if g["detected_ms"] == now]
    summary={"schema":SCHEMA,"venue":"Bitget spot","paper_only":True,
             "run_ms":now,
             "last_candle_ms":current_candle,"expected_candle_ms":expected_candle,
             "lag_bars":lag_bars,"new_gap_count":sum(g["count"] for g in new_gaps),
             "total_recorded_gaps":sum(g["count"] for g in state.get("continuity_gaps", [])),
             "started_ms":state["start_ms"],"ends_ms":state["end_ms"],
             "nav":nav,"return_pct":100*(nav/INITIAL-1),
             "decision_trace":(state["ticks"][-1].get("decision_trace")
                               if state["ticks"] else None),
             "research_shadows":research_shadow_summary(state),
             "independent_marks":state.get("independent_marks",{}),
             "costed_bitget_factors_v1":state.get("costed_bitget_factors_v1",{}),
             "costed_factor_errors":state.get("costed_factor_errors",{}),
             "observations":len(state["ticks"]),"trades":len(state["trades"]),
             "outages":len(state["outages"]),"finalized":state["finalized"],
             "healthy":bool(state["ticks"]) and state["ticks"][-1]["observed_ms"]==now and lag_bars==0 and not new_gaps,
             "last_error":state["outages"][-1] if state["outages"] and (not state["ticks"] or state["outages"][-1]["observed_ms"]>=state["ticks"][-1]["observed_ms"]) else None}
    (out/"summary.json").write_text(json.dumps(summary,indent=2)+"\n")
    print(json.dumps(summary))
    return state


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("--mode",choices=["start","tick"],required=True)
    p.add_argument("--state",default="results/regime_band30/state.json")
    p.add_argument("--out",default="results/regime_band30/report")
    a=p.parse_args()
    run(a.mode,Path(a.state),Path(a.out))
