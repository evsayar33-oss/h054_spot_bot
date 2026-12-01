import unittest
import pandas as pd
from research.regime_band30.independent_marks import observe,BAR
class Continuity(unittest.TestCase):
    def test_short_symbol_tracks_independently(self):
        state={}
        t=BAR*100
        x=pd.DataFrame({"ts":[t+i*BAR for i in range(31)],"o":range(100,131),"h":range(101,132),"l":range(99,130),"c":range(100,131),"v":1})
        now=t+31*BAR
        observe(state,"BTC/USDT",x,now)
        r=state["independent_marks"]["BTC/USDT"]["rules"]
        self.assertEqual(r["momentum_30"]["pending"]["side"],1)
        self.assertEqual(r["reverse_30"]["pending"]["side"],-1)
        self.assertIsNone(r["momentum_1200"]["pending"])
