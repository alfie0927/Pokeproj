"""To post: today's paid orders with each card's photo, so the right card goes in the right envelope, which ones
must go tracked, and dispatched £20+ orders that have no tracking number on eBay (you can't win a not-received
claim without one). Read-only: nothing changes on eBay from here."""
import datetime
import json
from concurrent.futures import ThreadPoolExecutor

import pandas as pd
import streamlit as st

from core import db, ebay
from ui.common import data_uri, header, photo, section, tiles

TRACKED_SERVICES = ("Tracked", "SpecialDelivery", "NextDay", "Signed")


def to_post(orders):
    """Pure. Paid, not cancelled orders still to be dispatched, oldest post-by date first."""
    out = [o for o in orders if o.get("orderPaymentStatus") == "PAID"
           and (o.get("cancelStatus") or {}).get("cancelState") != "CANCELED"
           and o.get("orderFulfillmentStatus") in ("NOT_STARTED", "IN_PROGRESS")]
    return sorted(out, key=post_by)


def post_by(o):
    return ((o.get("lineItems") or [{}])[0].get("lineItemFulfillmentInstructions") or {}).get("shipByDate", "")[:10]


def must_track(o, over):
    """Pure. The buyer paid for a tracked service, or the cards in it come to `over` £ or more."""
    svc = " ".join((s.get("shippingStep") or {}).get("shippingServiceCode") or "" for s in o.get("fulfillmentStartInstructions") or [])
    items = sum(float((li.get("lineItemCost") or {}).get("value", 0)) for li in o.get("lineItems") or [])
    return any(t in svc for t in TRACKED_SERVICES) or items >= over


@st.cache_data(ttl=300, show_spinner=False)
def _orders():
    since = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=30)).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    return ebay.orders(since)


@st.cache_data(ttl=1800, show_spinner=False)
def _untracked(order_ids):
    def tracked(oid):
        try:
            fs = ebay.call("GET", f"/sell/fulfillment/v1/order/{oid}/shipping_fulfillment").json().get("fulfillments", [])
            return any(f.get("shipmentTrackingNumber") for f in fs)
        except Exception:
            return True   # unknown: not flagged
    with ThreadPoolExecutor(6) as ex:
        return [oid for oid, ok in zip(order_ids, ex.map(tracked, order_ids)) if not ok]


def page():
    header("To post", "Paid orders waiting to go out, with the card to put in each envelope")
    try:
        orders = _orders()
    except Exception as e:
        st.error(f"Couldn't read your orders from eBay: {e}")
        return
    over = float(db.setting("tracked_over"))
    todo = to_post(orders)
    drafts = {f"PP-{r['id']}": r for r in db.q("SELECT id, front_path, data_json FROM drafts")}
    today = datetime.date.today().isoformat()
    tiles([("To post", len(todo), "paid orders not marked dispatched", bool(todo)),
           ("Due today", sum(1 for o in todo if post_by(o) and post_by(o) <= today), "post-by date today or earlier",
            any(post_by(o) and post_by(o) <= today for o in todo)),
           ("Send tracked", sum(1 for o in todo if must_track(o, over)), f"buyer paid for it, or £{over:g}+ of cards")])
    if st.button("↻ Refresh from eBay"):
        _orders.clear()
        st.rerun()
    if not todo:
        st.success("Nothing waiting to be posted.")
    for o in todo:
        with st.container(border=True):
            track = must_track(o, over)
            st.markdown(f"**Post by {post_by(o) or '—'}** · {len(o.get('lineItems') or [])} card(s) · eBay order "
                        f"{o.get('salesRecordReference') or o['orderId']}"
                        + (" · :red[**SEND TRACKED**]" if track else " · 2nd class letter is fine"))
            for li in o.get("lineItems") or []:
                r = drafts.get(li.get("sku"))
                c1, c2 = st.columns([1, 6])
                if r and r["front_path"]:
                    try:
                        c1.image(photo(r["front_path"], 160))
                    except Exception:
                        pass
                d = json.loads(r["data_json"]) if r else {}
                c2.markdown(f"**{li.get('title')}**  \n{li.get('sku') or 'not listed by this app'} · "
                            f"£{float((li.get('lineItemCost') or {}).get('value', 0)):.2f}"
                            + (f" · condition {d.get('condition')}" if d.get("condition") and not d.get("graded") else ""))

    section("Posted without tracking")
    sent = [o for o in orders if o.get("orderFulfillmentStatus") == "FULFILLED" and must_track(o, over)
            and (o.get("cancelStatus") or {}).get("cancelState") != "CANCELED"]
    missing = set(_untracked(tuple(o["orderId"] for o in sent)))
    rows = [{"Sold": o["creationDate"][:10], "Cards": ", ".join(li.get("title", "")[:60] for li in o["lineItems"]),
             "£": sum(float((li.get("lineItemCost") or {}).get("value", 0)) for li in o["lineItems"]),
             "Order": f"https://www.ebay.co.uk/sh/ord/details?orderid={o['orderId']}"}
            for o in sent if o["orderId"] in missing]
    st.caption(f"Orders from the last 30 days that should have gone tracked (£{over:g}+ or the buyer paid for "
               "tracking) but have no tracking number on eBay. If one was sent tracked, add the number on eBay: "
               "it's what wins a not-received claim.")
    if rows:
        st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch",
                     column_config={"£": st.column_config.NumberColumn(format="£%.2f"),
                                    "Order": st.column_config.LinkColumn(display_text="Add tracking ↗")})
    else:
        st.success("Every tracked-value order has a tracking number.")
