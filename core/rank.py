"""Where your live listings come up when a buyer searches eBay UK for the card. Once a day (morning job) each live
listing's card is searched the way a buyer would type it ('Charizard ex 183', '+ PSA 10' for a graded card) with
eBay's default Best Match order, and its position is stored in rank_daily. One free Browse call per listing.
ponytail: eBay's website personalises Best Match per buyer; the API's order is the unpersonalised one, so a
real buyer may see you a few places up or down."""
import datetime
import json
import re

from . import db, ebay, prices

PAGE = 60   # listings per page on eBay's website by default
RESERVE = 300   # Browse calls left for pricing new cards later in the day


def query_for(d):
    """Pure. What a buyer types for this card: the listing title up to the card number ('Charizard ex 183/165 151
    Ultra Rare…' -> 'Charizard ex 183'), else the stored name and number; plus the language, grader and grade."""
    words = []
    for w in str(d.get("title") or "").split():
        words.append(w)
        if any(ch.isdigit() for ch in w):
            break
    if words and any(ch.isdigit() for ch in words[-1]) and len(words) > 1:
        q = " ".join(words[:-1] + [re.split(r"/", words[-1])[0]])
    else:
        q = f"{(d.get('name') or '').strip()} {re.split(r'/', str(d.get('number') or ''))[0].strip()}".strip()
    q += prices.lang_word(d.get("language") or "en")
    if d.get("graded") and d.get("grader"):
        q += f" {d['grader']} {d.get('grade') or ''}".rstrip()
    return q


def _total(it):
    ship = ((it.get("shippingOptions") or [{}])[0].get("shippingCost") or {}).get("value", 0)
    return float((it.get("price") or it.get("currentBidPrice") or {}).get("value") or 0) + float(ship or 0)


def position(items, listing_id, my_total):
    """Pure. items: search results in order. -> (rank from 1 or None when not among them, how many listings above
    yours cost less with postage)."""
    for i, it in enumerate(items):
        if str(it.get("legacyItemId") or (str(it.get("itemId", "")).split("|") + ["", ""])[1]) == str(listing_id):
            return i + 1, sum(1 for x in items[:i] if 0 < _total(x) < my_total - 0.005)
    return None, None


def search(q):
    """Best Match results as a UK buyer sees them (your own listings included), up to 200, and eBay's total count."""
    j = ebay.call("GET", "/buy/browse/v1/item_summary/search", kind="app", params={
        "q": q, "category_ids": ebay.CATEGORY, "limit": 200, "filter": "deliveryCountry:GB"}).json()
    return j.get("itemSummaries", []), int(j.get("total") or 0)


def refresh():
    """Morning job: today's search position of every live listing. Returns a one-line summary."""
    today = datetime.date.today().isoformat()
    done = {r["listing_id"] for r in db.q("SELECT listing_id FROM rank_daily WHERE day=?", (today,))}
    live = [r for r in db.q("SELECT listing_id, data_json FROM drafts WHERE status='posted' AND listing_id IS NOT NULL")
            if str(r["listing_id"]) not in done]
    cache, n = {}, 0
    for r in live:
        if db.browse_calls_today() >= int(db.setting("browse_budget")) - RESERVE:
            break   # the rest are searched tomorrow
        d = json.loads(r["data_json"])
        q = query_for(d)
        if not q:
            continue
        if q not in cache:   # two of your listings of the same card share one search
            cache[q] = search(q)
        items, total = cache[q]
        price = float(d.get("price") or 0)
        rank, cheaper = position(items, r["listing_id"], price + ebay.postage_for(price)[1])
        db.run("INSERT OR REPLACE INTO rank_daily VALUES (?,?,?,?,?,?,?)",
               (today, str(r["listing_id"]), q, rank, total, cheaper, price))
        n += 1
    found = db.q("SELECT COUNT(*) n, SUM(rank <= ?) p1 FROM rank_daily WHERE day=? AND rank IS NOT NULL", (PAGE, today))[0]
    return f"{n} searched; {found['p1'] or 0} on page 1, {found['n'] - (found['p1'] or 0)} further down, " \
           f"{len(done) + n - found['n']} not in the top 200"


def band(rank):
    """Pure. A search position as a band."""
    if rank is None:
        return "6: not in top 200"
    return ("1: top 10" if rank <= 10 else "2: rest of page 1" if rank <= PAGE else "3: page 2"
            if rank <= 2 * PAGE else "4: page 3" if rank <= 3 * PAGE else "5: page 4")


def why_low(rank_, total, cheaper_above, price, postage, query):
    """Pure. Why a listing sits low in the search, from that day's record: cheaper copies above it (Best Match
    pushes a card down when most similar listings cost less with postage) and how crowded the search is."""
    if rank_ is not None and rank_ <= PAGE:
        return None
    out = []
    if cheaper_above is not None and rank_ and cheaper_above >= 0.5 * (rank_ - 1):
        out.append(f"{cheaper_above} of the {rank_ - 1} listings above it cost less with postage "
                   f"(yours £{price:.2f} + £{postage:.2f} postage)")
    elif rank_ is None:
        out.append(f"most copies of this card cost less with postage (yours £{price:.2f} + £{postage:.2f})")
    if total >= 2000:
        out.append(f"crowded search: {total:,} listings come up for '{query}'")
    return "; ".join(out) or "few listings above it are cheaper: eBay ranks it low on other signals (sales history, age)"


def reasons():
    """{listing id: why_low} for today's buried listings."""
    rows = db.q("SELECT * FROM rank_daily WHERE day = (SELECT MAX(day) FROM rank_daily)")
    out = {}
    for r in rows:
        price = r["price"] or 0
        w = why_low(r["rank"], r["total"] or 0, r["cheaper_above"], price, ebay.postage_for(price)[1], r["query"])
        if w:
            out[r["listing_id"]] = w
    return out
