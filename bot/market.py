"""Public Bitget closed candles. Never infer missing prices or mix venues."""
from __future__ import annotations

import math
import time
import pandas as pd

TF_MS = {"1h": 3_600_000, "4h": 14_400_000, "1d": 86_400_000}
MAX_RECOVERY_BARS = 40


def closes(ex, symbols: list[str], timeframe: str = "4h", days: int = 420,
           *, min_bars: int = 2, now_ms: int | None = None) -> dict[str, pd.Series]:
    out = {}
    now = int(time.time() * 1000) if now_ms is None else now_ms
    step = TF_MS[timeframe]
    expected = (now // step - 1) * step
    for sym in symbols:
        start = ((now - days * 86_400_000 + step - 1) // step) * step
        since, prices = start, {}

        def add(batch):
            for row in batch:
                if len(row) < 6:
                    raise ValueError(f"OHLCV_INVALID_ROW:{sym}")
                ts = row[0]
                if isinstance(ts, bool) or not isinstance(ts, int) or ts % step:
                    raise ValueError(f"OHLCV_UNALIGNED_TIMESTAMP:{sym}")
                if ts < start or ts > expected:
                    continue
                price = float(row[4])
                if not math.isfinite(price) or price <= 0:
                    raise ValueError(f"OHLCV_INVALID_CLOSE:{sym}")
                if ts in prices and prices[ts] != price:
                    raise ValueError(f"OHLCV_CONFLICTING_CLOSE:{sym}:{ts}")
                prices[ts] = price

        for _ in range(100):
            batch = ex.fetch_ohlcv(sym, timeframe, since=since, limit=200)
            if not batch:
                break
            add(batch)
            last = max(row[0] for row in batch)
            if last >= expected:
                break
            # A one-candle overlap prevents an exclusive since boundary from
            # dropping a bar. Repeated conflicting closes are not deduplicated.
            if last <= since:
                break
            since = last

        if not prices:
            raise ValueError(f"OHLCV_LATEST_CLOSED_MISSING:{sym}:{expected}")
        stamps = sorted(prices)
        missing = []
        for left, right in zip(stamps, stamps[1:] + [expected + step]):
            n = (right - left) // step - 1
            if len(missing) + n > MAX_RECOVERY_BARS:
                raise ValueError(f"OHLCV_HISTORY_GAP:{sym}:recovery_limit")
            missing.extend(range(left + step, right, step))
        # Recover bounded exact timestamps from the same spot venue; ensure
        # nearby repeated prices still agree. No interpolation or truncation.
        for ts in missing:
            if ts in prices:
                continue
            for params in ({"useHistoryEndpoint": True}, {}):
                batch = ex.fetch_ohlcv(sym, timeframe, since=ts-3*step,
                                      limit=12, params=params)
                add(batch)
                if ts in prices:
                    break
            if ts not in prices:
                reason = "LATEST_CLOSED_MISSING" if ts == expected else "HISTORY_GAP"
                raise ValueError(f"OHLCV_{reason}:{sym}:{ts}")
        stamps = sorted(prices)
        if stamps[-1] != expected:
            raise ValueError(f"OHLCV_LATEST_CLOSED_MISSING:{sym}:{expected}")
        if len(stamps) < min_bars:
            raise ValueError(f"OHLCV_INSUFFICIENT_HISTORY:{sym}:{len(stamps)}")
        if any(b - a != step for a, b in zip(stamps, stamps[1:])):
            raise ValueError(f"OHLCV_HISTORY_GAP:{sym}")
        out[sym] = pd.Series([prices[t] for t in stamps], index=pd.to_datetime(stamps, unit="ms"))
    return out
