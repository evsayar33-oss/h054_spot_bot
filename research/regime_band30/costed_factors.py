"""Bounded Bitget 4h research marks; no portfolio weights or synthetic fills."""
from __future__ import annotations

import math

import numpy as np
import pandas as pd

BAR = 4 * 3_600_000
WINDOWS = (30, 90)
FACTORS = ("momentum_control", "pct_threshold", "price_zscore", "vwap_reference", "momentum_volume_z")
ROUND_TRIP_COSTS = (0.003, 0.006)  # 15 or 30 bps per side; stress, not measured slippage
NAMESPACE = "costed_bitget_factors_v1"


def clean(frame, now):
    rows = frame.sort_values("ts").tail(128).set_index("ts")
    if rows.index.has_duplicates:
        return rows.iloc[0:0]
    rows = rows[["o", "h", "l", "c", "v"]].apply(pd.to_numeric, errors="coerce")
    valid = (np.isfinite(rows).all(axis=1) & (rows[["o","h","l","c"]] > 0).all(axis=1)
             & (rows.v >= 0) & (rows.h >= rows[["o","c","l"]].max(axis=1))
             & (rows.l <= rows[["o","c","h"]].min(axis=1)))
    return rows.loc[valid & (rows.index % BAR == 0) & (rows.index + BAR <= now)]


def side(value, threshold=0.0):
    return int(value > threshold) - int(value < -threshold)


def signals(rows, last, lookback):
    ix = list(range(last-lookback*BAR, last+BAR, BAR))
    if not all(t in rows.index for t in ix):
        return {}
    known = rows.loc[ix]
    past, current = known.iloc[:-1], known.iloc[-1]
    pct = float(current.c / past.c.iloc[0] - 1)
    momentum = side(pct)
    out = {"momentum_control": momentum, "pct_threshold": side(pct, .01)}
    std = float(past.c.std(ddof=0))
    if std > 0:
        out["price_zscore"] = side((current.c - past.c.mean()) / std, 1)
    total_vol = float(past.v.sum())
    if total_vol > 0:
        typical = (past.h + past.l + past.c) / 3
        vwap = float((typical * past.v).sum() / total_vol)
        out["vwap_reference"] = side(float(current.c/vwap - 1), .005)
    vol_std = float(past.v.std(ddof=0))
    if vol_std > 0:
        volume_z = (current.v - past.v.mean())/vol_std
        out["momentum_volume_z"] = momentum if volume_z >= 1 else 0
    return out


def observe(state, symbol, frame, now):
    """Preregister an unseen target; mark only its actual completed candle."""
    if frame.empty:
        return
    rows = clean(frame, now)
    if rows.empty:
        return
    last = int(rows.index[-1])
    book = state.setdefault(NAMESPACE, {}).setdefault(symbol, {})
    for n in WINDOWS:
        current = signals(rows, last, n) if 0 <= now-last-BAR < BAR else {}
        for factor in FACTORS:
            key = f"{factor}_{n}"
            cell = book.setdefault(key, {"marks":0, "directional":0, "missing":0,
                "gross":0.0, "cost_15bps_per_side":0.0, "cost_30bps_per_side":0.0,
                "pending":None, "status":"WAITING_SOURCE_OR_WARMUP"})
            pending = cell["pending"]
            if pending is not None:
                target = pending["target_ms"]
                if now < target+BAR:
                    continue
                if target not in rows.index:
                    if last < target+BAR:
                        continue
                    cell["missing"] += 1
                    cell["status"] = "MISSING_EXACT_TARGET"
                else:
                    op,cl = float(rows.at[target,"o"]),float(rows.at[target,"c"])
                    active = pending["side"] != 0
                    gross = pending["side"] * (cl/op-1)
                    if not math.isfinite(gross):
                        raise ValueError("NONFINITE_MARK")
                    cell["marks"] += 1
                    cell["directional"] += int(active)
                    cell["gross"] += gross
                    cell["cost_15bps_per_side"] += gross-(ROUND_TRIP_COSTS[0] if active else 0)
                    cell["cost_30bps_per_side"] += gross-(ROUND_TRIP_COSTS[1] if active else 0)
                    cell["status"] = "EXACT_REFERENCE_MARK"
                cell["pending"] = None
            if factor not in current or cell.get("feature_ms", -1)>=last:
                continue
            cell["pending"] = {"registered_ms": now, "target_ms": (now//BAR+1)*BAR, "side":current[factor]}
            cell["feature_ms"] = last
            cell["status"] = "WAITING_EXACT_TARGET"
