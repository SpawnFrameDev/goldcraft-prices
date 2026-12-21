"""Item icons for the mystery format, from Blizzard's own Game Data API (item media), never from fan sites.

Blizzard content in videos is used under the Blizzard Video Policy (non-commercial videos; YouTube's partner
programme is allowed). Icons are not committed to this public repo or redistributed on their own: each one is
fetched with the prices job's Blizzard API client, cached privately in Cloudflare KV ("asset:icon:<item id>",
30 days), and embedded only in the rendered video.
"""
import base64, json, os, urllib.parse, urllib.request

KV = ("https://api.cloudflare.com/client/v4/accounts/1822f2ccf61fba711a3c5916f8c4ef75/storage/kv/namespaces/"
      "7d748596b2fb44d88b59a046445c28fc/values/")
TTL = 30 * 86400
_tok = {}


def _kv(method, key, data=None, ttl=None):
    url = KV + urllib.parse.quote(key, safe="") + (f"?expiration_ttl={ttl}" if ttl else "")
    req = urllib.request.Request(url, data=data, method=method,
                                 headers={"Authorization": f"Bearer {os.environ['CF_KV_TOKEN']}", "Content-Type": "application/octet-stream"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.read()
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise


def _blizzard_token():
    if "t" not in _tok:
        cid, sec = os.environ.get("BLIZZARD_CLIENT_ID"), os.environ.get("BLIZZARD_CLIENT_SECRET")
        if not cid or not sec:
            return None
        auth = base64.b64encode(f"{cid}:{sec}".encode()).decode()
        req = urllib.request.Request("https://oauth.battle.net/token", data=b"grant_type=client_credentials",
                                     headers={"Authorization": f"Basic {auth}"})
        _tok["t"] = json.load(urllib.request.urlopen(req, timeout=30))["access_token"]
    return _tok["t"]


def icon(item_id):
    """The item's icon as a data: URI, or None if Blizzard has none for it (the video then shows the name only)."""
    key = f"asset:icon:{item_id}"
    data = _kv("GET", key)
    if not data:
        tok = _blizzard_token()
        if not tok:
            return None
        url = None
        for ns in ("static-forever-us", "static-us"):
            try:
                req = urllib.request.Request(f"https://us.api.blizzard.com/data/wow/media/item/{item_id}?namespace={ns}&locale=en_US",
                                             headers={"Authorization": f"Bearer {tok}"})
                assets = json.load(urllib.request.urlopen(req, timeout=30)).get("assets", [])
                url = next((a["value"] for a in assets if a.get("key") == "icon"), None)
                if url:
                    break
            except urllib.error.HTTPError:
                continue
        if not url:
            return None
        data = urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "spawnframe-video"}), timeout=30).read()
        _kv("PUT", key, data, ttl=TTL)
    kind = "png" if data[:4] == b"\x89PNG" else "jpeg"
    return f"data:image/{kind};base64," + base64.b64encode(data).decode()
