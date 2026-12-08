import unittest
from research.regime_band30 import native_challenger as c
from research.regime_band30.test_costed_factors import frame

class NativeChallenger(unittest.TestCase):
    def test_exact_grid_and_missing_features(self):
        self.assertEqual(len({c.unrank(i) for i in range(c.COUNT)}),c.COUNT)
        self.assertIsNone(c.side_for({"pct":1},("pct","zscore"),"both"))
        self.assertEqual(c.side_for({"pct":1,"zscore":-1},("pct","zscore"),"both"),0)
        self.assertEqual(c.side_for({"pct":1},("pct",),"reverse"),-1)
    def test_mark_only_real_exact_completed_bars_and_cost(self):
        g=c.clean(frame(),96*c.BAR)
        reg={"target_ms":95*c.BAR,"side":1,"exit":"hold1"}
        self.assertIsNone(c.settle(g,reg,95*c.BAR))
        r=c.settle(g,reg,96*c.BAR)
        self.assertAlmostEqual(r["stress"],196/195-1-.006)
    def test_same_feature_not_repeated_and_original_state_untouched(self):
        state={"balance":123}
        c.observe(state,"BTC/USDT",frame(1300),1300*c.BAR)
        first=dict(state[c.VERSION]["BTC/USDT"]["pending"])
        c.observe(state,"BTC/USDT",frame(1300),1300*c.BAR)
        self.assertEqual(state[c.VERSION]["BTC/USDT"]["pending"],first)
        self.assertEqual(state["balance"],123)
        self.assertFalse(c.summary(state)["live_allowed"])

    def test_dynamic_grid_is_distinct_and_frozen(self):
        self.assertEqual(len({c.dynamic_unrank(i) for i in range(c.DYNAMIC_COUNT)}),c.DYNAMIC_COUNT)
        self.assertGreater(c.DYNAMIC_COUNT,c.COUNT)
        state={"balance":123}
        c.observe(state,"BTC/USDT",frame(1300),1300*c.BAR)
        import copy
        old=copy.deepcopy(state)
        c.observe_dynamic(state,"BTC/USDT",frame(1300),1300*c.BAR)
        self.assertEqual({k:state[k] for k in old},old)
        self.assertTrue(state[c.DYNAMIC_VERSION]["BTC/USDT"]["pending"])
        before=copy.deepcopy(state)
        c.observe_dynamic(state,"BTC/USDT",frame(1300),1300*c.BAR)
        self.assertEqual(state,before)

    def test_dynamic_trail_uses_frozen_atr_and_matched_hold(self):
        import pandas as pd
        data=pd.DataFrame({"ts":[i*c.BAR for i in range(3)],"o":[100,104,101],
            "h":[105,105,104],"l":[99,100,100],"c":[104,101,103],"v":[1,1,1]})
        g=c.clean(data,3*c.BAR)
        p={"target_ms":0,"side":1,"hold":3,"policy":["trailing_atr",1.,4.],"atr":2.}
        self.assertIsNone(c.dynamic_settle(g,p,2*c.BAR))
        r=c.dynamic_settle(g,p,3*c.BAR)
        self.assertEqual(r["exit_reason"],"ATR_TRAIL")
        self.assertAlmostEqual(r["gross"],.01)
        self.assertAlmostEqual(r["hold_control_stress"],.03-.006)
        self.assertAlmostEqual(r["paired_excess"],-.02)
        self.assertEqual(r["elapsed_bars"],2)
        self.assertEqual(r["control_bars"],3)
        self.assertEqual(r["adverse_close"],0)
        # Later control loss cannot be attributed to the already exited policy.
        data.loc[2,["c","l"]]=[97,96]
        altered=c.dynamic_settle(c.clean(data,3*c.BAR),p,3*c.BAR)
        self.assertAlmostEqual(altered["control_adverse_close"],.03)
        self.assertEqual(altered["adverse_close"],0)

    def test_dynamic_missing_outcome_and_atr_do_not_invent_data(self):
        g=c.clean(frame(40),40*c.BAR)
        self.assertIsNone(c.frozen_atr(g.drop(30*c.BAR),39*c.BAR))
        p={"target_ms":30*c.BAR,"side":1,"hold":6,"policy":["fixed_atr",1.,2.],"atr":2.}
        self.assertEqual(c.dynamic_settle(g.drop(32*c.BAR),p,40*c.BAR),{"missing":True})

    def test_bounded_native_gap_repair_retains_exact_rows(self):
        end=(max(c.WINDOWS)+16)*c.BAR
        data=frame(max(c.WINDOWS)+16)
        missing=end-3*c.BAR
        raw=data.loc[data.ts!=missing].copy()
        calls=[]
        class Fake:
            def fetch_ohlcv(self,symbol,tf,**kwargs):
                calls.append((symbol,tf,kwargs))
                return data.loc[data.ts==missing,["ts","o","h","l","c","v"]].values.tolist()
        out,health=c.recover_native_gaps(Fake(),"BTC/USDT",raw,end,lambda fn,*a,**k:fn(*a,**k))
        self.assertEqual(health["missing_bars"],0)
        self.assertEqual(health["recovered_bars"],1)
        self.assertEqual(health["latest_contiguous_bars"],max(c.WINDOWS)+16)
        self.assertEqual(len(calls),1)
        self.assertEqual(out.loc[out.ts==missing,"c"].iloc[0],data.loc[data.ts==missing,"c"].iloc[0])
        out,health=c.recover_native_gaps(Fake(),"BTC/USDT",raw,end,lambda *a,**k:[],max_requests=1)
        self.assertEqual(health["missing_bars"],1)
        self.assertEqual(health["latest_contiguous_bars"],2)

    def test_page_overlap_prevents_since_exclusive_boundary_gaps(self):
        n=max(c.WINDOWS)+16;data=frame(n)
        end=n*c.BAR
        for exclusive in (False,True):
            class Fake:
                def fetch_ohlcv(self,symbol,tf,since,limit):
                    mask=data.ts>since if exclusive else data.ts>=since
                    return data.loc[mask,["ts","o","h","l","c","v"]].head(limit).values.tolist()
            out,error=c.fetch_native_window(Fake(),"BTC/USDT",end,lambda fn,*a,**k:fn(*a,**k))
            self.assertIsNone(error)
            self.assertEqual(len(out),n)
            self.assertEqual(len(c.clean(out,end)),n)
            self.assertEqual(list(out.ts),list(data.ts))
