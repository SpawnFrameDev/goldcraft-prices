"""Mystery-slot ordering (Dec 22): the slot's preference order comes first, then score.
Run: python3 -m unittest video/test_rank.py"""
import ast, pathlib, unittest

# load rank_key alone, so the test doesn't need the renderer's dependencies
src = pathlib.Path(__file__).with_name("produce.py").read_text(encoding="utf-8")
fn = next(n for n in ast.parse(src).body if isinstance(n, ast.FunctionDef) and n.name == "rank_key")
ns = {}
exec(compile(ast.Module(body=[fn], type_ignores=[]), "produce.py", "exec"), ns)
rank_key = ns["rank_key"]


def order(cands, prefer, mystery=False):
    return [c["id"] for c in sorted(cands, key=lambda c: rank_key(c, prefer, mystery))]


def old_order(cands, prefer):   # the ranking before Dec 22
    return [c["id"] for c in sorted(cands, key=lambda c: (c["category"] not in prefer, -c["score"]))]


class RankTest(unittest.TestCase):
    cands = [
        {"id": "demand90", "category": "high_demand", "score": 90},
        {"id": "trap75", "category": "trap", "score": 75},
        {"id": "cvs80", "category": "craft_vs_sell", "score": 80},
        {"id": "anom95", "category": "anomaly", "score": 95},
    ]

    def test_mystery_slot_puts_warnings_first(self):
        prefer = ["trap", "craft_vs_sell", "high_demand", "hidden_profit"]   # 9am slot in a mystery day
        self.assertEqual(order(self.cands, prefer, mystery=True), ["trap75", "cvs80", "demand90", "anom95"])

    def test_original_slots_rank_exactly_as_before(self):
        extra = [{"id": "hidden74", "category": "hidden_profit", "score": 74}]
        for prefer in (["high_demand", "hidden_profit"], ["hidden_profit", "high_demand", "trap"],
                       ["anomaly", "trap", "craft_vs_sell"]):
            self.assertEqual(order(self.cands + extra, prefer), old_order(self.cands + extra, prefer), prefer)

    def test_score_breaks_ties_within_a_category(self):
        c = [{"id": "t72", "category": "trap", "score": 72}, {"id": "t88", "category": "trap", "score": 88}]
        self.assertEqual(order(c, ["trap"], mystery=True), ["t88", "t72"])
        self.assertEqual(order(c, ["trap"]), ["t88", "t72"])


if __name__ == "__main__":
    unittest.main()
