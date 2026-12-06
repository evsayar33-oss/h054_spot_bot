"""Public Bitget data through ccxt (no key needed): closed 4h candles with enough history for the rule."""
from __future__ import annotations

import time
import math

import pandas as pd

TF_MS = {"1h": 3_600_000, "4h": 14_400_000, "1d": 86_400_000}


def closes(ex, symbols: list[str], timeframe: str = "4h", days: int = 420,
           *, min_bars: int = 2, now_ms: int | None = None) -> dict[str, pd.Series]:
    out = {}
    now = int(time.time() * 1000) if now_ms is None else now_ms
    step = TF_MS[timeframe]
    expected = (now // step - 1) * step
    for sym in symbols:
        since, rows = now - days * 86_400_000, []
        for _ in range(100):
            batch = ex.fetch_ohlcv(sym, timeframe, since=since, limit=200)
            if not batch:
                break
            rows += batch
            nxt = batch[-1][0] + step
            if nxt <= since:
                raise ValueError(f"OHLCV_PAGINATION_STALLED:{sym}")
            if nxt >= now or len(batch) < 2:
                break
            since = nxt
        # Exact closed candle at a single frozen clock for every asset.
        # Conflicting duplicates and history gaps change bar-count indicators.
        # Reject the entire snapshot rather than calculate weights from them.
        prices = {}
        for row in rows:
            if len(row) < 6:
                raise ValueError(f"OHLCV_INVALID_ROW:{sym}")
            ts = row[0]
            if isinstance(ts, bool) or not isinstance(ts, int) or ts % step:
                raise ValueError(f"OHLCV_UNALIGNED_TIMESTAMP:{sym}")
            if ts > expected:
                continue  # the forming candle is not evidence
            price = float(row[4])
            if not math.isfinite(price) or price <= 0:
                raise ValueError(f"OHLCV_INVALID_CLOSE:{sym}")
            if ts in prices and prices[ts] != price:
                raise ValueError(f"OHLCV_CONFLICTING_CLOSE:{sym}:{ts}")
            prices[ts] = price
        stamps = sorted(prices)
        if not stamps or stamps[-1] != expected:
            raise ValueError(f"OHLCV_LATEST_CLOSED_MISSING:{sym}:{expected}")
        if len(stamps) < min_bars:
            raise ValueError(f"OHLCV_INSUFFICIENT_HISTORY:{sym}:{len(stamps)}")
        if any(b - a != step for a, b in zip(stamps, stamps[1:])):
            raise ValueError(f"OHLCV_HISTORY_GAP:{sym}")
        out[sym] = pd.Series([prices[t] for t in stamps], index=pd.to_datetime(stamps, unit="ms"))
    return out
