"""List cards: upload photos -> review grid (condition, price, accept in one place) -> post, then live listings."""
import datetime
import json
import re
import string
import threading
import time

import pandas as pd
import streamlit as st

from core import catalog, db, ebay, listing, prices, scans, sheet, vision
from ui.common import (STATUS_KIND, cached_pairs, chip, data_uri, env_pills, esc, header, limits, money, photo, photo_order,
                       section, tiles, upload_thumb)

UPLOADS = listing.UPLOADS
CONDITIONS = ["NM", "LP", "MP", "HP"]


def page():
    header("List cards", "Photos in, eBay listings out", env_pills())
    counts = {r["status"]: r["n"] for r in db.q("SELECT status, COUNT(*) n FROM drafts GROUP BY status")}
    lim = limits()
    tiles([("To review", counts.get("draft", 0), "drafts waiting", True),
           ("Ready to post", counts.get("accepted", 0) + counts.get("failed", 0), "accepted + retries"),
           ("Live on eBay", counts.get("posted", 0), "listed by this app"),
           ("eBay allowance", lim["items_left"] if lim and lim.get("items_left") is not None else "—",
            f"listings left · {money(lim.get('value_left'))} value" if lim else "connect eBay in Settings")])
    s = listing.shop_stats([(r["status"], r["created_at"], json.loads(r["data_json"] or "{}")) for r in
                            db.q("SELECT status, created_at, data_json FROM drafts WHERE status IN ('posted', 'ended')")])
    tiles([("Listed value", money(s["live_value"]), f"{s['live']} live listing(s) at their eBay prices"),
           ("Sold", s["sold"], f"{s['sold30']} in the last 30 days"),
           ("Revenue", money(s["gross"]), f"{money(s['gross30'])} in the last 30 days (sale prices)"),
           ("You got", money(s["net"]), f"{money(s['net30'])} in the last 30 days, after fees and posting"),
           ("Avg time to sell", f"{s['avg_days']:g} days" if s["avg_days"] is not None else "—", "from listing to sale"),
           ("Refunded", money(s["refunded30"]), f"{s['refunds30']} refund(s) in the last 30 days", bool(s["refunds30"]))])
    upload_panel()
    review()
    live_listings()
    sold_section()


# ---------------------------------------------------------------- 1. upload
@st.cache_data(ttl=3600, show_spinner=False)
def lan_ip():
    """This PC's address on the home network (no traffic is sent: UDP connect only picks the route)."""
    import socket
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        try:
            s.connect(("192.168.1.1", 1))
            return s.getsockname()[0]
        except OSError:
            return "this-pc"


def upload_panel():
    st.session_state.setdefault("up_n", 0)
    pre = st.session_state.get("prefill")          # set by 'List this card' on the Prices page
    with st.expander("1 · Upload photos" + (f" for {pre['name']}" if pre else ""),
                     expanded=bool(pre) or not db.q("SELECT 1 FROM drafts WHERE status IN ('draft','accepted') LIMIT 1")):
        if pre:
            c1, c2 = st.columns([4, 1])
            c1.info(f"Listing **{pre['name']}** ({pre['number']}, {pre['set']}). Upload its front and back photos; "
                    "the card is already chosen, the photos are only read for slab/grade.")
            if c2.button("Cancel", key="cancel_prefill"):
                st.session_state.pop("prefill")
                st.rerun()
        st.caption(f"From your phone (same Wi-Fi): open **http://{lan_ip()}:8501** and upload there. Pick the photos "
                   "in the order you took them (front, back, front, back…).")
        files = st.file_uploader("Front and back of each card, any order (backs are recognised automatically), or "
                                 "scanner pages of cards: a page of fronts, then the page of their backs (PDF or images)",
                                 type=["jpg", "jpeg", "png", "webp", "heic", "heif", "pdf", "tif", "tiff"],
                                 accept_multiple_files=True,
                                 key=f"up{st.session_state.up_n}")
        c1, c2 = st.columns([3, 1])
        strategies = {"market": "Start at a % of market value (then the weekly steps)",
                      "lowest": "X% below cheapest same-condition listing"}
        cur = db.setting("strategy")
        strategy = c1.radio("Pricing", list(strategies), format_func=strategies.get, horizontal=True,
                            index=list(strategies).index(cur) if cur in strategies else 0)
        if strategy == "market":
            pct = 100 - c2.number_input("Start at % of market", 50.0, 200.0, float(db.setting("start_pct")), 5.0,
                                        help="100 = market, 110 = 10 % above. After a week unsold it's set to market, "
                                             "then lowered 5 % a week twice, then watchers get offers (Settings).")
        else:
            pct = c2.number_input("X %", 0.0, 90.0, float(db.setting("pct_below")), 1.0)
        to_sheet = st.checkbox("Add to spreadsheet", bool(db.setting("sheet_add")), key="sheet_add_box",
                               on_change=lambda: _sheet_all(st.session_state.sheet_add_box),
                               help="Ticks every draft below and every card you add next: each gets its own new "
                                    "row on the Pokemon tab when posted (card name in A, listing price in C), even "
                                    "if the card's already in the sheet. Change it per card in the Sheet column below.")
        files = files or []
        scan_pairs, files, scan_notes = _scan_split(files)   # scanner pages -> one front + back per card
        if scan_pairs:
            st.success(f"Cut {len(scan_pairs)} card(s) out of your scans, each back matched to the front in the same "
                       "place on its page. They're below as front, back.")
        for note in scan_notes:
            st.warning(note)
        if files and len(files) % 2:
            st.error(f"{len(files)} photos — need an even number (front + back per card).")
            if st.button(f"Remove all {len(files)} photos"):
                st.session_state.up_n += 1
                st.rerun()
            return
        if pre and len(files) + 2 * len(scan_pairs) > 2:
            st.error("Listing one chosen card: upload exactly 2 photos (front + back).")
            return
        if not files and not scan_pairs:
            return
        shots = [x for pair in scan_pairs for x in pair]
        idx, how = cached_pairs(tuple(x.file_id for x in files), [(x.name, x.getvalue()) for x in files])             if files else ([], "your scans")
        idx = [(2 * k, 2 * k + 1) for k in range(len(scan_pairs))] + [(a + len(shots), b + len(shots)) for a, b in idx]
        files = shots + files
        ids = tuple(x.file_id for x in files)
        db.set_setting("last_photo_upload", {"how": how, "names": [x.name for x in files],   # to diagnose order issues
                                             "at": int(time.time() * 1000), "pairs": idx})
        auto = [i for pair in idx for i in pair]
        if len(auto) != len(files):   # fronts and backs didn't come out even: the rest go last, for you to place
            st.warning("Couldn't find a back for every front. Arrange the photos below: each card is front, then back.")
            auto += [i for i in range(len(files)) if i not in auto]
        orders = st.session_state.setdefault("photo_orders", {})
        order = orders.get(ids) or auto
        moved = photo_order([{"id": i, "src": data_uri(upload_thumb(files[i].file_id, files[i].getvalue(), 240)),
                              "label": files[i].name} for i in order], key=f"po{st.session_state.up_n}_{hash(ids)}")
        if moved and sorted(moved) == sorted(order) and moved != order:
            orders[ids] = order = moved
        pairs = [(files[order[j]], files[order[j + 1]]) for j in range(0, len(order) - 1, 2)]
        manual = ids in orders
        if not manual and how.startswith("the order you picked") and len(files) > 2:
            st.warning("Your phone didn't send the order these photos were taken in (iPhone's photo picker removes "
                       "the times and names and hands them over in its own order). Check the cards below, or for a "
                       "reliable order: press Remove all, then add one card at a time (its front and back in one "
                       "go). Each add keeps its place, and front/back within a card is sorted out automatically.")
        st.caption(("Your order (dragged). " if manual else f"Order from {how}. ")
                   + "Drag a photo onto another to swap them, or press ⇄ to swap a card's front and back.")
        b1, b2 = st.columns([3, 1])
        if b2.button(f"Remove all {len(files)} photos", width="stretch"):
            orders.pop(ids, None)
            st.session_state.up_n += 1   # fresh, empty uploader
            st.rerun()
        if b1.button(f"Identify & price {len(pairs)} card(s)", type="primary"):
            orders.pop(ids, None)
            db.set_setting("strategy", strategy)
            db.set_setting("sheet_add", to_sheet)
            process(pairs, strategy, pct, (pre["lang"], pre["id"]) if pre else None, to_sheet)


class Shot:
    """A card cut out of a scan, standing in for an uploaded file (name, getvalue, file_id)."""
    def __init__(self, name, data):
        import hashlib
        self.name, self._data, self.file_id = name, data, "scan-" + hashlib.md5(data).hexdigest()

    def getvalue(self):
        return self._data


@st.cache_data(max_entries=3, show_spinner="Cutting the cards out of your scans…")
def _scan_cards(key, _named):
    return scans.split_uploads(_named)


def _scan_split(files):
    """(scan card pairs as Shots, the uploads that are ordinary photos, notes)."""
    if not files:
        return [], [], []
    cards, singles, notes = _scan_cards(tuple(x.file_id for x in files), [(x.name, x.getvalue()) for x in files])
    return ([(Shot(f"{lab} front.png", f), Shot(f"{lab} back.png", b)) for lab, f, b in cards],
            [files[i] for i in singles], notes)


def _sheet_all(on):
    """The Add to spreadsheet box: set the Sheet tick on every draft not yet on eBay, and remember it."""
    db.set_setting("sheet_add", on)
    for r in db.q("SELECT id, status, data_json FROM drafts WHERE status IN ('draft','accepted','failed')"):
        d = json.loads(r["data_json"] or "{}")
        if d and bool(d.get("to_sheet")) != on:
            d["to_sheet"] = on
            listing.save(r["id"], d, r["status"])


def process(pairs, strategy, pct, card=None, to_sheet=False):
    inv_id = (st.session_state.get("prefill") or {}).get("inventory_id")   # listing a card from Inventory
    bar = st.progress(0.0, "Identifying cards…")
    done, _ = listing.import_pairs([((f.name, f.getvalue()), (b.name, b.getvalue())) for f, b in pairs], strategy, pct,
                                   to_sheet, card, inv_id, lambda i, n: bar.progress(i / n, f"{i}/{n} done"))
    st.session_state.process_summary = done
    st.session_state.up_n += 1                       # fresh, empty uploader
    st.session_state.pop("prefill", None)
    st.rerun()


# ---------------------------------------------------------------- 2. review grid
@st.cache_data(ttl=86400, show_spinner=False)
def card_label(lang, card_id):
    """'Crown Zenith Galarian Gallery · GG10/GG70 · 2023' for the card picker (TCGdex calls are cached)."""
    c = catalog.card(lang, card_id) or {}
    s = c.get("set") or {}
    return " · ".join(x for x in (s.get("name"), vision.printed_full(c) if c else card_id,
                                  (s.get("releaseDate") or "")[:4]) if x)


def _rows(filter_status, text):
    rows = db.q("SELECT * FROM drafts WHERE status IN ('draft','accepted','failed','posting') ORDER BY id")
    out = []
    for r in rows:
        if filter_status != "All" and r["status"] != filter_status.lower():
            continue
        if text and text.lower() not in (r["data_json"] or "").lower():
            continue
        out.append(r)
    return out


@st.fragment   # an edit here reruns only this section, not the upload panel, tiles and live listings
def review():
    section("2 · Review & accept")
    s = st.session_state.pop("process_summary", None)
    if s:
        st.success(f"{s['ok'] + s['pick']} card(s) identified" + (f" · {s['pick']} need you to pick the right card"
                   if s["pick"] else "") + (f" · {s['fail']} failed" if s["fail"] else ""))
    f1, f2, f3 = st.columns([2, 3, 1.3])
    status = f1.segmented_control("Show", ["All", "Draft", "Accepted", "Failed"], default="All", key="flt_status") or "All"
    text = f2.text_input("Filter", placeholder="Search drafts by card, set, number…", label_visibility="collapsed",
                         key="flt_text")
    n_del = listing.unposted_count()
    with f3.popover(f"Delete all drafts ({n_del})", disabled=not n_del, width="stretch"):
        st.write(f"Deletes all **{n_del}** draft(s) that aren't on eBay (to review, accepted, failed or stuck "
                 "processing) together with their uploaded photos. Live listings are not touched. "
                 "This can't be undone.")
        if st.button(f"Yes, delete {n_del} draft(s)", type="primary", key="del_all_drafts"):
            st.toast(f"Deleted {listing.delete_drafts(UPLOADS)} draft(s)")
            st.rerun()
    rows = _rows(status, text)
    broken = [r for r in rows if not r["data_json"] or r["data_json"] == "{}"]
    rows = [r for r in rows if r not in broken]
    for r in broken:
        c1, c2 = st.columns([5, 1])
        c1.error(f"#{r['id']}: {r['error'] or 'still processing'}")
        if c2.button("Delete", key=f"del{r['id']}"):
            db.run("DELETE FROM drafts WHERE id=?", (r["id"],))
            st.rerun()
    if not rows:
        st.caption("Nothing to review. Upload photos above.")
        return
    data = [json.loads(r["data_json"]) for r in rows]
    df = pd.DataFrame([{
        "Photo": data_uri(photo(r["front_path"], 160)), "#": r["id"], "Title": d["title"],
        "Condition": f"{d['grader']} {d['grade']}" if d.get("graded") else (d.get("condition") or "NM"),
        "Market £": d.get("market"), "Cheapest £": (d.get("lowest") or {}).get("total"),
        "Price £": float(d.get("price") or 0), "Buyer pays £": round((d.get("price") or 0) + ebay.postage_for(d.get("price") or 0)[1], 2),
        "Status": r["status"], "Sheet": bool(d.get("to_sheet")), "Accept": r["status"] == "accepted",
        "Checks": len([w for w in d.get("warnings", []) if "photo pairing" not in w or "," in w])}
        for r, d in zip(rows, data)])
    graded_opts = sorted({v for v in df["Condition"] if v not in CONDITIONS})
    st.session_state.grid_key = f"grid_{status}_{text}_{st.session_state.get('grid_v', 0)}"
    st.session_state.grid_ids = [r["id"] for r in rows]
    edited = st.data_editor(
        df, hide_index=True, key=st.session_state.grid_key, width="stretch", row_height=64,
        disabled=["Photo", "#", "Market £", "Cheapest £", "Buyer pays £", "Status", "Checks"],
        column_config={
            "Photo": st.column_config.ImageColumn(width="small"),
            "#": st.column_config.NumberColumn(width="small"),
            "Title": st.column_config.TextColumn(max_chars=80, width="large"),
            "Condition": st.column_config.SelectboxColumn(options=CONDITIONS + graded_opts, width="small",
                                                          help="Raw condition. Slabs: change grade in Details."),
            "Market £": st.column_config.NumberColumn(format="£%.2f", width="small"),
            "Cheapest £": st.column_config.NumberColumn(format="£%.2f", width="small",
                                                        help="Cheapest same-condition UK listing, incl. postage"),
            "Price £": st.column_config.NumberColumn(format="£%.2f", min_value=0.0, step=0.5, width="small",
                                                     help="Exact item price that goes on eBay"),
            "Buyer pays £": st.column_config.NumberColumn(format="£%.2f", width="small",
                                                          help="Price + postage (letter or tracked, see Settings; "
                                                               "private sellers: eBay adds its buyer fee on top)"),
            "Sheet": st.column_config.CheckboxColumn(width="small", help="Add to spreadsheet when posted"),
            "Accept": st.column_config.CheckboxColumn(width="small"),
            "Checks": st.column_config.NumberColumn(width="small", help="Things to double-check, see Details")})
    changed = [(r, d, e) for r, d, (_, e), (_, o) in zip(rows, data, edited.iterrows(), df.iterrows())
               if any(e[k] != o[k] for k in ("Title", "Condition", "Price £", "Sheet", "Accept"))]
    if changed:   # an edit is kept as soon as you leave the cell: the price you type is the price that's posted
        if save_grid(changed):   # saving changed more than you typed (a re-price): fresh table from the drafts
            st.session_state.grid_v = st.session_state.get("grid_v", 0) + 1
            try:
                st.rerun(scope="fragment")
            except st.errors.StreamlitAPIException:   # this run was the whole page (no fragment rerun allowed)
                st.rerun()
        # otherwise no second run: what you typed is already in the table and saved, and the details below are
        # drawn from the saved draft in this same run, so a price or title edit shows at once
    b2, b3 = st.columns([1.3, 4.3])
    pending = [r["id"] for r, d in zip(rows, data) if r["status"] == "draft" and (d.get("price") or 0) > 0]
    if b2.button(f"Accept all {len(pending)}", disabled=not pending):
        for did in pending:
            db.run("UPDATE drafts SET status='accepted' WHERE id=?", (did,))
        st.rerun()
    b3.caption("Edit condition, price or title right in the table and tick Accept: each change is kept as soon as "
               "you click off it. A price you type is exactly what goes on eBay; changing only the condition "
               "re-prices automatically.")
    for r, d in zip(rows, data):   # all on one page; each draft's box redraws on its own when you edit it
        draft_details(r, d)
    post_bar()


def save_grid(changed):
    """Save the edited rows. True when a saved draft now differs from what the table shows (a condition change
    re-priced it): the table must then be rebuilt, or the old edits shown would be saved again."""
    strategy = db.setting("strategy")
    pct = listing.default_pct(strategy)
    rebuild = False
    for r, d, e in changed:
        cond = e["Condition"] if e["Condition"] in CONDITIONS else d.get("condition")
        listing.apply_grid_row(d, e["Title"], cond, float(e["Price £"] or 0), d.get("strategy") or strategy, pct)
        d["to_sheet"] = bool(e["Sheet"])
        listing.save(r["id"], d, "accepted" if e["Accept"] else ("draft" if r["status"] == "accepted" else r["status"]))
        rebuild |= grid_view(d) != (e["Title"], e["Condition"], float(e["Price £"] or 0))
        for key in [x for x in st.session_state if str(x).startswith(f"dd{r['id']}_")]:
            del st.session_state[key]   # its details box shows the saved draft, not the price it had before
    st.toast(f"Saved {len(changed)} draft(s)")
    return rebuild


def grid_view(d):
    """Pure. The editable values the review table shows for a draft: (title, condition, price)."""
    return (d["title"], f"{d['grader']} {d['grade']}" if d.get("graded") else (d.get("condition") or "NM"),
            float(d.get("price") or 0))


def priced_drafts():
    """Ids of drafts still to accept that have a price (a £0 draft can't go on eBay)."""
    return [r["id"] for r in db.q("SELECT id, data_json FROM drafts WHERE status='draft'")
            if (json.loads(r["data_json"] or "{}").get("price") or 0) > 0]


def ready_to_post():
    return [r["id"] for r in db.q("SELECT id FROM drafts WHERE status='accepted' OR "
                                  "(status='failed' AND data_json NOT IN ('', '{}'))")]


@st.fragment
def draft_details(r, d):
    if st.session_state.pop("dd_full_rerun", False):   # the table above holds an older edit of a draft just saved
        st.rerun()
    did = r["id"]
    row = db.q("SELECT * FROM drafts WHERE id=?", (did,))   # this box redraws on its own: always the saved draft
    if not row or row[0]["status"] not in ("draft", "accepted", "failed") or row[0]["data_json"] in ("", "{}"):
        return
    r, d = row[0], json.loads(row[0]["data_json"])
    kind = STATUS_KIND.get(r["status"], "accent")
    checks = [w.replace("photo pairing (not checked by OCR), ", "").replace("photo pairing (not checked by OCR)", "")
              for w in d.get("warnings", []) + d.get("errors", [])]
    checks = [w for w in checks if w.strip().rstrip(":") != "Uncertain"]
    with st.expander(f"#{did} · {d['title']}" + (f"  ·  ⚠ {len(checks)}" if checks else ""), expanded=True):
        st.html(f'<div class="pp-head">{chip(r["status"], kind)}<span class="pp-muted">Market '
                f'{esc(money(d.get("market")))} ({esc((d.get("market_basis") or "no data").split("· ")[-1])})'
                + (f' · cheapest same condition {esc(money(d["lowest"]["total"]))}' if d.get("lowest") else "")
                + "</span></div>")
        if r["error"]:
            st.error(r["error"])
        for w in checks:
            st.warning(w)
        a, b, c, info = st.columns([1, 1, 1, 3])
        a.image(photo(r["front_path"]) or r["front_path"], caption="front")
        b.image(photo(r["back_path"]) or r["back_path"], caption="back")
        if d.get("image_ref"):
            c.image(d["image_ref"], caption="catalog match")
        slug = re.sub(r"[^a-z0-9]+", "-", f"{d['name']} {d['number']}".lower()).strip("-")   # charizard-ex-183-165
        info.markdown(f"[Open on pokepulse](https://pokepulse.io/cards/{slug})" + (
            f" · [Cheapest same-condition listing]({d['lowest']['url']}) · {money(d['lowest']['total'])}" if d.get("lowest") else ""))
        # every field saves itself, and only itself, as soon as you leave it. The names change with each save of
        # the draft (from the table too), so a value your browser still holds from before is never saved back
        k = lambda f: f"dd{did}_{d.get('v', 0)}_{f}"
        on = lambda f: dict(on_change=details_changed, args=(did, False, None, k(f), f))
        f1, f2, f3 = info.columns(3)
        cands = d.get("candidates") or []
        if len(cands) > 1:
            opts = [None] + cands
            f1.selectbox("Catalog card", opts, index=opts.index(d.get("card_id")) if d.get("card_id") in cands else 0,
                         format_func=lambda i: "— pick the card —" if i is None else card_label(d["language"], i),
                         key=k("card"), **on("card"))
        f1.checkbox("Graded slab", d["graded"], key=k("graded"), **on("graded"))
        f1.checkbox("Pokémon Center stamp", bool(d.get("stamp")), key=k("stamp"), **on("stamp"),
                    help="Stamped copy: priced only against other stamped listings, and the title says so")
        f1.checkbox("Sealed promo (in its wrapper)", bool(d.get("sealed")), key=k("sealed"), **on("sealed"),
                    help="Still in its plastic: priced only against other sealed listings, the title says Sealed, "
                         "and the condition stays NM")
        f2.selectbox("Grader", list(ebay.GRADER_IDS), key=k("grader"), **on("grader"),
                     index=list(ebay.GRADER_IDS).index(d["grader"]) if d["grader"] in ebay.GRADER_IDS else 0)
        f2.selectbox("Grade", list(ebay.GRADE_IDS), key=k("grade"), **on("grade"),
                     index=list(ebay.GRADE_IDS).index(str(d["grade"])) if str(d["grade"]) in ebay.GRADE_IDS else 0)
        f3.text_input("Cert number", d.get("cert_number") or "", key=k("cert"), **on("cert"))
        prints = list(listing.VARIANT_NAME)
        f2.selectbox("Print", prints, index=prints.index(d.get("variant")) if d.get("variant") in prints else 0,
                     format_func=listing.VARIANT_NAME.get, key=k("variant"), **on("variant"),
                     help="Holo, reverse holo or plain: read from the foil in the photo when the card came in more "
                          "than one. Changing it updates the title and the price")
        f3.selectbox("Raw condition", CONDITIONS, index=CONDITIONS.index(d["condition"] or "NM"), key=k("cond"), **on("cond"))
        p1, p2 = info.columns(2)
        p1.number_input("Market £ (your own figure, e.g. from pokepulse; 0 = eBay solds)",
                        0.0, 100000.0, float(d.get("own_market") or 0.0), 0.5, key=k("own"), **on("own"))
        p2.number_input(f"Price £ (item; buyer also pays £{ebay.postage_for(d.get('price'))[1]:.2f} postage)",
                        0.0, 100000.0, float(d.get("price") or 0.0), 0.5, key=k("price"), **on("price"))
        info.text_input("Title", d["title"], max_chars=80, key=k("title"), **on("title"))
        info.text_area("Description (HTML)", d["description"], height=130, key=k("desc"), **on("desc"))
        s1, s2, s3 = info.columns(3)
        s1.button("Accepted ✓" if r["status"] == "accepted" else "Accept", type="primary", key=k("accept"),
                  disabled=r["status"] == "accepted", on_click=details_changed, args=(did, False, "accepted"))
        s2.button("Re-price now", key=k("reprice"), on_click=details_changed, args=(did, True),
                  help="Look the market up again and set the price from it")
        if s3.button("Discard", key=k("skip")):
            db.run("UPDATE drafts SET status='skipped' WHERE id=?", (did,))
            st.rerun()


def details_changed(did, reprice=False, status=None, wkey=None, field=None):
    """One field in a draft's details was left (or Accept / Re-price pressed): save that field. A price you type is
    the price that's posted; a condition, stamp, sealed or card change also updates the title, description and
    price (unless you've written your own title, or typed the price)."""
    row = db.q("SELECT * FROM drafts WHERE id=?", (did,))[0]
    d = json.loads(row["data_json"])
    before = grid_view(d)
    ss = st.session_state
    v = lambda f, default: ss.get(wkey, default) if f == field else default   # the one field you changed
    card_id = v("card", d.get("card_id"))
    graded, stamp, sealed = v("graded", d["graded"]), v("stamp", bool(d.get("stamp"))), v("sealed", bool(d.get("sealed")))
    grader, grade, cert = v("grader", d["grader"]), v("grade", d["grade"]), v("cert", d.get("cert_number") or "")
    cond, own = v("cond", d["condition"] or "NM"), v("own", float(d.get("own_market") or 0.0))
    price, title, desc = v("price", float(d.get("price") or 0.0)), v("title", d["title"]), v("desc", d["description"])
    changed_card = card_id and card_id != d.get("card_id")
    changed_cond = listing.cond_key(graded, grader, grade, cond) !=         listing.cond_key(d["graded"], d["grader"], d["grade"], d["condition"])
    old_price = d.get("price")
    changed_own = abs(own - float(d.get("own_market") or 0)) > 0.004
    changed_stamp = stamp != bool(d.get("stamp")) or sealed != bool(d.get("sealed"))
    variant = v("variant", d.get("variant") or "normal")
    untouched = d["title"] == listing.title_for(d)   # before anything changes: your own title is never rewritten
    if variant != (d.get("variant") or "normal"):   # a print you chose: the title names it and it's priced as that print
        d["variant"], d["variant_shown"] = variant, True
        changed_stamp = True
    if sealed and not graded:
        cond = "NM"
        changed_cond = d["condition"] != "NM"
    old_title, old_desc = d["title"], d["description"]
    auto_title = title == old_title and untouched   # untouched: follows condition, stamp, card
    d["stamp"] = "Pokemon Center" if stamp else None   # stamped / sealed / plain copies are priced apart
    d["sealed"] = sealed
    if not graded and changed_cond:
        listing.set_condition(d, cond)                 # the description's condition follows too
    d["own_market"] = own or None
    d.update(graded=graded, grader=grader if graded else None, grade=grade if graded else None,
             cert_number=cert if graded else None, condition=None if graded else cond, price=price,
             title=title if title != old_title else d["title"],
             description=desc if desc != old_desc else d["description"])
    if changed_card:
        cc = catalog.card(d["language"], card_id)
        d.update(card_id=card_id, card_key=f"{d['language']}:{card_id}", image_ref=catalog.image(cc),
                 number=catalog.printed_number(cc), rarity=string.capwords(cc.get("rarity") or ""),
                 set_name=cc["set"]["name"] if d["language"] == "en" else d["set_name"])
        if d.get("variant") != "first_edition" and not d.get("graded"):
            from core import learn
            learn.apply()
            d["variant"], d["variant_shown"] = vision.foil_variant(row["front_path"], cc)
    if auto_title:
        d["title"] = listing.title_for(d)
    typed_before = bool(d.get("price_typed"))   # your own market figure asks for a price from it, like Re-price now
    listing.note_typed_price(d, old_price, price, reprice or changed_own)
    if listing.needs_reprice(old_price, price, changed_card, changed_cond or changed_stamp, reprice or changed_own,
                             typed_before):
        strat = d.get("strategy") or db.setting("strategy")
        listing.price_draft(d, strat, listing.default_pct(strat))
    d["aspects"] = listing.aspects_for(d)
    listing.save(did, d, status or row["status"])
    for key in [x for x in ss if str(x).startswith(f"dd{did}_")]:
        del ss[key]                                      # the fields show the saved draft again (new title, price)
    held = (ss.get(ss.get("grid_key")) or {}).get("edited_rows") or {}
    row_i = (ss.get("grid_ids") or []).index(did) if did in (ss.get("grid_ids") or []) else None
    if grid_view(d) != before and (row_i in held or str(row_i) in held):
        ss.grid_v = ss.get("grid_v", 0) + 1   # the table holds an older edit of this row: it'd be saved again
        ss.dd_full_rerun = True               # so the table is drawn again too, not only this box


# ---------------------------------------------------------------- 3. post
def post_bar():
    accepted = ready_to_post()
    n_all = len(accepted) + len(priced_drafts())
    section("3 · Post to eBay")
    lim = limits()
    blocked = lim is not None and lim.get("items_left") == 0
    c1, c3, c2 = st.columns([1.3, 1.8, 3])
    go = c1.button(f"Post {len(accepted)} accepted", type="primary", disabled=not accepted or blocked)
    go_all = c3.button(f"Accept all & post {n_all}", disabled=not n_all or blocked,
                       help="Accepts every draft that has a price, then posts them all. "
                            "Drafts priced £0 are left as drafts.")
    if go_all:
        for did in priced_drafts():
            db.run("UPDATE drafts SET status='accepted' WHERE id=?", (did,))
        accepted, go = ready_to_post(), True
    if blocked:
        c2.warning("eBay's monthly selling limit is used up (0 listings left), so eBay would refuse new listings. "
                   "Drafts stay saved: post them when your limit resets.")
    elif lim and lim.get("items_left") is not None and accepted and len(accepted) > lim["items_left"]:
        c2.warning(f"Only {lim['items_left']} listing(s) left this period; posting stops when eBay refuses the rest.")
    else:
        c2.caption("Posts one by one with a progress bar; you can cancel between cards. Retries never duplicate.")
    if go:
        post_all(accepted)
        limits(fresh=True)
        with st.spinner("Updating your spreadsheet…"):
            sheet.sync_quiet()
        st.rerun()
    show_post_results()


def post_all(ids):
    titles = {r["id"]: json.loads(r["data_json"] or "{}").get("title") for r in
              db.q(f"SELECT id, data_json FROM drafts WHERE id IN ({','.join('?' * len(ids))})", ids)}
    bar, t0, results = st.progress(0.0, f"Posting 0/{len(ids)}…"), time.time(), []
    # Clicking any button stops this run at its next screen update, i.e. after the current card; results are saved
    # after every card, so a cancel keeps what was done.
    st.button("Cancel posting (stops after the current card)", key="cancel_posting")
    st.session_state.post_results = (results, 0.0, len(ids), False)
    for i, did in enumerate(ids, 1):
        try:
            results.append((did, titles.get(did), True, ebay.listing_url(listing.post(did))))
        except Exception as e:
            results.append((did, titles.get(did), False, str(e)[:400]))
        ok = sum(r[2] for r in results)
        el = time.time() - t0
        st.session_state.post_results = (results, el, len(ids), i == len(ids))
        left = el / i * (len(ids) - i)
        bar.progress(i / len(ids), f"Posting {i}/{len(ids)} · {ok} posted · {i - ok} failed · {el:.0f}s"
                                   + (f" · ~{left:.0f}s left" if i < len(ids) else ""))


def show_post_results():
    if "post_results" not in st.session_state:
        return
    results, secs, total, finished = st.session_state.post_results
    ok = [r for r in results if r[2]]
    bad = [r for r in results if not r[2]]
    st.progress(len(results) / max(total, 1), f"Last run: {len(ok)} posted · {len(bad)} failed · {secs:.0f}s"
                + ("" if finished else f" · cancelled, {total - len(results)} not posted (still accepted)"))
    for did, title, _, url in ok:
        st.success(f"#{did} {title or ''} — [view on eBay]({url})")
    for did, title, _, err in bad:
        st.error(f"#{did} {title or ''} — {err}")
    if st.button("Clear results"):
        del st.session_state.post_results
        st.rerun()


# ---------------------------------------------------------------- 4. live
def live_market(d):
    if not d.get("card_key"):
        return None
    return _live_market(d["card_key"], d.get("grader") if d.get("graded") else None, d.get("grade"),
                        d.get("condition") or "NM")


@st.cache_data(ttl=600, show_spinner=False)   # 100 live cards cost ~1 s on every click; market data moves daily
def _live_market(card_key, grader, grade, condition):
    try:
        return prices.item_market(card_key, grader, grade, condition)[0]
    except Exception:
        return None


@st.cache_data(ttl=900, show_spinner=False)
def _sync_live():
    """Live prices read from eBay at most every 15 minutes for all sessions (was ~3 s on every new browser session);
    the Sync button and a price push clear it."""
    ended = db.q("SELECT COUNT(*) n FROM drafts WHERE status='ended'")[0]["n"]
    out = listing.sync_live_prices()
    if db.q("SELECT COUNT(*) n FROM drafts WHERE status='ended'")[0]["n"] > ended:   # maybe sold: record the sale
        threading.Thread(target=_record_sales, daemon=True).start()                 # + spreadsheet, off the page
    return out


def _record_sales():
    try:
        prices.sync_own_sales()
        sheet.sync_quiet()
    except Exception:
        pass   # the daily job and Settings → sync sold catch up


def _matches(text, *fields):
    """Pure. Every word of the search appears somewhere in the fields (any order, any case)."""
    hay = " ".join(str(f or "") for f in fields).lower()
    return all(w in hay for w in (text or "").lower().split())


LIVE_SORTS = {"Newest first": lambda r: -r["#"], "Oldest first": lambda r: r["#"],
              "Price: high to low": lambda r: -(r["Price £"] or 0), "Price: low to high": lambda r: r["Price £"] or 0,
              "Most above market": lambda r: -(r["vs market"] if r["vs market"] == r["vs market"] and r["vs market"] is not None else -9)}


def live_listings():
    posted = db.q("SELECT * FROM drafts WHERE status='posted' ORDER BY id DESC")
    if not posted:
        return
    section(f"Live on eBay ({len(posted)})")
    h1, h2 = st.columns([1, 4])
    if h1.button("↻ Sync from eBay"):
        _sync_live.clear()
    try:
        synced = _sync_live()
    except Exception as e:
        synced = []
        h2.warning(f"Couldn't read prices from eBay: {e}")
    if synced:
        h2.caption("Picked up from eBay: " + ", ".join(f"#{i} £{o:.2f}→£{n:.2f}" for i, o, n in synced))
        posted = db.q("SELECT * FROM drafts WHERE status='posted' ORDER BY id DESC")
    else:
        h2.caption("Prices are the ones actually on eBay, including changes made in Seller Hub.")
    stale_days, above = int(db.setting("stale_days")), float(db.setting("start_pct")) / 100 + 0.05
    pct = 0.0   # suggestions: market value (where the weekly steps take a listing after its first week)
    traffic = (db.setting("traffic") or {}).get("by_listing") or {}
    fill = st.session_state.pop("live_fill", False)
    rows, current, today = [], {}, datetime.date.today()
    for p in posted:
        d = json.loads(p["data_json"])
        mkt = live_market(d)
        price = float(d.get("price") or 0)
        postage = ebay.postage_for(price)[1]   # ponytail: assumes the policy matching today's price, not the one posted with
        sugg = listing.priced("market", pct, mkt, None)[0] if mkt else None
        listed = (d.get("posted_at") or p["created_at"] or "")[:10]
        days = (today - datetime.date.fromisoformat(listed)).days if listed else 0
        floor = d.get("profit_floor") or listing.profit_floor(d.get("market") or mkt, listing.cost_of(d))
        need, new = listing.stale_check(price, mkt, days, stale_days, pct, floor, above)
        t = {**traffic.get(str(p["listing_id"]), {})}
        current[p["id"]] = price
        rows.append({"Photo": None, "#": p["id"], "Title": d.get("title"), "_front": p["front_path"],
                     "_find": (d.get("name"), d.get("number"), d.get("set_name"), d.get("condition"), d.get("grader")),
                     "Price £": new if fill and new else price, "+ postage": postage, "Market now": mkt,
                     "vs market": (price / mkt - 1) if mkt else None, "Floor £": floor,
                     "Suggested £": new or (max(sugg, floor or 0) if sugg else None),
                     "Needs": f"⚠ {need}" if need else "", "_new": new, "_why": need or "", "Days": days,
                     "Seen": t.get("seen"), "Views": t.get("views"), "Watchers": t.get("watchers"),
                     "Why unsold": traffic_flag(t, days),
                     "Added": listed, "Listing": ebay.listing_url(p["listing_id"])})
    flagged = [r for r in rows if r["Needs"]]

    f1, f2, f3 = st.columns([3, 2, 1.4])
    text = f1.text_input("Search live listings", placeholder="Card, set, number, condition, #…", key="live_q",
                         label_visibility="collapsed")
    show = f2.segmented_control("Show", ["All", f"Flagged ({len(flagged)})", "No market price"], default="All",
                                key="live_show", label_visibility="collapsed") or "All"
    order = f3.selectbox("Sort", list(LIVE_SORTS), key="live_sort", label_visibility="collapsed")
    shown = [r for r in rows if _matches(text, r["#"], r["Title"], *r["_find"])
             and (show == "All" or (show.startswith("Flagged") and r["Needs"]) or (show == "No market price" and not r["Market now"]))]
    shown.sort(key=LIVE_SORTS[order])

    if flagged:
        with st.container(border=True):
            st.markdown(f"**{len(flagged)} flagged listing(s): suggested new prices**")
            st.dataframe(pd.DataFrame([{"#": r["#"], "Card": r["Title"], "Now £": current[r["#"]],
                                        "Suggested £": r["_new"] or r["Suggested £"],
                                        "Change £": ((r["_new"] or r["Suggested £"] or current[r["#"]]) - current[r["#"]]),
                                        "Market £": r["Market now"], "Floor £": r["Floor £"], "Why": r["_why"]}
                                       for r in flagged]),
                         hide_index=True, width="stretch",
                         column_config={k: st.column_config.NumberColumn(format="£%.2f")
                                        for k in ("Now £", "Suggested £", "Change £", "Market £", "Floor £")})
            if st.button(f"Fill in these {len(flagged)} suggested price(s) below",
                         help="Only fills the table. Nothing changes on eBay until you press Push."):
                st.session_state.live_fill = True
                st.session_state.live_v = st.session_state.get("live_v", 0) + 1
                st.rerun()
    st.caption(f"**Market now** = median eBay sold price without postage for the card in its condition · "
               f"**Suggested** = market value; for a flagged listing (more than {above * 100 - 100:g} % above "
               f"market, or unsold after {stale_days} days) also at least 5 % below today's price · **Floor** = the "
               "lowest price that still makes your minimum profit · **Seen / Views** = times shown in eBay search / "
               "listing opened, last 30 days · **Why unsold**: *seen, not bought* points at the price, *hardly seen* at "
               "the title or photo. Edit **Price £** and press Push to change it on eBay.")
    if not shown:
        st.caption("No live listings match.")
    df = pd.DataFrame([{k: v for k, v in r.items() if not k.startswith("_")} | {"Photo": data_uri(photo(r["_front"], 160))}
                       for r in shown], columns=[k for k in rows[0] if not k.startswith("_")])
    for k in ("Market now", "vs market", "Floor £", "Suggested £", "Seen", "Views", "Watchers"):
        df[k] = pd.to_numeric(df[k], errors="coerce")   # blank, not 'None', where there's no market price
    edited = st.data_editor(df, hide_index=True, key=f"live_editor_{st.session_state.get('live_v', 0)}", width="stretch",
                            row_height=64, height=min(64 * len(df) + 40, 720),
                            disabled=[c for c in df.columns if c != "Price £"],
                            column_config={"Photo": st.column_config.ImageColumn(width="small"),
                                           "Title": st.column_config.TextColumn(width="large"),
                                           "Listing": st.column_config.LinkColumn(display_text="Open ↗"),
                                           "Price £": st.column_config.NumberColumn(min_value=0.99, step=0.5, format="£%.2f"),
                                           "+ postage": st.column_config.NumberColumn(format="£%.2f"),
                                           "Market now": st.column_config.NumberColumn(format="£%.2f"),
                                           "Suggested £": st.column_config.NumberColumn(format="£%.2f"),
                                           "Floor £": st.column_config.NumberColumn(
                                               format="£%.2f", help="Lowest price that still makes your minimum "
                                               "profit (Settings): cost, or your buy % of market, + min profit %"),
                                           "vs market": st.column_config.NumberColumn(format="percent",
                                                                                      help="Your price vs market; + = above"),
                                           "Days": st.column_config.NumberColumn(help="Days since listed")})
    changes = [(int(b["#"]), float(b["Price £"])) for _, b in edited.iterrows()
               if abs(current[int(b["#"])] - float(b["Price £"])) > 0.004]
    floors = {r["#"]: r["Floor £"] for r in rows}
    under = [(did, p, floors[did]) for did, p in changes if floors.get(did) and p < floors[did] - 0.004]
    if under:
        st.warning("Under your profit floor, so these would sell below your minimum profit: "
                   + ", ".join(f"#{did} £{p:.2f} (floor £{f:.2f})" for did, p, f in under))
    if st.button(f"Push {len(changes)} price change(s) to eBay", type="primary", disabled=not changes):
        for did, price in changes:
            try:
                listing.update_live_price(did, price)
                st.success(f"#{did} now £{price:.2f} on eBay")
            except Exception as e:
                st.error(f"#{did}: {e}")
        _sync_live.clear()
        st.session_state.live_v = st.session_state.get("live_v", 0) + 1
        with st.spinner("Updating your spreadsheet…"):
            sheet.sync_quiet()
        st.rerun()
    watcher_offer_box()


def sold_section():
    sold = []
    for r in db.q("SELECT id, front_path, created_at, data_json FROM drafts WHERE status='ended'"):
        d = json.loads(r["data_json"])
        if d.get("sold_gross") is None:
            continue
        listed = (d.get("posted_at") or r["created_at"] or "")[:10]
        cost = listing.cost_of(d)
        sold.append({"Photo": r["front_path"], "#": r["id"], "Card": d.get("title"), "Sold on": d.get("sold_at"),
                     "Listed at £": d.get("price"), "Sold for £": d["sold_gross"], "You got £": d.get("sold_net"),
                     "Paid £": cost, "Profit £": (d["sold_net"] - cost) if cost and d.get("sold_net") is not None else None,
                     "Days to sell": (datetime.date.fromisoformat(d["sold_at"][:10]) - datetime.date.fromisoformat(listed)).days
                     if listed and d.get("sold_at") else None,
                     "What happened": d.get("note") or "",
                     "_find": (d.get("name"), d.get("number"), d.get("set_name"))})
    if not sold:
        return
    section(f"Sold ({len(sold)})")
    s1, s2 = st.columns([3, 1.4])
    text = s1.text_input("Search sales", placeholder="Card, set, number, #…", key="sold_q", label_visibility="collapsed")
    period = s2.segmented_control("Period", ["All", "30 days", "7 days"], default="All", key="sold_period",
                                  label_visibility="collapsed") or "All"
    since = "" if period == "All" else (datetime.date.today() - datetime.timedelta(days=int(period.split()[0]))).isoformat()
    shown = sorted((r for r in sold if (r["Sold on"] or "") >= since and _matches(text, r["#"], r["Card"], *r["_find"])),
                   key=lambda r: (r["Sold on"] or "", r["#"]), reverse=True)
    net = sum(r["You got £"] or 0 for r in shown)
    st.caption(f"{len(shown)} sale(s) · sold for **{money(sum(r['Sold for £'] for r in shown))}** · you got "
               f"**{money(net)}** (after eBay's fees and your posting cost, as in your spreadsheet)")
    if not shown:
        return
    df = pd.DataFrame([{k: v for k, v in r.items() if k != "_find"} | {"Photo": data_uri(photo(r["Photo"], 160))}
                       for r in shown])
    for k in ("Listed at £", "Sold for £", "You got £", "Paid £", "Profit £", "Days to sell"):
        df[k] = pd.to_numeric(df[k], errors="coerce")
    st.dataframe(df, hide_index=True, width="stretch", row_height=64, height=min(64 * len(df) + 40, 560),
                 column_config={"Photo": st.column_config.ImageColumn(width="small"),
                                "Card": st.column_config.TextColumn(width="large"),
                                **{k: st.column_config.NumberColumn(format="£%.2f")
                                   for k in ("Listed at £", "Sold for £", "You got £", "Paid £", "Profit £")}})


def step_name(kind, pct):
    return {"cut": f"Lower price {pct:g} %", "offer": f"Offer watchers {pct:g} % off",
            "market": "Set to today's market" if pct == 100 else f"Set to {pct:g} % of today's market"}[kind]


def traffic_flag(t, days):
    from core import traffic
    return traffic.flag(t, days) or ""


def watcher_offer_box():
    """The weekly steps on unsold listings (listing.PLANS): price changes, then watcher offers."""
    with st.container(border=True):
        st.markdown("**Weekly price drops and offers**")
        try:
            plan = _markdown_plan()
        except Exception as e:
            st.caption(f"Couldn't ask eBay which listings have watchers: {e}")
            return
        due = [p for p in plan if p["due"]]
        st.caption("Cards listed from 15 Dec 2026 start at 100 % of market. Unsold after a week: set to that day's "
                   "market; then 5 % lower after two weeks and again after three; from four weeks its watchers are "
                   "sent an offer 5 % off every week. Cards listed before keep their schedule: 5 % lower after one "
                   "and two weeks, watchers offered 5 % off after three, then 10 % off every week. This runs by itself "
                   "each morning (Settings), whatever the profit floor.")
        tiles([("Due now", len(due), "steps waiting for the next run or the button", bool(due)),
               ("Price changes due", sum(p["kind"] in ("cut", "market") for p in due), "on eBay"),
               ("Offers due", sum(p["kind"] == "offer" and not p["why"] for p in due), "to watchers")])
        money = {k: st.column_config.NumberColumn(format="£%.2f") for k in ("Price £", "New price / offer £")}
        rows = lambda ps: pd.DataFrame([{"#": p["id"], "Card": p["title"], "Price £": p["price"],
                                         "Next step": step_name(p["kind"], p["pct"]), "New price / offer £": p["new"],
                                         "Due": p["due_on"], "Note": p["why"]} for p in ps])
        if due:
            st.dataframe(rows(due), hide_index=True, width="stretch", column_config=money)
        else:
            st.caption("Nothing due today.")
        if st.button(f"Do the {len(due)} due step(s) now", disabled=not due, type="primary",
                     help="Lowers those prices on eBay and sends the offers now instead of waiting for the morning run."):
            _, done, errors = listing.markdowns(send=True)
            _markdown_plan.clear()
            if done:
                st.success(f"Done {done} step(s)")
            for e in errors:
                st.error(e)
        later = sorted((p for p in plan if not p["due"]), key=lambda p: p["due_on"])
        if later:
            with st.expander(f"Coming up ({len(later)})"):
                st.dataframe(rows(later), hide_index=True, width="stretch", column_config=money)


def after_sale_box():
    """Buyer questions waiting, cards back with you after a cancelled or returned sale (relist), open returns and
    not-received claims. Hidden when there's nothing."""
    qs = (db.setting("questions") or {}).get("list") or []
    back = listing.came_back()
    cases = []
    for r in db.q("SELECT id, data_json FROM drafts WHERE status IN ('posted', 'ended')"):
        d = json.loads(r["data_json"])
        if d.get("case"):
            cases.append((r["id"], d))
    if not (qs or back or cases):
        st.success("Nothing needs you right now: no buyer questions waiting, no cards to relist, no open returns.")
        return
    with st.container():
        if qs:
            st.markdown(f"**{len(qs)} buyer question(s) waiting for an answer** · "
                        "[Answer in eBay Messages ↗](https://mesg.ebay.co.uk/mesgweb/ViewMessages/0)")
            st.dataframe(pd.DataFrame([{"Asked": q["at"][:10], "About": q["title"], "Question": q["body"][:300]}
                                       for q in sorted(qs, key=lambda q: q["at"], reverse=True)]),
                         hide_index=True, width="stretch")
        if back:
            st.markdown(f"**{len(back)} card(s) back with you, not on sale**: the order was cancelled before you "
                        "posted it, or the buyer sent it back. Check you have the card (and its condition), then relist: "
                        "the same eBay listing comes back at the price it had.")
            for did, d in back:
                c1, c2, c3 = st.columns([1, 6, 1.4])
                c1.image(photo(db.q("SELECT front_path FROM drafts WHERE id=?", (did,))[0]["front_path"], 120))
                c2.markdown(f"#{did} **{d.get('title')}** · £{float(d.get('price') or 0):.2f}  \n{d.get('note') or ''}"
                            + (" · relists by itself tomorrow morning" if d["back"].get("relist") == "auto" else ""))
                if c3.button("Relist", key=f"relist_{did}"):
                    try:
                        listing.relist(did)
                        st.success(f"#{did} is back on eBay")
                        sheet.sync_quiet()
                        st.rerun()
                    except Exception as e:
                        st.error(f"#{did}: {e}")
        if cases:
            st.markdown(f"**{len(cases)} open return / claim(s)**: answer them on eBay before the date shown.")
            st.dataframe(pd.DataFrame([{"#": did, "Card": d.get("title"), "Kind": d["case"]["kind"],
                                        "State": d["case"]["state"], "Buyer wants £": d["case"]["amount"],
                                        "Respond by": d["case"]["respond_by"]} for did, d in cases]),
                         hide_index=True, width="stretch",
                         column_config={"Buyer wants £": st.column_config.NumberColumn(format="£%.2f")})
            st.link_button("Open returns and requests in eBay ↗", "https://www.ebay.co.uk/sh/ord/?filter=status:RETURNS_REQUESTS")


@st.cache_data(ttl=600, show_spinner=False)
def _markdown_plan():
    return listing.markdowns(send=False)[0]
