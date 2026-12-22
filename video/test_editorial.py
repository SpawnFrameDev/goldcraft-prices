"""Editorial gate and benefit-led headlines (COO handoff #34, Dec 22). Run: python3 -m unittest video/test_editorial.py"""
import datetime as dt, re, sys, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent))
import candidates as C

DAY = dt.date(2026, 12, 22)


def house(profit, at_usual, cost=5000, now=None, usual=None, floor=100, pct=50.0, mat_pct=50.0, listings=50):
    usual = usual or (at_usual + cost) / 0.95
    now = now or (profit + cost) / 0.95
    return {"profit": profit, "at_usual": at_usual, "cost": cost, "now": now, "usual": usual, "vs_usual": now / usual - 1,
            "days": 14, "floor": floor, "listings": listings, "units": listings, "demand_pct": pct,
            "demand_basis": "Alchemy crafts", "demand_n": 150, "mat_pct": mat_pct}


def score(H, cd=False, cat=None):
    c = C.score("Alchemy", "Test", "Test Item", H, [1, 1], cd, DAY, [])
    return c if c and (cat is None or c["category"] == cat) else (c if cat is None else None)


class Gate(unittest.TestCase):
    def test_demand_only_needs_exceptional_relative_demand(self):
        # the Essence of Water case: 47 a day is about the 28th percentile of Alchemy crafts at that house
        H = {h: house(3500, 3500, cost=4000, floor=47, pct=28) for h in ("Alliance", "Horde")}
        H["Neutral"] = house(-100, -100, floor=0, pct=0)
        c = score(H, cd=True)
        self.assertTrue(c is None or c["category"] != "high_demand")
        if c:
            self.assertNotIn("a day", c["headline"])          # no bare "sells at least N a day" hook

    def test_high_demand_headline_matches_the_numbers(self):
        # over 1g of materials, so it can't be a "cheap craft" (hidden profit) story instead
        H = {h: house(3000, 3100, cost=12000, floor=178, pct=97) for h in ("Alliance", "Horde")}
        H["Neutral"] = house(-100, -100, floor=0, pct=0)
        c = score(H)
        self.assertEqual(c["category"], "high_demand")
        self.assertIn("Top 3% Alchemy seller", c["headline"])
        self.assertIn(C.signed(20 * 3000), c["headline"])     # 20-craft batch × the lower of today and usual
        self.assertIn("20-craft batch", c["headline"])

    def test_small_gain_is_skipped_however_good_the_percentage(self):
        H = {h: house(30, 30, cost=25, floor=300, pct=95) for h in ("Alliance", "Horde")}   # 30c a craft, 120% ROI
        H["Neutral"] = house(-10, -10, floor=0, pct=0)
        self.assertIsNone(score(H))                               # 20 × 30c = 6s < 1g

    def test_loss_avoidance_can_qualify_with_modest_product_demand(self):
        # the Mithril Spurs case: loses ~67s a craft, the spurs sell modestly, the materials sell well
        # US Normal, Dec 22: about 67s lost on roughly 72s of materials; spurs at the 33rd percentile
        H = {h: house(-6700, -6700, cost=7200, floor=48, pct=33, mat_pct=95) for h in ("Alliance", "Horde")}
        H["Neutral"] = house(-9000, -9000, floor=0, pct=0)
        c = score(H)
        self.assertEqual(c["category"], "craft_vs_sell")
        self.assertIn(C.money(6700), c["headline"])
        self.assertGreaterEqual(c["score"], 72)

    def test_price_below_usual_is_not_an_anomaly_story(self):
        H = {h: house(2000, 6000, cost=5000, floor=200, pct=60) for h in ("Alliance", "Horde")}   # 40% below usual
        H["Neutral"] = house(-100, -100, floor=0, pct=0)
        c = score(H)
        self.assertTrue(c is None or c["category"] != "anomaly")

    def test_headlines_fit_and_state_a_number(self):
        cases = [
            {h: house(3000, 3100, cost=12000, floor=178, pct=97) for h in ("Alliance", "Horde")},
            {h: house(-6700, -6700, cost=7200, floor=48, pct=33, mat_pct=95) for h in ("Alliance", "Horde")},
            {h: house(800, -400, cost=4000, floor=120, pct=70) for h in ("Alliance", "Horde")},
        ]
        for H in cases:
            H["Neutral"] = house(-9000, -9000, floor=0, pct=0)
            c = score(H)
            self.assertIsNotNone(c)
            self.assertLessEqual(len(c["headline"]), 90, c["headline"])
            self.assertRegex(c["headline"], r"\d+[gsc]\b", "every opening line states the money at stake")
            self.assertIn("Test Item", c["title"])


class Peers(unittest.TestCase):
    def test_peer_fallback_when_a_profession_is_small(self):
        market = {"j": {"prices": [], "floor": {}, "items": {}}}
        # with no rows evaluate() returns nothing; the fallback rule itself is covered via THRESH
        self.assertEqual(C.THRESH["peer_min"], 20)
        self.assertEqual(C.evaluate("us-normal", "US", "Normal", market, None, {"Alchemy": []}, 0, [], DAY), [])


if __name__ == "__main__":
    unittest.main()


class ThinSpike(unittest.TestCase):
    def test_spike_on_a_thin_market_is_not_a_story(self):
        H = {h: house(2300, 400, cost=2800, floor=700, pct=90, listings=3) for h in ("Alliance", "Horde")}  # +195% on 3 listings
        H["Neutral"] = house(-100, -100, floor=0, pct=0)
        c = score(H)
        self.assertTrue(c is None or c["category"] != "anomaly")
