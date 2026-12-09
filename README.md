# goldcraft-prices

Hourly WoW Forever auction house prices for [GoldCraftForever](https://spawnframe.dev/goldcraft/), its free
[GoldCraft Companion](https://spawnframe.dev/goldcraft/companion/) and the free
[market pages](https://spawnframe.dev/goldcraft/market/), from Blizzard's Game Data API.

The job reads Blizzard's hourly auction house snapshot and turns it into the same per-item numbers players
already share (lowest price, listed quantity, usual price, sales a day). Prices are shown to players for free;
this repository does not publish or redistribute the raw data. The Battle.net client secret lives only in
this repository's Actions secrets.

Each run also saves the market pages' numbers (`tools/market.py`): it asks the Companion's shared
`public_market()` for the items listed at spawnframe.dev/api/market-ids, keeps the US houses the pages show,
and writes KV key `market`, so a page view never waits on the database.

By SpawnFrame. Not affiliated with Blizzard Entertainment.

## Studio standards
This product follows the SpawnFrame studio standards (brand, design, engineering, product and release lifecycle). There is one copy, kept by SpawnFrame (`claude/design-standard.md` in the SpawnFrame project), so this repository links to it instead of keeping its own.
