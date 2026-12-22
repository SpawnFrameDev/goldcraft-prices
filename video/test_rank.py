"""Mystery-slot ordering (Dec 22): the slot's preference order comes first, then score.
Run: python3 -m unittest video/test_rank.py"""
import ast, pathlib, unittest

# load rank_key alone, so the test doesn't need the renderer's dependencies
src = pathlib.Path(__file__).with_name("produce.py").read_text(encoding="utf-8")
fn = next(n for n in ast.parse(src).body if isinstance(n, ast.FunctionDef) and n.name == "rank_key")
ns = {}
exec(compile(ast.Module(body=[fn], type_ignores=[]), "produce.py", "exec"), ns)
rank_key = ns["rank_key"]


def order(cands, prefer):
    return [c["id"] for c in sorted(cands, key=lambda c: rank_key(c, prefer))]


class RankTest(unittest.TestCase):
    cands = [
        {"id": "demand90", "category": "high_demand", "score": 90},
        {"id": "trap75", "category": "trap", "score": 75},
        {"id": "cvs80", "category": "craft_vs_sell", "score": 80},
        {"id": "anom95", "category": "anomaly", "score": 95},
    ]

    def test_mystery_slot_puts_warnings_first(self):
        prefer = ["trap", "craft_vs_sell", "high_demand", "hidden_profit"]   # 9am slot in a mystery day
        self.assertEqual(order(self.cands, prefer), ["trap75", "cvs80", "demand90", "anom95"])

    def test_original_slot_keeps_its_order(self):
        prefer = ["high_demand", "hidden_profit"]
        self.assertEqual(order(self.cands, prefer), ["demand90", "anom95", "cvs80", "trap75"])

    def test_score_breaks_ties_within_a_category(self):
        c = [{"id": "t72", "category": "trap", "score": 72}, {"id": "t88", "category": "trap", "score": 88}]
        self.assertEqual(order(c, ["trap"]), ["t88", "t72"])


if __name__ == "__main__":
    unittest.main()
