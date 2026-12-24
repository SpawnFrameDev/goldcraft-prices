"""Market Watch story: how a group of items moved at the faction houses before and after a dated event
(#43/#44, Dec 24 2026). Built only from the public day summaries
(spawnframe.dev/api/prices/{region}/day/{day}.json?ruleset=...), the same data the market pages use.

Rules (COO review #44): faction houses separately; UTC windows and item counts stated; "observed after", never a
sole cause; no buy or stock-up advice; gold per hour is unknown; a day counts only with 20+ compared hours.

  python video/story_watch.py --event herbs-2026-12-17 --out story.json [--days DIR]
"""
import argparse, datetime as dt, json, statistics as st, urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent
MIN_HOURS = 20
HOUSES = ("Alliance", "Horde")

# One entry per episode. Event wording is Blizzard's change in our words, with its source; the numbers come from data.
EVENTS = {
    "herbs-2026-12-17": {
        "region": "us", "ruleset": "Normal", "kicker": "Hotfix watch",
        "pre": (20798, 20803), "post": (20805, 20810),          # Dec 11-16 v Dec 18-23 UTC; Dec 17 = the change-over day
        "group": "herbs",
        # every herb GoldCraftForever tracks (Data/GatheredItems.lua, Herbalism)
        "group_ids": [2447, 765, 2449, 785, 2450, 3820, 2453, 3355, 3369, 3356, 3357, 3818, 3821, 3358, 3819, 4625, 8831, 8836, 8838, 8839, 8845, 8846, 13464, 13463, 13465, 13466, 13467, 13468, 2452, 19726],
        "changed": ["Average herbs per node doubled", "except scarce and zone- or quest-specific herbs.",
                    "High-level herbs: 1–3% chance of a bonus Black Lotus."],
        "changed_when": "Blizzard hotfix, Dec 17",
        "source": "Blizzard's WoW Forever hotfix notes, Dec 17",
        "examples": [8846, 13463, 13468],                        # Gromsblood, Dreamfoil, Black Lotus
        "held": [3820, 3369],                                    # Stranglekelp, Grave Moss (the kinds the hotfix excluded)
        "held_note": "the kinds the hotfix left out",
        "takeaways": [
            ("Herbalists", "Each node gives about twice as many herbs, each worth about half. How fast they sell isn't known yet."),
            ("Everyone", "The scarce herbs held their value best."),
        ],
    },
}


def money(c):
    c = int(round(c)); g, s, cc = c // 10000, c // 100 % 100, c % 100
    return f"{g}g {s}s" if g else (f"{s}s {cc}c" if s else f"{cc}c")


def fetch_day(region, ruleset, day, cache=None):
    if cache:
        p = Path(cache) / f"{day}.json"
        if p.exists():
            return json.loads(p.read_text())
    url = f"https://spawnframe.dev/api/prices/{region}/day/{day}.json?ruleset={ruleset}"
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "SpawnFrame-video"}), timeout=60) as r:
        return json.load(r)


def window(days_data, house, item, days):
    got = []
    for d in days:
        v = days_data[d]["houses"].get(house, {}).get("items", {}).get(str(item))
        if v and v[3] >= MIN_HOURS:
            got.append(v)
    if len(got) < len(days) - 1:          # at most one missing or short day per window
        return None
    return {"p": st.median(v[0] for v in got), "q": st.median(v[1] for v in got), "n": len(got)}


def build(event_key, names, days_dir=None, when=None, group_ids=None):
    E = EVENTS[event_key]
    group_ids = group_ids or E["group_ids"]
    pre, post = range(E["pre"][0], E["pre"][1] + 1), range(E["post"][0], E["post"][1] + 1)
    data = {d: fetch_day(E["region"], E["ruleset"], d, days_dir) for d in [*pre, *post]}
    date = lambda d: (dt.date(1970, 1, 1) + dt.timedelta(d)).strftime("%b %-d")
    houses = {}
    for h in HOUSES:
        key = f'{E["ruleset"]}:{h}'
        rows = {}
        for i in group_ids:
            a, b = window(data, key, i, pre), window(data, key, i, post)
            if a and b and a["p"] and a["q"]:
                rows[i] = {"dp": b["p"] / a["p"] - 1, "dq": b["q"] / a["q"] - 1, "p1": a["p"], "p2": b["p"]}
        if len(rows) < 10:
            raise SystemExit(f"{h}: only {len(rows)} {E['group']} with both windows; not enough for a median")
        houses[h] = {"n": len(rows), "price": st.median(r["dp"] for r in rows.values()),
                     "listed": st.median(r["dq"] for r in rows.values()), "rows": rows}
    pct = lambda x: f"{'+' if x >= 0 else '−'}{abs(round(x * 100))}%"
    item = lambda i: {"name": names[i], "rows": [{"faction": h, "before": money(houses[h]["rows"][i]["p1"]),
                                                   "after": money(houses[h]["rows"][i]["p2"]), "pct": pct(houses[h]["rows"][i]["dp"]),
                                                   "up": houses[h]["rows"][i]["dp"] >= 0} for h in HOUSES]}
    for i in E["examples"] + E["held"]:
        for h in HOUSES:
            if i not in houses[h]["rows"]:
                raise SystemExit(f"{names.get(i, i)} missing at {h}")
    lo = min(-houses[h]["price"] for h in HOUSES)
    story = {
        "format": "watch", "kicker": E["kicker"],
        "market": f'{E["region"].upper()} {E["ruleset"]}', "when": when or f"data to {date(post[-1])} UTC",
        "hook": f"{E['group'].capitalize()} sell for about half since the {E['changed_when'].split(', ')[1]} hotfix." if lo >= 0.45
                else f"{E['group'].capitalize()} fell after the {E['changed_when'].split(', ')[1]} hotfix.",
        "headline": [{"faction": h, "value": pct(houses[h]["price"]), "neg": houses[h]["price"] < 0} for h in HOUSES],
        "headline_note": f"Median {E['group'][:-1]} price, {date(pre[0])}–{date(pre[-1])} vs {date(post[0])}–{date(post[-1])} (UTC), "
                         f"{houses['Alliance']['n']} {E['group']} at each house",
        "changed": E["changed"], "changed_when": E["changed_when"],
        "examples": [item(i) for i in E["examples"]],
        "listed": [{"faction": h, "value": pct(houses[h]["listed"])} for h in HOUSES],
        "held": [item(i) for i in E["held"]], "held_note": E["held_note"],
        "takeaways": [{"who": w, "text": t} for w, t in E["takeaways"]],
        "source": E["source"],
        "check": {h: {"n": houses[h]["n"], "price": round(houses[h]["price"], 4), "listed": round(houses[h]["listed"], 4)} for h in HOUSES},
    }
    return story


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--event", required=True, choices=sorted(EVENTS))
    ap.add_argument("--out", required=True)
    ap.add_argument("--days", help="folder of cached day files (day.json), else fetched")
    ap.add_argument("--names", required=True, help="market copy with item names (shortlist artifact markets/us-normal.json)")

    a = ap.parse_args()
    names = {int(k): v[0] for k, v in json.load(open(a.names))["j"]["items"].items()}
    story = build(a.event, names, a.days)
    Path(a.out).write_text(json.dumps(story, indent=1))
    print(json.dumps(story["check"]))


if __name__ == "__main__":
    main()
