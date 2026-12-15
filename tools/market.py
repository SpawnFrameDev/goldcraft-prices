"""Every hour: save the numbers for spawnframe.dev's public market pages to Cloudflare KV (2026-12-09).

The pages used to ask Supabase's public_market() themselves. Public calls get 3 seconds, and on a cold
database the call takes longer, which was nearly every time a page asked (once every few hours), so the
pages kept showing their saved copy. This job asks instead: the first try warms the database, a retry
answers in about a second. The page works out the same numbers from the saved copy as before.

Reads the item list from spawnframe.dev/api/market-ids (built from the same recipes as the pages), asks for
only the houses the pages show, and writes one KV key per game market, "market:us-normal" etc. =
{"saved": unix time, "j": that market's public_market() numbers}. "market" (US Normal) is still written for
older copies of the site. Uses only the public key, the same one the website uses. Logs print counts only.

Safety (2026-12-14): a market's saved copy is the pages' last good copy too, so a new copy that lost more
than half its prices (or all of them) is not written; the old one stays and the run says so.
"""
import gzip, json, os, time, urllib.error, urllib.parse, urllib.request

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
            if j and j.get("prices"):
                print(f"  public_market answered in {time.time() - t:.1f} s (try {i + 1})")
                return j
            print(f"  public_market came back empty (try {i + 1})")
        except urllib.error.HTTPError as e:
            print(f"  public_market HTTP {e.code} after {time.time() - t:.1f} s (try {i + 1})")
        except Exception as e:
            print(f"  public_market {type(e).__name__} (try {i + 1})")
        time.sleep(5 * (i + 1))
    raise RuntimeError("public_market didn't answer")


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


def floors(wanted):
    """At least this many sold a day, per market key and item, from Blizzard's hourly snapshots.

    Counts only stacks that were partly bought while still listed (tools/fetch.py, "certainly sold"):
    a cancel removes a whole listing, so this can't include cancels or expiries. It misses every listing
    bought out whole, so it's a floor, never an estimate of the total. Days from before fetch.py counted
    it (rows of 4) are skipped, not read as zero. House ids come from config/houses.json.
    """
    from pathlib import Path
    houses = json.loads((Path(__file__).resolve().parent.parent / "config" / "houses.json").read_text())
    today = int(time.time()) // 86400
    acc = {}
    for region in ("us", "eu"):
        hmap = houses.get(region, {})
        for day in range(today - FLOOR_DAYS, today):
            d = kv_get(f"day:{region}:{day}")
            if not d: continue
            for hid, items in (d.get("houses") or {}).items():
                m = (hmap.get(hid) or {}).get("market")
                mk = f"{region.upper()}:{m}" if m else None
                if mk not in wanted: continue
                for item, v in items.items():
                    if len(v) < 5 or not v[3] or v[3] <= 0: continue
                    a = acc.setdefault(mk, {}).setdefault(item, [0, 0.0])
                    a[0] += v[4]; a[1] += v[3]
    out = {}
    for mk, items in acc.items():
        f = {i: round(c * 24 / h, 1) for i, (c, h) in items.items() if c > 0 and h >= FLOOR_MIN_HOURS}
        if f: out[mk] = f
    return out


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
    j = public_market(want["ids"], every)
    print(f"  {len(want['ids'])} items asked, {len(j['items'])} named, {len(j['prices'])} prices ({len(every)} houses)")
    try:
        floor = {} if DRY else floors(set(every))
        print(f"  sales floors: {sum(len(v) for v in floor.values())} items across {len(floor)} houses")
    except Exception as e:  # the floor is extra: never let it stop the page numbers
        print(f"  sales floors skipped: {type(e).__name__}: {e}"); floor = {}
    now, kept, status = int(time.time()), 0, {}
    cov = coverage(j, every)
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
        kv_put(f"market:{slug}", {"saved": now, "j": part}); kept += 1
        status[slug] = {"saved": now, "prices": n, "houses": {h: cov[h] for h in houses}}
        if slug == "us-normal":
            kv_put("market", {"saved": now, "j": part})
    # a few hundred bytes for /api/prices/status.json and the daily report
    kv_put("market:status", {"t": now, "markets": status})
    if kept < len(markets):
        raise SystemExit(f"{len(markets) - kept} market(s) kept their older copy")


if __name__ == "__main__":
    main()
