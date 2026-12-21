"""Build the story for a "one recipe, three houses" video from a market snapshot, using the website's maths
(functions/goldcraft/market/[[path]].js): sale = price now (capped at 1.6x usual) after the house's cut,
materials = cheaper of the auction house or a vendor, profit = sale - materials. "At usual" uses the 14-day
median. Sales evidence is only Blizzard's "at least" floor (stacks seen partly bought, 7-day average); the
raw "sold that day" counts include cancels and are never used.

python story_three_houses.py SNAPSHOT.json ITEM_ID MAT_ID:QTY [MAT_ID:QTY ...] > stories/NAME.json
"""
import datetime as dt, json, sys
from zoneinfo import ZoneInfo

CUT = {"Alliance": 0.05, "Horde": 0.05, "Neutral": 0.15}
NAME = {"Alliance": "Alliance", "Horde": "Horde", "Neutral": "Blackwater"}
ODD_HIGH = 1.6


def money(c):
    """Same rounding and parts as the website's money()."""
    c = int(c + 0.5) if c >= 0 else -int(-c + 0.5)
    neg, c = c < 0, abs(c)
    g, s, k = c // 10000, (c % 10000) // 100, c % 100
    parts = []
    if g: parts.append(f"{g:,}g")
    if s and g < 100: parts.append(f"{s}s")
    if not g and (k or not s): parts.append(f"{k}c")
    return ("−" if neg else "") + " ".join(parts)


def build(snap, item, mats, makes=1):
    rows = {(r[0], str(r[1])): r for r in snap["prices"]}
    prefix = snap.get("market_key") or snap["market"].replace(" ", ":")   # e.g. "US:RPPvP"
    houses = []
    for h in ("Alliance", "Horde", "Neutral"):
        mk = f"{prefix}:{h}"
        p = rows.get((mk, str(item)))
        if not p:
            raise SystemExit(f"no price for {item} at {mk}")
        now, usual = p[3], p[6]
        sale_unit = min(now, usual * ODD_HIGH) if usual and p[7] >= 3 else now
        cost = 0
        for mid, q in mats:
            m = rows.get((mk, str(mid)))
            vendor = (snap["items"].get(str(mid)) or [None, None])[1]
            fresh = m and m[5] > 0 and snap["snapshot"] - m[2] < 24 * 3600   # a listing seen in the last day
            opts = [x for x in ((m[3] if fresh else None), vendor) if x]
            if not opts:
                raise SystemExit(f"no price for material {mid} at {mk}")
            cost += min(opts) * q
        cost /= makes
        cut = CUT[h]
        profit = sale_unit * (1 - cut) - cost
        at_usual = usual * (1 - cut) - cost if usual else None
        houses.append({
            "house": NAME[h], "faction": h, "cut": f"{int(cut * 100)}%",
            "listed": money(now), "usual": money(usual) if usual else None,
            "vs_usual": round(100 * (now / usual - 1)) if usual else None,
            "materials": money(cost), "sells_for": money(sale_unit * (1 - cut)),
            "profit": profit, "profit_txt": ("+" if profit >= 0 else "") + money(profit),
            "at_usual": at_usual, "at_usual_txt": ("+" if at_usual >= 0 else "") + money(at_usual),
            "at_least_sold": int(snap["floor"].get(mk, {}).get(str(item), 0)),
            "listings": snap["listings"].get(mk, {}).get(str(item)),
        })
    t = dt.datetime.fromtimestamp(snap["snapshot"], ZoneInfo("America/New_York"))
    return {"format": "three-houses", "market": snap["market"], "item": snap["items"][str(item)][0],
            "materials": [f'{q} {snap["items"][str(m)][0]}' for m, q in mats],
            "snapshot": snap["snapshot"], "when": t.strftime("%b %-d, %-I:%M %p ET"), "houses": houses}


if __name__ == "__main__":
    snap = json.load(open(sys.argv[1]))
    mats = [tuple(int(x) for x in a.split(":")) for a in sys.argv[3:]]
    print(json.dumps(build(snap, int(sys.argv[2]), mats), indent=1, ensure_ascii=False))
