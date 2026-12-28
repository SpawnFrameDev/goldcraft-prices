"""Editorial gate and benefit-led headlines (COO handoff spawnframe-reports#34, review fixes #35).
Run: python3 -m unittest video/test_editorial.py video/test_rank.py"""
import datetime as dt, sys, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent))
import candidates as C

DAY = dt.date(2026, 12, 22)


def house(profit, at_usual, cost=5000, now=None, usual=None, floor=100, pct=50.0, mat_pct=50.0, mat_floor=500,
          listings=50, basis="Alchemy crafts"):
    usual = usual or (at_usual + cost) / 0.95
    now = now or (profit + cost) / 0.95
    return {"profit": profit, "at_usual": at_usual, "cost": cost, "now": now, "usual": usual, "vs_usual": now / usual - 1,
            "days": 14, "floor": floor, "listings": listings, "units": listings, "demand_pct": pct,
            "demand_basis": basis, "demand_n": 150, "mat_pct": mat_pct, "mat_floor": mat_floor}


def market(alliance, horde=None, neutral=None):
    return {"Alliance": alliance, "Horde": horde or dict(alliance),
            "Neutral": neutral or house(-9000, -9000, floor=0, pct=0, mat_floor=0)}


def score(H, cd=False, made=1):
    return C.score("Alchemy", "Test", "Test Item", H, [1, 1], cd, DAY, [], made)


class Gate(unittest.TestCase):
    def test_demand_only_needs_exceptional_relative_demand(self):
        # Essence of Water, Dec 21: 47 a day was about the 28th percentile of Alchemy crafts at that house
        c = score(market(house(3500, 3500, cost=4000, floor=47, pct=28)), cd=True)
        self.assertTrue(c is None or c["category"] != "high_demand")
        if c:
            self.assertNotIn("sold daily", c["headline"])

    def test_high_demand_says_observed_minimum_and_matches_the_numbers(self):
        c = score(market(house(3000, 3100, cost=12000, floor=178, pct=97)))
        self.assertEqual(c["category"], "high_demand")
        self.assertIn("178+ sold daily, top 3% of Alchemy crafts at Alliance AH", c["headline"])
        self.assertIn(C.signed(20 * 3000) + " for 20 crafts", c["headline"])
        self.assertIn("observed minimum", c["why"])
        self.assertEqual(c["gain"]["amount"], C.signed(20 * 3000))
        self.assertEqual((c["gain"]["crafts"], c["gain"]["items"]), (20, 20))

    def test_small_gain_is_skipped_however_good_the_percentage(self):
        self.assertIsNone(score(market(house(30, 30, cost=25, floor=300, pct=95))))   # 20 × 30c = 6s < 1g

    def test_loss_avoidance_with_modest_product_demand_counts_the_cut_on_materials(self):
        # Mithril Spurs, US Normal Dec 22: about 67s lost against ~72s of materials; spurs at the 33rd percentile
        c = score(market(house(-6700, -6700, cost=7200, floor=48, pct=33, mat_pct=95)))
        self.assertEqual(c["category"], "craft_vs_sell")
        net = 6700 - 0.05 * 7200                                   # selling the materials pays the cut too
        self.assertIn(f"Loses {C.money(net)} a craft vs selling the materials", c["headline"])
        self.assertGreaterEqual(c["score"], 72)

    def test_craft_vs_sell_needs_materials_seen_selling(self):
        c = score(market(house(-6700, -6700, cost=7200, floor=48, pct=33, mat_pct=95, mat_floor=3)))
        self.assertTrue(c is None or c["category"] != "craft_vs_sell")

    def test_craft_vs_sell_not_when_selling_materials_is_no_better(self):
        # loses 3s at usual prices, but selling 1g of materials costs 5s in cut: no real loss vs selling
        c = score(market(house(-300, -300, cost=10000, floor=200, pct=60, mat_pct=95)))
        self.assertTrue(c is None or c["category"] != "craft_vs_sell")

    def test_price_below_usual_is_not_an_anomaly_story(self):
        c = score(market(house(2000, 6000, cost=5000, floor=200, pct=60)))
        self.assertTrue(c is None or c["category"] != "anomaly")

    def test_headlines_fit_and_state_the_money(self):
        for H in (market(house(3000, 3100, cost=12000, floor=178, pct=97)),
                  market(house(-6700, -6700, cost=7200, floor=48, pct=33, mat_pct=95)),
                  market(house(800, -400, cost=4000, floor=120, pct=70))):
            c = score(H)
            self.assertIsNotNone(c)
            self.assertLessEqual(len(c["headline"]), 90, c["headline"])
            self.assertRegex(c["headline"], r"\d+[gsc]\b")
            self.assertIn("Test Item", c["title"])


class UnknownAndThin(unittest.TestCase):
    def test_spike_with_unknown_listings_fails_closed(self):
        H = market(house(2300, 400, cost=2800, floor=700, pct=90, listings=None))   # +195%, listings unknown
        c = score(H)
        self.assertTrue(c is None or c["category"] != "anomaly")

    def test_spike_on_a_thin_market_is_not_a_story(self):
        c = score(market(house(2300, 400, cost=2800, floor=700, pct=90, listings=3)))
        self.assertTrue(c is None or c["category"] != "anomaly")

    def test_trap_needs_observed_turnover(self):
        # looks profitable on a price spike, loses at usual, but nothing has been seen selling
        c = score(market(house(2000, -3000, cost=8000, floor=0, pct=0, listings=40)))
        self.assertTrue(c is None or c["category"] != "trap")


class YieldAndCooldown(unittest.TestCase):
    def test_multi_item_recipe_uses_whole_crafts_and_says_each(self):
        # 5 items a craft, at least 100 sold a day: a fifth is 20 items = 4 crafts
        c = score(market(house(1500, 1600, cost=500, floor=100, pct=95)), made=5)
        self.assertEqual((c["gain"]["crafts"], c["gain"]["items"]), (4, 20))
        self.assertIn("each", c["headline"])
        self.assertNotIn("a craft", c["headline"])
        self.assertEqual(c["gain"]["amount"], C.signed(20 * 1500))

    def test_too_little_selling_for_one_multi_item_craft(self):
        self.assertIsNone(score(market(house(30000, 30000, cost=2000, floor=24, pct=95)), made=5))   # 24/5 < 5 items

    def test_cooldown_is_one_craft(self):
        c = score(market(house(35000, 35000, cost=2700, floor=40, pct=23)), cd=True)
        self.assertIsNotNone(c)
        self.assertEqual(c["gain"]["crafts"], 1)
        self.assertIn("per cooldown", c["gain"]["basis"])


class FactionFocus(unittest.TestCase):
    def test_blackwater_is_never_the_focus(self):
        bw = house(-9000, -9000, floor=5000, pct=99, mat_floor=900)   # sells far more at Blackwater, loses there too
        c = score(market(house(-6700, -6700, cost=7200, floor=48, pct=33, mat_pct=95), neutral=bw))
        self.assertIsNotNone(c)
        self.assertNotIn("Blackwater", c["headline"] + c["title"])
        self.assertIn(c["demand"]["house"], ("Alliance AH", "Horde AH"))


class Peers(unittest.TestCase):
    def test_profession_peers_when_enough(self):
        prof = list(range(1, 41))                    # 40 Alchemy crafts with measured sales
        pct, basis, n = C.rank_demand(prof, list(range(1, 500)), "Alchemy", 37)
        self.assertEqual((basis, n), ("Alchemy crafts", 40))
        self.assertAlmostEqual(pct, 90.0)

    def test_falls_back_to_all_crafted_items_when_a_profession_is_small(self):
        pct, basis, n = C.rank_demand([5, 9, 12], list(range(1, 201)), "First Aid", 181)
        self.assertEqual((basis, n), ("crafted items", 200))
        self.assertAlmostEqual(pct, 90.0)

    def test_nothing_seen_selling_ranks_zero(self):
        self.assertEqual(C.rank_demand(list(range(1, 41)), [], "Alchemy", 0)[0], 0.0)


class ProductionHook(unittest.TestCase):
    """produce.py keeps the checked benefit line in both formats and on the mystery fallback (#35)."""
    @classmethod
    def setUpClass(cls):
        try:
            import produce
        except Exception as e:                       # the renderer needs Playwright; skip where it isn't installed
            raise unittest.SkipTest(f"produce.py not importable here: {e}")
        cls.P = produce

    def test_final_hook_is_the_candidate_claim(self):
        cand = {"headline": "Loses 63s 40c a craft vs selling the materials. Sell them instead.", "category": "craft_vs_sell"}
        self.assertEqual(self.P.final_hook(cand, {}), cand["headline"])

    def test_mystery_fallback_keeps_the_checked_hook(self):
        story = {"format": "three-houses", "hook": "Checked line"}
        cand = {"profession": "Alchemy", "item": "Test Item"}
        kept, note = self.P.as_mystery(story, cand, "icon.png", lambda s: ["text outside the safe area"])
        self.assertEqual(kept, story)
        self.assertEqual(kept["hook"], "Checked line")
        self.assertIn("used the original format", note)
        mys, note = self.P.as_mystery(story, cand, "icon.png", lambda s: [])
        self.assertEqual((mys["format"], mys["hook"], note), ("mystery", "Checked line", None))


class TikTok(unittest.TestCase):
    def meta(self, fmt, hook):
        import produce as P
        cand = {"item": "Rugged Leather", "market": "US Normal", "profession": "First Aid", "category": "trap", "why": "Why",
                "headline": "Loses 15s a craft.", "houses": {"Alliance": {"sold_a_day_at_least": 30}}}
        return P.metadata(cand, {"when": "Dec 28, 1:38 PM ET", "format": fmt, "hook": hook}, "SF-20261228-1pm")["tiktok"]["caption"]

    def test_mystery_never_names_the_item(self):
        self.assertNotIn("Rugged Leather", self.meta("mystery", "Can you guess it?"))

    def test_other_formats_name_it_and_stay_short(self):
        c = self.meta("three-houses", "Loses money. " * 40)
        self.assertTrue(c.startswith("Rugged Leather: "))
        self.assertLessEqual(len(c), 300)
        self.assertTrue(c.endswith("#WoWForever #wowgold #FirstAid"))
        self.assertNotIn("Ref:", c)


if __name__ == "__main__":
    unittest.main()
