"""Daily video shortlist (COO, 2026-12-20): rank today's market stories and suggest five for Zack to pick from.

Editorial standard: find the most interesting thing happening in WoW Forever's economy today, explain why it
matters, and give players what they need to decide. Not "the most profitable recipe".

Data (WoW Forever only, the same copies the market pages read):
  - each market's prices, 14-day usual price and sales floor: Cloudflare KV market:{slug} (PRICES_KV), written
    by goldcraft-prices from Blizzard's dynamic-forever snapshots;
  - listing counts: spawnframe.dev/api/prices/{region}/{ruleset}.json (the same snapshot);
  - recipes: spawnframe-site functions/_lib/recipes.js (generated from GoldCraftForever's recipe data).
Money maths is the website's (story_three_houses.py): sale = price now capped at 1.6x usual, after the house's
cut (5% faction, 15% Blackwater); materials = cheaper of the auction house or a vendor. "Sold a day, at least" is
Blizzard's floor (stacks seen partly bought, 7-day average), never the raw "sold that day" counts.

Factions: an Alliance player can sell at the Alliance house or Blackwater, a Horde player at the Horde house or
Blackwater. Every comparison here is from one faction's side.

Score out of 100 (COO weights): demand 25, economic value 25, story 20, data confidence 15, novelty 10,
accessibility 5. Unreliable data disqualifies instead of lowering the score. Thresholds are the COO's proposed
starting values (THRESH) and are meant to be calibrated against the data, then against audience results.

  python video/candidates.py [--markets DIR] [--listings DIR] [--out video/shortlist.json] [--md shortlist.md]
Without --markets it reads KV with CF_KV_TOKEN; without --listings it fetches the public API.
"""
import argparse, csv, datetime as dt, json, math, os, re, sys, urllib.request
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent
ACCOUNT, NS = "1822f2ccf61fba711a3c5916f8c4ef75", "7d748596b2fb44d88b59a046445c28fc"
RECIPES_URL = "https://raw.githubusercontent.com/SpawnFrameDev/spawnframe-site/main/functions/_lib/recipes.js"
MARKETS = [("us-normal", "US", "Normal"), ("us-pvp", "US", "PvP"), ("us-rp", "US", "RP"), ("us-rppvp", "US", "RPPvP"),
           ("eu-normal", "EU", "Normal"), ("eu-pvp", "EU", "PvP"), ("eu-rp", "EU", "RP"), ("eu-rppvp", "EU", "RPPvP")]
LABEL = {"Normal": "Normal", "PvP": "PvP", "RP": "RP", "RPPvP": "RP-PvP"}
CUT = {"Alliance": 0.05, "Horde": 0.05, "Neutral": 0.15}
ODD_HIGH = 1.6
THRESH = {
    "fresh_h": 2,            # product price at every house seen within 2 hours, or the recipe is skipped
    "usual_days": 7,         # at least 7 days of history before "usual" is used (14 preferred)
    "sales": 20,             # "sold a day, at least" for a normal opportunity
    "roi": 0.15,             # profit at usual prices / material cost
    "anomaly": 0.25,         # price now vs usual
    "gap_rel": 0.5,          # house difference: 50%+ ...
    "gap_abs_share": 0.10,   # ... and at least 10% of the material cost, and
    "gap_abs_min": 20,       # ... at least 20c (no universal gold threshold: price levels differ by profession)
    "thin": 10,              # fewer listings than this gets the thin-market warning
    "cooldown_days": 14,     # no item twice in 14 days
    "publish": 72,           # minimum score (COO started at 65; 80 on all eight markets with Blackwater stories, Dec 20;
                             # 72 for US faction-house stories only, Dec 21, chosen by Zack: about the top tenth)
    "batch_min": 1000,       # an opportunity has to be worth at least 10s over an example batch to be worth a video
    "batch": 20,             # illustrative batch size; never more than a fifth of what sells a day
}
# weekly mix (a preference, not a schedule): the day's theme gets a small story bonus
THEME = {0: "high_demand", 1: "hidden_profit", 2: "house_gap", 3: "anomaly", 4: "high_demand", 5: "trap", 6: "anomaly"}
PRIORITY = {"high_demand": 1.0, "hidden_profit": 1.0, "house_gap": 1.0, "anomaly": 1.0, "trap": 0.85, "craft_vs_sell": 0.7}
CATEGORY = {
    "high_demand": "High demand", "hidden_profit": "Hidden profit", "house_gap": "Auction house difference",
    "anomaly": "Market anomaly", "trap": "Crafting trap", "craft_vs_sell": "Craft vs sell",
}


def money(c):
    c = int(c + 0.5) if c >= 0 else -int(-c + 0.5)
    neg, c = c < 0, abs(c)
    g, s, k = c // 10000, (c % 10000) // 100, c % 100
    parts = []
    if g: parts.append(f"{g:,}g")
    if s and g < 100: parts.append(f"{s}s")
    if not g and (k or not s): parts.append(f"{k}c")
    return ("−" if neg else "") + " ".join(parts)


def signed(c):
    return ("+" if c >= 0 else "") + money(c)


def get(url, headers=None):
    req = urllib.request.Request(url, headers={"User-Agent": "spawnframe-shortlist", **(headers or {})})
    with urllib.request.urlopen(req, timeout=60) as r:
        return r.read()


def load_recipes(path=None):
    txt = Path(path).read_text() if path else get(RECIPES_URL).decode()
    body = txt[txt.index("export default") + len("export default"):].strip().rstrip(";")
    return json.loads(body)["professions"]


def load_market(slug, src):
    if src:
        return json.loads((Path(src) / f"{slug}.json").read_text())
    tok = os.environ.get("CF_KV_TOKEN")
    if not tok:
        raise SystemExit("CF_KV_TOKEN isn't set (or pass --markets DIR)")
    url = f"https://api.cloudflare.com/client/v4/accounts/{ACCOUNT}/storage/kv/namespaces/{NS}/values/market%3A{slug}"
    return json.loads(get(url, {"Authorization": f"Bearer {tok}"}))


def load_listings(region, ruleset, src):
    if src:
        p = Path(src) / f"{region.lower()}-{ruleset}.json"
        return json.loads(p.read_text()) if p.exists() else None
    try:
        return json.loads(get(f"https://spawnframe.dev/api/prices/{region.lower()}/{ruleset}.json"))
    except Exception:
        return None


def recent_videos(today):
    """Items and professions featured in the production log, with dates."""
    out = []
    p = ROOT / "log.csv"
    if p.exists():
        for r in csv.DictReader(p.open()):
            try:
                out.append((dt.date.fromisoformat(r["date"]), r["video"].split(":")[0].strip(), r.get("profession", "")))
            except ValueError:
                pass
    return out


def clamp(x, lo=0.0, hi=1.0):
    return max(lo, min(hi, x))


def evaluate(slug, region, ruleset, market, listings, recipes, now_ts, recent, today):
    j = market["j"]
    rows = {}
    for mk, iid, t, now, depth, qty, usual, days, per_day, src in j["prices"]:
        rows[(mk, iid)] = {"t": t, "now": now, "qty": qty or 0, "usual": usual, "days": days or 0}
    floor = j.get("floor", {})
    items = j.get("items", {})
    name = lambda i: (items.get(str(i)) or [f"Item {i}"])[0] or f"Item {i}"
    vendor = lambda i: (items.get(str(i)) or [None, None])[1]
    lst = {}
    if listings:
        for h, v in listings.get("houses", {}).items():
            lst[h] = {int(k): x[3] for k, x in v.get("items", {}).items() if len(x) > 3}
    featured = {n for d, n, _ in recent if (today - d).days < THRESH["cooldown_days"]}
    recent_profs = [p for d, _, p in sorted(recent, reverse=True)[:3] if p]
    market_label = f"{region} {LABEL[ruleset]}"
    out = []
    for prof, recs in recipes.items():
        for rname, item, made, mats, cd in recs:
            iname = name(item)
            if iname in featured:
                continue
            houses, bad = {}, None
            for h in ("Alliance", "Horde", "Neutral"):
                mk = f"{region}:{ruleset}:{h}"
                p = rows.get((mk, item))
                if not p or not p["now"] or now_ts - p["t"] > THRESH["fresh_h"] * 3600:
                    bad = "stale or missing price"; break
                if not p["usual"] or p["days"] < THRESH["usual_days"]:
                    bad = "under 7 days of history"; break
                cost = 0
                for i in range(0, len(mats), 2):
                    mid, q = mats[i], mats[i + 1]
                    m = rows.get((mk, mid))
                    ah = m["now"] if m and m["qty"] > 0 and now_ts - m["t"] < 24 * 3600 else None
                    opts = [x for x in (ah, vendor(mid)) if x]
                    if not opts:
                        bad = "no material price"; break
                    cost += min(opts) * q
                if bad:
                    break
                cost /= made
                cut = CUT[h]
                sale = min(p["now"], p["usual"] * ODD_HIGH)
                houses[h] = {
                    "profit": sale * (1 - cut) - cost, "at_usual": p["usual"] * (1 - cut) - cost, "cost": cost,
                    "now": p["now"], "usual": p["usual"], "vs_usual": p["now"] / p["usual"] - 1, "days": p["days"],
                    "floor": float(floor.get(mk, {}).get(str(item), 0) or 0),
                    "listings": lst.get(h, {}).get(item), "units": p["qty"],
                }
            if bad or len(houses) < 3 or houses["Alliance"]["cost"] <= 0:
                continue
            cand = score(prof, rname, iname, houses, mats, cd, today, recent_profs)
            if cand:
                cand.update({"market": market_label, "market_slug": slug, "market_key": f"{region}:{ruleset}", "item_id": item,
                             "mats": [[mats[i], mats[i + 1]] for i in range(0, len(mats), 2)],
                             "materials": [f"{mats[i + 1]} {name(mats[i])}" for i in range(0, len(mats), 2)],
                             "makes": made, "snapshot": max(rows[(f"{region}:{ruleset}:{h}", item)]["t"] for h in houses)})
                out.append(cand)
    return out


def score(prof, rname, iname, H, mats, cd, today, recent_profs):
    N = H["Neutral"]
    cost = H["Alliance"]["cost"]
    # each faction's best house at usual prices (own house or Blackwater)
    best = {}
    for f in ("Alliance", "Horde"):
        own = H[f]
        best[f] = ("Neutral" if N["at_usual"] > own["at_usual"] else f)
    stories, risks = [], []
    # Zack, Dec 21: few players use Blackwater yet, so skip any recipe where Blackwater is the better place to sell
    # for either faction, today or at usual prices (differences under 20c or a tenth of the materials don't count)
    for f in ("Alliance", "Horde"):
        own, worth = H[f], max(20, 0.1 * H[f]["cost"])
        if (N["profit"] > 0 and N["profit"] - own["profit"] > worth) or (N["at_usual"] > 0 and N["at_usual"] - own["at_usual"] > worth):
            return None

    # house difference, from one faction's side
    for f in ("Alliance", "Horde"):
        a, b = H[f]["at_usual"], N["at_usual"]
        hi, lo = max(a, b), min(a, b)
        diff = hi - lo
        rel = diff / max(abs(lo), 1)
        if min(H[f]["profit"] if a >= b else N["profit"], hi) > 0 and rel >= THRESH["gap_rel"] and diff >= max(THRESH["gap_abs_min"], THRESH["gap_abs_share"] * cost):
            win = "Blackwater" if b > a else f"the {f} house"
            stories.append(("house_gap", clamp(rel / 4) * 0.5 + clamp(diff / max(cost, 1) / 2) * 0.5,
                            f"{f} players: {win} pays {money(diff)} more per craft at usual prices", f))
    # anomaly: price well away from its usual, at a faction house (Zack, Dec 21: faction houses only)
    for h, x in ((k, v) for k, v in H.items() if k != "Neutral"):
        if abs(x["vs_usual"]) >= THRESH["anomaly"]:
            hn = "Blackwater" if h == "Neutral" else f"the {h} house"
            stories.append(("anomaly", clamp(abs(x["vs_usual"]) / 1.0),
                            f"{iname} is {abs(round(100 * x['vs_usual']))}% {'above' if x['vs_usual'] > 0 else 'below'} usual at {hn}", h))
    # demand and margin, at each faction's best house
    for f in ("Alliance", "Horde"):
        x = H[best[f]]
        roi = min(x["profit"], x["at_usual"]) / x["cost"]   # the lower of today and usual: no story from a crash or a spike
        if x["floor"] >= THRESH["sales"] and roi >= THRESH["roi"]:
            stories.append(("high_demand", clamp(math.log10(1 + x["floor"]) / math.log10(2001)) * 0.5 + clamp(roi) * 0.5,
                            f"At least {int(x['floor'])} sell a day and it makes {round(100 * roi)}% (the lower of today and usual)", f))
            if x["cost"] < 10000:
                stories.append(("hidden_profit", clamp(roi / 1.5) * 0.6 + clamp(1 - x["cost"] / 10000) * 0.4,
                                f"Costs {money(x['cost'])} to make and returns {round(100 * roi)}% (the lower of today and usual)", f))
    # traps: looks profitable today, isn't at usual prices (faction houses)
    for h, x in ((k, v) for k, v in H.items() if k != "Neutral"):
        if x["profit"] > 0 and x["at_usual"] < 0 and (x["floor"] >= THRESH["sales"] or x["vs_usual"] > THRESH["anomaly"]):
            hn = "Blackwater" if h == "Neutral" else f"the {h} house"
            stories.append(("trap", clamp((x["profit"] - x["at_usual"]) / max(cost, 1)),
                            f"Looks like {signed(x['profit'])} today at {hn}, but {signed(x['at_usual'])} at usual prices", h))
    # craft vs sell: loses at every house at usual prices, but the materials sell
    F = [H["Alliance"], H["Horde"]]
    if all(x["at_usual"] < 0 for x in F) and max(x["floor"] for x in F) >= THRESH["sales"]:
        stories.append(("craft_vs_sell", clamp(-max(x["at_usual"] for x in F) / max(cost, 1)),
                        f"Crafting loses money at every house at usual prices: sell the materials instead", None))
    if not stories:
        return None

    theme = THEME[today.weekday()]
    cat, strength, why, side = max(stories, key=lambda s: s[1] * PRIORITY[s[0]] + (0.15 if s[0] == theme else 0))
    strength *= PRIORITY[cat]
    if cat in ("anomaly", "trap"):
        focus = H[side]                      # the house where it's happening
    elif side in best:
        focus = H[best[side]]                # that faction's best house
    else:
        focus = max(H.values(), key=lambda x: x["floor"])
    cost = focus["cost"]                             # materials at the house the story is about
    safe = min(focus["profit"], focus["at_usual"])   # the lower of today and usual
    roi = safe / cost

    demand = 25 * clamp(math.log10(1 + focus["floor"]) / math.log10(2001))
    # a cooldown recipe can be made once per cooldown, so it never gets a 20-craft batch
    per_day = (1 if cd else min(THRESH["batch"], focus["floor"] / 5)) * max(safe, 0)
    if cat in ("trap", "craft_vs_sell"):
        loss = -max(x["at_usual"] for x in H.values()) if cat == "craft_vs_sell" else focus["profit"] - focus["at_usual"]
        avoided = (1 if cd else min(THRESH["batch"], focus["floor"] / 5)) * loss   # what a batch would lose (or give back)
        if avoided < THRESH["batch_min"]:
            return None
        value = 8 * clamp(loss / max(cost, 1)) + 17 * clamp(math.log10(avoided / 1000) / math.log10(200))
    else:
        if per_day < THRESH["batch_min"]:
            return None                      # too small to act on, however good the percentage
        value = 8 * clamp(roi) + 17 * clamp(math.log10(per_day / 1000) / math.log10(200))   # 10s → 0, 20g a day → full
    story = 20 * clamp(strength + (0.15 if cat == theme else 0))
    days = min(x["days"] for x in H.values())
    lists = [x["listings"] for x in H.values() if x["listings"] is not None]
    confidence = 5 * clamp((days - 6) / 8) + 5 * (clamp(min(lists) / THRESH["thin"]) if lists else 0.4) \
        + 5 * (1 if all(x["floor"] > 0 for x in H.values()) else 0.5)
    novelty = 10 if prof not in recent_profs else 5
    access = 5 if cost < 10000 else 3 if cost < 100000 else 1
    if cd:
        access = max(0, access - 2)
    total = round(demand + value + story + confidence + novelty + access)

    for h, x in H.items():
        hn = "Blackwater" if h == "Neutral" else h
        if x["listings"] is not None and x["listings"] < THRESH["thin"]:
            risks.append(f"{hn}: only {x['listings']} listings (thin market)")
        if x["vs_usual"] > THRESH["anomaly"]:
            risks.append(f"{hn} is {round(100 * x['vs_usual'])}% above usual and may fall back")
        if x["floor"] == 0:
            risks.append(f"{hn}: no sales seen in 7 days")
    if days < 10:
        risks.append(f"only {days} days of history")
    if cd:
        risks.append("recipe has a cooldown")
    batch = 1 if cd else int(min(THRESH["batch"], focus["floor"] / 5))
    hooks = {
        "high_demand": f"This {prof} recipe sells at least {int(focus['floor'])} a day.",
        "hidden_profit": f"A {money(cost)} {prof} recipe returning {round(100 * roi)}%.",
        "house_gap": "Same recipe. Which house pays?",
        "anomaly": f"{iname} is {abs(round(100 * focus['vs_usual']))}% {'above' if focus['vs_usual'] > 0 else 'below'} its usual price.",
        "trap": "This looks profitable today. Here's the catch.",
        "craft_vs_sell": "Stop crafting this. Sell the ingredients instead.",
    }
    return {
        "score": total, "parts": {"demand": round(demand), "value": round(value), "story": round(story),
                                  "confidence": round(confidence), "novelty": novelty, "access": access},
        "category": cat, "category_label": CATEGORY[cat], "theme_match": cat == theme, "focus_floor": int(focus["floor"]),
        "profession": prof, "recipe": rname, "item": iname, "headline": hooks[cat], "why": why,
        "template_ready": True, "cooldown": bool(cd),   # the three-houses template shows any of these; new layouts come after the 30-day test
        "material_cost": money(cost),
        "houses": {("Blackwater" if h == "Neutral" else h): {
            "now": money(x["now"]), "usual": money(x["usual"]), "vs_usual": round(100 * x["vs_usual"]),
            "profit_now": signed(x["profit"]), "profit_usual": signed(x["at_usual"]),
            "sold_a_day_at_least": int(x["floor"]), "listings": x["listings"]} for h, x in H.items()},
        "best_house": {f: ("Blackwater" if b == "Neutral" else f) for f, b in best.items()},
        "batch": {"crafts": batch, "profit": signed(batch * safe)} if batch and safe > 0 else None,
        "risks": risks,
    }


def pick(cands, n=5):
    """Top n, at most one per item, two per profession and two per category."""
    seen_item, prof, cat, out = set(), {}, {}, []
    for c in sorted(cands, key=lambda c: -c["score"]):
        if c["score"] < THRESH["publish"]:
            break
        if c["item"] in seen_item or prof.get(c["profession"], 0) >= 2 or cat.get(c["category"], 0) >= 2:
            continue
        seen_item.add(c["item"]); prof[c["profession"]] = prof.get(c["profession"], 0) + 1
        cat[c["category"]] = cat.get(c["category"], 0) + 1
        out.append(c)
        if len(out) == n:
            break
    return out


def markdown(res):
    et = lambda t: dt.datetime.fromtimestamp(t, ZoneInfo("America/New_York")).strftime("%b %-d, %-I:%M %p ET")
    L = [f"# Video shortlist, {et(res['made'])}", "",
         f"Today's theme: **{CATEGORY[res['theme']]}** (a preference, not a rule). "
         f"{res['evaluated']} recipe-market pairs passed the data checks; {res['qualified']} scored {THRESH['publish']}+.", ""]
    for i, c in enumerate(res["shortlist"], 1):
        L += [f"## {i}. {c['item']} · {c['market']} · {c['score']}/100", "",
              f"- **{c['category_label']}**{' (today’s theme)' if c['theme_match'] else ''}: {c['headline']}",
              f"- Why: {c['why']}",
              f"- {c['profession']}: {' + '.join(c['materials'])} (materials {c['material_cost']} a craft)",
              f"- Best house: Alliance → {c['best_house']['Alliance']}, Horde → {c['best_house']['Horde']}"]
        for h, x in c["houses"].items():
            L.append(f"  - {h}: now {x['now']} vs usual {x['usual']} ({x['vs_usual']:+d}%), profit {x['profit_now']} now / "
                     f"{x['profit_usual']} usual, sold ≥{x['sold_a_day_at_least']}/day, {x['listings'] if x['listings'] is not None else '?'} listings")
        if c["batch"]:
            L.append(f"- Example batch: {c['batch']['crafts']} crafts → {c['batch']['profit']} at the lower of today's and usual prices "
                     f"(assumes all sell and materials hold; not a forecast)")
        L.append(f"- Risks: {'; '.join(c['risks']) or 'none flagged'}")
        p = c["parts"]
        L += [f"- Score: demand {p['demand']}/25, value {p['value']}/25, story {p['story']}/20, "
              f"confidence {p['confidence']}/15, novelty {p['novelty']}/10, access {p['access']}/5", ""]
    if not res["shortlist"]:
        L.append("Nothing reached the publication score today.")
    return "\n".join(L)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--markets"); ap.add_argument("--listings"); ap.add_argument("--recipes")
    ap.add_argument("--out", default=str(ROOT / "shortlist.json")); ap.add_argument("--md")
    ap.add_argument("--save-markets", help="also write the raw market copies here (for calibration)")
    a = ap.parse_args()
    recipes = load_recipes(a.recipes)
    now_ts = int(dt.datetime.now(dt.timezone.utc).timestamp())
    today = dt.datetime.now(ZoneInfo("America/New_York")).date()
    recent = recent_videos(today)
    cands, evaluated = [], 0
    for slug, region, ruleset in MARKETS:
        try:
            m = load_market(slug, a.markets)
        except Exception as e:
            print(f"::warning::{slug}: {e}", file=sys.stderr); continue
        if a.save_markets:
            Path(a.save_markets).mkdir(parents=True, exist_ok=True)
            (Path(a.save_markets) / f"{slug}.json").write_text(json.dumps(m))
        lst = load_listings(region, ruleset, a.listings)
        if a.save_markets and lst:
            (Path(a.save_markets) / f"{region.lower()}-{ruleset}.json").write_text(json.dumps(lst))
        ref = m["j"].get("now") or now_ts
        if a.markets:
            now_ts = ref   # calibrating on saved copies: judge freshness against when they were made
        c = evaluate(slug, region, ruleset, m, lst, recipes, now_ts, recent, today)
        evaluated += len(c)
        cands += c
    res = {"made": now_ts, "theme": THEME[today.weekday()], "thresholds": THRESH, "evaluated": evaluated,
           "qualified": sum(c["score"] >= THRESH["publish"] for c in cands), "shortlist": pick(cands),
           "distribution": sorted((c["score"] for c in cands), reverse=True)}
    Path(a.out).write_text(json.dumps(res, indent=1, ensure_ascii=False))
    md = markdown(res)
    if a.md:
        Path(a.md).write_text(md)
    print(md)


if __name__ == "__main__":
    main()
