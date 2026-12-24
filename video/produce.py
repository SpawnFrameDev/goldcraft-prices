"""Make one ready-to-post SpawnFrame Short with no Claude in the loop (COO, Dec 20 2026).

  python video/produce.py --slot 9am|1pm|7pm [--dry-run] [--out out/]

1. Reads every WoW Forever market copy once (Cloudflare KV, the same data the market pages use) and the
   public listing counts, and ranks today's stories with candidates.py.
2. Picks the best story for the slot: 9 AM opportunity, 1 PM comparison, 7 PM emerging change; any story the
   current layout can tell, scoring at least the publication score, not featured in the last 14 days.
   Nothing qualifies → no video (the COO: no weak content to fill a quota).
3. Builds the story with story_three_houses.py (the website's maths) and checks it against the candidate
   (a second calculation): every figure on screen must match to the copper, and prices must be < 2 hours old.
4. Measures every text box against the platform safe area at every quarter second, then renders.
5. Writes the title, description, caption and hashtags, and stores the video and its details in KV for
   spawnframe.dev/hq/videos, where Zack reviews, downloads and posts it himself. Nothing is published here.

KV keys (PRICES_KV): video:file:<id> (MP4, kept 7 days), video:ready (the last 7 days' videos and details),
video:history (one row per video, kept for the content performance history).
"""
import argparse, datetime as dt, json, os, sys, urllib.parse, urllib.request
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
import candidates as C          # noqa: E402
import story_three_houses as S  # noqa: E402
import render as R              # noqa: E402
import media                    # noqa: E402
import story_watch as W         # noqa: E402

ET = ZoneInfo("America/New_York")
KV = f"https://api.cloudflare.com/client/v4/accounts/{C.ACCOUNT}/storage/kv/namespaces/{C.NS}/values/"
READY_DAYS, FILE_TTL = 7, 7 * 86400
FRESH_H = 2
# the stories the three-houses layout can tell honestly today; traps and craft-vs-sell need their own text first
# house_gap was an own-house-vs-Blackwater story; with faction houses only (Dec 21) it isn't produced
TEMPLATE_READY = {"high_demand", "hidden_profit", "anomaly", "trap", "craft_vs_sell"}
# opening line for the original format when the story isn't "which house pays?"
PLAIN_HOOK = {"trap": "This looks profitable today. Here's the catch.",
              "craft_vs_sell": "Stop crafting this. Sell the materials instead."}
SLOT = {
    "9am": {"label": "9 AM", "prefer": ["high_demand", "hidden_profit"]},
    "1pm": {"label": "1 PM", "prefer": ["hidden_profit", "high_demand", "trap"]},
    "7pm": {"label": "7 PM", "prefer": ["anomaly", "trap", "craft_vs_sell"]},
}
TAGS = ["#WoWForever", "#WorldofWarcraft", "#wowgold"]
REGIONS = {"US"}   # Zack, Dec 21: US realms only for now (largest audience)
# Formats: "three-houses" (the original, kept as the control) and "mystery" (experimental, Dec 20). The mystery
# format is only used once it's listed in FORMATS_ON, after Zack approves the sample. Slot preferences from the
# COO: morning original, afternoon mystery, evening either (alternating by day so formats and times can be
# compared separately).
FORMATS_ON = {"three-houses", "mystery"}   # mystery approved by Zack, Dec 20
# Formats rotate through the slots day by day (COO, Dec 21), so a format's results aren't tied to one time of day:
# day 1 9am original / 1pm mystery / 7pm original, day 2 9am mystery / 1pm original / 7pm mystery, and so on.
SLOT_ORDER = ["9am", "1pm", "7pm"]
REVEAL_AT = {"mystery": 9.0}   # seconds; recorded with each video for retention before/after the reveal


def choose_format(slot, today, forced=None):
    if forced:
        return forced
    f = ["three-houses", "mystery"][(today.toordinal() + SLOT_ORDER.index(slot)) % 2]
    return f if f in FORMATS_ON else "three-houses"


def rank_key(c, prefer, mystery=False):
    """Mystery slots (Dec 22): the preference list's order counts, so trap and craft_vs_sell come first, then
    score. Original-format slots keep their old ranking: any preferred category first, then score."""
    if mystery:
        pos = prefer.index(c["category"]) if c["category"] in prefer else len(prefer)
        return (pos, -c["score"])
    return (c["category"] not in prefer, -c["score"])


def final_hook(cand, story):
    """The opening line for both formats: the candidate's benefit-led claim (#34), else the older fallbacks."""
    return cand.get("headline") or PLAIN_HOOK.get(cand["category"]) or mystery_hook(cand, story)


def as_mystery(story, cand, icon, check):
    """The mystery version of a story that already passed the original-format check with its final hook.
    If the mystery layout fails, keep the original story unchanged (same hook, already checked)."""
    mys = story | {"format": "mystery", "profession": cand["profession"], "icon": icon, "cooldown": cand.get("cooldown", False)}
    probs = check(mys)
    if probs:
        return story, f"- Mystery layout problem for {cand['item']}: " + "; ".join(probs[:2]) + " (used the original format)"
    return mys, None


def mystery_hook(cand, story):
    """The opening line: what's interesting, with the item's name held back. Only claims the data supports."""
    prof = cand["profession"]
    worth = lambda h: max(20, 0.1 * h["profit"] if h["profit"] > 0 else 20)
    if any(h["faction"] != "Neutral" and h["vs_usual"] and h["vs_usual"] > 25 and h["profit"] - h["at_usual"] > worth(h) for h in story["houses"]):
        return f"This {prof} recipe looks profitable, until you check its usual price."
    floor = cand.get("focus_floor") or max(x["sold_a_day_at_least"] for x in cand["houses"].values())
    if cand["category"] == "craft_vs_sell":
        return f"Can you guess which {prof} recipe is worth less than its materials?"
    if cand["category"] == "trap":
        return f"Can you guess which {prof} recipe might actually be costing you gold?"
    if cand["category"] == "high_demand":
        return f"Can you guess which {prof} recipe sells at least {floor:,} a day?"
    if cand["category"] == "hidden_profit":
        # absolute profit, not a percentage (COO: don't dress up small profits with percentages)
        best = max(min(h["profit"], h["at_usual"]) for h in story["houses"] if h["faction"] != "Neutral")
        return f"This {prof} recipe makes {S.money(best)} a craft, even at usual prices. Can you guess it?"
    if cand["category"] == "anomaly":
        low = min((h for h in story["houses"] if h["faction"] != "Neutral"), key=lambda h: h["vs_usual"] or 0)
        if (low["vs_usual"] or 0) < -25:
            return f"This {prof} item is {-low['vs_usual']}% below its usual price right now."
    return f"Same {prof} recipe. Very different profits, depending on where you sell."


def kv_get(key, binary=False):
    req = urllib.request.Request(KV + urllib.parse.quote(key, safe=""), headers={"Authorization": f"Bearer {os.environ['CF_KV_TOKEN']}"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            data = r.read()
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise
    return data if binary else json.loads(data)


def kv_put(key, data, ttl=None, content_type="application/json"):
    url = KV + urllib.parse.quote(key, safe="") + (f"?expiration_ttl={ttl}" if ttl else "")
    body = data if isinstance(data, bytes) else json.dumps(data, ensure_ascii=False).encode()
    req = urllib.request.Request(url, data=body, method="PUT",
                                 headers={"Authorization": f"Bearer {os.environ['CF_KV_TOKEN']}", "Content-Type": content_type})
    with urllib.request.urlopen(req, timeout=120) as r:
        if not json.loads(r.read()).get("success"):
            raise RuntimeError(f"KV write failed for {key}")


def snapshot_for(cand, market, listings):
    """The rows the story needs (the item and its materials at all three houses), from the copy already read."""
    j = market["j"]
    ids = {cand["item_id"], *[m for m, _ in cand["mats"]]}
    prefix = cand["market_key"]
    rows = [r for r in j["prices"] if r[1] in ids and r[0].startswith(prefix + ":")]
    lst = {}
    for h in ("Alliance", "Horde", "Neutral"):
        items = (listings or {}).get("houses", {}).get(h, {}).get("items", {})
        lst[f"{prefix}:{h}"] = {str(i): (items.get(str(i)) or [None] * 4)[3] for i in ids}
    return {
        "market": cand["market"], "market_key": prefix,
        "snapshot": max(r[2] for r in rows if r[1] == cand["item_id"]),
        "items": {str(i): j["items"].get(str(i)) for i in ids},
        "prices": rows,
        "floor": {f"{prefix}:{h}": {str(i): j.get("floor", {}).get(f"{prefix}:{h}", {}).get(str(i)) or 0 for i in ids}
                  for h in ("Alliance", "Horde", "Neutral")},
        "listings": lst,
    }


def verify(story, cand, now_ts):
    """Every figure the video shows must match the second calculation exactly; data must be fresh."""
    errs = []
    if now_ts - story["snapshot"] > FRESH_H * 3600:
        errs.append(f"snapshot is {(now_ts - story['snapshot']) / 3600:.1f} h old")
    for h in story["houses"]:
        c = cand["houses"][h["house"]]
        pairs = [("profit now", h["profit_txt"], c["profit_now"]), ("profit at usual", h["at_usual_txt"], c["profit_usual"]),
                 ("listed", h["listed"], c["now"]), ("usual", h["usual"], c["usual"]),
                 ("vs usual", h["vs_usual"], c["vs_usual"]), ("sold a day", h["at_least_sold"], c["sold_a_day_at_least"]),
                 ("listings", h["listings"], c["listings"])]
        for name, shown, check in pairs:
            if shown != check:
                errs.append(f"{h['house']} {name}: video {shown!r} vs check {check!r}")
        if h["usual"] is None or h["at_usual"] is None:
            errs.append(f"{h['house']}: no usual price")
    return errs


YT_TITLE_MAX = 100          # YouTube's title limit (characters)
YT_DESC_MAX = 5000
IG_CAPTION_MAX = 2200


def fit(text, limit):
    """Shorten at a word boundary, never mid-word, if a text is over a platform's limit."""
    if len(text) <= limit:
        return text
    cut = text[:limit - 1].rsplit(" ", 1)[0].rstrip(" ,:;-·(")
    return cut + "…"


def prof_link(platform, prof):
    """Tracked short link to the featured profession's market page (spawnframe.dev/yt/cooking, /ig/first-aid)."""
    return f"spawnframe.dev/{platform}/{prof.lower().replace(' ', '-')}"


def metadata(cand, story, ref):
    """ref (e.g. SF-20261221-9am) goes at the end of the YouTube description and the Instagram caption, so the
    analytics job can match each platform post back to its content ID without guessing."""
    item, market, when, prof = cand["item"], cand["market"], story["when"], cand["profession"]
    floor = cand.get("focus_floor") or max(x["sold_a_day_at_least"] for x in cand["houses"].values())   # same house as the story
    titles = {
        "house_gap": f"Alliance or Horde: where to sell {item} (WoW Forever {market})",
        "high_demand": f"{item} sells {floor:,}+ a day. Worth crafting? (WoW Forever {market})",
        "hidden_profit": f"A cheap {prof} craft worth making: {item} (WoW Forever {market})",
        "anomaly": f"{item}: today's price vs usual, house by house (WoW Forever {market})",
        "trap": f"{item} looks profitable today. Here's the catch (WoW Forever {market})",
        "craft_vs_sell": f"Stop crafting {item}: sell the materials instead (WoW Forever {market})",
    }
    title = titles.get(cand["category"], f"Where to sell {item} today (WoW Forever {market})")
    if cand.get("title"):              # #34: the candidate's own claim, the same one the video opens with
        title = f"{cand['title']} (WoW Forever {market})"
    if story["format"] == "mystery":   # don't give the answer away in the title
        title = f"{story['hook']} (WoW Forever {market})"
    if len(title) > YT_TITLE_MAX:      # drop the market tag first, then shorten at a word boundary
        title = title.rsplit(" (WoW Forever", 1)[0]
    title = fit(title, YT_TITLE_MAX)
    tags = TAGS + [f"#{prof.replace(' ', '')}"]
    desc = (f"{cand['why']}. {item} on {market}, from Blizzard's own WoW Forever auction house data "
            f"(snapshot {when}). Profit is for each faction's own auction house, after the 5% house cut and materials. "
            f"Prices change hourly, so check before you sell.\n\n"
            f"Today's {prof} prices at every house: {prof_link('yt', prof)} (link on the channel page). "
            f"Free addon GoldCraftForever shows them in game.\n\n"
            + " ".join(tags) + f"\n\nRef: {ref}")
    caption = (f"{cand['headline']} {item} · {market} · WoW Forever, snapshot {when}. "
               f"Prices change hourly. Free addon & market prices: link in profile.\n\n" + " ".join(tags) + f"\n\nRef: {ref}")
    return {"youtube": {"title": title, "description": fit(desc, YT_DESC_MAX), "link": "https://" + prof_link("yt", prof)},
            "instagram": {"caption": fit(caption, IG_CAPTION_MAX), "link": "https://spawnframe.dev/ig (bio)"},
            "hashtags": tags}


def report(lines):
    print("\n".join(lines))
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as f:
            f.write("\n".join(lines) + "\n")


def watch(a):
    """A Market Watch episode (#43/#44): one dated event, faction houses before and after, from the public day
    summaries. Rendered and stored for spawnframe.dev/hq/videos like every Short; Zack reviews and posts it."""
    now = dt.datetime.now(ET); now_ts = int(now.timestamp()); today = now.date()
    E = W.EVENTS[a.watch]
    slug = f'{E["region"]}-{E["ruleset"].lower()}'
    names = {int(k): v[0] for k, v in C.load_market(slug, None)["j"]["items"].items()}
    story = W.build(a.watch, names, when=f"{now:%b %-d}, data to " + (dt.date(1970, 1, 1) + dt.timedelta(E["post"][1])).strftime("%b %-d") + " UTC")
    errs = R.check(story)
    summary = [f"## Market Watch: {a.watch}, {now:%b %-d %-I:%M %p} ET", f"Check: {json.dumps(story['check'])}"]
    if errs:
        summary.append("**Not made**: " + "; ".join(errs[:3])); report(summary); return
    out = Path(a.out); out.mkdir(parents=True, exist_ok=True)
    vid = f"{today:%Y%m%d}-watch-{a.watch}"
    fname = f"SpawnFrame Market Watch {today:%Y-%m-%d} {a.watch}.mp4"
    mp4 = out / fname
    R.render(story, mp4)
    ref = f"SF-{today:%Y%m%d}-watch"
    market = story["market"]
    title = fit(f"{story['hook']} (WoW Forever {market})", YT_TITLE_MAX)
    tags = TAGS + ["#Herbalism"] if E["group"] == "herbs" else TAGS
    head = " ".join(f"{x['faction']} {x['value']}" for x in story["headline"])
    desc = (f"{story['headline_note']}: {head}. {story['changed_when']}: {' '.join(story['changed'])} "
            f"Observed after the hotfix; other things move prices too. From Blizzard's own WoW Forever auction house data.\n\n"
            f"Free addon GoldCraftForever shows prices in game: spawnframe.dev\n\n" + " ".join(tags) + f"\n\nRef: {ref}")
    caption = (f"{story['hook']} {head} ({market}). Observed after the hotfix. Free addon & market prices: link in profile.\n\n"
               + " ".join(tags) + f"\n\nRef: {ref}")
    entry = {"id": vid, "ref": ref, "status": "ready", "expires": now_ts + FILE_TTL, "slot": a.slot, "made": now_ts, "file": fname,
             "bytes": mp4.stat().st_size, "item": f"Market Watch: {E['kicker'].lower()}, {E['group']}", "profession": "Herbalism" if E["group"] == "herbs" else "",
             "market": market, "category": "watch", "category_label": "Market Watch", "score": 0, "format": "watch",
             "headline": story["hook"], "why": f"{story['headline_note']}: {head}", "risks": ["observed after the hotfix, not proven cause"],
             "materials": [], "material_cost": "", "houses": {}, "best_house": {}, "when": story["when"], "images": False,
             "checks": {"figures": "from the public day summaries", "layout": "inside the safe area"},
             "youtube": {"title": title, "description": fit(desc, YT_DESC_MAX), "link": "https://spawnframe.dev"},
             "instagram": {"caption": fit(caption, IG_CAPTION_MAX), "link": "https://spawnframe.dev/ig (bio)"}, "hashtags": tags}
    (out / f"{vid}.json").write_text(json.dumps(entry | {"story": story}, indent=1, ensure_ascii=False))
    summary.append(f"Title: {title}")
    if not a.dry_run:
        kv_put(f"video:file:{vid}", mp4.read_bytes(), ttl=FILE_TTL, content_type="video/mp4")
        ready = [r for r in (kv_get("video:ready") or []) if now_ts - r["made"] < READY_DAYS * 86400 and r["id"] != vid]
        kv_put("video:ready", [entry] + ready)
        history = kv_get("video:history") or []
        history.append({"id": vid, "ref": ref, "status": "ready", "date": today.isoformat(), "slot": a.slot, "made": now_ts,
                        "item": entry["item"], "item_id": None, "profession": entry["profession"], "market": market, "category": "watch",
                        "score": 0, "template": "watch", "hook": story["hook"], "reveal_s": None, "market_key": f'{E["region"].upper()}:{E["ruleset"]}',
                        "duration_s": R.length(story), "snapshot": None, "youtube_id": None, "youtube_published": None,
                        "instagram_id": None, "instagram_published": None})
        kv_put("video:history", history)
        summary.append("Stored for spawnframe.dev/hq/videos.")
    report(summary)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--slot", choices=SLOT, required=True)
    ap.add_argument("--dry-run", action="store_true", help="pick, check and render, but store nothing in KV")
    ap.add_argument("--out", default="out")
    ap.add_argument("--format", choices=["three-houses", "mystery"], help="force a format (samples and tests)")
    ap.add_argument("--sample", action="store_true", help="store the checked story in KV as video:sample for review; no video")
    ap.add_argument("--watch", choices=sorted(W.EVENTS), help="make a Market Watch episode for this event instead of the slot's pick")
    a = ap.parse_args()
    if a.watch:
        return watch(a)
    now = dt.datetime.now(ET)
    now_ts = int(now.timestamp())
    today = now.date()
    history = kv_get("video:history") or []
    recent = [(dt.date.fromisoformat(h["date"]), h["item"], h.get("profession", "")) for h in history if h.get("item")]
    recipes = C.load_recipes()

    markets, listings, cands = {}, {}, []
    for slug, region, ruleset in C.MARKETS:
        if region not in REGIONS:
            continue
        try:
            markets[slug] = C.load_market(slug, None)
        except Exception as e:
            print(f"::warning::{slug}: {e}")
            continue
        listings[slug] = C.load_listings(region, ruleset, None)
        cands += C.evaluate(slug, region, ruleset, markets[slug], listings[slug], recipes, now_ts, recent, today)

    prefer = SLOT[a.slot]["prefer"]
    # COO, Dec 21: in a mystery slot, try loss-avoidance stories first (the mystery-and-warning hybrid), when the
    # data has one; otherwise the slot's usual preference applies
    is_mystery = choose_format(a.slot, today, a.format) == "mystery"
    if is_mystery:
        prefer = ["trap", "craft_vs_sell"] + [c for c in prefer if c not in ("trap", "craft_vs_sell")]
    ok = [c for c in cands if c["category"] in TEMPLATE_READY and c["score"] >= C.THRESH["publish"]]
    ok.sort(key=lambda c: rank_key(c, prefer, is_mystery))
    seen, order = set(), []
    for c in ok:
        if c["item"] not in seen:
            seen.add(c["item"]); order.append(c)
    summary = [f"## {SLOT[a.slot]['label']} video, {now:%b %-d %-I:%M %p} ET",
               f"{len(cands)} stories found; {len(ok)} the current layout can tell at {C.THRESH['publish']}+; "
               f"this slot prefers {', '.join(C.CATEGORY[p] for p in prefer)}."]
    out = Path(a.out)
    made = None
    for cand in order[:4]:
        story = S.build(snapshot_for(cand, markets[cand["market_slug"]], listings[cand["market_slug"]]),
                        cand["item_id"], [tuple(m) for m in cand["mats"]], cand.get("makes", 1))
        # #34/#35: the opening line states the candidate's supported benefit (the same claim as the title), and the
        # layout is checked with that final line, in whichever format is published
        story["hook"] = final_hook(cand, story)
        errs = verify(story, cand, now_ts)
        if not errs:
            errs = R.check(story)
        if errs:
            summary.append(f"- Skipped {cand['item']} ({cand['market']}): " + "; ".join(errs[:3]))
            continue
        fmt = choose_format(a.slot, today, a.format)
        if fmt == "mystery":
            icon = media.icon(cand["item_id"])
            if icon:
                story, note = as_mystery(story, cand, icon, R.check)
                if note:
                    summary.append(note)
            else:
                summary.append(f"- No Blizzard icon for {cand['item']}: used the original format")
        made = (cand, story)
        break
    pool = {"stories": len(cands), "qualified": len(ok), "distinct": len(order)}
    if not made:
        summary.append("**No video this slot**: nothing qualified that passed the checks.")
        if not a.dry_run:
            history.append({"id": f"{today:%Y%m%d}-{a.slot}", "date": today.isoformat(), "slot": a.slot, "made": now_ts,
                            "status": "skipped", "reason": "no qualifying story passed the checks", "pool": pool})
            kv_put("video:history", history)
        report(summary)
        return
    cand, story = made
    if a.sample:
        kv_put("video:sample", {"cand": cand, "story": story}, ttl=2 * 86400)
        summary.append(f"Sample story stored ({story['format']}): {cand['item']} · {cand['market']}")
        report(summary)
        return
    vid = f"{today:%Y%m%d}-{a.slot}-{cand['item_id']}"
    fname = f"SpawnFrame Short {today:%Y-%m-%d} {a.slot} {cand['item']}.mp4"
    mp4 = out / fname
    R.render(story, mp4)
    # the Instagram market card and the cover image, from the same checked story (COO, Dec 20)
    card = cover = None
    try:
        icon = story.get("icon") or media.icon(cand["item_id"])
        R.images(story | {"icon": icon, "profession": cand["profession"], "category_label": cand["category_label"],
                          "cooldown": cand.get("cooldown", False)},
                 out / f"{vid}-card.png", out / f"{vid}-cover.jpg")
        card, cover = out / f"{vid}-card.png", out / f"{vid}-cover.jpg"
    except Exception as e:
        summary.append(f"- No market card this time: {e}")
    ref = f"SF-{today:%Y%m%d}-{a.slot}"
    meta = metadata(cand, story, ref)
    entry = {
        "id": vid, "ref": ref, "status": "ready", "expires": now_ts + FILE_TTL, "pool": pool, "slot": a.slot, "made": now_ts, "file": fname, "bytes": mp4.stat().st_size,
        "item": cand["item"], "profession": cand["profession"], "market": cand["market"], "market_slug": cand["market_slug"],
        "category": cand["category"], "category_label": cand["category_label"], "score": cand["score"], "format": story["format"],
        "parts": cand["parts"], "headline": cand["headline"], "why": cand["why"], "risks": cand["risks"],
        "materials": cand["materials"], "material_cost": cand["material_cost"], "houses": cand["houses"],
        "best_house": cand["best_house"], "snapshot": story["snapshot"], "when": story["when"],
        "images": bool(card),
        "card_caption": (f"{cand['item']} · {cand['market']} · WoW Forever market card, snapshot {story['when']}. "
                         f"{cand['why']}. Listings after fees, not completed sales. Free addon & market prices: link in profile.\n\n"
                         + " ".join(TAGS + [f"#{cand['profession'].replace(' ', '')}"]) + f"\n\nRef: {ref}-card"),
        "checks": {"figures": "match", "layout": "inside the safe area", "data_age_min": round((now_ts - story["snapshot"]) / 60)},
        **meta,
    }
    (out / f"{vid}.json").write_text(json.dumps(entry, indent=1, ensure_ascii=False))
    summary += [f"**{cand['item']}** · {cand['market']} · {cand['category_label']} · {cand['score']}/100",
                f"- {cand['why']}", f"- Risks: {'; '.join(cand['risks']) or 'none flagged'}",
                f"- Title: {meta['youtube']['title']}"]
    if not a.dry_run:
        kv_put(f"video:file:{vid}", mp4.read_bytes(), ttl=FILE_TTL, content_type="video/mp4")
        if card:
            kv_put(f"video:card:{vid}", card.read_bytes(), ttl=FILE_TTL, content_type="image/png")
            kv_put(f"video:cover:{vid}", cover.read_bytes(), ttl=FILE_TTL, content_type="image/jpeg")
        ready = [r for r in (kv_get("video:ready") or []) if now_ts - r["made"] < READY_DAYS * 86400 and r["id"] != vid]
        kv_put("video:ready", [entry] + ready)
        history.append({"id": vid, "ref": ref, "status": "ready", "pool": pool, "date": today.isoformat(), "slot": a.slot, "made": now_ts, "item": cand["item"],
                        "item_id": cand["item_id"], "profession": cand["profession"], "market": cand["market"],
                        "category": cand["category"], "score": cand["score"], "template": story["format"],
                        "hook": story.get("hook") or "Worth crafting today?", "reveal_s": REVEAL_AT.get(story["format"]),
                        "market_key": cand["market_key"],
                        "duration_s": R.length(story), "snapshot": story["snapshot"],
                        # filled in by the analytics job when it finds the post (by its Ref line); None = not seen yet
                        "youtube_id": None, "youtube_published": None, "instagram_id": None, "instagram_published": None})
        kv_put("video:history", history)
        summary.append("Stored for spawnframe.dev/hq/videos.")
    report(summary)


if __name__ == "__main__":
    main()
