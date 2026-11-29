import tempfile
import unittest
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).parent))
from paper import BAR, INITIAL, SYMBOLS, run, seed, tick, _repair_missing_candles, _fresh_orderbook_quotes
import pandas as pd


def snap(now):
    weights={s:0. for s in SYMBOLS}
    weights[SYMBOLS[0]]=0.4
    return {"candle_ms":now-BAR,
            "weights":weights,
            "quotes":{s:{"bid":100.,"ask":100.2,"ts":now-1000} for s in SYMBOLS}}


class PaperTests(unittest.TestCase):
    def test_shadow_cohort_equal_start_and_no_backfill_or_control_mutation(self):
        from paper import advance_research_shadows, research_shadow_summary
        import copy
        t=200*BAR
        s=seed(t)
        tick(s,t,snap(t))  # pre-upgrade observation is never replayed
        x=snap(t+BAR)
        x["decision_trace"]={"actual_signal_parity":True,"candle_ms":x["candle_ms"],
             "shadow_alternative_signals_not_pnl":{
                "20pp":{k:(0.25 if k==SYMBOLS[1] else 0.) for k in SYMBOLS},
                "25pp":{k:0. for k in SYMBOLS}}}
        tick(s,t+BAR,x)
        original=copy.deepcopy(s)
        advance_research_shadows(s,t+BAR,x)
        self.assertEqual({k:v for k,v in s.items() if k!="research_shadows"},original)
        report=research_shadow_summary(s)
        self.assertEqual(report["started_ms"],t+BAR)
        self.assertEqual({b["observations"] for b in report["books"].values()},{1})
        self.assertEqual(report["books"]["25pp"]["trades"],0)
        self.assertGreater(report["books"]["20pp"]["trades"],0)
        self.assertFalse(report["paper_approved"])
        # Duplicate OHLC candle cannot create another observation.
        advance_research_shadows(s,t+BAR,x)
        self.assertEqual({b["observations"] for b in research_shadow_summary(s)["books"].values()},{1})

    def test_buy_spread_fee_and_no_duplicate(self):
        t=200*BAR;s=seed(t)
        self.assertTrue(tick(s,t,snap(t)))
        self.assertLess(s["ticks"][-1]["nav"],INITIAL)
        self.assertGreaterEqual(s["cash"],0)
        self.assertFalse(tick(s,t+1000,snap(t)))
        self.assertEqual(len(s["ticks"]),1)

    def test_full_exit_and_no_leverage(self):
        t=200*BAR;s=seed(t);tick(s,t,snap(t))
        x=snap(t+BAR);x["weights"][SYMBOLS[0]]=0.
        tick(s,t+BAR,x)
        self.assertAlmostEqual(s["qty"][SYMBOLS[0]],0.)
        x=snap(t+2*BAR);x["weights"][SYMBOLS[0]]=1.1
        with self.assertRaisesRegex(ValueError,"INVALID_EXPOSURE"):
            tick(s,t+2*BAR,x)

    def test_network_failure_preserves_state_and_idempotent_restart(self):
        t=200*BAR
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/"state.json";out=Path(d)/"out"
            def bad(_):raise TimeoutError("offline")
            state=run("start",path,out,now=t,snapshot_fn=bad)
            self.assertEqual(len(state["outages"]),1)
            restarted=run("start",path,out,now=t+BAR,snapshot_fn=snap)
            self.assertEqual(restarted["start_ms"],t)
            self.assertEqual(len(restarted["ticks"]),1)
            state=run("tick",path,out,now=t+BAR,snapshot_fn=snap)
            self.assertEqual(len(state["ticks"]),1)

    def test_missed_intervals_are_audited_without_backfill(self):
        t=200*BAR
        s=seed(t)
        self.assertTrue(tick(s,t,snap(t)))
        self.assertTrue(tick(s,t+3*BAR,snap(t+3*BAR)))
        self.assertEqual(len(s["ticks"]),2)
        self.assertEqual(len(s["trades"]),2)
        self.assertEqual(len(s["outages"]),0)
        self.assertEqual(s["continuity_gaps"][0]["count"],2)
        self.assertEqual(s["continuity_gaps"][0]["first_missed_candle_ms"],t)
        self.assertFalse(tick(s,t+3*BAR+100,snap(t+3*BAR)))
        self.assertEqual(len(s["continuity_gaps"]),1)

    def test_exact_gap_recovery_only(self):
        ts=[i*BAR for i in (1,2,4,5)]
        rows=[[x,100,101,99,100,1] for x in ts]
        df=pd.DataFrame(rows,columns=["ts","o","h","l","c","v"])
        class Fake:
            def fetch_ohlcv(self,sym,tf,since,limit,params):
                return [[3*BAR,100,101,99,100,1]]
        repaired=_repair_missing_candles(Fake(),"BTC/USDT",df)
        self.assertEqual(repaired.ts.tolist(),[i*BAR for i in (1,2,3,4,5)])

    def test_missing_gap_never_interpolated(self):
        ts=[i*BAR for i in (1,2,4)]
        df=pd.DataFrame([[x,100,101,99,100,1] for x in ts],
                        columns=["ts","o","h","l","c","v"])
        class Fake:
            def fetch_ohlcv(self,*args,**kwargs): return []
        with self.assertRaisesRegex(ValueError,"UNRECOVERABLE_BITGET_GAPS"):
            _repair_missing_candles(Fake(),"BTC/USDT",df)

    def test_fresh_books_without_ticker_timestamp(self):
        class Exchange:
            def fetch_order_book(self,sym,limit):
                return {"bids":[[100.,2.]],"asks":[[100.1,2.]],"timestamp":1000000}
        q=_fresh_orderbook_quotes(Exchange(),SYMBOLS,clock_ms=lambda:1001000)
        self.assertEqual(set(q),set(SYMBOLS))
        self.assertTrue(all(x["source"]=="bitget_spot_orderbook" for x in q.values()))
        # Top-of-book size is observed data, not hypothetical execution.
        self.assertTrue(all(x["bid_size"]==2. for x in q.values()))
        self.assertTrue(all(x["ask_size"]==2. for x in q.values()))
        self.assertTrue(all(x["top_bid_notional_usdt"]==200. for x in q.values()))
        self.assertTrue(all(x["top_ask_notional_usdt"]==200.2 for x in q.values()))

    def test_missing_book_sizes_are_unknown_not_fabricated_or_trade_blocked(self):
        class Exchange:
            def fetch_order_book(self,sym,limit):
                return {"bids":[[100.]],"asks":[[100.2]],"timestamp":1000000}
        q=_fresh_orderbook_quotes(Exchange(),SYMBOLS,clock_ms=lambda:1001000)
        self.assertTrue(all("bid_size" not in x and "ask_size" not in x for x in q.values()))
        self.assertTrue(all(x["bid"]==100. and x["ask"]==100.2 for x in q.values()))

    def test_transient_stale_book_recovered_from_same_venue(self):
        from unittest.mock import patch
        class Exchange:
            calls=0
            def fetch_order_book(self,sym,limit):
                self.calls+=1
                if self.calls==1:
                    return {"bids":[[100.,2.]],"asks":[[100.1,2.]],"timestamp":1}
                return {"bids":[[100.,2.]],"asks":[[100.1,2.]],"timestamp":1000000}
        ex=Exchange()
        with patch("paper.time.sleep") as delay:
            quotes=_fresh_orderbook_quotes(ex,SYMBOLS,clock_ms=lambda:1001000)
        self.assertEqual(ex.calls,len(SYMBOLS)+1)
        self.assertEqual(quotes[SYMBOLS[0]]["ts"],1000000)
        self.assertEqual(quotes[SYMBOLS[0]]["source"],"bitget_spot_orderbook")
        delay.assert_called_once_with(1.5)

    def test_repeated_stale_books_never_allow_a_paper_fill(self):
        from unittest.mock import patch
        class Exchange:
            calls=0
            def fetch_order_book(self,sym,limit):
                self.calls+=1
                return {"bids":[[100.,2.]],"asks":[[100.1,2.]],"timestamp":1}
        ex=Exchange()
        with patch("paper.time.sleep") as delay:
            with self.assertRaisesRegex(ValueError,"STALE_ORDERBOOK_QUOTE"):
                _fresh_orderbook_quotes(ex,SYMBOLS,clock_ms=lambda:1001000)
        self.assertEqual(ex.calls,3)
        self.assertEqual(delay.call_count,2)

    def test_missing_stale_and_crossed_book_fail_closed(self):
        class Exchange:
            book={}
            def fetch_order_book(self,sym,limit):return self.book
        e=Exchange()
        for book in (
            {"bids":[[100,1]],"asks":[[101,1]],"timestamp":None},
            {"bids":[[100,1]],"asks":[[101,1]],"timestamp":100000},
            {"bids":[[101,1]],"asks":[[100,1]],"timestamp":1000000},
        ):
            e.book=book
            with self.assertRaisesRegex(ValueError,"ORDERBOOK_QUOTE"):
                _fresh_orderbook_quotes(e,SYMBOLS,clock_ms=lambda:1001000)


if __name__=="__main__":unittest.main()
