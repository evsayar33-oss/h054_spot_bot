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
        c.observe(state,"BTC/USDT",frame(400),400*c.BAR)
        first=dict(state[c.VERSION]["BTC/USDT"]["pending"])
        c.observe(state,"BTC/USDT",frame(400),400*c.BAR)
        self.assertEqual(state[c.VERSION]["BTC/USDT"]["pending"],first)
        self.assertEqual(state["balance"],123)
        self.assertFalse(c.summary(state)["live_allowed"])
