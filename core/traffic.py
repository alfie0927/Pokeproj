"""How many people see and open each live listing: eBay's traffic report (Sell Analytics; needs the
sell.analytics.readonly sign-in from get_ebay_token.py) plus watcher counts (Trading GetMyeBaySelling, any sign-in).
Read once a day by the morning job into the setting 'traffic': {by_listing: {listing id: {seen, views, ctr,
watchers}}, shop: whole-shop totals, compare: eBay's own comparison of you with similar sellers}, and into the table
traffic_daily (one row per live listing per morning) so core/insights.py can see what the numbers led to."""
import datetime
import re

from . import db, ebay

NEEDS_SIGN_IN = "listing views need one more eBay sign-in: run get_ebay_token.py"


def watchers():
    """{listing id: watcher count} for your live listings."""
    out, page = {}, 1
    while True:
        t = ebay.trading("GetMyeBaySelling", "<ActiveList><Include>true</Include><Pagination><EntriesPerPage>200"
                                            f"</EntriesPerPage><PageNumber>{page}</PageNumber></Pagination></ActiveList>")
        for x in re.findall(r"<Item>(.*?)</Item>", t, re.S):
            out[ebay.xml_first(x, "ItemID")] = int(ebay.xml_first(x, "WatchCount") or 0)
        if page >= int(ebay.xml_first(t, "TotalNumberOfPages") or 1):
            return out
        page += 1


def _no_scope(e):
    return "403" in str(e) or "nsufficient" in str(e) or "scope" in str(e).lower()


def _report(dimension, metrics, days, more=""):
    """One traffic report: (metric keys, records). Dates are eBay's (US Pacific) days."""
    end = datetime.date.today()
    rng = f"[{(end - datetime.timedelta(days=days)):%Y%m%d}..{end:%Y%m%d}]"
    j = ebay.call("GET", "/sell/analytics/v1/traffic_report", params={
        "dimension": dimension, "metric": metrics,
        "filter": f"marketplace_ids:{{{ebay.MARKET}}},date_range:{rng}{more}"}).json()
    return [m["key"] for m in (j.get("header") or {}).get("metrics", [])], j.get("records", [])


def views(listing_ids, days=30):
    """{listing id: {seen, views, ctr}} over the last `days` (impressions in search, listing page views, % of
    impressions clicked). Raises EbayError without the analytics sign-in."""
    out, ids = {}, [str(i) for i in listing_ids]
    for k in range(0, len(ids), 200):
        keys, records = _report("LISTING", "LISTING_IMPRESSION_TOTAL,LISTING_VIEWS_TOTAL,CLICK_THROUGH_RATE", days,
                                f",listing_ids:{{{'|'.join(ids[k:k + 200])}}}")
        for rec in records:
            vals = dict(zip(keys, [m.get("value") for m in rec.get("metricValues", [])]))
            out[str(rec["dimensionValues"][0]["value"])] = {
                "seen": int(vals.get("LISTING_IMPRESSION_TOTAL") or 0), "views": int(vals.get("LISTING_VIEWS_TOTAL") or 0),
                "ctr": float(vals.get("CLICK_THROUGH_RATE") or 0)}
    return out


def shop_totals(keys, records):
    """Pure. Day records -> totals and the two rates in %: click-through = views from search ÷ times shown in
    search, conversion = sales ÷ listing views (eBay's own definitions)."""
    t = dict.fromkeys(keys, 0.0)
    for rec in records:
        for k, m in zip(keys, rec.get("metricValues", [])):
            t[k] += float(m.get("value") or 0)
    seen, views, sales = t.get("LISTING_IMPRESSION_TOTAL", 0), t.get("LISTING_VIEWS_TOTAL", 0), t.get("TRANSACTION", 0)
    s_seen, s_views = t.get("LISTING_IMPRESSION_SEARCH_RESULTS_PAGE", 0), t.get("LISTING_VIEWS_SOURCE_SEARCH_RESULTS_PAGE", 0)
    return {"seen": int(seen), "views": int(views), "sales": int(sales),
            "ctr": round(100 * s_views / s_seen, 2) if s_seen else None,
            "conversion": round(100 * sales / views, 2) if views else None}


def shop(days=30):
    """Whole-shop totals for the last `days` days (see shop_totals)."""
    return {"days": days, **shop_totals(*_report(
        "DAY", "LISTING_IMPRESSION_TOTAL,LISTING_IMPRESSION_SEARCH_RESULTS_PAGE,LISTING_VIEWS_TOTAL,"
               "LISTING_VIEWS_SOURCE_SEARCH_RESULTS_PAGE,TRANSACTION", days))}


def compare():
    """eBay's own comparison of you with similar sellers, as eBay sends it: 'item not received' and 'not as
    described' rates against the peer average, and your seller level. compare_rows() reads it."""
    out = {}
    for name, kind in (("not_received", "ITEM_NOT_RECEIVED"), ("not_as_described", "ITEM_NOT_AS_DESCRIBED")):
        out[name] = ebay.call("GET", f"/sell/analytics/v1/customer_service_metric/{kind}/CURRENT",
                              params={"evaluation_marketplace_id": ebay.MARKET}).json()
    out["standards"] = ebay.call("GET", "/sell/analytics/v1/seller_standards_profile").json()
    return out


def _find(obj, key):
    """Every value stored under `key` anywhere inside a JSON answer."""
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k == key:
                yield v
            yield from _find(v, key)
    elif isinstance(obj, list):
        for v in obj:
            yield from _find(v, key)


def compare_rows(raw):
    """Pure. compare() -> [(what, eBay's rating of you against similar sellers, their average)] plus your seller
    level. ponytail: reads the fields by name wherever they sit, because eBay's answer couldn't be tested before
    the analytics sign-in; tighten once a real answer has been seen."""
    rows = []
    for key, label in (("not_received", "Item not received claims"), ("not_as_described", "Not as described returns")):
        j = (raw or {}).get(key) or {}
        rating, avg = next(_find(j, "rating"), None), next(_find(j, "benchmarkAverage"), None)
        if rating or avg:
            rows.append((label, str(rating or "").replace("_", " ").capitalize(), avg))
    profiles = [p for p in ((raw or {}).get("standards") or {}).get("standardsProfiles", [])
                if (p.get("cycle") or {}).get("cycleType") == "CURRENT"]
    profile = next((p for p in profiles if "UK" in str(p.get("program"))), profiles[0] if profiles else None)
    return rows, str(profile.get("standardsLevel") or "").replace("_", " ").capitalize() if profile else None


def flag(t, days_live):
    """Pure. Why a listing over a week old isn't selling, from its numbers: 'seen, not bought' (people look: price)
    or 'hardly seen' (few impressions: title, photo or category). None when it's too new or doing fine."""
    if not t or days_live < 7:
        return None
    if t.get("views", 0) >= 15 or t.get("watchers", 0) >= 3:
        return "seen, not bought"
    if t.get("seen", 0) < 100:
        return "hardly seen"
    return None


def refresh():
    """Morning job: store watchers (always) and views (when signed in for analytics), and today's row per live
    listing in traffic_daily. Returns a one-line summary."""
    today = datetime.date.today()
    live = db.q("SELECT listing_id, json_extract(data_json, '$.price') price FROM drafts "
                "WHERE status='posted' AND listing_id IS NOT NULL")
    sold = [r["listing_id"] for r in db.q(   # sold in the last 30 days: how much looking a sale took
        "SELECT listing_id FROM drafts WHERE status='ended' AND listing_id IS NOT NULL "
        "AND json_extract(data_json, '$.sold_at') >= ?", ((today - datetime.timedelta(days=30)).isoformat(),))]
    w = watchers()
    data = {str(r["listing_id"]): {"watchers": w.get(str(r["listing_id"]), 0)} for r in live}
    out, notes = {}, []
    for name, fn in (("views", lambda: views([r["listing_id"] for r in live] + sold)), ("shop", shop), ("compare", compare)):
        try:   # each on its own: one that eBay refuses doesn't lose the others, or the watcher counts
            out[name] = fn()
        except ebay.EbayError as e:
            note = NEEDS_SIGN_IN if _no_scope(e) else f"{name}: {str(e)[:160]}"
            notes += [note] if note not in notes else []
    for i, v in (out.pop("views", None) or {}).items():
        data.setdefault(i, {}).update(v)
    msg = "".join("; " + n for n in notes)
    db.many("INSERT OR REPLACE INTO traffic_daily VALUES (?,?,?,?,?,?)", [
        (today.isoformat(), str(r["listing_id"]), data[str(r["listing_id"])].get("seen"),
         data[str(r["listing_id"])].get("views"), data[str(r["listing_id"])]["watchers"], r["price"]) for r in live])
    db.set_setting("traffic", {"at": datetime.datetime.now().isoformat(timespec="seconds"), "by_listing": data, **out})
    return f"{len(live)} listings, {sum(1 for v in data.values() if v.get('watchers'))} watched" + msg
