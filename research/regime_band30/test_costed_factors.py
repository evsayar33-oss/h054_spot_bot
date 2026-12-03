import copy
import unittest

import pandas as pd

from research.regime_band30 import costed_factors as f


def frame(n=96):
    p = list(range(100, 100+n))
    return pd.DataFrame(dict(ts=[i*f.BAR for i in range(n)], o=p, h=[i+2 for i in p],
                             l=[i-1 for i in p], c=[i+1 for i in p], v=list(range(50,50+n))))


class CostedFactors(unittest.TestCase):
    def test_exact_target_and_roundtrip_costs_no_existing_state_change(self):
        state = {"cash":90,"trades":[1],"independent_marks":{"old":7}}
        incumbent = copy.deepcopy(state)
        first = 94*f.BAR
        f.observe(state,"BTC/USDT",frame(),first)
        b = state[f.NAMESPACE]["BTC/USDT"]
        self.assertEqual(len(b),10)
        self.assertEqual(b["momentum_control_30"]["feature_ms"],93*f.BAR)
        self.assertEqual(b["momentum_control_30"]["pending"]["target_ms"],95*f.BAR)
        self.assertEqual(b["momentum_control_30"]["marks"],0)
        f.observe(state,"BTC/USDT",frame(),96*f.BAR)
        x=b["momentum_control_30"]
        self.assertEqual(x["marks"],1)
        self.assertEqual(x["directional"],1)
        self.assertAlmostEqual(x["gross"],196/195-1)
        self.assertAlmostEqual(x["cost_15bps_per_side"],x["gross"]-.003)
        self.assertAlmostEqual(x["cost_30bps_per_side"],x["gross"]-.006)
        self.assertEqual({k:state[k] for k in incumbent}, incumbent)
        f.observe(state,"BTC/USDT",frame(),96*f.BAR)
        self.assertEqual(x["marks"],1)

    def test_no_interpolated_candle_or_moved_entry(self):
        state={}
        f.observe(state,"BTC/USDT",frame(),94*f.BAR)
        f.observe(state,"BTC/USDT",frame(100).drop(index=95),100*f.BAR)
        x=state[f.NAMESPACE]["BTC/USDT"]["momentum_control_30"]
        self.assertEqual(x["missing"],1)
        self.assertEqual(x["marks"],0)
        self.assertIsNone(x["pending"])

    def test_flat_is_zero_and_incomplete_feature_is_unknown(self):
        p=frame()
        p["v"]=0
        state={}
        f.observe(state,"ETH/USDT",p,94*f.BAR)
        lane=state[f.NAMESPACE]["ETH/USDT"]
        self.assertIsNotNone(lane["price_zscore_30"]["pending"])
        self.assertIsNone(lane["vwap_reference_30"]["pending"])
        self.assertIsNone(lane["momentum_volume_z_30"]["pending"])
