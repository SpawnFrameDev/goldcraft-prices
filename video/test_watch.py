"""Market Watch story (story_watch.py): numbers from day summaries, faction houses separately, guards.
Run: python3 -m unittest discover -s video -p "test_*.py" """
import json, sys, tempfile, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import story_watch as W

E = W.EVENTS["herbs-2026-12-17"]
IDS = E["group_ids"]


def day_files(tmp, pre_price, post_price, hours=24, skip=()):
    for d in range(E["pre"][0], E["post"][1] + 1):
        price = pre_price if d <= E["pre"][1] else post_price
        qty = 100 if d <= E["pre"][1] else 180
        houses = {f"Normal:{h}": {"items": {str(i): [price * (2 if h == "Horde" else 1), qty, 50, hours, 5] for i in IDS if i not in skip}}
                  for h in ("Alliance", "Horde", "Neutral")}
        Path(tmp, f"{d}.json").write_text(json.dumps({"houses": houses}))


NAMES = {i: f"Herb {i}" for i in IDS}


class WatchStory(unittest.TestCase):
    def test_halved(self):
        with tempfile.TemporaryDirectory() as t:
            day_files(t, 1000, 450)
            s = W.build("herbs-2026-12-17", NAMES, t)
        self.assertEqual(s["format"], "watch")
        self.assertEqual([x["value"] for x in s["headline"]], ["−55%", "−55%"])
        self.assertEqual([x["value"] for x in s["listed"]], ["+80%", "+80%"])
        self.assertTrue(s["hook"].startswith("Herbs sell for about half"))
        self.assertEqual(s["examples"][0]["rows"][1], {"faction": "Horde", "before": "20s 0c", "after": "9s 0c", "pct": "−55%", "up": False})
        self.assertIn(f"{len(IDS)} herbs at each house", s["headline_note"])

    def test_smaller_fall_gets_plain_hook(self):
        with tempfile.TemporaryDirectory() as t:
            day_files(t, 1000, 800)
            self.assertTrue(W.build("herbs-2026-12-17", NAMES, t)["hook"].startswith("Herbs fell after"))

    def test_short_days_dont_count(self):
        with tempfile.TemporaryDirectory() as t:
            day_files(t, 1000, 450, hours=12)
            with self.assertRaises(SystemExit):
                W.build("herbs-2026-12-17", NAMES, t)

    def test_missing_example_stops(self):
        with tempfile.TemporaryDirectory() as t:
            day_files(t, 1000, 450, skip=(E["examples"][0],))
            with self.assertRaises(SystemExit):
                W.build("herbs-2026-12-17", NAMES, t)


if __name__ == "__main__":
    unittest.main()
