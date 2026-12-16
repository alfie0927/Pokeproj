"""Interactive charts for the Statistics page: where your listings come up in eBay search, sales and watchers per
day, what sells by price, and the listings doing worst. They read the daily tables the morning job fills
(rank_daily, traffic_daily), so they move on by a day every morning. Hover any mark for its numbers.

Look: one theme for every chart (CHART_THEME) on the app's navy background. Colours were checked with the dataviz
validator against that background: search position is one blue ramp from bright (top of search) to deep (page 3+),
grey for 'not in the top 200'; 'nobody watching' is orange against blue for 'watched'."""
import datetime

import altair as alt
import pandas as pd
import streamlit as st

from core import db, ebay, insights, rank
from ui.common import section

SURFACE, INK, MUTED, GRID = "#0D1B4C", "#F3F6FF", "#A9B6E3", "#22357A"
BLUE, ORANGE = "#338ced", "#e76624"
BANDS = ["Top 10", "Rest of page 1", "Page 2", "Page 3 or lower", "Not in the top 200"]
BAND_COLOURS = ["#84b9f3", "#519ced", "#2370cd", "#1757ac", "#5b6787"]
NOT_FOUND = 250   # where 'not in the top 200' sits on the position axis
FONT = "Nunito, system-ui, sans-serif"


def _theme():
    return {"config": {
        "background": "transparent", "font": FONT, "padding": {"top": 8, "right": 12, "bottom": 4, "left": 4},
        "view": {"stroke": None},
        "axis": {"labelColor": MUTED, "titleColor": MUTED, "labelFontSize": 12, "titleFontSize": 12,
                 "titleFontWeight": 600, "gridColor": GRID, "gridWidth": 1, "domain": False, "ticks": False,
                 "labelPadding": 6, "titlePadding": 10},
        "axisX": {"grid": False}, "axisBand": {"grid": False},
        "legend": {"labelColor": INK, "titleColor": MUTED, "labelFontSize": 12, "orient": "top", "title": None,
                   "symbolType": "circle", "symbolSize": 90},
        "title": {"color": INK, "fontSize": 15, "fontWeight": 600, "anchor": "start", "offset": 10,
                  "subtitleColor": MUTED, "subtitleFontSize": 12},
        "bar": {"cornerRadiusEnd": 4},
        "line": {"strokeWidth": 2, "strokeCap": "round", "strokeJoin": "round"},
        "point": {"size": 70, "filled": True, "stroke": SURFACE, "strokeWidth": 2},
        "circle": {"size": 70, "stroke": SURFACE, "strokeWidth": 2},
        "text": {"color": INK, "fontSize": 12, "font": FONT},
        "rule": {"color": MUTED}}}


alt.themes.register("pokeproj", _theme)
alt.themes.enable("pokeproj")


def _chart(c, key=None):
    """Draw a chart. With key: clicks on the chart's 'pick' selection come back (the rows clicked), else []."""
    if not key:
        st.altair_chart(c, use_container_width=True, theme=None)
        return []
    ev = st.altair_chart(c, use_container_width=True, theme=None, key=key, on_select="rerun", selection_mode=["pick"])
    return ((ev or {}).get("selection") or {}).get("pick") or []


def _hover(fields):
    return alt.selection_point(fields=fields, on="pointerover", clear="pointerout", empty=False)


def _crosshair(base, x, layers, tip, height, zoom=True):
    """A time chart with a vertical crosshair that follows the pointer, a dot on each line at that day and the
    day's numbers in the tooltip; with zoom, drag to pan and scroll to zoom the days (off for bars: Vega hides bars
    on a time axis bound to zoom)."""
    near = alt.selection_point(fields=["day"], nearest=True, on="pointerover", clear="pointerout", empty=False)
    hit = base.mark_rule(strokeWidth=24, opacity=0).encode(x=x, tooltip=tip).add_params(near)
    rule = base.mark_rule(color=MUTED, strokeWidth=1).encode(x=x).transform_filter(near)
    chart = alt.layer(*layers, rule, hit)
    if zoom:
        chart = chart.add_params(alt.selection_interval(bind="scales", encodings=["x"]))
    return chart.properties(height=height)


def _band(r):
    if r is None or pd.isna(r):
        return BANDS[4]
    return BANDS[0] if r <= 10 else BANDS[1] if r <= rank.PAGE else BANDS[2] if r <= 2 * rank.PAGE else BANDS[3]


@st.cache_data(ttl=600, show_spinner=False)
def _ranks():
    r = pd.DataFrame([dict(x) for x in db.q("SELECT * FROM rank_daily")],
                     columns=["day", "listing_id", "query", "rank", "total", "cheaper_above", "price"])
    r["Where"] = [_band(x) for x in r["rank"]]
    return r


@st.cache_data(ttl=600, show_spinner=False)
def _traffic():
    return pd.DataFrame([dict(x) for x in db.q("SELECT * FROM traffic_daily")],
                        columns=["day", "listing_id", "seen", "views", "watchers", "price"])


def _hbars(df, y, x, title, subtitle, xtitle, colour=None, fmt=",.0f", order=None, pick=False):
    """Horizontal bars with the value at each tip, a value axis with gridlines, and a highlight under the pointer.
    colour: one hex, or None to colour by BANDS. pick: a click selects a bar (read back by _chart with a key)."""
    hover = _hover([y])
    base = alt.Chart(df, title=alt.Title(title, subtitle=subtitle)).encode(
        y=alt.Y(f"{y}:N", sort=order or "-x", title=None, axis=alt.Axis(labelColor=INK, labelLimit=220)),
        x=alt.X(f"{x}:Q", title=xtitle, axis=alt.Axis(format=fmt, grid=True, tickCount=5),
                scale=alt.Scale(domainMax=float(df[x].max()) * 1.12 if len(df) and df[x].max() > 0 else None)))
    bars = base.mark_bar(size=22, cursor="pointer" if pick else "default").encode(
        color=alt.value(colour) if colour else alt.Color(f"{y}:N", scale=alt.Scale(domain=BANDS, range=BAND_COLOURS),
                                                         legend=None),
        opacity=alt.condition(hover, alt.value(1), alt.value(0.8)),
        stroke=alt.condition(hover, alt.value(INK), alt.value(None)),
        tooltip=[alt.Tooltip(f"{y}:N", title=" "), alt.Tooltip(f"{x}:Q", format=fmt, title=x)]).add_params(hover)
    if pick:
        bars = bars.add_params(alt.selection_point(fields=[y], name="pick", on="click"))
    labels = base.mark_text(align="left", dx=6, color=INK).encode(text=alt.Text(f"{x}:Q", format=fmt))
    return (bars + labels).properties(height=36 * len(df) + 50)


def _listing_table(rows):
    st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch", column_config={
        "Price": st.column_config.NumberColumn(format="£%.2f"),
        "Market": st.column_config.NumberColumn(format="£%.2f"),
        "Card": st.column_config.TextColumn(width="medium"),
        "Why": st.column_config.TextColumn(width="large"),
        "Listing": st.column_config.LinkColumn(display_text="Open ↗")})


def search_section(cards, why=None):
    """why: {listing id: why it sits low} from rank.reasons()."""
    section("Where your cards come up in search")
    ranks, why = _ranks(), why or {}
    if ranks.empty:
        st.caption("The first search check runs with tomorrow morning's job.")
        return
    day = ranks["day"].max()
    today = ranks[ranks["day"] == day]
    on1 = int((today["rank"] <= rank.PAGE).sum())
    st.caption(f"Every live card searched on eBay UK the way a buyer types it (e.g. *Charizard ex 183*), in eBay's "
               f"default Best Match order, on {day}. eBay tailors Best Match a little to each buyer, so a real buyer "
               "may see you a few places up or down. **Click a bar or a dot** to list those listings.")

    by = {c["listing_id"]: c for c in cards if c["live"]}
    t = today.assign(
        Card=[by.get(i, {}).get("title", "") for i in today["listing_id"]],
        num=[by.get(i, {}).get("id") for i in today["listing_id"]],
        Days=[by.get(i, {}).get("days") for i in today["listing_id"]],
        Watchers=[by.get(i, {}).get("watchers") or 0 for i in today["listing_id"]],
        market=[by.get(i, {}).get("market") for i in today["listing_id"]],
        Position=today["rank"].fillna(NOT_FOUND))
    t["vs_market"] = [(p / m - 1) if m else None for p, m in zip(t["price"], t["market"])]
    t["Interest"] = ["Watched" if w else "Nobody watching" for w in t["Watchers"]]

    def rows(sub):
        return [{"#": r.num, "Card": r.Card, "Position": "not found" if pd.isna(r.rank) else str(int(r.rank)),
                 "Price": r.price, "Market": r.market, "Watchers": r.Watchers, "Days": r.Days,
                 "Why": why.get(r.listing_id) or ("on the first page" if r.Position <= rank.PAGE else ""),
                 "Listing": ebay.listing_url(r.listing_id)} for r in sub.sort_values("Position").itertuples()]

    c1, c2 = st.columns(2)
    with c1:
        counts = t.groupby("Where").size().reindex(BANDS, fill_value=0).reset_index(name="Listings")
        picked = _chart(_hbars(counts, "Where", "Listings", f"{on1} of {len(t)} on the first page",
                               f"Median position {today['rank'].median():.0f} · {rank.PAGE} results to a page",
                               "Live listings", order=BANDS, pick=True), key="band_pick")
    with c2:
        hist = ranks.groupby(["day", "Where"]).size().reset_index(name="Listings")
        hist["Share"] = hist["Listings"] / hist.groupby("day")["Listings"].transform("sum")
        focus = alt.selection_point(fields=["Where"], bind="legend", on="pointerover", clear="pointerout")
        _chart(alt.Chart(hist, title=alt.Title("Day by day", subtitle="Share of live listings in each place")).mark_bar(
            size=22, cornerRadiusEnd=0, stroke=SURFACE, strokeWidth=2).encode(
            x=alt.X("day:O", title="Day", axis=alt.Axis(labelAngle=0, labelExpr="timeFormat(toDate(datum.value), '%d %b')")),
            y=alt.Y("Share:Q", title="Share of live listings", stack="normalize",
                    axis=alt.Axis(format="%", tickCount=5)),
            color=alt.Color("Where:N", scale=alt.Scale(domain=BANDS, range=BAND_COLOURS),
                            legend=alt.Legend(orient="bottom", columns=3)),
            opacity=alt.condition(focus, alt.value(1), alt.value(0.3)),
            order=alt.Order("order:Q"),
            tooltip=[alt.Tooltip("day:T", format="%d %b", title="Day"), alt.Tooltip("Where:N", title="Place"),
                     "Listings:Q", alt.Tooltip("Share:Q", format=".0%")]
        ).transform_calculate(order=f"indexof({BANDS}, datum.Where)").add_params(focus).properties(height=280))
    band = picked[0].get("Where") if picked else None
    if band:
        st.markdown(f"**{band}: {int((t['Where'] == band).sum())} listing(s)**")
        _listing_table(rows(t[t["Where"] == band]))

    legend = alt.selection_point(fields=["Interest"], bind="legend")
    hover = _hover(["listing_id"])
    pts = t.dropna(subset=["vs_market"])
    base = alt.Chart(pts, title=alt.Title(
        "Search position against price", subtitle="Each dot is a live listing; bottom left is where you want to be. "
                                                  "Scroll to zoom, drag to move, double-click to reset."))
    dots = base.mark_circle(cursor="pointer").encode(
        x=alt.X("Position:Q", scale=alt.Scale(type="log", domain=[1, NOT_FOUND + 40], nice=False),
                title="Position in eBay search (log scale)",
                axis=alt.Axis(values=[1, 2, 5, 10, 20, 60, 120, NOT_FOUND], grid=True,
                              labelExpr=f"datum.value == {NOT_FOUND} ? 'not found' : datum.value")),
        y=alt.Y("vs_market:Q", title="Your price against market", axis=alt.Axis(format="+%", tickCount=6),
                scale=alt.Scale(clamp=True, domain=[-0.6, 1.0])),
        color=alt.Color("Interest:N", scale=alt.Scale(domain=["Watched", "Nobody watching"], range=[BLUE, ORANGE]),
                        legend=alt.Legend(title="Click to show one group")),
        size=alt.condition(hover, alt.value(260), alt.value(70)),
        opacity=alt.condition(legend, alt.value(0.9), alt.value(0.1)),
        tooltip=[alt.Tooltip("Card:N"), alt.Tooltip("price:Q", format=",.2f", title="Price £"),
                 alt.Tooltip("vs_market:Q", format="+.0%", title="Against market"), alt.Tooltip("rank:Q", title="Position"),
                 alt.Tooltip("total:Q", format=",", title="Search results"),
                 alt.Tooltip("cheaper_above:Q", title="Cheaper listings above"), "Watchers:Q",
                 alt.Tooltip("Days:Q", title="Days listed"), alt.Tooltip("query:N", title="Searched for")]
    ).add_params(legend, hover, alt.selection_point(fields=["listing_id"], name="pick", on="click"),
                 alt.selection_interval(bind="scales"))
    page1 = alt.Chart(pd.DataFrame({"x": [rank.PAGE], "label": ["end of page 1"]}))
    market = alt.Chart(pd.DataFrame({"y": [0], "label": ["market price"]}))
    refs = (page1.mark_rule(strokeDash=[6, 4], strokeWidth=1.5).encode(x="x:Q")
            + page1.mark_text(align="left", dx=5, baseline="top", color=MUTED).encode(x="x:Q", y=alt.value(4), text="label:N")
            + market.mark_rule(strokeDash=[6, 4], strokeWidth=1.5).encode(y="y:Q")
            + market.mark_text(align="left", dy=-8, color=MUTED).encode(y="y:Q", x=alt.value(6), text="label:N"))
    picked = _chart(alt.layer(dots, refs).properties(height=440), key="dot_pick")
    ids = {p.get("listing_id") for p in picked}
    if ids:
        _listing_table(rows(t[t["listing_id"].isin(ids)]))

    share = t.groupby("Where")["Watchers"].apply(lambda w: (w > 0).mean()).reindex(BANDS).dropna().reset_index(name="Watched")
    _chart(_hbars(share, "Where", "Watched", "How often a listing has a watcher", "By where it comes up in search",
                  "Listings with at least one watcher", colour=BLUE, fmt=".0%", order=BANDS))


def activity_section(cards):
    section("Sales and interest, day by day")
    c1, c2 = st.columns(2)
    sold = pd.DataFrame([{"day": datetime.date.fromisoformat(c["listed"]) + datetime.timedelta(days=c["days"]),
                          "price": c["price"]} for c in cards if c["sold"]])
    with c1:
        if not sold.empty:
            s = sold.groupby("day").agg(Sold=("price", "size"), Takings=("price", "sum")).reset_index()
            s = s.set_index("day").reindex(pd.date_range(s["day"].min(), s["day"].max()), fill_value=0) \
                 .rename_axis("day").reset_index()
            s["Average"] = s["Sold"].rolling(7, min_periods=1).mean()
            base = alt.Chart(s, title=alt.Title("Cards sold per day", subtitle="Bars: each day · line: 7-day average · "
                                                                               "hover a day for its numbers"))
            x = alt.X("day:T", title="Day", axis=alt.Axis(format="%d %b", tickCount=7))
            tip = [alt.Tooltip("day:T", format="%a %d %b", title="Day"), alt.Tooltip("Sold:Q", title="Cards sold"),
                   alt.Tooltip("Takings:Q", format=",.2f", title="Takings £"),
                   alt.Tooltip("Average:Q", format=".1f", title="7-day average")]
            bars = base.mark_bar(size=10, color=BLUE, opacity=0.6).encode(
                x=x, y=alt.Y("Sold:Q", title="Cards sold", axis=alt.Axis(tickCount=5, tickMinStep=1)))
            line = base.mark_line(color=INK).encode(x=x, y="Average:Q")
            _chart(_crosshair(base, x, [bars, line], tip, 280, zoom=False))
    with c2:
        tr = _traffic()
        if tr.empty:
            st.caption("Watchers are recorded from the next morning run.")
        else:
            w = tr.groupby("day").agg(Watchers=("watchers", "sum"), Live=("listing_id", "size"),
                                      Watched=("watchers", lambda x: int((x > 0).sum()))).reset_index()
            w["day"] = pd.to_datetime(w["day"])
            base = alt.Chart(w, title=alt.Title("Watchers on your live listings", subtitle="All watchers added up, each morning"))
            x = alt.X("day:T", title="Day", axis=alt.Axis(format="%d %b", values=list(w["day"]) if len(w) <= 8 else None,
                                                          tickCount=7))
            y = alt.Y("Watchers:Q", title="Watchers", scale=alt.Scale(zero=True), axis=alt.Axis(tickCount=5))
            tip = [alt.Tooltip("day:T", format="%a %d %b", title="Day"), "Watchers:Q",
                   alt.Tooltip("Watched:Q", title="Listings watched"), alt.Tooltip("Live:Q", title="Live listings")]
            _chart(_crosshair(base, x, [base.mark_area(color=BLUE, opacity=0.1).encode(x=x, y=y),
                                        base.mark_line(color=BLUE).encode(x=x, y=y),
                                        base.mark_point(color=BLUE).encode(x=x, y=y)], tip, 280))

    p = insights.patterns(cards, min_n=1)
    price = pd.DataFrame([r for r in p["rows"] if r["by"] == "Price"])
    if not price.empty:
        price = price.rename(columns={"group": "Price", "rate": "Sold within a week"})
        _chart(_hbars(price, "Price", "Sold within a week", "Share sold within a week, by price",
                      f"Of the {p['listed']} cards listed at least a week ago", "Sold within a week of listing",
                      colour=BLUE, fmt=".0%", order=[label for _, label in insights.PRICE_BANDS]))


def worst_section(cards, unsold, why=None):
    """why: {listing id: reason a buried listing sits low} from rank.reasons()."""
    section("Listings doing worst")
    ranks, why = _ranks(), why or {}
    latest = {}
    if not ranks.empty:
        today = ranks[ranks["day"] == ranks["day"].max()]
        latest = {i: None if pd.isna(r) else int(r) for i, r in zip(today["listing_id"], today["rank"])}
    rows = []
    for c in unsold:
        pos = latest.get(c["listing_id"])
        buried = c["listing_id"] in latest and (pos is None or pos > rank.PAGE)
        score = c["days"] + (30 if buried else 0) + (20 if not c.get("watchers") else -40)
        rows.append({"_score": score, "#": c["id"], "Card": c["title"], "Days": c["days"], "Price": c["price"],
                     "Market": c.get("market"),
                     "Position": ("not found" if c["listing_id"] in latest else "—") if pos is None else str(pos),
                     "Watchers": c.get("watchers") or 0,
                     "Why": why.get(c["listing_id"]) or c["shows"], "Listing": ebay.listing_url(c["listing_id"])})
    rows.sort(key=lambda r: -r["_score"])
    st.caption("Up a week or more and not sold, worst first: the longer it's been up, the lower it sits in search and "
               "the fewer watchers, the higher it comes.")
    _listing_table([{k: v for k, v in r.items() if k != "_score"} for r in rows[:25]])

    live = {f"#{c['id']} {c['title']}": c["listing_id"] for c in sorted(cards, key=lambda c: -c["days"]) if c["live"]}
    worst = next((k for k in live if rows and k.startswith(f"#{rows[0]['#']} ")), None)
    pick = st.selectbox("One listing over time", list(live), index=list(live).index(worst) if worst else 0)
    lid = live.get(pick)
    tr = _traffic()
    h = pd.merge(ranks[ranks["listing_id"] == lid][["day", "rank", "price"]],
                 tr[tr["listing_id"] == lid][["day", "watchers"]], on="day", how="outer").sort_values("day")
    if h.empty:
        st.caption("No daily records for this listing yet.")
        return
    h["day"] = pd.to_datetime(h["day"])
    h["Position"] = h["rank"].fillna(NOT_FOUND)
    x = alt.X("day:T", title="Day", axis=alt.Axis(format="%d %b", values=list(h["day"]) if len(h) <= 6 else None, tickCount=4))
    tip = [alt.Tooltip("day:T", format="%a %d %b", title="Day"), alt.Tooltip("rank:Q", title="Position"),
           alt.Tooltip("price:Q", format=",.2f", title="Price £"), alt.Tooltip("watchers:Q", title="Watchers")]
    near = alt.selection_point(fields=["day"], nearest=True, on="pointerover", clear="pointerout", empty=False)

    def small(y, title):
        b = alt.Chart(h, title=alt.Title(title)).encode(x=x)
        return alt.layer(b.mark_line(color=BLUE).encode(y=y), b.mark_point(color=BLUE).encode(y=y),
                         b.mark_rule(color=MUTED).transform_filter(near),
                         b.mark_rule(strokeWidth=24, opacity=0).encode(tooltip=tip).add_params(near)
                         ).properties(width=300, height=190)
    _chart(alt.hconcat(
        small(alt.Y("Position:Q", title="Position (top = best)", scale=alt.Scale(reverse=True, zero=False), axis=alt.Axis(
            tickCount=4, tickMinStep=1, labelExpr=f"datum.value == {NOT_FOUND} ? 'not found' : format(datum.value, 'd')")),
            "Search position"),
        small(alt.Y("price:Q", title="Price", scale=alt.Scale(zero=False),
                    axis=alt.Axis(labelExpr="'£' + format(datum.value, ',.2f')", tickCount=4)), "Price"),
        small(alt.Y("watchers:Q", title="Watchers", scale=alt.Scale(zero=True), axis=alt.Axis(tickCount=4, tickMinStep=1)),
              "Watchers"), spacing=40))
