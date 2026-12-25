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
import argparse, bisect, csv, datetime as dt, json, math, os, re, sys, urllib.request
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
    "publish": 55,   # one-off run Dec 24 (Zack: loosen); main stays 72           # minimum score (COO started at 65; 80 on all eight markets with Blackwater stories, Dec 20;
                             # 72 for US faction-house stories only, Dec 21, chosen by Zack: about the top tenth)
    "batch_min": 1000,       # (before Dec 22) 10s over an example batch; replaced by gain_min in the editorial gate
    # Editorial gate (COO handoff #34, Dec 22): a story must say what the player gains or avoids losing, and
    # a demand-only story must be exceptional compared with similar crafts at the same house.
    "gain_min": 10000,       # 1g gained (or loss avoided) over a realistic batch, or per cooldown
    "demand_pct": 90,        # high demand = top tenth of comparable crafted items at that house
    "peer_min": 20,          # profession peers needed; fewer and it compares with every crafted item at the house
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
    # demand compared with similar crafts at the same house: each profession's crafted items with a measured
    # sales floor; all crafted items when a profession has too few (COO #34: relative, with sample size)
    peers, allc, alli = {}, {}, {}
    for h in ("Alliance", "Horde", "Neutral"):
        fl = floor.get(f"{region}:{ruleset}:{h}", {})
        got = lambda ids: sorted(v for v in (float(fl.get(str(i), 0) or 0) for i in ids) if v > 0)
        peers[h] = {prof: got({r[1] for r in recs}) for prof, recs in recipes.items()}
        allc[h] = got({r[1] for recs in recipes.values() for r in recs})
        alli[h] = sorted(v for v in (float(x or 0) for x in fl.values()) if v > 0)   # every item with sales here

    def demand_rank(h, prof, x):
        return rank_demand(peers[h].get(prof, []), allc[h], prof, x)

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
                pct, basis, n = demand_rank(h, prof, houses[h]["floor"])
                # for loss-avoidance stories the action is selling the materials: how well the best-selling
                # material sells, against every item with sales at this house
                mf = max((float(floor.get(mk, {}).get(str(mats[i]), 0) or 0) for i in range(0, len(mats), 2)), default=0)
                mpct = 100 * bisect.bisect_left(alli[h], mf) / len(alli[h]) if alli[h] and mf > 0 else 0.0
                houses[h].update(demand_pct=pct, demand_basis=basis, demand_n=n, mat_pct=mpct, mat_floor=mf)
            if bad or len(houses) < 3 or houses["Alliance"]["cost"] <= 0:
                continue
            cand = score(prof, rname, iname, houses, mats, cd, today, recent_profs, made)
            if cand:
                cand.update({"market": market_label, "market_slug": slug, "market_key": f"{region}:{ruleset}", "item_id": item,
                             "mats": [[mats[i], mats[i + 1]] for i in range(0, len(mats), 2)],
                             "materials": [f"{mats[i + 1]} {name(mats[i])}" for i in range(0, len(mats), 2)],
                             "makes": made, "snapshot": max(rows[(f"{region}:{ruleset}:{h}", item)]["t"] for h in houses)})
                out.append(cand)
    return out


def rank_demand(prof_floors, all_floors, prof, x):
    """Percentile of an observed daily sales minimum among crafts with measured sales at the same house:
    the profession's crafts, or every crafted item when the profession has fewer than peer_min (#34).
    Returns (percentile 0-100, basis label, peer count). No sales seen ranks 0."""
    arr, basis = sorted(prof_floors), f"{prof} crafts"
    if len(arr) < THRESH["peer_min"]:
        arr, basis = sorted(all_floors), "crafted items"
    return (100 * bisect.bisect_left(arr, x) / len(arr) if arr and x > 0 else 0.0), basis, len(arr)


def score(prof, rname, iname, H, mats, cd, today, recent_profs, made=1):
    N = H["Neutral"]
    cost = H["Alliance"]["cost"]
    # each faction's best house at usual prices (own house or Blackwater)
    # #35: stories are about a faction house; recipes where Blackwater is clearly better are skipped below,
    # so smaller Blackwater edges never move a story's focus there
    best = {"Alliance": "Alliance", "Horde": "Horde"}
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
    # #34: only when it's a sell-now opportunity (above usual, profitable today, not a thin market); below usual is a
    # weaker crafting day, not an action, and loss-avoidance has its own stories (trap, craft vs sell)
    for h, x in ((k, v) for k, v in H.items() if k != "Neutral"):
        if x["vs_usual"] >= THRESH["anomaly"] and x["profit"] > 0 and (x["listings"] or 0) >= THRESH["thin"]:
            hn = "Blackwater" if h == "Neutral" else f"the {h} house"
            stories.append(("anomaly", clamp(abs(x["vs_usual"]) / 1.0),
                            f"{iname} is {abs(round(100 * x['vs_usual']))}% {'above' if x['vs_usual'] > 0 else 'below'} usual at {hn}", h))
    # demand and margin, at each faction's best house
    for f in ("Alliance", "Horde"):
        x = H[best[f]]
        roi = min(x["profit"], x["at_usual"]) / x["cost"]   # the lower of today and usual: no story from a crash or a spike
        if x["floor"] >= THRESH["sales"] and roi >= THRESH["roi"] and x["demand_pct"] >= THRESH["demand_pct"]:
            stories.append(("high_demand", clamp(x["demand_pct"] / 100) * 0.5 + clamp(roi) * 0.5,
                            f"At least {int(x['floor'])} sell a day and it makes {round(100 * roi)}% (the lower of today and usual)", f))
        if x["floor"] >= THRESH["sales"] and roi >= THRESH["roi"] and x["cost"] < 10000:
            stories.append(("hidden_profit", clamp(roi / 1.5) * 0.6 + clamp(1 - x["cost"] / 10000) * 0.4,
                            f"Costs {money(x['cost'])} to make and returns {round(100 * roi)}% (the lower of today and usual)", f))
    # traps: looks profitable today, isn't at usual prices (faction houses)
    for h, x in ((k, v) for k, v in H.items() if k != "Neutral"):
        # #35: observed turnover required; the spike route also needs a non-thin, known market
        if x["profit"] > 0 and x["at_usual"] < 0 and x["floor"] > 0 and (
                x["floor"] >= THRESH["sales"]):   # one-off run Dec 24: observed turnover only, no spike route
            hn = "Blackwater" if h == "Neutral" else f"the {h} house"
            stories.append(("trap", clamp((x["profit"] - x["at_usual"]) / max(cost, 1)),
                            f"Looks like {signed(x['profit'])} today at {hn}, but {signed(x['at_usual'])} at usual prices", h))
    # craft vs sell: loses at every house at usual prices, but the materials sell
    # #35: compared with selling the materials, which also pays the 5% cut: crafting loses
    # -(at_usual) - 5% of the materials. Both houses must lose, and the materials must be seen selling.
    F = [H["Alliance"], H["Horde"]]
    net = [-x["at_usual"] - 0.05 * x["cost"] for x in F]
    if min(net) > 0 and max(x["floor"] for x in F) >= THRESH["sales"] and max(x["mat_floor"] for x in F) >= THRESH["sales"]:
        stories.append(("craft_vs_sell", clamp(min(net) / max(cost, 1)),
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
        focus = max((H["Alliance"], H["Horde"]), key=lambda x: x["floor"])   # #35: faction houses only
    cost = focus["cost"]                             # materials at the house the story is about
    safe = min(focus["profit"], focus["at_usual"])   # the lower of today and usual
    roi = safe / cost

    demand = 25 * clamp(focus["demand_pct"] / 100)      # relative to similar crafts at that house (#34)
    if cat in ("trap", "craft_vs_sell"):                # warnings: the product and its materials, averaged
        demand = 25 * clamp((focus["demand_pct"] + focus["mat_pct"]) / 200)
    # #35: one whole-number batch for the gate, the gain, the text and the title. Prices and profits are per item
    # (materials divided by the recipe's yield); a craft makes `made` items. A cooldown recipe is one craft; otherwise
    # up to 20 crafts, and no more items than a fifth of what's seen selling a day.
    made = max(1, int(made or 1))
    crafts = 1 if cd else int(min(THRESH["batch"], focus["floor"] / (5 * made)))
    items = crafts * made
    if crafts < 1:
        return None                          # too little measured selling for even one craft
    per_day = items * max(safe, 0)
    if cat in ("trap", "craft_vs_sell"):
        # craft vs sell: against selling the materials (both pay the 5% cut); trap: what today's price gives back
        loss = min(-x["at_usual"] - 0.05 * x["cost"] for x in (H["Alliance"], H["Horde"])) if cat == "craft_vs_sell" \
            else focus["profit"] - focus["at_usual"]
        avoided = items * loss               # what a batch would lose (or give back)
        if avoided < THRESH["gain_min"]:
            return None                      # editorial gate: not worth a player's attention
        value = 8 * clamp(loss / max(cost, 1)) + 17 * clamp(math.log10(avoided / 1000) / math.log10(200))
    else:
        gain = per_day
        if cat == "anomaly":                 # the move must change what a batch earns, not just a percentage
            gain = items * (focus["profit"] - max(focus["at_usual"], 0))
        if gain < THRESH["gain_min"] or focus["floor"] <= 0:
            return None                      # editorial gate: too small to act on, or nothing measured selling
        value = 8 * clamp(roi) + 17 * clamp(math.log10(max(gain, 1000) / 1000) / math.log10(200))   # 10s → 0, 20g → full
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
    unit = "a craft" if made == 1 else "each"          # per item; a multi-item craft is described per item
    per = "per cooldown" if cd else (f"for {crafts} crafts" if made == 1 else f"for {crafts} crafts ({items} items)")
    hs = next((f"{h} AH" for h, x in (("Alliance", H["Alliance"]), ("Horde", H["Horde"])) if x is focus), "the AH")
    top = max(1, round(100 - focus["demand_pct"]))
    move = focus["profit"] - max(focus["at_usual"], 0)
    amount = {"trap": items * (focus["profit"] - focus["at_usual"]), "craft_vs_sell": avoided if cat == "craft_vs_sell" else 0,
              "anomaly": items * move}.get(cat, items * safe)
    peers = f"{prof} crafts" if focus["demand_basis"] != "crafted items" else "crafts"
    # one claim for the opening line, the mystery hook and the title (#34). Sales are observed minimums
    # ("at least N a day"), ranked against crafts with measured sales at that house, never total sales (#35).
    hooks = {   # kept under ~82 characters so the opening scene fits; the profession is on screen already
        "high_demand": f"{int(focus['floor'])}+ sold daily, top {top}% of {peers} at {hs}: {signed(items * safe)} {per}.",
        "hidden_profit": f"{prof}: costs {money(cost)}, makes {signed(safe)} {unit} even at usual prices.",
        "house_gap": "Same recipe. Which house pays?",
        "anomaly": f"Listed {round(100 * focus['vs_usual'])}% above usual at {hs}: {signed(move)} {unit} over usual prices.",
        "trap": f"Looks like {signed(focus['profit'])} {unit} today at {hs}. At usual prices: {signed(focus['at_usual'])}.",
        "craft_vs_sell": f"Loses {money(avoided / items if cat == 'craft_vs_sell' else 0)} {unit} vs selling the materials. Sell them instead.",
    }
    titles = {
        "high_demand": f"{iname}: {int(focus['floor'])}+ sold daily, {signed(items * safe)} {per}",
        "hidden_profit": f"{iname}: {signed(safe)} {unit}, even at usual prices",
        "house_gap": f"Alliance or Horde: where to sell {iname}",
        "anomaly": f"{iname} is {round(100 * focus['vs_usual'])}% above usual today",
        "trap": f"{iname} looks profitable today. At usual prices it isn't",
        "craft_vs_sell": f"Crafting {iname} loses money: sell the materials instead",
    }
    if cat == "high_demand":
        why = (f"At least {int(focus['floor'])} sold a day at {hs} (an observed minimum), more than "
               f"{round(focus['demand_pct'])}% of the {focus['demand_n']} {peers} with measured sales there")
    return {
        "score": total, "parts": {"demand": round(demand), "value": round(value), "story": round(story),
                                  "confidence": round(confidence), "novelty": novelty, "access": access},
        "category": cat, "category_label": CATEGORY[cat], "theme_match": cat == theme, "focus_floor": int(focus["floor"]),
        "profession": prof, "recipe": rname, "item": iname, "headline": hooks[cat], "title": titles[cat], "why": why,
        "demand": {"percentile": round(focus["demand_pct"]), "basis": focus["demand_basis"], "peers": focus["demand_n"],
                   "house": hs, "floor_min": int(focus["floor"]), "note": "observed minimum sold a day, ranked among measured peers"},
        "gain": {"amount": signed(amount), "crafts": crafts, "items": items, "basis": per},
        "template_ready": True, "cooldown": bool(cd),   # the three-houses template shows any of these; new layouts come after the 30-day test
        "material_cost": money(cost),
        "houses": {("Blackwater" if h == "Neutral" else h): {
            "now": money(x["now"]), "usual": money(x["usual"]), "vs_usual": round(100 * x["vs_usual"]),
            "profit_now": signed(x["profit"]), "profit_usual": signed(x["at_usual"]),
            "sold_a_day_at_least": int(x["floor"]), "listings": x["listings"]} for h, x in H.items()},
        "best_house": {f: ("Blackwater" if b == "Neutral" else f) for f, b in best.items()},
        "batch": {"crafts": crafts, "items": items, "profit": signed(items * safe)} if safe > 0 else None,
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
