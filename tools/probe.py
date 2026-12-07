"""One-off check of Blizzard's WoW Forever auction house API: which rulesets and houses exist, how big each
snapshot is, when it last changed, and a few sample prices to match houses to the ones GoldCraftForever uses.
Prints counts and a handful of prices only. Needs BLIZZARD_CLIENT_ID and BLIZZARD_CLIENT_SECRET."""
import base64, json, os, sys, time, urllib.request, urllib.parse, urllib.error

REGION = os.environ.get("REGION", "us")
NS = f"dynamic-forever-{REGION}"
API = f"https://{REGION}.api.blizzard.com"
SAMPLES = {2589: "Linen Cloth", 2447: "Peacebloom", 765: "Silverleaf", 2449: "Earthroot", 2770: "Copper Ore", 4306: "Silk Cloth"}

def token():
    cid, sec = os.environ["BLIZZARD_CLIENT_ID"], os.environ["BLIZZARD_CLIENT_SECRET"]
    req = urllib.request.Request("https://oauth.battle.net/token", data=b"grant_type=client_credentials",
                                 headers={"Authorization": "Basic " + base64.b64encode(f"{cid}:{sec}".encode()).decode()})
    return json.load(urllib.request.urlopen(req, timeout=30))["access_token"]

TOK = token()
def get(path, ns=NS):
    url = f"{API}{path}{'&' if '?' in path else '?'}" + urllib.parse.urlencode({"namespace": ns, "locale": "en_US"})
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {TOK}", "Accept-Encoding": "identity"})
    t = time.time()
    try:
        r = urllib.request.urlopen(req, timeout=120)
        body = r.read()
        return r.status, dict(r.headers), body, time.time() - t
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), e.read(), time.time() - t

out = []
def say(*a):
    s = " ".join(str(x) for x in a); print(s); out.append(s)

st, h, b, _ = get("/data/wow/ruleset/index")
say(f"## Region {REGION}, namespace {NS}\n\nruleset index: {st}")
if st != 200:
    say(b[:300].decode(errors="replace")); sys.exit(0)
rulesets = json.loads(b).get("rulesets") or json.loads(b).get("ruleset") or []
say("```\n" + json.dumps(json.loads(b), indent=1)[:1500] + "\n```")
houses = {}; FULL = {}
for rs in rulesets:
    rid = rs.get("id")
    st, h, b, _ = get(f"/data/wow/ruleset/{rid}")
    info = json.loads(b) if st == 200 else {}
    st2, h2, b2, _ = get(f"/data/wow/ruleset/{rid}/auctions/")
    idx = json.loads(b2).get("auctions", []) if st2 == 200 else []
    say(f"\n### Ruleset {rid}: {info.get('name')} (status {info.get('status', {}).get('type') if isinstance(info.get('status'), dict) else info.get('status')}) · auction index {st2}, {len(idx)} houses")
    for a in idx:
        say(f"- house {a.get('id')}: {a.get('name')} (key {a.get('key', {}).get('href', '')[-60:] if isinstance(a.get('key'), dict) else a.get('key')})")
        houses.setdefault(a.get("id"), (rid, a.get("name")))

say("\n### Each house (fetched once, through the first ruleset that lists it)\n")
say("| house | name | status | MB | auctions | commodities | Last-Modified | secs | " + " | ".join(SAMPLES.values()) + " |")
say("|---|---|---|---|---|---|---|---|" + "---|" * len(SAMPLES))
for hid, (rid, name) in sorted(houses.items()):
    st, h, b, secs = get(f"/data/wow/ruleset/{rid}/auctions/{hid}")
    n = c = 0; low = {}; qty = {}; full = {}
    if st == 200:
        d = json.loads(b)
        auc = d.get("auctions") or []
        n = len(auc)
        for a in auc:
            iid = (a.get("item") or {}).get("id"); q = a.get("quantity") or 1
            p = a.get("unit_price") or ((a.get("buyout") or 0) / q if a.get("buyout") else 0)
            if iid in SAMPLES: qty[iid] = qty.get(iid, 0) + q
            if iid and p:
                f = full.setdefault(iid, [p, 0]); f[0] = min(f[0], p); f[1] += q
            if iid in SAMPLES and p and (iid not in low or p < low[iid]): low[iid] = p
        if isinstance(d.get("commodities"), dict):
            st3, h3, b3, s3 = get(f"/data/wow/ruleset/{rid}/auctions/{hid}/commodities")
            if st3 == 200:
                cm = json.loads(b3).get("auctions") or []
                c = len(cm)
                for a in cm:
                    iid = (a.get("item") or {}).get("id"); p = a.get("unit_price") or 0
                    if iid in SAMPLES: qty[iid] = qty.get(iid, 0) + (a.get("quantity") or 0)
                    if iid and p:
                        f = full.setdefault(iid, [p, 0]); f[0] = min(f[0], p); f[1] += (a.get("quantity") or 0)
                    if iid in SAMPLES and p and (iid not in low or p < low[iid]): low[iid] = p
                b = b + b3; secs += s3
        if n and not low and hid == sorted(houses)[0]:
            say("sample auction: " + json.dumps(auc[0])[:400])
    fmt = lambda c: f"{c/10000:.2f}g" if c >= 10000 else f"{c/100:.0f}s{int(c)%100:02d}" if c >= 100 else f"{int(c)}c"
    say(f"| {hid} | {name} | {st} | {len(b)/1e6:.2f} | {n} | {c} | {h.get('Last-Modified', '')} | {secs:.1f} | " + " | ".join((fmt(low[i]) + f" ×{qty.get(i, 0)}") if i in low else "—" for i in SAMPLES) + " |")
    FULL[hid] = full
    import hashlib; say(f"  digest {hid}: {hashlib.md5(b).hexdigest()[:10]} date={h.get('Date', '')} age={h.get('Age', '')} cache={h.get('Cache-Control', '')}")

# does the same house id give the same data through another ruleset?
if len(rulesets) > 1 and houses:
    hid = sorted(houses)[0]
    sizes = []
    for rs in rulesets[:4]:
        st, h, b, _ = get(f"/data/wow/ruleset/{rs['id']}/auctions/{hid}")
        sizes.append(f"ruleset {rs['id']}: {st}, {len(b)} bytes, {h.get('Last-Modified', '')}")
    say(f"\n### House {hid} through each ruleset\n" + "\n".join("- " + s for s in sizes))

if os.environ.get("GITHUB_STEP_SUMMARY"):
    open(os.environ["GITHUB_STEP_SUMMARY"], "a").write("\n".join(out) + "\n")

os.makedirs("out", exist_ok=True)
json.dump({str(k): v for k, v in FULL.items()}, open("out/houses.json", "w"))
