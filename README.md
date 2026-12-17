# PokéProj

Pokémon card price tracker (eBay UK), sealed EV ranking and an AI eBay listing assistant.

## Where prices come from (eBay only, free)
1. **Real sold prices (Marketplace Insights)**: used automatically once eBay approves your keyset for this
   restricted API (Settings → "Test Marketplace Insights access"). Source `insights`.
2. **Sold prices, inferred**: the app follows cards (watched, drafted, viewed, and every rare+ the Deal finder
   sees) and tracks their UK listings, fixed price and auctions. When a followed listing vanishes or an auction
   ends, it asks eBay (Browse `getItem`): auction with bids → sold at the final bid; fixed price ended/out of stock
   with ≥1 sold → sold at list price (flagged when Best Offer was on, since the accepted offer is hidden); ended
   with stock left → seller ended it (ignored). Source `ebay`.
3. **Your own orders**: exact prices of cards you sold through this app. Source `own`.
4. **Today's UK asks, low quartile**: the cheaper end of current UK listings (the asks that actually sell), after
   removing accessories/fakes/foreign copies (stickers, binder inserts, metal cards, keyrings, Spanish…), listings
   with another set's number (`215/163` for `215/203`) and anything under 40 % of the median.

**List cards** market = what the card sells for, item price **without postage** (how pokepulse quotes it), as a
blend of eBay **sales** and today's **listings**, sales weighted more (`prices.blend`, design reviewed with Fable):
each sale weighs ½ every 45 days (14 when the market moved >20 % in a month), a Best-Offer sale 90 % at half weight;
listings count as their median × the sold ÷ asking ratio learned daily per price band (2026-11-19: 0.64 under £10,
0.75 £10–25, 0.70 £25–60, 0.75 £60+), weighing at most 1.5 sales. Odd sales outside a spread-based band
(1.6–2.5× the median) and listings outside 0.5–3× theirs are left out; fakes, lots (`x10`), other languages, graded
copies and **titles naming another card's number** (`Blastoise 017/078` is not Base Set 2/102, `MEP 131` is not
131/131) never count, and your own listings never feed your price. Backtest on the latest sale of 81 cards: median
error 14.5 % (old method 18.5 %); one sale differs from the next by a median 20 %, so that's about the limit.
A draft says *Check the price* only when the data is thin on a £10+ card, sales and listings disagree, many sales
looked odd, or a £60+ card has under 2 sales in 60 days. With no stored data (e.g. Chinese cards) a live eBay search
is used. The strategy applies to that figure, so 5 % under = market × 0.95. Each draft has an *Open on pokepulse* link
and a *Market £* box: type your own figure and the strategy applies to that instead (0 = back to eBay). Elsewhere,
market value = manual override → sold median (≥3 sales in 90 days: the 30-day median when there are 3+ that
recent, else the latest 10; Best-Offer sales dropped once 3 clean sales exist) → asks low quartile (≥3 listings) →
"thin" (1–2 sales/listings, shown but never used for deals) → none. **Cardmarket is never used for prices**: it's
shown on the card view as an EU reference, and only fills in sealed-EV hit cards that have no eBay data yet
(labelled). Played (LP) prices use a multiplier learned from cards with both raw and played sales once 10 cards
qualify (Settings until then). Every value says its basis, e.g. `sold ×7 (30 d, ebay)` or `asks ×22 (low quartile)`.

**Keep it running daily** (Windows Task Scheduler; the registered task runs at 08:00, on mains or battery, and only while you're logged on):
```
schtasks /create /sc daily /st 08:00 /tn PokeProjRefresh /tr "D:\pokeproj\.venv\Scripts\python.exe D:\pokeproj\refresh_daily.py"
```
Each morning, step by step (one failing doesn't stop the rest; problems pop up as a Windows notification and in the
app's sidebar, which also warns when no run happened for 26 hours):
1. **Sales, refunds and returns**: every order changed in the last 90 days is re-read, so a refund, return or
   cancellation after a sale is caught. Sold figure = what eBay pays you, less posting (91p for a 2nd Class letter;
   tracked, next day and international: what the buyer paid for postage) and 15p packing, both once per order and
   shared by its cards by price (Settings). Part refund: the sold figure drops by it. Card gone (not received, refunded
   without a return, cancelled after posting): sold figure 0. Card back (order cancelled before posting, or
   returned): the sale is taken off. A note says what happened (spreadsheet column F, List cards → Sold).
2. **Relist cancelled orders**: a card whose order is cancelled before you post it goes back on eBay (same listing,
   same price). Returned cards wait for you on the *Needs you* page (check the card first).
3. **Postage and Best Offer check**: £20+ listings on the tracked postage policy, cards under £5 on the free-postage
   policy ("Cards under 5 - free postage", Settings → cheap-card policy), the rest on the letter policy (£1.55, extra
   cards in the same order post free); Best Offer answers every offer (accept from X % of the price, decline under it,
   never under your floor).
   **Cheapest under £5** (`listing.cheapest_rule`, also applied when you list a card): every card under £5 is priced
   1p under the cheapest other copy on eBay UK (postage included), never under your profit floor (cost + 5 %, which
   doesn't count the postage you now pay) and never lowered when the app knows neither cost nor market. When the
   cheaper copies go, it rises back up to market (under £5). One eBay search per card each morning.
4. **Weekly steps** (`listing.PLANS`): cards listed from 15 Dec 2026 start at 100 % of market (Settings); unsold a
   week → set to that day's market; then −5 %, −5 %; then watchers offered 5 % off every week. Cards listed before
   keep −5 %, −5 %, offer 5 %, then 10 % weekly. Neither looks at the profit floor.
5. Thank-you messages, **positive feedback for buyers** (paid, nothing refunded or open), **buyer questions**
   (also every 15 minutes while the app runs; the app never answers), **listing views** (seen in search, opened,
   watchers: List cards → Live; one row per live listing per morning is kept in `traffic_daily`), **shop
   statistics** (a selling pattern that is new since yesterday pops up as a notification), **search positions**
   (`core/rank.py`: each live card searched the way a buyer types it, Best Match order, one free Browse call per
   card; your listing's place is kept in `rank_daily`), labels, spreadsheet,
   learning from posts.

Listing views and exact fees (eBay's payout records, incl. fee credits and return-label charges) need the
`sell.analytics.readonly` and `sell.finances` permissions: run `.venv\Scripts\python get_ebay_token.py` once and
approve. Until then the app uses the order totals and shows watchers only.

**Photos from your iPhone become drafts by themselves** (iCloud "pokemon" Shared Album → iCloud for Windows):
`watch_photos.py` checks the album's folder every minute (Settings → Photo watcher shows the folder it found; set
it there if it's elsewhere). Photos are paired front + back, read and priced like List cards, with the pricing and
"Add to spreadsheet" choices you last used there; a photo whose partner hasn't synced yet waits. Each photo is
imported once (by content), never twice. The first run only notes photos already in the album (run once with
`--import-existing` to import those too). Log: `data/watch.log`; a Windows notification says "N new drafts".
Start it at logon:
```
schtasks /create /sc onlogon /tn PokeProjWatchPhotos /tr "D:\pokeproj\.venv\Scripts\pythonw.exe D:\pokeproj\watch_photos.py"
```
The daily job refreshes followed cards highest priority first (watched/draft/deal → viewed → scanner-seen),
2 Browse calls per card + 1 per ended listing, and stops at the daily budget (Settings, default 4,500 of eBay's
5,000). Watched/draft/deal cards are also re-checked every 6 hours while the app is running. Cards unseen for 30
days stop being followed. The deal scanner starts a pass every minute (titles first, 4 at a time; values 6 cards at
a time, 1 Browse call for a card it has never priced; listing photos last). With fewer than 1,000 of today's calls
left it slows to every 3 minutes and stops pricing new cards; at 0 it pauses until the next day.

**Speed notes**: eBay and TCGdex calls share kept-open connections (`ebay.session()`), listing checks run 6 at a
time (`ebay.get_items`), the database runs in WAL mode with one connection per thread, and price history / risers
and fallers read the small `ask_daily` table (one row per card, day and condition) instead of every listing row.

## How cards are read from photos (free by default)
`VISION_BACKEND = "ocr"` (default): RapidOCR runs offline on your CPU and reads the printed collector number
(`199/165`), set code (`MEW`, `SV2a`) and, for slabs, the PSA/BGS/CGC label. The TCGdex catalog turns number +
set code into the exact card; when several match you pick from a dropdown. **Condition is yours to set** on each
draft (defaults to NM). Tips: photograph straight-on, in focus, with the bottom corner readable.
`VISION_BACKEND = "claude"` + `ANTHROPIC_API_KEY`: Claude identifies and grades condition (~3–6p per card).

## Setup
1. `python -m venv .venv` then `.venv\Scripts\pip install streamlit anthropic rapidocr onnxruntime pillow-heif pypdfium2`
   (pillow-heif reads iPhone HEIC photos)
2. Copy `.streamlit/secrets.toml.example` → `.streamlit/secrets.toml` and fill it in.
   eBay: free developer account at developer.ebay.com → create Production and Sandbox keysets → User Tokens
   (OAuth, scopes `sell.inventory`, `sell.account`, `sell.fulfillment`, `sell.finances`, `sell.analytics.readonly`). Production keys also need the marketplace
   account-deletion step (choose the exemption: this app stores no eBay user data).
3. Run: `.venv\Scripts\streamlit run app.py --server.address 0.0.0.0`
   Phone on home Wi-Fi: `http://<PC-IP>:8501` (allow Python through Windows Firewall).
4. In **Settings**: postcode → "Create / check inventory location", "Load my policies from eBay", your eBay
   username, postage. Then "Show required item specifics" to check nothing required is missing.
   Press "Run daily refresh now" once to seed tracking, then schedule it (above).
5. Test posting with `EBAY_ENV = "sandbox"` first, then switch to `"production"`.

## Pages
- **List cards** — upload front/back photos in any order or with any file names: they're put in shooting order by
  each photo's capture time (kept by AirDrop; file names otherwise), neighbours are paired and the back is found by
  matching the printed card-back design (`core/card_back_en.jpg`; Japanese backs by likeness). Shown as card rows:
  **drag a photo onto another to swap**, ⇄ swaps a card's front and back (`ui/photo_order/`, no extra package). The
  caption says how the order was decided and asks you to check when the photos had neither capture times nor
  ordered names. Then cards are identified and priced → **review grid** (set
  condition, price, title, tick Accept, Save) → **Post** with a progress bar and cancel. Header shows your eBay
  listing allowance; posting is blocked with a reason when it's 0. **Live on eBay** syncs real prices from eBay
  (incl. Seller Hub edits), shows market now and a suggested price per listing, and lets you push price changes.
  Listings more than 5 % above your start % of market or unsold after N days (Settings) are flagged ⚠; one button
  fills their suggested prices into the table, and nothing changes on eBay until you press Push. **Best Offer**
  (Settings, on by default): eBay accepts offers from X % of the price and declines the rest straight away; a price
  change moves the figure with the price.
- **Needs you** — lists buyer questions waiting, cards back
  with you (Relist button) and open returns / not-received claims with eBay's respond-by date.
- **Statistics** (`core/insights.py`, `ui/stats_charts.py`, read-only) — interactive charts that move on each
  morning: where your listings come up in search (today and day by day, position against price, whether position
  brings watchers), sales and listings per day, watchers per day, sell rate by price, the 25 listings doing
  worst and any one listing's position, price and watchers over time. Below them: which kinds of card sell within a week against your other cards
  (price band, condition, rarity, era, set, Pokémon; only differences bigger than luck), sell rate by listing age,
  every listing unsold after a week with its sign and what it shows (looked at but cheaper elsewhere / over market
  / fairly priced, hardly shown, shown but not opened, no one watching), what each morning's watchers and views led
  to in the week after, and you against other sellers: listings sold per week and how price against the typical
  asking price changes it (from the other sellers' listings the app follows for pricing), plus eBay's own
  comparison with similar sellers and views → sales conversion once the analytics sign-in is done.
- **To post** — paid orders still to dispatch, each card's photo, post-by date and **SEND TRACKED** on £20+ orders
  or when the buyer paid for tracking; below, dispatched orders that should have tracking but have none on eBay.
- **Excel spreadsheet** (Settings): every card the app posts gets a row on the workbook's *Pokemon* sheet (A card,
  B buy price, C listing price, D sold price, E eBay SKU), matched to a row you typed yourself when the name and
  number agree (`Kingdra TG03` = `Kingdra TG03/TG30`). Your buy and sold figures are never overwritten, except
  when a sale is refunded: then, only on a row tagged with the card's SKU and only while Sold still shows the figure
  this app wrote, Sold becomes the new figure (0 for a card that's gone; cleared for a card that came back, so it's
  in *Unsold Stuff* again) and column F says what happened. It runs
  after posting, price pushes, syncing your sold orders and the daily refresh, through Excel itself so macros, stock
  data and FILTER formulas survive. If the workbook is open, the changes go into the open window for you to save.
  Dated backup in `data/sheet_backups/` before the first write each day. Needs `pip install pywin32`.
- **Card prices** — one search box (`charizard 199`, `sv08 238`, `199/165`, `Kingdra TG03`, `リザードン`), era filter,
  market overview (tracked cards, risers/fallers, watchlist with trend lines, recently viewed), card view with value
  by condition, history, live UK listings with photos, Watch, and **List this card →** (skips identification).
- **Sealed EV**: a ranking of every English Booster Box / Elite Trainer Box / Booster Bundle from Mega Evolution
  (2025-26, incl. 30th Celebration) back to XY. Each row:
  stock product photo, **UK price** = median of recent eBay UK sales (`sold ×N`, 3+ sales) or a UK estimate from the
  cheaper current listings (`est.`) until then, **EV if opened** (estimated pull rates × UK card values), **profit
  if opened**, EV ÷ price and a verdict. "EV x % eBay-priced" says how much of the EV uses eBay card prices (the
  rest is a labelled Cardmarket stand-in until those cards have eBay data). Sealed sales are confirmed from listings
  that end sold and from units sold on multi-quantity listings. Photos come from TCGCSV (free daily mirror of
  TCGplayer's catalogue). Pull rates: `data/pull_rates.toml`; custom/Japanese sets: `data/sets.toml`.
  Every row shows the **7-day and 30-day % change** of its UK price; the table view adds a 30-day sparkline, and
  **EV ▸** / "Inside a set" draw the UK price over time (daily median of current UK listings, `ask_daily`).
  **One Piece Booster Boxes** is its own tab: English OP/EB sets from TCGCSV (card list, rarities incl. parallel /
  manga / SP arts, TCGplayer market prices → £ via the USD→GBP rate in Settings); the box price is eBay UK like
  everything else; pull rates `[eras.op]` are rough community box tallies.
  **EV ▸** on any row opens the working: every card inside with its picture, UK value and price basis, its rarity's
  pull rate (1 in N packs), how many of it to expect in the product and its £ share of the EV. Pull rates are
  community tallies (TCGplayer's where published; the file says which lines are rough); the Pokémon Company
  publishes none. Sealed prices ignore other sets/series/languages with similar names, combo listings, risky
  sellers and listings under 40 % of the product's sold value; 1-2 listings show as `thin` and rank last.
- **Deal finder** (Buy): two feeds, filled by a background scanner while the app runs. A listing that looks like
  a deal from its title gets one extra look (`getItem` + its photos): eBay's structured **Card Condition** (sellers
  declare LP/MP there far more often than in the title) re-prices it against that condition's value, a description
  that admits a crease or bend counts as MP, and **the photos decide for raw cards**: a listing with no photo of the
  back, or whose back is photographed on a white background (whitening can't be seen), is ignored; with
  `ANTHROPIC_API_KEY` set, Claude (`vision.GRADE_MODEL`, about 1-2p a listing) grades corners, edges, surface and
  back from every photo, and a grade below the seller's wins (shown as `LP · photos` with a 📷 note of the wear
  seen). Without a key only the back / white-background checks run and the seller's declared condition stands.
  The scam checks drop a listing (seller under 95 % positive, a brand-new seller on a £50+ card, a lot, a
  description saying proxy/reprint/replica, or a price under 20 % of market); softer signs (few feedback, under
  35 % of market, one photo) show as a ⚠ chip. "Near mint / graded only" hides played cards. The same seller
  checks apply to every listing used for pricing, and popular cards get a second search on eBay's condition so
  declared-played listings sit in the played bucket.
  *Buy now*: the newest UK listings, card read from the title (or OCR of the photo), condition from eBay's
  condition + title, compared with market value. Listed when at or under 70 % of market (modern, XY onwards) /
  50 % (vintage), rare+, worth ≥ £5, with a solid eBay value. Each shows **profit and ROI** if resold at market
  (minus your postage cost and selling fee %), how fast the card sells (`6 sold / 30 d`), when it was listed and
  where. Sort by newest / £ profit / ROI / % of market; min-profit filter. **Beep + Windows notification** when a
  deal lands (click opens the listing). *Auctions ending soon*: UK auctions ending within 2 h whose bid + postage
  is under the line, with a suggested **max bid**. The app never buys or bids. **Bought** adds the card to Inventory.
- **Inventory** (Buy): what you bought, cost, value now, unrealised and realised profit; **List this →** opens the
  List page with the card chosen; when it sells through the app, the sale price is filled in.
- **Settings** — pricing defaults, postage, eBay policies, item location, selling limits, daily refresh.

## Checks
`.venv\Scripts\python tests\test_core.py`
