"""Statistics: what sells, what gets looked at and doesn't, what the numbers on a listing led to, and you against
other sellers. Everything is worked out in core/insights.py from data the morning job collects; nothing here
changes anything on eBay."""
import pandas as pd
import streamlit as st

from core import db, ebay, insights, rank, traffic
from ui import stats_charts
from ui.common import header, section, tiles


@st.cache_data(ttl=600, show_spinner="Working out the statistics…")
def _load():
    cards = insights.own_cards()
    return cards, insights.peers(cards), insights.unsold(cards), insights.signs()


def _pct(x, digits=0):
    return "—" if x is None else f"{x:.{digits}%}"


def _table(rows, **kw):
    st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch", **kw)


def page():
    header("Statistics", "What sells, what gets looked at and doesn't, and how you compare with other sellers")
    cards, peers, unsold, signs = _load()
    if not cards:
        st.info("Nothing to measure yet: statistics start once cards are listed.")
        return
    t = db.setting("traffic") or {}
    shop, s = t.get("shop") or {}, insights.shop(cards)
    signed_in = bool(shop)
    tiles([("Sell-through, 30 days", _pct(s["sell_through"]), f"{s['sold30']} sold, {s['live']} still live"),
           ("Sold within a week", _pct(s["week_share"]), "of the cards that sold"),
           ("Typical days to sell", "—" if s["median_days"] is None else f"{s['median_days']:g}", "median of sold cards"),
           ("Views that end in a sale", f"{shop['conversion']:g} %" if shop.get("conversion") is not None else "—",
            f"{shop['sales']} sales from {shop['views']} views" if signed_in else "needs the eBay sign-in"),
           ("Opened when shown in search", f"{shop['ctr']:g} %" if shop.get("ctr") is not None else "—",
            f"shown {shop['seen']:,} times" if signed_in else "needs the eBay sign-in")])
    if not signed_in:
        st.info("Views, times shown in search and eBay's own comparison with similar sellers need one more eBay "
                "sign-in. In a terminal in the project folder run `.venv\\Scripts\\python get_ebay_token.py` and "
                "approve it in the browser. Everything else on this page works without it.")

    stats_charts.search_section(cards, rank.reasons())
    stats_charts.activity_section(cards)

    section("You and other sellers")
    lo, hi = insights.TYPICAL_CONVERSION
    rows = []
    if peers:
        rows.append({"Measure": "Listings sold per week", "You": _pct(peers["you"]["rate"]),
                     "Other sellers": f"{_pct(peers['new']['rate'])} for new listings, {_pct(peers['old']['rate'])} for older ones",
                     "What it shows": "Out of 100 listings on sale for a week, how many sell. Same cards as yours, "
                                      f"{peers['new']['n'] + peers['old']['n']:,} listings."})
    rows.append({"Measure": "Views that end in a sale", "You": f"{shop['conversion']:g} %" if shop.get("conversion") is not None else "after sign-in",
                 "Other sellers": f"about {lo:g} to {hi:g} % (rough guide)",
                 "What it shows": "Low with plenty of views means the price or condition puts buyers off."})
    rows.append({"Measure": "Opened when shown in search", "You": f"{shop['ctr']:g} %" if shop.get("ctr") is not None else "after sign-in",
                 "Other sellers": "no dependable figure published",
                 "What it shows": "Low means the first photo, title or price loses to the listings next to it."})
    compare, level = traffic.compare_rows(t.get("compare"))
    for what, rating, avg in compare:
        rows.append({"Measure": what, "You": f"rated {rating or '—'} by eBay", "Other sellers": f"average {avg} %" if avg else "—",
                     "What it shows": "eBay's own comparison with sellers like you. Low is good."})
    if level:
        rows.append({"Measure": "Seller level", "You": level, "Other sellers": "—", "What it shows": "eBay's rating of your account."})
    _table(rows)
    if peers:
        st.markdown("**Price against the other copies, and how fast it sells**")
        _table([{"Price with postage": b["band"], "Other sellers: sold per week": _pct(b["others"], 1),
                 "Their listings": b["others_n"], "Yours: sold per week": _pct(b["you"], 1) if b["you_n"] >= 5 else "—",
                 "Your listings": b["you_n"], "Yours live now": b["you_live"]} for b in peers["bands"]])
        st.caption("The typical price is the middle asking price, with postage, of the same card on eBay UK. Other "
                   "sellers' figures come from the listings this app follows to price your cards; a copy that is "
                   "listed and sold between two checks is never seen, so their real rates are somewhat higher. "
                   "The conversion range is what seller guides quote for eBay as a whole, not for trading cards.")

    section("What sells")
    p = insights.patterns(cards)
    st.caption(f"Of {p['listed']} cards listed at least {p['days']} days ago, {_pct(p['rate'])} sold within the week. "
               "A group is listed here when it differs from your other cards by more than luck would explain.")

    def group_rows(rs):
        return [{"Group": r["group"], "Kind": r["by"], "Listed": r["listed"], "Sold within a week": _pct(r["rate"]),
                 "Your other cards": _pct(r["rest"]),
                 "Days to sell": "—" if r["days"] is None else f"{r['days']:g}"} for r in rs]
    fast, slow = [r for r in p["rows"] if r["z"] >= 2], [r for r in p["rows"] if r["z"] <= -2][::-1]
    c1, c2 = st.columns(2)
    with c1:
        st.markdown("**Sell faster**")
        _table(group_rows(fast)) if fast else st.caption("No group stands out yet.")
    with c2:
        st.markdown("**Sell slower**")
        _table(group_rows(slow)) if slow else st.caption("No group stands out yet.")
    with st.expander("Every group"):
        _table(group_rows(sorted(p["rows"], key=lambda r: (r["by"], -r["rate"]))))
    st.markdown("**How long a listing has been up**")
    _table([{"Listing age": label, "Sold": sold, "Sold per week": _pct(rate)} for label, sold, _, rate in insights.age_rates(cards)])

    section(f"Unsold after a week ({len(unsold)})")
    counts = {}
    for c in unsold:
        counts[c["sign"]] = counts.get(c["sign"], 0) + 1
    _table([{"Sign": k, "Listings": n} for k, n in sorted(counts.items(), key=lambda kv: -kv[1])])
    stats_charts.worst_section(cards, unsold, rank.reasons())

    section("What the numbers led to")
    if signs["rows"]:
        _table([{"On the morning": sign, "Listing-mornings": n, "Sold within the next 7 days": _pct(rate, 1)}
                for sign, n, rate in signs["rows"]])
        st.caption(f"From {signs['mornings']} mornings of records since {signs['since']}: each morning's numbers for "
                   "each live listing, against whether it sold in the week after.")
    else:
        st.caption(f"Recording since {signs['since'] or 'the next morning run'}: {signs['mornings']} morning(s) so far. "
                   "After a week this shows how often a listing with, say, two watchers or fifteen views sold in the "
                   "following seven days, so you can tell which numbers mean a sale is coming.")
    last = (db.setting("insights") or {})
    if last.get("at"):
        st.caption(f"Last morning check: {last['at'][:16].replace('T', ' ')}.")
