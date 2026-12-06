"""No external access or live orders; exact bar-path regressions."""
import pytest
from bot.market import closes

STEP = 14_400_000
NOW = 1000 * STEP + 60_000
EXPECTED = NOW // STEP * STEP - STEP

def row(t, close=100):
    return [t, close, close, close, close, 1]

class Exchange:
    def __init__(self, data):
        self.data = data

    def fetch_ohlcv(self, sym, timeframe, since, limit):
        return [r for r in self.data[sym] if r[0] >= since][:limit]

def good():
    return [row(EXPECTED - 2*STEP), row(EXPECTED - STEP), row(EXPECTED), row(EXPECTED+STEP)]

def collect(data, minimum=3):
    return closes(Exchange(data), list(data), min_bars=minimum, now_ms=NOW)

def test_identical_closed_clock_excludes_forming_bar():
    result = collect({"BTC":good(), "ETH":good()})
    assert len(result["BTC"]) == 3
    assert result["BTC"].index.equals(result["ETH"].index)
    assert result["BTC"].index[-1].value // 1_000_000 == EXPECTED

@pytest.mark.parametrize("bad,reason", [
    (good()[:2], "LATEST_CLOSED_MISSING"),
    ([good()[0],good()[2],good()[3]], "HISTORY_GAP"),
    (good()[1:], "INSUFFICIENT_HISTORY"),
    ([good()[0],good()[1],row(EXPECTED, float("nan")),good()[3]], "INVALID_CLOSE"),
    ([good()[0],good()[1],row(EXPECTED,100),row(EXPECTED,101),good()[3]], "CONFLICTING_CLOSE"),
])
def test_one_bad_asset_rejects_all(bad, reason):
    with pytest.raises(ValueError,match=reason):
        collect({"BTC":good(), "ETH":bad}, minimum=2 if reason=="HISTORY_GAP" else 3)

def test_exact_duplicate_is_not_extra_observation():
    result=collect({"BTC":[good()[0],good()[0],*good()[1:]]})
    assert len(result["BTC"])==3
