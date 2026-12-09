"""Every hour: save the numbers for spawnframe.dev's public market pages to Cloudflare KV (2026-12-09).

The pages used to ask Supabase's public_market() themselves. Public calls get 3 seconds, and on a cold
database the call takes longer, which was nearly every time a page asked (once every few hours), so the
pages kept showing their saved copy. This job asks instead: the first try warms the database, a retry
answers in about a second. The page works out the same numbers from the saved copy as before.

Reads the item list from spawnframe.dev/api/market-ids (built from the same recipes as the pages), keeps
only the houses the pages show, and writes KV key "market" = {"saved": unix time, "j": public_market()}.
Uses only the public key, the same one the website uses. Logs print counts only.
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


def public_market(ids, tries=4):
    body = json.dumps({"ids": ids}).encode()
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


def main():
    want = read(urllib.request.Request(f"{SITE}/api/market-ids", headers=UA), 30)
    houses = set(want["houses"])
    j = public_market(want["ids"])
    before = len(j["prices"])
    j["prices"] = [p for p in j["prices"] if p[0] in houses]
    print(f"  {len(want['ids'])} items asked, {len(j['items'])} named, {len(j['prices'])} of {before} prices kept ({len(houses)} houses)")
    kv_put("market", {"saved": int(time.time()), "j": j})


if __name__ == "__main__":
    main()
