"""Every half hour: read Blizzard's WoW Forever auction house snapshots (US and EU, every house), turn
them into per-item numbers, and save them to Cloudflare KV for the website and the GoldCraft Companion.

Per item and house:  [price now, depth price, quantity listed, listings, sold since the last snapshot,
hours between the two snapshots, certainly sold], with price now and depth worked out exactly as GoldCraftForever does
(Market/Prices.lua): bait listings far below the rest don't set the price.
  sold = listings that vanished between two snapshots (not ones that were about to expire) plus
  commodity quantities that went down. Cancels count too, so it's an estimate, like every site's.
  certainly sold (2026-12-14) = only the commodity quantities that went down while the listing stayed:
  a cancel removes a whole listing, so a partly bought stack can only have been bought from. A floor:
  it never counts cancels or expiries, and misses every listing bought out whole.

KV keys (namespace goldcraft-prices, read by spawnframe.dev's functions):
  latest:{region}          every house's latest numbers, the house map and when each snapshot was seen
  day:{region}:{day}       one finished UTC day: per house and item [median lowest price, median
                           quantity, sold that day, hours covered, certainly sold that day]. day = days since 1970, as the addon counts.
State between runs (previous listings, the day so far) lives in the Actions cache, in state/.
Logs print counts only. Needs BLIZZARD_CLIENT_ID, BLIZZARD_CLIENT_SECRET, CF_KV_TOKEN.
"""
import base64, gzip, hashlib, json, os, statistics, sys, time, urllib.error, urllib.parse, urllib.request
from pathlib import Path

ACCOUNT = "1822f2ccf61fba711a3c5916f8c4ef75"
KV_NS = "7d748596b2fb44d88b59a046445c28fc"
REGIONS = [r for r in os.environ.get("REGIONS", "us,eu").split(",") if r]
DRY = os.environ.get("DRY_RUN") == "1"
STATE = Path("state"); STATE.mkdir(exist_ok=True)
HOUSES = json.loads(Path("config/houses.json").read_text())
EXPIRING = {"SHORT"}  # gone from SHORT may simply have expired: not counted as sold

def token():
    cid, sec = os.environ["BLIZZARD_CLIENT_ID"], os.environ["BLIZZARD_CLIENT_SECRET"]
    req = urllib.request.Request("https://oauth.battle.net/token", data=b"grant_type=client_credentials",
                                 headers={"Authorization": "Basic " + base64.b64encode(f"{cid}:{sec}".encode()).decode()})
    return json.load(urllib.request.urlopen(req, timeout=30))["access_token"]

TOK = token()

def get(region, path, tries=3):
    url = f"https://{region}.api.blizzard.com{path}?" + urllib.parse.urlencode({"namespace": f"dynamic-forever-{region}", "locale": "en_US"})
    for i in range(tries):
        try:
            r = urllib.request.urlopen(urllib.request.Request(url, headers={"Authorization": f"Bearer {TOK}"}), timeout=180)
            return json.loads(r.read())
        except urllib.error.HTTPError as e:
            if e.code == 404: return None
            if i == tries - 1: raise
        except Exception:
            if i == tries - 1: raise
        time.sleep(5 * (i + 1))

def kv_put(key, obj):
    body = json.dumps(obj, separators=(",", ":")).encode()
    if DRY:
        print(f"  (dry run) would write {key}: {len(body)/1e6:.2f} MB"); return
    req = urllib.request.Request(f"https://api.cloudflare.com/client/v4/accounts/{ACCOUNT}/storage/kv/namespaces/{KV_NS}/values/{urllib.parse.quote(key, safe='')}",
                                 data=body, method="PUT", headers={"Authorization": f"Bearer {os.environ['CF_KV_TOKEN']}", "Content-Type": "application/json"})
    r = json.load(urllib.request.urlopen(req, timeout=120))
    if not r.get("success"): raise RuntimeError(f"KV write {key} failed: {r.get('errors')}")
    print(f"  wrote {key}: {len(body)/1e6:.2f} MB")

# Ready-made answers for spawnframe.dev/api/prices (2026-12-29): the site sends these as they are instead of
# unpacking latest:{region} (2.1 MB) and building the answer, which ran over Cloudflare's per-request limit
# on Dec 28. Same shape as functions/api/prices/[[path]].js builds. A ruleset's answer is only written when
# one of its houses has a new snapshot, to stay well under KV's 1,000 free writes a day.
RULESETS = ["Normal", "PvP", "RP", "RPPvP"]

def ruleset_answer(region, latest, hmap, rs):
    houses = {}
    for hid, h in latest["houses"].items():
        m = (hmap.get(hid) or {}).get("market") or ""
        r, _, side = m.partition(":")
        if r == rs:
            houses[side.split(":")[0]] = {"id": int(hid), "verified": bool(hmap[hid].get("verified")), "t": h["t"], "items": h["items"]}
    return {"v": 1, "region": region, "ruleset": rs, "t": latest["t"], "houses": houses}

def day_answer(region, day, hmap, out, rs=None):
    houses = {}
    for hid, items in out.items():
        m = (hmap.get(hid) or {}).get("market") or f"house:{hid}"
        if rs and not m.startswith(rs + ":"): continue
        houses[m] = {"id": int(hid), "items": items}
    return {"v": 1, "region": region, "day": day, "houses": houses}

def load_state(region):
    f = STATE / f"{region}.json.gz"
    if f.exists():
        try: return json.loads(gzip.decompress(f.read_bytes()))
        except Exception as e: print("  state unreadable, starting fresh:", e)
    return {"seen": {}, "listings": {}, "day": None, "acc": {}, "latest": None}

def save_state(region, st):
    (STATE / f"{region}.json.gz").write_bytes(gzip.compress(json.dumps(st, separators=(",", ":")).encode(), 6))

def read_house(region, rid, hid):
    """Every listing in a house: {auction id: [item, quantity, unit price, time left code]}"""
    d = get(region, f"/data/wow/ruleset/{rid}/auctions/{hid}") or {}
    rows = {}
    for a in d.get("auctions") or []:
        q = a.get("quantity") or 1
        bo = a.get("buyout") or 0
        if not bo: continue  # bid only: no price to compare
        rows[str(a["id"])] = [a["item"]["id"], q, bo / q, a.get("time_left", "")]
    if isinstance(d.get("commodities"), dict):
        for a in (get(region, f"/data/wow/ruleset/{rid}/auctions/{hid}/commodities") or {}).get("auctions") or []:
            if a.get("unit_price"):
                rows["c" + str(a["id"])] = [a["item"]["id"], a.get("quantity") or 1, a["unit_price"], a.get("time_left", "")]
    return rows

def stats(ls):
    """GoldCraftForever's own price maths (Market/Prices.lua ComputeStats), so the numbers mean the same.
    ls: [(unit price, quantity)], cheapest first. Returns price now (the cheapest price real volume
    stands behind: units dumped far below the cheapest 5% are stepped over), depth (average of the
    cheapest 20% of units, at least 5 and at most 1000), total quantity, the true cheapest."""
    total = sum(q for _, q in ls)
    target = min(total, 1000, max(int(total * 0.20), 5))
    rem, sm, used = target, 0, 0
    for p, q in ls:
        if rem <= 0: break
        take = min(rem, q); sm += take * p; used += take; rem -= take
    depth = int(sm / used + 0.5) if used else ls[0][0]
    cheapest = ls[0][0]
    want, seen, mark = max(1, int(total * 0.05)), 0, cheapest
    for p, q in ls:
        seen += q
        if seen >= want: mark = p; break
    market = cheapest
    if cheapest < mark * 0.70:
        for p, q in ls:
            if p >= mark * 0.70: market = p; break
    return int(market + 0.5), depth, total, int(cheapest + 0.5)

def summarise(rows):
    per = {}
    for item, q, p, _ in rows.values():
        per.setdefault(item, []).append((p, q))
    out = {}
    for item, ls in per.items():
        ls.sort()
        market, depth, total, cheapest = stats(ls)
        out[item] = [market, depth, total, len(ls)]
    return out

def sold_between(prev, now):
    """(sold estimate, certainly sold) per item between two snapshots."""
    sold, certain = {}, {}
    for aid, (item, q, tl) in prev.items():
        cur = now.get(aid)
        if cur is None:
            if tl not in EXPIRING: sold[item] = sold.get(item, 0) + q
        elif cur[1] < q:  # a commodity listing partly bought: only a buyer can do that
            sold[item] = sold.get(item, 0) + (q - cur[1])
            certain[item] = certain.get(item, 0) + (q - cur[1])
    return sold, certain

def run_region(region):
    print(f"== {region}")
    st = load_state(region)
    rulesets = (get(region, "/data/wow/ruleset/index") or {}).get("rulesets") or []
    if not rulesets: print("  no rulesets"); return
    rid = rulesets[0]["id"]
    index = (get(region, f"/data/wow/ruleset/{rid}/auctions/") or {}).get("auctions") or []
    hmap = HOUSES.get(region, {})
    now = int(time.time())
    today = now // 86400
    changed = 0
    changed_hids = set()
    latest = st.get("latest") or {"houses": {}}
    # a new UTC day: write yesterday's summary first
    if st.get("day") is not None and st["day"] != today and st.get("acc"):
        day = st["day"]
        out = {}
        for hid, items in st["acc"].items():
            out[hid] = {i: [round(statistics.median(v["p"])), round(statistics.median(v["q"])), v["s"], round(v["h"], 2), v.get("c", 0)]
                        for i, v in items.items() if v["p"]}
        kv_put(f"day:{region}:{day}", {"v": 1, "region": region, "day": day, "map": hmap, "houses": out})
        kv_put(f"api:{region}:day:{day}", day_answer(region, day, hmap, out))
        for rs in RULESETS: kv_put(f"api:{region}:day:{day}:{rs}", day_answer(region, day, hmap, out, rs))
        st["acc"] = {}
    st["day"] = today
    for h in index:
        hid = str(h["id"])
        rows = read_house(region, rid, hid)
        if not rows: continue
        digest = hashlib.md5(json.dumps(sorted(rows)[:5000]).encode()).hexdigest()
        if st["seen"].get(hid, {}).get("digest") == digest:
            continue  # same snapshot as last time
        prev = st["listings"].get(hid)
        hours = (now - st["seen"][hid]["t"]) / 3600 if hid in st["seen"] else 0
        sold, certain = sold_between(prev, rows) if prev and 0 < hours <= 3 else ({}, {})
        summ = summarise(rows)
        items = {}
        acc = st["acc"].setdefault(hid, {})
        for item, (mn, depth, qty, n) in summ.items():
            s = sold.get(item, 0)
            items[str(item)] = [mn, depth, qty, n, s, round(hours, 2) if sold else 0, certain.get(item, 0)]
            a = acc.setdefault(str(item), {"p": [], "q": [], "s": 0, "h": 0, "c": 0})
            a["p"].append(mn); a["q"].append(qty)
        if sold:
            for item in summ: acc[str(item)]["h"] += hours
            for item, s in sold.items():
                a = acc.setdefault(str(item), {"p": [], "q": [], "s": 0, "h": hours, "c": 0})
                a["s"] += s
                a["c"] = a.get("c", 0) + certain.get(item, 0)
        latest["houses"][hid] = {"name": h.get("name"), "t": now, "items": items}
        st["listings"][hid] = {aid: [v[0], v[1], v[3]] for aid, v in rows.items()}
        st["seen"][hid] = {"t": now, "digest": digest}
        changed += 1
        changed_hids.add(hid)
        print(f"  house {hid} ({h.get('name')}): {len(rows)} listings, {len(summ)} items, sold over {hours:.1f} h: {sum(sold.values())} units")
    if changed:
        latest.update({"v": 1, "region": region, "t": now, "map": hmap})
        kv_put(f"latest:{region}", latest)
        for rs in RULESETS:
            if any(((hmap.get(hid) or {}).get("market") or "").startswith(rs + ":") for hid in changed_hids):
                kv_put(f"api:{region}:{rs}", ruleset_answer(region, latest, hmap, rs))
    else:
        print("  no new snapshots")
    st["latest"] = latest
    save_state(region, st)

failed = []
for r in REGIONS:
    try: run_region(r)
    except Exception as e:
        print(f"  {r} failed: {type(e).__name__}: {e}"); failed.append(r)
if failed and len(failed) == len(REGIONS): sys.exit(1)
