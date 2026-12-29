# SpawnFrame Shorts: automatic production

**Stopped Dec 28, 2026 (Zack): the daily silent videos and their schedule are gone.** SpawnFrame now posts animated, narrated
videos made separately. This code is kept for reference; `.github/workflows/video.yml` is in the git history (173820f) if it's
ever needed. Price collection (`prices.yml`) is separate and unaffected.

Ready-to-post vertical videos from WoW Forever market data, made by `.github/workflows/video.yml` about 80 minutes
before each publishing window (9 AM, 1 PM, 7 PM ET). Zack reviews each one on spawnframe.dev/hq/videos and posts
it himself; nothing here publishes anything. Runs in this public repo so GitHub Actions time is free.

- `candidates.py` ranks today's stories (COO Content Opportunity Score; thresholds in `THRESH`).
- `produce.py` picks the slot's story, builds it with `story_three_houses.py` (the website's maths), checks every
  figure against a second calculation, checks the layout against the platform safe area, renders with
  `render.py`, writes the titles/description/caption, and stores the result in Cloudflare KV.
- `templates/three-houses.html` is the layout (SpawnFrame colours, wordmark, 34 s).

Music: "Game Setting Fantasy" by Armónicamente (Pixabay, track 142092,
pixabay.com/users/armónicamente-32752748), under Pixabay's Content License. The licence doesn't allow sharing the
track on its own, so it isn't in this repo: the workflow reads it from KV (`asset:music`).
Fonts: Space Grotesk, Plus Jakarta Sans, JetBrains Mono (SIL Open Font License).
