"""Shop statistics: which cards sell, which get looked at and not bought, what the numbers on a listing show, and
how you compare with other sellers. Read-only: nothing here changes anything on eBay.
Sources: your drafts (listings and sales), traffic_daily (one row per live listing per morning: seen, views,
watchers, price) and `tracked` (other sellers' fixed-price listings of the cards you list, which the app already
follows for pricing). The morning job runs daily() so the numbers build up; the Statistics page shows them."""
import datetime
import json
import math
import statistics

from . import catalog, db, ebay, prices

ERAS = {"me": "Mega Evolution", "sv": "Scarlet & Violet", "swsh": "Sword & Shield", "sm": "Sun & Moon", "xy": "XY"}
LANGS = {"ja": "Japanese", "zh": "Chinese", "ko": "Korean"}
PRICE_BANDS = [(5, "under £5"), (10, "£5 to £10"), (20, "£10 to £20"), (50, "£20 to £50"), (1e9, "£50 and over")]
# a listing's price with postage against the typical (median) asking price of the same card
ASK_BANDS = [(0.9, "10 %+ under the typical price"), (1.1, "within 10 % of typical"), (1.3, "10 to 30 % over"),
             (1e9, "30 %+ over")]
TYPICAL_CONVERSION = (1.0, 5.0)   # % of listing views that end in a sale: the rough range seller guides quote for eBay


def _d(s):
    return datetime.date.fromisoformat(s[:10])


def _band(x, bands):
    return next(label for top, label in bands if x < top)


def card_row(draft_id, status, listing_id, created_at, d, today, traffic=None):
    """Pure. One posted card as a flat dict, or None for one that was never on sale or whose sale didn't stand
    (cancelled, returned, taken down): those say nothing about what sells."""
    listed = (d.get("posted_at") or created_at or "")[:10]
    stood = d.get("sold_gross") is not None and d.get("outcome") in (None, "sold", "part")
    sold = (d.get("sold_at") or "")[:10] if stood else ""
    if not listed or (status == "ended" and not sold):
        return None
    price = float((d.get("sold_gross") if sold else d.get("price")) or 0)
    lang = d.get("language") or "en"
    era = LANGS.get(lang) or ERAS.get(catalog.era_of((d.get("card_id") or "").rsplit("-", 1)[0]) or "", "Older (before XY)")
    rarity = str(d.get("rarity") or "").strip()
    cond = "Graded" if d.get("graded") else (d.get("condition") or "NM")
    return {"id": draft_id, "listing_id": str(listing_id or ""), "title": d.get("title") or d.get("name") or "",
            "name": d.get("name") or "", "card_key": d.get("card_key"), "price": price,
            # a stamped or special print isn't the card the other listings are: no price comparison for it
            "bucket": "Special print" if d.get("stamp") else prices._bucket(d.get("grader"), d.get("grade")) if d.get("graded") else "Raw",
            "market": d.get("market"), "sold": bool(sold), "live": status == "posted",
            "days": ((_d(sold) if sold else today) - _d(listed)).days, "listed": listed,
            "Price": _band(price, PRICE_BANDS), "Condition": "MP or HP" if cond in ("MP", "HP", "DMG") else cond,
            "Rarity": rarity if rarity and rarity != "None" else None, "Era": era, "Set": d.get("set_name") or None,
            "Pokémon": d.get("name") or None, **(traffic or {})}


def own_cards(today=None):
    """Every card you've posted that is live or sold, with its latest views and watchers."""
    today = today or datetime.date.today()
    traffic = (db.setting("traffic") or {}).get("by_listing") or {}
    rows = db.q("SELECT id, status, listing_id, created_at, data_json FROM drafts WHERE status IN ('posted','ended')")
    out = (card_row(r["id"], r["status"], r["listing_id"], r["created_at"], json.loads(r["data_json"] or "{}"), today,
                    traffic.get(str(r["listing_id"]))) for r in rows)
    return [c for c in out if c]


def known(c, days):
    """Pure. Did the card sell within its first `days` days? True / False, or None when it's too new to say."""
    if c["sold"] and c["days"] <= days:
        return True
    return False if c["days"] >= days else None


def patterns(cards, days=7, min_n=12):
    """Pure. Which kinds of card sell: for each group (a price band, a rarity, a set…) the share sold within `days`
    days of listing, against all your other cards. z says how sure the difference is (2 or more = unlikely to be
    luck); groups under min_n cards (5 for one Pokémon) are left out. -> {listed, sold, rate, rows}."""
    res = [(c, k) for c in cards for k in [known(c, days)] if k is not None]
    n_all, s_all = len(res), sum(k for _, k in res)
    out = []
    for by in ("Price", "Condition", "Rarity", "Era", "Set", "Pokémon"):
        groups = {}
        for c, k in res:
            if c.get(by):
                g = groups.setdefault(c[by], [0, 0, []])
                g[0] += 1
                g[1] += k
                if c["sold"]:
                    g[2].append(c["days"])
        for name, (n, s, ds) in groups.items():
            if n < (5 if by == "Pokémon" else min_n) or n == n_all:
                continue
            p, rest = s_all / n_all, (s_all - s) / (n_all - n)
            z = (s / n - rest) / math.sqrt(p * (1 - p) * (1 / n + 1 / (n_all - n))) if 0 < p < 1 else 0.0
            out.append({"by": by, "group": name, "listed": n, "sold": s, "rate": s / n, "rest": rest, "z": round(z, 1),
                        "days": statistics.median(ds) if ds else None})
    return {"days": days, "listed": n_all, "sold": s_all, "rate": s_all / n_all if n_all else None,
            "rows": sorted(out, key=lambda r: -r["z"])}


def _weeks(sold, days):
    return max(days, 0.5 if sold else 0) / 7   # a card sold on the day it was listed was still on sale for part of a day


def age_rates(cards):
    """Pure. Share of your listings that sell per week, by how long they've been up: [(label, sold, weeks, rate)]."""
    out = []
    for label, a, b in (("First week", 0, 7), ("Second week", 7, 14), ("After two weeks", 14, 10 ** 6)):
        sold = sum(1 for c in cards if c["sold"] and a <= c["days"] < b)
        weeks = sum(max(0.0, min(_weeks(c["sold"], c["days"]) * 7, b) - a) for c in cards) / 7
        out.append((label, sold, round(weeks, 1), sold / weeks if weeks else None))
    return out


def peer_rates(listings, typical, first_seen, mine):
    """Pure. Weekly sell rate (sold ÷ listing-weeks on sale) of other sellers' fixed-price listings, and yours.
    listings: [(card_key, bucket, total £, sold?, first day, last day)] of other sellers; typical: {(card_key,
    bucket): median asking price}; first_seen: {card_key: first day the card was checked} (a listing first seen
    later than that is known to be new); mine: [(card_key, bucket, total £, sold?, days, live?)].
    -> {you, new, old, bands: [{band, others, others_n, you, you_n, you_live}]} with rates as fractions."""
    def add(acc, key, sold, weeks):
        a = acc.setdefault(key, [0, 0.0, 0])
        a[0] += sold
        a[1] += weeks
        a[2] += 1

    def rate(a):
        return {"sold": a[0], "weeks": round(a[1], 1), "n": a[2], "rate": a[0] / a[1] if a[1] else None}

    others, own, live = {}, {}, {}
    for key, bucket, total, sold, first, last in listings:
        weeks = _weeks(sold, (_d(last) - _d(first)).days)
        if not weeks:
            continue   # seen once: nothing known about it yet
        add(others, "new" if first[:10] > first_seen.get(key, "9") else "old", sold, weeks)
        if typical.get((key, bucket)):
            add(others, _band(total / typical[(key, bucket)], ASK_BANDS), sold, weeks)
    for key, bucket, total, sold, days, is_live in mine:
        add(own, "all", sold, _weeks(sold, days))
        if typical.get((key, bucket)):
            band = _band(total / typical[(key, bucket)], ASK_BANDS)
            add(own, band, sold, _weeks(sold, days))
            live[band] = live.get(band, 0) + bool(is_live)
    zero = [0, 0.0, 0]
    return {"you": rate(own.get("all", zero)), "new": rate(others.get("new", zero)), "old": rate(others.get("old", zero)),
            "bands": [{"band": b, "others": rate(others.get(b, zero))["rate"], "others_n": others.get(b, zero)[2],
                       "you": rate(own.get(b, zero))["rate"], "you_n": own.get(b, zero)[2], "you_live": live.get(b, 0)}
                      for _, b in ASK_BANDS]}


def _in(keys):
    return ",".join("?" * len(keys))


def _total(c):
    return c["price"] + ebay.postage_for(c["price"])[1]


def peers(cards):
    """You against other sellers of the same cards, from the listings the app follows for pricing. Their quick sales
    between two checks are never seen, so their real rate is somewhat higher than shown."""
    keys = sorted({c["card_key"] for c in cards if c["card_key"]})
    if not keys:
        return None
    rows = db.q(f"""SELECT t.card_key, t.bucket, t.price + COALESCE(t.shipping, 0) total, t.status,
        substr(t.first_seen, 1, 10) a, substr(t.last_seen, 1, 10) b, substr(s.sold_at, 1, 10) s
        FROM tracked t LEFT JOIN sales s ON s.item_id = t.item_id
        WHERE t.buying = 'FIXED_PRICE' AND t.card_key IN ({_in(keys)})""", keys)
    typical = {(r["card_key"], r["bucket"]): r["median"] for r in db.q(
        f"SELECT card_key, bucket, median, MAX(seen_on) FROM ask_daily WHERE card_key IN ({_in(keys)}) AND n >= 3 "
        "GROUP BY card_key, bucket", keys)}
    first = {r["card_key"]: r["d"] for r in db.q(
        f"SELECT card_key, MIN(seen_on) d FROM ask_daily WHERE card_key IN ({_in(keys)}) GROUP BY card_key", keys)}
    listings = [(r["card_key"], r["bucket"], r["total"] or 0, r["status"] == "sold", r["a"],
                 (r["s"] if r["status"] == "sold" and r["s"] and r["s"] >= r["a"] else r["b"])) for r in rows if r["a"] and r["b"]]
    mine = [(c["card_key"], c["bucket"], _total(c), c["sold"], c["days"], c["live"]) for c in cards if c["card_key"]]
    return peer_rates(listings, typical, first, mine)


def reading(c):
    """Pure. (sign, what it shows) for a live listing that hasn't sold, from its own numbers: views and times seen
    in search (30 days, None before the analytics sign-in), watchers, price against market, and how many of the
    other copies on eBay cost less (cheaper of others)."""
    views, seen, watchers = c.get("views"), c.get("seen"), c.get("watchers") or 0
    over = c["price"] / c["market"] - 1 if c.get("market") else None
    share = c["cheaper"] / c["others"] if c.get("others") else None
    looked = watchers >= 1 or (views or 0) >= 15
    who = " and ".join(x for x in (f"{views} views" if views else "", f"{watchers} watching" if watchers else "") if x)
    if looked and share is not None and share >= 0.5:
        return ("Looked at, cheaper elsewhere",
                f"{who}, but {c['cheaper']} of {c['others']} other copies cost less with postage: buyers look, then take a cheaper one")
    if looked and over is not None and over >= 0.05:
        return "Looked at, over market", f"{who}, priced {over:.0%} above market: the weekly steps bring it down"
    if looked:
        return ("Looked at, fairly priced",
                f"{who} at a fair price: watchers usually wait for an offer, which the weekly offer sends")
    if seen is not None and seen < 100:
        return ("Hardly shown in search",
                f"shown {seen} times in 30 days: few people search for it, or the title lacks the words they type")
    if seen is not None and views is not None and views < seen * 0.005:
        return ("Shown but not opened",
                f"shown {seen} times, opened {views}: the price or first photo loses to the copies next to it")
    if share is not None and share >= 0.5:
        return "No one watching, cheaper elsewhere", f"{c['cheaper']} of {c['others']} other copies cost less with postage"
    if over is not None and over >= 0.05:
        return "No one watching, over market", f"priced {over:.0%} above market"
    return "No one watching", "fairly priced with no interest yet: a slow card, or one few people search for"


def unsold(cards, min_days=7):
    """Live listings up for `min_days`+ days, most looked-at first, each with reading(): the sign and what it shows."""
    live = [c for c in cards if c["live"] and c["days"] >= min_days]
    keys = sorted({c["card_key"] for c in live if c["card_key"]})
    asks = {}
    if keys:
        mine = {f"v1|{c['listing_id']}|0" for c in cards}
        for r in db.q(f"""SELECT a.card_key, a.bucket, a.item_id, a.total FROM asks a JOIN (SELECT card_key, MAX(seen_on) d
                FROM ask_daily WHERE card_key IN ({_in(keys)}) GROUP BY card_key) l
                ON l.card_key = a.card_key AND l.d = a.seen_on""", keys):
            if r["item_id"] not in mine and r["total"]:
                asks.setdefault((r["card_key"], r["bucket"]), []).append(r["total"])
    out = []
    for c in live:
        others = asks.get((c["card_key"], c["bucket"]), [])
        c = {**c, "others": len(others), "cheaper": sum(1 for t in others if t < _total(c) - 0.005)}
        c["sign"], c["shows"] = reading(c)
        out.append(c)
    return sorted(out, key=lambda c: (-(c.get("views") or 0), -(c.get("watchers") or 0), -c["days"]))


def sign_rates(snaps, sold_on, today, horizon=7):
    """Pure. What a listing's numbers on one morning said about the week after. snaps: [(day, listing id, seen,
    views, watchers)] from traffic_daily; sold_on: {listing id: day sold}. Only mornings at least `horizon` days
    ago count (the week after is known). -> [(sign, listing-mornings, share sold within the week)]."""
    groups = {}
    for day, lid, seen, views, watchers in snaps:
        if (today - _d(day)).days < horizon:
            continue
        sold = sold_on.get(str(lid))
        hit = bool(sold and 0 <= (_d(sold) - _d(day)).days <= horizon)
        signs = ["No watchers" if not watchers else "1 watcher" if watchers == 1 else "2 or more watchers"]
        if views is not None:
            signs.append("Under 5 views" if views < 5 else "5 to 14 views" if views < 15 else "15 or more views")
        if seen is not None:
            signs.append("Seen under 100 times" if seen < 100 else "Seen 100 to 499 times" if seen < 500 else "Seen 500+ times")
        for s in signs:
            g = groups.setdefault(s, [0, 0])
            g[0] += 1
            g[1] += hit
    order = ["No watchers", "1 watcher", "2 or more watchers", "Under 5 views", "5 to 14 views", "15 or more views",
             "Seen under 100 times", "Seen 100 to 499 times", "Seen 500+ times"]
    return [(s, groups[s][0], groups[s][1] / groups[s][0]) for s in order if s in groups]


def signs(today=None):
    today = today or datetime.date.today()
    snaps = [(r["day"], r["listing_id"], r["seen"], r["views"], r["watchers"]) for r in db.q("SELECT * FROM traffic_daily")]
    sold_on = {str(r["listing_id"]): json.loads(r["data_json"]).get("sold_at") for r in db.q(
        "SELECT listing_id, data_json FROM drafts WHERE status='ended' AND data_json LIKE '%sold_at%'")}
    days = sorted({s[0] for s in snaps})
    return {"since": days[0] if days else None, "mornings": len(days), "rows": sign_rates(snaps, sold_on, today)}


def shop(cards, today=None):
    """Pure. Headline numbers for the last 30 days: sold, live, eBay's sell-through (sold ÷ (sold + still live)),
    the median days a sold card took, and the share of all your sold cards that went within a week."""
    today = today or datetime.date.today()
    sold = [c for c in cards if c["sold"]]
    sold30 = [c for c in sold if c["days"] is not None and (today - _d(c["listed"])).days - c["days"] <= 30]
    live = sum(1 for c in cards if c["live"])
    return {"live": live, "sold30": len(sold30), "sell_through": len(sold30) / (len(sold30) + live) if sold30 or live else None,
            "median_days": statistics.median(c["days"] for c in sold) if sold else None,
            "week_share": sum(1 for c in sold if c["days"] <= 7) / len(sold) if sold else None}


def findings(cards):
    """Pure-ish (patterns only). Short sentences for the clear patterns: used for the morning notification."""
    p = patterns(cards)
    out = []
    for r in p["rows"]:
        if abs(r["z"]) >= 2:
            out.append(f"{r['group']} ({r['by'].lower()}): {r['rate']:.0%} sold within a week against "
                       f"{r['rest']:.0%} for the rest ({r['listed']} listed)")
    return out


def daily():
    """Morning job: work out today's clear patterns, keep them (setting 'insights'), and return the ones that are new
    since the last run so the job can show them."""
    now = findings(own_cards())
    before = set((db.setting("insights") or {}).get("lines") or [])
    names = {s.split(":")[0] for s in before}
    new = [s for s in now if s.split(":")[0] not in names]
    db.set_setting("insights", {"at": datetime.datetime.now().isoformat(timespec="seconds"), "lines": now})
    return new
