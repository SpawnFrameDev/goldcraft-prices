// spawnframe-price-starter (Cloudflare Worker, free plan): starts the "Prices" workflow at :07 and :37 every
// hour. GitHub's own schedule fires late (often only every ~2 h), so pages showed prices hours old.
// The workflow's GitHub schedule stays as a backup; its concurrency group keeps runs from overlapping.
// Secret GH_DISPATCH_TOKEN: a fine-grained GitHub token for SpawnFrameDev/goldcraft-prices only, with
// "Actions: Read and write". Entered by Zack in the Cloudflare dashboard; never stored anywhere else.
// Deployed 2026-12-15 with cron "7,37 * * * *" (Cloudflare cron is UTC). Source kept here.
export default {
  async scheduled(event, env, ctx) {
    ctx.waitUntil(start(env));
  },
  async fetch() {
    return new Response("Not found", { status: 404 });
  },
};

async function start(env) {
  if (!env.GH_DISPATCH_TOKEN) { console.log("no GH_DISPATCH_TOKEN yet: nothing started"); return; }
  const r = await fetch("https://api.github.com/repos/SpawnFrameDev/goldcraft-prices/actions/workflows/prices.yml/dispatches", {
    method: "POST",
    headers: {
      Authorization: `Bearer ${env.GH_DISPATCH_TOKEN}`,
      Accept: "application/vnd.github+json",
      "X-GitHub-Api-Version": "2022-11-28",
      "User-Agent": "spawnframe-price-starter",
    },
    body: JSON.stringify({ ref: "main" }),
  });
  console.log("dispatch", r.status, r.status === 204 ? "" : await r.text());
}
