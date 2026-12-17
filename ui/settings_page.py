"""Settings: pricing defaults, postage, eBay policies, item location, data refresh."""
import os

import streamlit as st

from core import db, ebay, labels, prices, sheet, vision
from ui.common import env_pills, header, limits, money, section


def page():
    header("Settings", "Pricing defaults, postage, eBay policies and your item location", env_pills())
    missing = [k for k in ("EBAY_APP_ID", "EBAY_CERT_ID") if not os.environ.get(k)]
    if missing:
        st.warning("Missing in .streamlit/secrets.toml: " + ", ".join(missing))
    section("Pricing & listing defaults")
    with st.form("prefs", border=True):
        c1, c2, c3 = st.columns(3)
        vals = {
            "start_pct": c1.number_input("New listings start at % of market", 50.0, 200.0, float(db.setting("start_pct")),
                                         5.0, help="100 = market, 110 = 10 % above. The weekly steps then take it to market "
                                                   "after a week and lower it from there."),
            "pct_below": c1.number_input("'Cheapest listing' pricing: X % below", 0.0, 90.0, float(db.setting("pct_below"))),
            "postage": c1.number_input("Postage you charge buyers £", 0.0, 50.0, float(db.setting("postage")),
                                       help="Match your eBay postage policy (0 for free postage). Suggested prices "
                                            "compare totals, so this is taken off the suggested item price."),
            "tracked_over": c1.number_input("Use the tracked policy from item price £", 0.0, 10000.0,
                                            float(db.setting("tracked_over")), 1.0,
                                            help="Only if a tracked postage policy is chosen under eBay business policies."),
            "postage_tracked": c1.number_input("Tracked postage you charge buyers £", 0.0, 50.0,
                                               float(db.setting("postage_tracked")),
                                               help="Match the price in your tracked postage policy."),
            "cheap_under": c1.number_input("Use the cheap-card policy under item price £", 0.0, 1000.0,
                                           float(db.setting("cheap_under")), 0.5,
                                           help="Only if a cheap-card postage policy is chosen under eBay business policies."),
            "postage_cheap": c1.number_input("Cheap-card postage you charge buyers £", 0.0, 50.0,
                                             float(db.setting("postage_cheap")),
                                             help="Match the price in your cheap-card postage policy."),
            "postage_cost": c1.number_input("Your cost to post a 2nd Class letter £", 0.0, 20.0,
                                            float(db.setting("postage_cost")), 0.01,
                                            help="Taken once per order from sold figures (spreadsheet column D). "
                                                 "Tracked / next day / international orders: what the buyer paid."),
            "packing_cost": c1.number_input("Packing cost per order £", 0.0, 20.0,
                                            float(db.setting("packing_cost")), 0.01,
                                            help="Sleeves, toploaders, envelope: taken once per order, however "
                                                 "many cards are in it."),
            "ebay_username": c1.text_input("Your eBay username", db.setting("ebay_username"),
                                           help="Your own listings are excluded from 'cheapest listing'."),
            "stale_hours": c3.number_input("Refresh asking prices after (hours)", 1, 720, int(db.setting("stale_hours"))),
            "eur_gbp": c3.number_input("EUR→GBP rate (Cardmarket EU reference only)", 0.5, 1.5, float(db.setting("eur_gbp"))),
            "usd_gbp": c3.number_input("USD→GBP rate (One Piece card values from TCGplayer)", 0.5, 1.5, float(db.setting("usd_gbp"))),
            "browse_budget": c3.number_input("eBay Browse calls per day the app may use", 500, 5000,
                                             int(db.setting("browse_budget")), 100,
                                             help="eBay's free limit is 5,000/day. The daily refresh, deal scanner "
                                                  "and 6-hourly checks stop at this number."),
            "search_listing_only": c3.toggle("Use eBay searches only for listing", bool(db.setting("search_listing_only")),
                                             help="On: the deal scanner, auction checks, 6-hourly checks and the "
                                                  "daily refresh make no eBay searches, so the whole allowance prices "
                                                  "the cards you list (about 10 searches a card)."),
            "postcode": c3.text_input("Item location postcode", db.setting("postcode")),
            "best_offer": c2.toggle("Best Offer on new listings", bool(db.setting("best_offer")),
                                    help="Applies to cards posted from now on."),
            "bo_answer_pct": c2.number_input("Accept offers from % of price, decline the rest", 50.0, 99.0,
                                             float(db.setting("bo_answer_pct")), 1.0,
                                             help="eBay answers every offer straight away, so none expire waiting for "
                                                  "you. Never under your profit floor. Live listings are updated in "
                                                  "the next morning run."),
            "stale_days": c2.number_input("Flag live listings unsold after (days)", 1, 365,
                                          int(db.setting("stale_days"))),
        }
        vals["footer"] = st.text_area("Description footer", db.setting("footer"))
        if st.form_submit_button("Save settings", type="primary"):
            for k, v in vals.items():
                db.set_setting(k, v)
            st.success("Saved")
    c1, c2 = st.columns(2)
    with c1.container(border=True):
        st.markdown("**eBay business policies**")
        if st.button("Load my policies from eBay"):
            try:
                st.session_state.policies = ebay.policies()
            except Exception as e:
                st.error(str(e))
        pol = st.session_state.get("policies")
        if pol:
            with st.form("pol", border=False):
                picks = {}
                for kind in ("fulfillment", "payment", "return"):
                    opts = pol[kind]
                    cur = db.setting(f"{kind}_policy")
                    names = list(opts)
                    idx = next((i for i, n in enumerate(names) if opts[n] == cur), 0)
                    picks[kind] = st.selectbox({"fulfillment": "Postage"}.get(kind, kind.title()), names, index=idx) if names else None
                tracked_opts = ["(none)"] + list(pol["fulfillment"])
                cur = db.setting("tracked_policy")
                tracked = st.selectbox(f"Tracked postage, from £{float(db.setting('tracked_over')):g}", tracked_opts,
                                       index=next((i for i, n in enumerate(tracked_opts) if pol["fulfillment"].get(n) == cur), 0),
                                       help="Optional. Listings at or above the price set under Pricing & listing "
                                            "defaults use this policy; cheaper ones use Postage above.")
                cur = db.setting("cheap_policy")
                cheap = st.selectbox(f"Cheap-card postage, under £{float(db.setting('cheap_under')):g}", tracked_opts,
                                     index=next((i for i, n in enumerate(tracked_opts) if pol["fulfillment"].get(n) == cur), 0),
                                     help="Optional. Cheaper postage for cards under the price set under Pricing & "
                                          "listing defaults, so they rank higher in search. The morning job moves "
                                          "live listings onto it.")
                if st.form_submit_button("Use these policies"):
                    for kind, n in picks.items():
                        if n:
                            db.set_setting(f"{kind}_policy", pol[kind][n])
                    db.set_setting("tracked_policy", pol["fulfillment"].get(tracked, ""))
                    db.set_setting("cheap_policy", pol["fulfillment"].get(cheap, ""))
                    st.success("Saved")
    with c2.container(border=True):
        st.markdown("**Item location & account**")
        if st.button("Create / check inventory location"):
            try:
                ebay.ensure_location(db.setting("location_key"), db.setting("postcode"))
                st.success("Location ready")
            except Exception as e:
                st.error(str(e))
        lim = limits(fresh=st.button("Check selling limits"))
        if lim:
            st.caption(f"Listings left this period: **{lim.get('items_left')}** · value left {money(lim.get('value_left'))}")
    section("Data")
    c1, c2 = st.columns(2)
    with c1.container(border=True):
        st.markdown("**Daily refresh**")
        st.caption("Snapshots UK prices, checks which followed listings sold, refreshes sealed EV. Schedule "
                   "`refresh_daily.py` (see README) so it runs while the app is closed. Last run: "
                   + (db.setting("last_refresh", "") or "never")[:16].replace("T", " "))
        if st.button("Run daily refresh now"):
            import refresh_daily
            with st.spinner("Refreshing… (a few minutes)"):
                try:
                    refresh_daily.main()
                    st.success("Done")
                except Exception as e:
                    st.error(str(e))
    with c2.container(border=True):
        st.markdown("**Your own sales**")
        st.caption("Adds cards you sold through this app to the sold-price history (needs the sell.fulfillment scope).")
        if st.button("Sync my sold orders"):
            try:
                st.success(f"Added {prices.sync_own_sales()} of your sales")
                if msg := sheet.sync_quiet():
                    st.info(msg)
            except Exception as e:
                st.error(str(e))
    with st.container(border=True):
        st.markdown("**Excel spreadsheet**")
        wbp = sheet.workbook_path()
        st.caption(f"Workbook: **{wbp.name if wbp else 'none found'}** · sheet **{sheet.SHEET}** · every card this "
                   "app posts gets a row (A card, B buy price from Inventory, C listing price, D sold price, E the eBay "
                   "SKU so the row is found again). A row you typed yourself with the same card name is used instead "
                   "of adding a new one. Your buy and sold figures are never overwritten. A dated backup goes to "
                   "data/sheet_backups before the first change each day.")
        last = db.setting("sheet_last")
        if last:
            st.caption(f"Last update {last['at'].replace('T', ' ')}: {last['msg']}")
        s1, s2, s3 = st.columns([2, 2, 3])
        auto = s1.toggle("Update automatically", bool(db.setting("sheet_auto")),
                         help="After posting, price pushes, syncing your sold orders and the daily refresh.")
        if auto != bool(db.setting("sheet_auto")):
            db.set_setting("sheet_auto", auto)
        path_in = s3.text_input("Workbook path (blank = the .xlsm in the project folder)", db.setting("sheet_path"))
        if path_in != db.setting("sheet_path"):
            db.set_setting("sheet_path", path_in.strip().strip('"'))
        if s2.button("Update spreadsheet now"):
            with st.spinner("Writing to Excel…"):
                try:
                    st.success(sheet.sync())
                except Exception as e:
                    st.error(f"Couldn't update the spreadsheet: {e}")
    with st.container(border=True):
        st.markdown("**Selling fast without losing money**")
        st.caption("Your profit floor = what a card cost you (Inventory), or your buy % of market, plus your minimum "
                   "profit. Prices, stale-listing suggestions and Best Offer auto-accept/decline never go under "
                   "it. The weekly price drops and offers don't look at it.")
        f1, f2, f4 = st.columns(3)
        for col, key, label, lo, hi in ((f1, "buy_pct", "You buy at % of market", 10.0, 100.0),
                                        (f2, "min_profit_pct", "Minimum profit %", 0.0, 100.0)):
            v = col.number_input(label, lo, hi, float(db.setting(key)), 1.0, key=f"set_{key}")
            if v != float(db.setting(key)):
                db.set_setting(key, v)
        auto = f4.toggle("Weekly price drops & offers", bool(db.setting("watcher_offers_auto")),
                         help="Each morning, cards listed from 15 Dec 2026 (they start at 100 % of market): unsold after "
                              "a week -> set to that day's market; two weeks -> 5 % lower; three weeks -> another 5 %; "
                              "from four weeks watchers get an offer 5 % off every week. Cards listed before: 5 % lower "
                              "after one and two weeks, watchers offered 5 % off after three, then 10 % off every week. "
                              "Off: nothing happens by itself; List cards has a button.")
        if auto != bool(db.setting("watcher_offers_auto")):
            db.set_setting("watcher_offers_auto", auto)
        t1, t2 = st.columns(2)
        thank = t1.toggle("Thank buyers & ask for feedback", bool(db.setting("thank_buyers_auto")),
                          help="The daily refresh sends each buyer one eBay message: thanks for buying, please leave "
                               "feedback if you haven't. Once per order; a buyer is messaged at most once a month.")
        if thank != bool(db.setting("thank_buyers_auto")):
            db.set_setting("thank_buyers_auto", thank)
        days = t2.number_input("…days after they buy", 1, 25, int(db.setting("thank_after_days")), 1, key="set_thank_days")
        if days != int(db.setting("thank_after_days")):
            db.set_setting("thank_after_days", days)
        u1, u2 = st.columns(2)
        fb = u1.toggle("Leave buyers positive feedback", bool(db.setting("feedback_auto")),
                       help="The morning run leaves each buyer positive feedback once they've paid. Not for orders "
                            "that were cancelled, refunded or have an open return or not-received claim.")
        if fb != bool(db.setting("feedback_auto")):
            db.set_setting("feedback_auto", fb)
        ma = u2.toggle("Alert me to buyer questions", bool(db.setting("message_alerts")),
                       help="Checked every 15 minutes while the app runs: a Windows notification for each new "
                            "unanswered question. The app never answers for you.")
        if ma != bool(db.setting("message_alerts")):
            db.set_setting("message_alerts", ma)
        b, m = float(db.setting("buy_pct")), float(db.setting("min_profit_pct"))
        st.caption(f"Floor now: **{b:g} % of market + {m:g} % = {b * (1 + m / 100):.0f} % of market** "
                   "for cards without a recorded cost.")
    with st.container(border=True):
        st.markdown("**Photo watcher (iCloud 'pokemon' folder)**")
        import watch_photos
        found = watch_photos.find_folder()
        st.caption("watch_photos.py turns photos added to your iCloud “pokemon” shared album into drafts every "
                   "minute, using the pricing and spreadsheet choices from List cards (see README to start it at "
                   f"logon). Folder: **{found or 'not found yet: install iCloud for Windows and turn on Shared Albums'}**.")
        log = watch_photos.LOG
        if log.exists():
            st.caption("Last: " + (log.read_text(encoding="utf-8", errors="replace").strip().splitlines() or [""])[-1][:200])
        wf = st.text_input("Album folder (blank = find the iCloud 'pokemon' folder)", db.setting("watch_folder"))
        if wf != db.setting("watch_folder"):
            db.set_setting("watch_folder", wf.strip().strip('"'))
    with st.container(border=True):
        st.markdown("**Address labels**")
        st.caption("When something sells on eBay, a label-sized PDF with the buyer's address (and your return "
                   "address) is emailed to you within about 2 minutes. Print at actual size and add stamps. Sales from "
                   "before you turn this on are skipped. Needs SMTP_USER and SMTP_PASSWORD in secrets.toml.")
        if not (os.environ.get("SMTP_USER") and os.environ.get("SMTP_PASSWORD")):
            st.warning("Email isn't set up yet: add SMTP_USER and SMTP_PASSWORD (a Gmail app password) to "
                       ".streamlit/secrets.toml, then restart the app.")
        last = db.setting("label_last")
        if last:
            st.caption(f"Last check {last['at'].replace('T', ' ')}: {last['msg']}")
        l1, l2 = st.columns([2, 3])
        on = l1.toggle("Email a label when something sells", bool(db.setting("label_auto")))
        if on != bool(db.setting("label_auto")):
            db.set_setting("label_auto", on)
        ret = l2.text_input("Return address (one line, printed small at the top)", db.setting("return_address"))
        if ret != db.setting("return_address"):
            db.set_setting("return_address", ret.strip())
        if l1.button("Email me a test label"):
            try:
                labels.send("Test label", "Print at actual size to check it fits your labels.",
                            [("test label.pdf", labels.render(["A. Buyer", "1 Example Street", "Sample Town",
                                                                "AB1 2CD"], ret.strip(), "eBay 000"))])
                st.success("Test label sent.")
            except Exception as e:
                st.error(f"Couldn't send: {e}")
    section("eBay price data")
    c1, c2 = st.columns(2)
    with c1.container(border=True):
        st.markdown("**Followed cards & sales**")
        pri = {r["priority"]: r["n"] for r in db.q("SELECT priority, COUNT(*) n FROM followed GROUP BY priority")}
        week = db.q("SELECT source, COUNT(*) n FROM sales WHERE sold_at >= date('now', '-7 day') GROUP BY source")
        st.caption(f"Browse calls today **{prices.calls_today():,} / {int(db.setting('browse_budget')):,}** · followed: "
                   f"**{pri.get(3, 0)}** watched/draft/deal (every 6 h), **{pri.get(2, 0)}** viewed, "
                   f"**{pri.get(1, 0)}** seen by the scanner (daily, as budget allows)")
        st.caption("Sales confirmed in the last 7 days: "
                   + (", ".join(f"**{r['n']}** {r['source']}" for r in week) or "none yet: they appear as followed "
                      "listings end (the daily refresh checks them)"))
        cm = db.setting("cond_mults")
        rows = {lo: r for lo, r in cm["bands"]} if cm else prices.COND_DEFAULT
        bands = list(rows)
        st.caption("Played copies, share of the NM price (learned daily from UK listings"
                   + (f", {cm['cards']} cards, {cm['at']}" if cm else "") + "): "
                   + " · ".join(f"NM £{lo}" + (f"–{bands[i + 1]}" if i + 1 < len(bands) else "+")
                                + f": LP {r['LP']:.0%}, MP {r['MP']:.0%}, HP {r['HP']:.0%}"
                                for i, (lo, r) in enumerate(rows.items())))
    with c2.container(border=True):
        st.markdown("**Real sold prices (Marketplace Insights)**")
        st.caption("eBay's sold-items API gives true UK sold prices (90 days) but is restricted: apply for access "
                   "on developer.ebay.com (your keyset: request Marketplace Insights / Application Growth Check). "
                   "Once approved it's used automatically, ahead of inferred sales.")
        denied = db.setting("insights_denied_at")
        st.caption("Status: " + (f"not approved (checked {denied[:16].replace('T', ' ')}; retried weekly)"
                                 if denied else "not checked yet / working"))
        if st.button("Test Marketplace Insights access"):
            ok, msg = prices.test_insights()
            (st.success if ok else st.warning)(msg)
    learned = db.setting("learned_cutoffs")
    with st.expander("Learned from your posts: condition and holo type"):
        st.caption("Each card you post is a lesson: the photos the app measured, and the condition and printing you "
                   "settled on. The daily refresh re-fits the cut-offs from them; a cut-off only moves once it agrees "
                   "with you on 2+ more cards, with 8+ cards on each side.")
        if not learned:
            st.write("Not run yet: it runs with the daily refresh.")
        else:
            c, r, cut = learned["report"]["condition"], learned["report"], learned["cutoffs"]
            st.markdown(
                f"**Condition** (NM or played, from the back's border): {c['now_right']} of {c['cards']} posted cards "
                f"called as you posted them (hand-set cut-offs: {c['hand_set_right']}). Whitening from "
                f"{cut['WEAR_LP']:.1%} of the edge or chips from {cut['CHIPS_LP']:g} make it LP. "
                f"MP and worse stay yours to set ({c['worse_than_lp']} posted so far).\n\n"
                f"**Printing** (non holo, holo, reverse holo, for cards printed more than one way): "
                f"{r['printing_right_now']} of {r['printing_cards']} called as you posted them "
                f"(the first calls got {r['printing_first_call_right']}). Reverse holo from text-box glitter "
                f"{cut['REVERSE_AT']:g}, holo from picture glitter {cut['HOLO_AT']:g}."
                + (" Sets where the photo has misled, so your usual printing is used: "
                   + ", ".join(f"{k}: {v}" for k, v in r["sets_off"].items()) if r["sets_off"] else "")
                + f"\n\nLast run {learned['at'][:16].replace('T', ' ')} UTC.")
            if c["missed"]:
                st.caption("Still called differently from you: " + "; ".join(
                    f"{n} (you: {k}, whitening {e:.1%}, chips {ch if ch is not None else '-'})" for n, k, e, ch in c["missed"]))
        if st.button("Learn now"):
            from core import learn
            with st.spinner("Measuring new posted cards..."):
                st.success(learn.run())
    st.caption("Card reading: OCR on this computer; " + (
        f"Claude double-checks only cards it isn't sure of. Claude spend so far about "
        f"${vision.claude_spent():.2f} of a ${vision.claude_budget():.0f} cap (estimated on the high side)."
        if os.environ.get("ANTHROPIC_API_KEY") else "add ANTHROPIC_API_KEY to secrets for a Claude second read."))
