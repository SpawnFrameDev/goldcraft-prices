"""Every hour: save the numbers for spawnframe.dev's public market pages to Cloudflare KV (2026-12-09).

The pages used to ask Supabase's public_market() themselves. Public calls get 3 seconds, and on a cold
database the call takes longer, which was nearly every time a page asked (once every few hours), so the
pages kept showing their saved copy. This job asks instead: the first try warms the database, a retry
answers in about a second. The page works out the same numbers from the saved copy as before.

Reads the item list from spawnframe.dev/api/market-ids (built from the same recipes as the pages), asks for
only the houses the pages show, and writes one KV key per game market, "market:us-normal" etc. =
{"saved": unix time, "j": that market's public_market() numbers}. A copy is only rewritten when its numbers
changed (hash in market:status), to stay well inside KV's 1,000 free writes a day (2026-12-17). Uses only the public key, the same one the website uses. Logs print counts only.

Blizzard's hourly snapshots (2026-12-15): every house's prices come from Blizzard's own hourly snapshot
(latest:{region}, written by tools/fetch.py a minute earlier) unless a player's shared scan of that house is
newer, which wins (in-game scans are real time). "Usually" is the median of the last 14 days' daily prices,
from whichever source has more days: Blizzard's daily summaries (day:{region}:{day}, since 2026-12-08)
build that history for every house even with no players. "Sold a day" stays player-measured only (whole
listings vanishing can't be told apart from cancels); the "at least" floor is the Blizzard-side number.
Each price row carries its source as a 10th value: "b" Blizzard snapshot, "p" shared by players. Item names
Supabase doesn't have come from Blizzard's item API, saved in state/item_names.json between runs.

Safety (2026-12-14): a market's saved copy is the pages' last good copy too, so a new copy that lost more
than half its prices (or all of them) is not written; the old one stays and the run says so.
"""
import base64, gzip, hashlib, json, os, statistics, time, urllib.error, urllib.parse, urllib.request
from pathlib import Path

ACCOUNT = "1822f2ccf61fba711a3c5916f8c4ef75"
KV_NS = "7d748596b2fb44d88b59a046445c28fc"  # goldcraft-prices, bound as PRICES_KV on the site
DRY = os.environ.get("DRY_RUN") == "1"
SUPABASE = "https://xdvellqxqjttokqttoss.supabase.co"
KEY = "sb_publishable_7c7qeppwded9w-zod4ex6Q_5Ds6L5t6"  # public key: it can only call public functions
SITE = os.environ.get("SITE", "https://spawnframe.dev")
UA = {"User-Agent": "goldcraft-prices (github.com/SpawnFrameDev/goldcraft-prices)"}


def read(req, timeout):
    r = urllib.request.urlopen(req, timeout=timeout)
    body = r.read()
    if r.headers.get("Content-Encoding") == "gzip":
        body = gzip.decompress(body)
    return json.loads(body)


def public_market(ids, markets=None, tries=4):
    body = json.dumps({"ids": ids, **({"markets": markets} if markets else {})}).encode()
    for i in range(tries):
        t = time.time()
        try:
            req = urllib.request.Request(f"{SUPABASE}/rest/v1/rpc/public_market", data=body, method="POST",
                                         headers={**UA, "apikey": KEY, "Content-Type": "application/json",
                                                  "Accept-Encoding": "gzip"})
            j = read(req, 60)
            if j and "now" in j and (j.get("prices") or markets):  # one market can rightly have no player prices
                print(f"  public_market answered in {time.time() - t:.1f} s (try {i + 1})")
                return j
            print(f"  public_market came back empty (try {i + 1})")
        except urllib.error.HTTPError as e:
            print(f"  public_market HTTP {e.code} after {time.time() - t:.1f} s (try {i + 1})")
        except Exception as e:
            print(f"  public_market {type(e).__name__} (try {i + 1})")
        time.sleep(5 * (i + 1))
    raise RuntimeError("public_market didn't answer")


def players(ids, markets):
    """Players' shared prices, one call per house rather than all 12 houses at once: the anonymous 3 s
    statement limit was hit on a cold start (HTTP 500 at 3.4-3.9 s, run of 2026-12-16 14:52 UTC; 3 houses
    still took 3.5 s cold at 15:07). A house whose call still fails gets Blizzard's prices alone this run
    (logged and in market:status); the run fails only if no house answers (then item names are missing too)."""
    out, missing = None, []
    for house in sorted({h for hs in markets.values() for h in hs}):
        try:
            j = public_market(ids, [house])
        except RuntimeError:
            print(f"  {house}: players' prices didn't answer: Blizzard's prices alone this run")
            missing.append(house)
            continue
        if out is None:
            out = {**j, "prices": list(j.get("prices") or []), "stats": list(j.get("stats") or []), "items": dict(j.get("items") or {})}
        else:
            out["prices"] += j.get("prices") or []
            out["stats"] += j.get("stats") or []
            out["items"].update(j.get("items") or {})
            out["now"] = max(out["now"], j["now"])
    if out is None:
        raise RuntimeError("public_market didn't answer for any market")
    out["players_missing"] = missing
    return out


def kv_put(key, obj):
    body = json.dumps(obj, separators=(",", ":")).encode()
    if DRY:
        print(f"  (dry run) would write {key}: {len(body)/1e6:.2f} MB"); return
    req = urllib.request.Request(f"https://api.cloudflare.com/client/v4/accounts/{ACCOUNT}/storage/kv/namespaces/{KV_NS}/values/{urllib.parse.quote(key, safe='')}",
                                 data=body, method="PUT", headers={"Authorization": f"Bearer {os.environ['CF_KV_TOKEN']}", "Content-Type": "application/json"})
    r = json.load(urllib.request.urlopen(req, timeout=120))
    if not r.get("success"): raise RuntimeError(f"KV write {key} failed: {r.get('errors')}")
    print(f"  wrote {key}: {len(body)/1e6:.2f} MB")


def kv_get(key):
    req = urllib.request.Request(f"https://api.cloudflare.com/client/v4/accounts/{ACCOUNT}/storage/kv/namespaces/{KV_NS}/values/{urllib.parse.quote(key, safe='')}",
                                 headers={"Authorization": f"Bearer {os.environ['CF_KV_TOKEN']}"})
    try:
        return json.load(urllib.request.urlopen(req, timeout=60))
    except urllib.error.HTTPError as e:
        if e.code == 404: return None
        raise


def shrank(new_rows, old):
    """True if a new copy shouldn't replace the saved one: it lost everything, or more than half."""
    old_rows = len(((old or {}).get("j") or {}).get("prices") or [])
    if old_rows == 0: return False
    return new_rows == 0 or (old_rows >= 200 and new_rows < old_rows * 0.5)


FLOOR_DAYS = 7      # finished UTC days of Blizzard snapshots behind the "at least N sold a day" floor
FLOOR_MIN_HOURS = 12  # less compared time than this and no floor is given


USUAL_DAYS = 14     # "usually" = median of this many finished days, as public_market() does for players
HOUSES = json.loads((Path(__file__).resolve().parent.parent / "config" / "houses.json").read_text())


def blizzard(wanted, ids):
    """Blizzard's side, from KV, in one pass over each region's latest snapshot and the last 14 days:
      latest[mk] = (snapshot time, {item: [price now, depth, quantity, ...]})   page items only
      hist[mk][item] = [daily median price, ...]                                  usual-price history
      floor[mk][item] = at least this many sold a day (last 7 finished days; see below)
    The floor counts only stacks that were partly bought while still listed (tools/fetch.py, "certainly
    sold"): a cancel removes a whole listing, so this can't include cancels or expiries. It misses every
    listing bought out whole, so it's a floor, never an estimate of the total. Day rows from before
    fetch.py counted it (rows of 4) are skipped, not read as zero.
    """
    today = int(time.time()) // 86400
    latest, hist, acc = {}, {}, {}
    for region in ("us", "eu"):
        hmap = HOUSES.get(region, {})
        mkof = lambda hid: (f"{region.upper()}:{hmap[hid]['market']}" if hid in hmap else None)
        l = kv_get(f"latest:{region}") or {}
        for hid, h in (l.get("houses") or {}).items():
            mk = mkof(hid)
            if mk not in wanted: continue
            latest[mk] = (h.get("t") or 0, {i: v for i, v in (h.get("items") or {}).items() if i in ids})
        for day in range(today - USUAL_DAYS, today):
            d = kv_get(f"day:{region}:{day}")
            if not d: continue
            for hid, items in (d.get("houses") or {}).items():
                mk = mkof(hid)
                if mk not in wanted: continue
                hm = hist.setdefault(mk, {})
                for item, v in items.items():
                    if item not in ids: continue
                    if v[0] > 0: hm.setdefault(item, []).append(v[0])
                    if day >= today - FLOOR_DAYS and len(v) >= 5 and v[3] and v[3] > 0:
                        a = acc.setdefault(mk, {}).setdefault(item, [0, 0.0])
                        a[0] += v[4]; a[1] += v[3]
    floor = {}
    for mk, items in acc.items():
        f = {i: round(c * 24 / h, 1) for i, (c, h) in items.items() if c > 0 and h >= FLOOR_MIN_HOURS}
        if f: floor[mk] = f
    return latest, hist, floor


def merge(j, latest, hist):
    """Blizzard's snapshot for every house, a player's scan where it's newer. Returns the merged rows
    [mk, item, time, price now, depth, quantity, usual, days, sold a day, source]."""
    players = {(p[0], str(p[1])): p for p in j["prices"]}
    out = []
    for mk, (t, items) in latest.items():
        for i, v in items.items():
            if not v or not v[0] or v[0] <= 0: continue
            h = (hist.get(mk) or {}).get(i) or []
            p = players.pop((mk, i), None)
            if p and (p[2] or 0) >= t:
                row, src = list(p[:6]), "p"
            else:
                row, src = [mk, int(i), t, v[0], v[1], v[2]], "b"
            pu, pd = (p[6], p[7] or 0) if p else (None, 0)
            usual, days = (int(statistics.median(h)), len(h)) if h and len(h) >= pd else (pu, pd)
            out.append(row + [usual, days, p[8] if p else None, src])
    for p in players.values():  # houses or items Blizzard's snapshot doesn't have
        out.append(list(p[:9]) + [None] * (9 - len(p)) + ["p"])
    return out


NAMES = Path("state") / "item_names.json"


def fill_names(j, ids):
    """Names for page items Supabase has never seen (no player has scanned them), from Blizzard's item API.
    Saved between runs; at most 500 lookups a run. Vendor price stays empty: Blizzard's purchase price is
    set even on items no vendor sells, and the pages would treat it as a vendor price."""
    missing = [i for i in ids if i not in j["items"]]
    if not missing: return
    cache = {}
    try: cache = json.loads(NAMES.read_text())
    except Exception: pass
    todo = [i for i in missing if i not in cache][:500]
    if todo and os.environ.get("BLIZZARD_CLIENT_ID"):
        cid, sec = os.environ["BLIZZARD_CLIENT_ID"], os.environ["BLIZZARD_CLIENT_SECRET"]
        tok = json.load(urllib.request.urlopen(urllib.request.Request("https://oauth.battle.net/token", data=b"grant_type=client_credentials",
              headers={"Authorization": "Basic " + base64.b64encode(f"{cid}:{sec}".encode()).decode()}), timeout=30))["access_token"]
        got = 0
        for i in todo:
            name = None
            for ns in ("static-forever-us", "static-us"):
                try:
                    r = json.load(urllib.request.urlopen(urllib.request.Request(
                        f"https://us.api.blizzard.com/data/wow/item/{i}?namespace={ns}&locale=en_US",
                        headers={"Authorization": f"Bearer {tok}"}), timeout=20))
                    name = r.get("name")
                    if name: break
                except Exception:
                    pass
            cache[i] = name or ""; got += bool(name)
        print(f"  item names: looked up {len(todo)}, found {got}")
        NAMES.parent.mkdir(exist_ok=True); NAMES.write_text(json.dumps(cache))
    for i in missing:
        if cache.get(i): j["items"][i] = [cache[i], None]


THIN_SHARE = 0.4  # a house is "thin" below 40% of the best house of its kind in the same run


def coverage(j, houses):
    """Per house: prices in the 3-day window, hours since its freshest scan, players this week, and a state.

    "ok", "thin" (scanned, but well below the best house of its kind today) or "none" (no price in the
    window: nobody has scanned it for 3 days, or its scans held none of the page items). Neutral houses
    list far fewer items than faction houses (about 1,000 vs 1,650 page items when fully scanned,
    Dec 2026), so each kind is compared only with its own kind. This is coverage, not a failed refresh.
    """
    count = {h: 0 for h in houses}
    for p in j["prices"]:
        if p[0] in count: count[p[0]] += 1
    stats = {s["market_key"]: s for s in j.get("stats") or []}
    kind = lambda h: "neutral" if h.endswith(":Neutral") else "faction"
    best = {}
    for h, n in count.items(): best[kind(h)] = max(best.get(kind(h), 0), n)
    out = {}
    for h, n in count.items():
        st = stats.get(h) or {}
        fresh = st.get("freshest")
        out[h] = {"prices": n, "scan_h": round((j["now"] - fresh) / 3600, 1) if fresh else None,
                  "players_week": st.get("players_week", 0),
                  "state": "none" if n == 0 else ("thin" if n < THIN_SHARE * best[kind(h)] else "ok")}
    return out


def main():
    want = read(urllib.request.Request(f"{SITE}/api/market-ids", headers=UA), 30)
    markets = want.get("markets") or {"us-normal": want["houses"]}
    every = sorted({h for hs in markets.values() for h in hs})
    j = players(want["ids"], markets)
    print(f"  {len(want['ids'])} items asked, {len(j['items'])} named, {len(j['prices'])} prices ({len(every)} houses)")
    ids = {str(i) for i in want["ids"]}
    latest, hist, floor = blizzard(set(every), ids)
    print(f"  Blizzard: {len(latest)} of {len(every)} houses, {sum(len(v[1]) for v in latest.values())} prices, "
          f"history for {sum(len(v) for v in hist.values())} house-items, sales floors for {sum(len(v) for v in floor.values())}")
    cov = coverage(j, every)  # players' own coverage: what the Companion adds, tracked on its own
    j["prices"] = merge(j, latest, hist)
    try:
        fill_names(j, ids)
    except Exception as e:  # names are extra: an unnamed item still shows as "Item 123"
        print(f"  item names skipped: {type(e).__name__}")
    stats = {st["market_key"]: st for st in j.get("stats") or []}
    for h in every:
        st = stats.setdefault(h, {"market_key": h, "items": 0, "freshest": None, "players_week": 0, "players_today": 0})
        st["blizzard"] = latest[h][0] if h in latest else None
        st["items_all"] = sum(1 for p in j["prices"] if p[0] == h)
    j["stats"] = list(stats.values())
    for h in every:
        cov[h]["blizzard"] = sum(1 for p in j["prices"] if p[0] == h and p[-1] == "b")
        cov[h]["all"] = stats[h]["items_all"]
        cov[h]["blizzard_h"] = round((j["now"] - latest[h][0]) / 3600, 1) if h in latest else None
        if h not in latest: print(f"  {h}: no Blizzard snapshot")
    src = {}
    for p in j["prices"]: src[p[-1]] = src.get(p[-1], 0) + 1
    print(f"  merged: {len(j['prices'])} prices ({src.get('b', 0)} Blizzard snapshot, {src.get('p', 0)} players' newer scans)")
    now, kept, status = int(time.time()), 0, {}
    # KV writes (2026-12-17): the free plan allows 1,000 a day and this job used ~770 (10+ per run, 3 runs an
    # hour). A market copy whose numbers didn't change since the last run isn't written again; its "saved"
    # time stays the time its numbers last changed. Each copy's hash is kept in market:status.
    old_status = (None if DRY else kv_get("market:status")) or {}
    old_marks = old_status.get("markets") or {}
    wrote = 0
    for h, c in cov.items():
        if c["state"] != "ok": print(f"  {h}: {c['state']} coverage, {c['prices']} prices, last scan {c['scan_h']} h ago")
    for slug, houses in markets.items():
        hs = set(houses)
        part = {"now": j["now"], "items": j["items"],
                "stats": [s for s in j.get("stats") or [] if s.get("market_key") in hs],
                "prices": [p for p in j["prices"] if p[0] in hs],
                "floor": {h: floor[h] for h in houses if h in floor}}
        n = len(part["prices"])
        old = None if DRY else kv_get(f"market:{slug}")
        if shrank(n, old):
            # Nobody scanned any of its houses inside the 3-day window: that's coverage, not a broken
            # refresh, so keep the saved copy without failing the run (else a failure email every hour
            # until a player scans). Anything else that empties or halves a copy still fails it. (2026-12-15)
            aged = n == 0 and all(cov[h]["scan_h"] is None or cov[h]["scan_h"] >= 72 for h in houses)
            print(f"  {slug}: {n} prices, saved copy has {len(old['j']['prices'])}: not replaced"
                  + (" (no scans in 3 days: coverage, not a fault)" if aged else ""))
            status[slug] = {"saved": old["saved"], "prices": len(old["j"]["prices"]), "refused": n,
                            "houses": {h: cov[h] for h in houses}, **({"aged_out": True} if aged else {})}
            if aged: kept += 1
            continue
        digest = hashlib.sha1(json.dumps({k: v for k, v in part.items() if k != "now"}, separators=(",", ":"), sort_keys=True).encode()).hexdigest()[:16]  # "now" is the run time
        prev = old_marks.get(slug) or {}
        if prev.get("h") == digest and prev.get("saved") and old is not None:
            saved = prev["saved"]  # same numbers as the saved copy: nothing to write
            print(f"  {slug}: unchanged since {time.strftime('%H:%M', time.gmtime(saved))} UTC, not rewritten")
        else:
            kv_put(f"market:{slug}", {"saved": now, "j": part}); saved = now; wrote += 1
        kept += 1
        status[slug] = {"saved": saved, "prices": n, "h": digest, "houses": {h: cov[h] for h in houses},
                        **({"players_missing": True} if set(houses) & set(j.get("players_missing") or []) else {})}
        # "market" (the pre-Dec-14 US Normal key) is no longer written: the site only falls back to it when
        # market:us-normal is missing, and its old copy is past the pages' 12 h limit anyway (2026-12-17).
    # a few KB for /api/prices/status.json and the daily report: written when a copy changed, else at most
    # once every 55 minutes (coverage hours keep moving, and the report checks this time) (2026-12-17)
    if wrote or now - (old_status.get("t") or 0) >= 55 * 60:
        kv_put("market:status", {"t": now, "markets": status})
    else:
        print(f"  market:status: no copy changed, last written {(now - old_status['t']) // 60} min ago, not rewritten")
    if kept < len(markets):
        raise SystemExit(f"{len(markets) - kept} market(s) kept their older copy")


if __name__ == "__main__":
    main()
