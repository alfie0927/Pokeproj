"""How many people see and open each live listing: eBay's traffic report (Sell Analytics; needs the
sell.analytics.readonly sign-in from get_ebay_token.py) plus watcher counts (Trading GetMyeBaySelling, any sign-in).
Read once a day by the morning job into the setting 'traffic': {listing id: {seen, views, ctr, watchers}}."""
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


def views(listing_ids, days=30):
    """{listing id: {seen, views, ctr}} over the last `days` (impressions in search, listing page views, % of
    impressions clicked). Raises EbayError without the analytics sign-in."""
    end = datetime.date.today()
    rng = f"[{(end - datetime.timedelta(days=days)):%Y%m%d}..{end:%Y%m%d}]"
    out, ids = {}, [str(i) for i in listing_ids]
    for k in range(0, len(ids), 200):
        j = ebay.call("GET", "/sell/analytics/v1/traffic_report", params={
            "dimension": "LISTING", "metric": "LISTING_IMPRESSION_TOTAL,LISTING_VIEWS_TOTAL,CLICK_THROUGH_RATE",
            "filter": f"marketplace_ids:{{{ebay.MARKET}}},date_range:{rng},listing_ids:{{{'|'.join(ids[k:k + 200])}}}"}).json()
        keys = [m["key"] for m in (j.get("header") or {}).get("metrics", [])]
        for rec in j.get("records", []):
            vals = dict(zip(keys, [m.get("value") for m in rec.get("metricValues", [])]))
            out[str(rec["dimensionValues"][0]["value"])] = {
                "seen": int(vals.get("LISTING_IMPRESSION_TOTAL") or 0), "views": int(vals.get("LISTING_VIEWS_TOTAL") or 0),
                "ctr": float(vals.get("CLICK_THROUGH_RATE") or 0)}
    return out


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
    """Morning job: store watchers (always) and views (when signed in for analytics). Returns a one-line summary."""
    lids = [r["listing_id"] for r in db.q("SELECT listing_id FROM drafts WHERE status='posted' AND listing_id IS NOT NULL")]
    w = watchers()
    data = {str(i): {"watchers": w.get(str(i), 0)} for i in lids}
    msg = ""
    try:
        for i, v in views(lids).items():
            data.setdefault(i, {}).update(v)
    except ebay.EbayError as e:
        if "403" not in str(e) and "nsufficient" not in str(e) and "scope" not in str(e).lower():
            raise
        msg = "; " + NEEDS_SIGN_IN
    db.set_setting("traffic", {"at": datetime.datetime.now().isoformat(timespec="seconds"), "by_listing": data})
    return f"{len(data)} listings, {sum(1 for v in data.values() if v.get('watchers'))} watched" + msg
