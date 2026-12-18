"""Photo pair -> draft listing -> posted eBay listing."""
import datetime
import json
import re
import string
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import catalog, db, ebay, prices, vision

def profit_floor(market, cost=None, buy_pct=None, min_profit_pct=None, fee_pct=None):
    """The lowest price that still makes min_profit_pct % on what the card cost you, after eBay's selling fee:
    your real cost when known (Inventory), else buy_pct % of market (your rule: buy at 80 % of market).
    None with neither. Settings by default: buy_pct 80, min_profit_pct 5, sell_fee_pct (0 for UK private sellers)
    -> 84 % of market. The buyer pays postage on top, which covers posting it."""
    buy_pct = float(db.setting("buy_pct") if buy_pct is None else buy_pct)
    mp = float(db.setting("min_profit_pct") if min_profit_pct is None else min_profit_pct)
    fee = float(db.setting("sell_fee_pct") if fee_pct is None else fee_pct)
    basis = cost if cost else (market * buy_pct / 100 if market else None)
    if not basis:
        return None
    return max(round(basis * (1 + mp / 100) / (1 - min(fee, 50) / 100), 2), 0.99)


def target_price(strategy, pct, market, lowest_total, postage, floor=None):
    """Returns (item_price, basis, warning). Pure, tested. Market is a sold price WITHOUT postage (as pokepulse
    quotes it), so 5 % under market = market × 0.95. The cheapest listing is a total, so postage comes off it."""
    warn = None
    if strategy == "lowest" and lowest_total is None:
        strategy, warn = "market", "No same-condition listing found; priced from market value"
    base = lowest_total if strategy == "lowest" else market
    if base is None:
        return None, None, "No market data: set the price manually"
    price = max(round(base * (1 - pct / 100) - (postage if strategy == "lowest" else 0), 2), 0.99)
    if floor and price < floor:   # never under your profit floor, even to match a cheaper listing
        price, warn = floor, f"Held at your profit floor £{floor:.2f} (the {strategy} price £{price:.2f} would lose money)"
    return price, strategy, warn


def default_pct(strategy):
    """The X % that target_price takes for a strategy, from Settings: 'market' starts new listings at start_pct %
    of market (100 -> 0, i.e. at market), 'lowest' prices pct_below % under the cheapest listing."""
    if strategy == "market":
        return round(100 - float(db.setting("start_pct")), 2)
    return float(db.setting("pct_below"))


def priced(strategy, pct, market, lowest_total, floor=None):
    """target_price with the postage the price ends up on: letter below `tracked_over`, tracked from it up.
    If taking the dearer tracked postage off drops the price under the line, it stays letter just under it."""
    letter = ebay.postage_for(None)
    price, used, warn = target_price(strategy, pct, market, lowest_total, letter[1], floor)
    if price is not None and ebay.postage_for(price) != letter:
        p2 = target_price(strategy, pct, market, lowest_total, ebay.postage_for(price)[1], floor)[0]
        if ebay.postage_for(p2) != letter:
            price = p2
        elif price >= float(db.setting("tracked_over")):   # tracked postage off drops it under the line: letter, just under
            price = round(float(db.setting("tracked_over")) - 0.01, 2)   # (cheap-card side: keeps the letter-based price)
    ruled = cheapest_rule(price, lowest_total, floor)
    if ruled != price:
        warn = (f"Under £{float(db.setting('cheap_under')):g}: 1p under the cheapest copy (£{lowest_total:.2f} with postage)"
                + (", held at your profit floor" if floor and ruled == floor else ""))
    return ruled, used, warn


def warnings(price, market, stats, read, matched):
    w = []
    if market and price and not 0.6 * market <= price <= 1.5 * market:
        w.append(f"Price is far from market value (£{market:.2f})")
    if stats and stats.get("kind") == "blend":
        if stats["check"]:
            w.append("Check the price: " + "; ".join(stats["check"]))
    elif not stats or stats["n"] < 3:
        w.append("Thin data: fewer than 3 comparable sales/listings for this condition — check the price")
    if read.uncertain_fields:
        w.append("Uncertain: " + ", ".join(read.uncertain_fields))
    if not read.pair_ok:
        w.append("Photo 2 doesn't look like the back of this card — check the pairing")
    if not matched:
        w.append("Card not found in catalog — check name/set/number")
    return w


LANG_NAME = {"ja": "Japanese", "zh": "Chinese", "ko": "Korean"}   # anything else is English


VARIANT_NAME = {"normal": "Non Holo", "holo": "Holo", "reverse_holo": "Reverse Holo", "first_edition": "1st Edition"}


def title_for(d):
    cond = f"{d['grader']} {d['grade']}" if d["graded"] else d["condition"] or "NM"
    # the print says which copy it is when the card came in more than one (the photo told them apart)
    var = VARIANT_NAME.get(d.get("variant")) if d.get("variant_shown") or d.get("variant") == "first_edition" else None
    parts = [d["name"], d["number"], var, d.get("stamp") and f"{d['stamp']} Stamp", d.get("sealed") and "Sealed", d["set_name"], d.get("rarity") or "",
             LANG_NAME.get(d["language"], ""), cond, "Pokemon Card"]
    t = re.sub(r"\s+", " ", " ".join(p for p in parts if p)).strip()
    while len(t) > 80 and d.get("rarity") and d["rarity"] in t:  # drop rarity first, then truncate
        t = t.replace(d["rarity"] + " ", "")
    return t[:80]


def description_for(d, read):
    cond = f"Graded {d['grader']} {d['grade']}" + (f" (cert {d['cert_number']})" if d.get("cert_number") else "") \
        if d["graded"] else {"NM": "Near Mint or better", "LP": "Lightly Played", "MP": "Moderately Played",
                             "HP": "Heavily Played"}[d["condition"] or "NM"]
    notes = "".join(f"<li>{n}</li>" for n in read.condition_notes)
    return (f"<p><b>{d['name']}</b> — {d['number']} — {d['set_name']}"
            f"{' — ' + d['rarity'] if d.get('rarity') else ''} — {LANG_NAME.get(d['language'], 'English')}</p>"
            f"<p><b>Condition:</b> {cond}</p><p>{read.condition_summary}</p>"
            + (f"<ul>{notes}</ul>" if notes else "") + f"<p>{db.setting('footer')}</p>")


def aspects_for(d):
    return {"Game": "Pokémon TCG", "Card Name": d["name"], "Character": d["name"].split(" ")[0],
            "Set": d["set_name"], "Card Number": d["number"], "Rarity": d.get("rarity"),
            "Language": LANG_NAME.get(d["language"], "English"),
            "Manufacturer": "The Pokémon Company", "Graded": "Yes" if d["graded"] else "No",
            "Professional Grader": d["grader"] if d["graded"] else None, "Grade": d["grade"] if d["graded"] else None,
            "Certification Number": d.get("cert_number") if d["graded"] else None,
            "Features": {"reverse_holo": "Reverse Holo", "holo": "Holo", "first_edition": "1st Edition"}.get(d["variant"])}


def cond_key(graded, grader, grade, condition):
    """Pure. What actually defines a card's condition: grader/grade only for slabs, raw condition only for raw cards.
    (The form always shows grader/grade boxes, so their defaults must not count as a change on raw cards.)"""
    return (True, grader, str(grade)) if graded else (False, condition or "NM")


def needs_reprice(old, new_price, changed_card, changed_cond, reprice_clicked, typed_before=False):
    """Pure. Recompute the price? Always on 'Re-price now'; on a card/condition change only if you haven't typed
    your own price, in this save or any earlier one (typed_before: the draft's price_typed). Fields save one at a
    time, so a price typed before ticking Sealed or changing the condition must still win."""
    typed = abs((new_price or 0) - (old or 0)) > 0.004
    return reprice_clicked or ((changed_card or changed_cond) and not typed and not typed_before)


def note_typed_price(d, old, new_price, reprice_clicked):
    """A price you type is remembered on the draft (price_typed) until you press Re-price now."""
    if reprice_clicked:
        d.pop("price_typed", None)
    elif abs((new_price or 0) - (old or 0)) > 0.004:
        d["price_typed"] = True


def cost_of(d):
    """What you paid for a draft's card (from Inventory), or None."""
    if not d.get("inventory_id"):
        return None
    got = db.q("SELECT cost FROM inventory WHERE id=?", (d["inventory_id"],))
    return got[0]["cost"] if got and got[0]["cost"] else None


def lowest_for(d):
    """The cheapest other seller's copy of a draft's card in the same condition (ebay.lowest_listing), or None."""
    first, lang = d["name"].split(" ")[0], d["language"]
    stamp, sealed, rev = bool(d.get("stamp")), bool(d.get("sealed")), d.get("variant") == "reverse_holo"
    return ebay.lowest_listing(f"{d['name']} {d['number'].split('/')[0]}" + prices.lang_word(lang)
                               + (" pokemon center" if stamp else "") + (" sealed" if sealed else "")
                               + (" reverse holo" if rev else ""),
                               lambda t: prices.title_ok(t, [first], number=d["number"], lang=lang, stamp=stamp,
                                                         sealed=sealed, reverse=rev),
                               d["grader"] if d["graded"] else None, d["grade"], d["condition"] or "NM")


def cheapest_rule(price, lowest_total, floor, ceiling=None):
    """Pure-ish (reads Settings). Your rule for cards under `cheap_under` (they go on the cheap-card postage policy):
    1p under the cheapest other copy, postage included, but never under the floor (cost + 5 %) or eBay's £0.99,
    and never above `ceiling` (default: the price as it is). No floor known (no cost, no market): never lowered.
    Off until a cheap-card policy is chosen in Settings."""
    if price is None or lowest_total is None or not db.setting("cheap_policy") \
            or price >= float(db.setting("cheap_under")):
        return price
    target = round(lowest_total - 0.01 - float(db.setting("postage_cheap")), 2)
    return max(min(target, price if ceiling is None else ceiling), price if floor is None else floor, MIN_PRICE)


def cheapest_under(send=False):
    """Morning job: every live card under `cheap_under` kept 1p under today's cheapest other copy (cheapest_rule),
    up to its market price when the cheaper copies have gone. One eBay search per card. -> (changes, errors)."""
    if not db.setting("cheap_policy"):
        return [], []
    under, changes, errors = float(db.setting("cheap_under")), [], []
    for r in db.q("SELECT id, data_json FROM drafts WHERE status='posted' AND listing_id IS NOT NULL"):
        d = json.loads(r["data_json"])
        price = float(d.get("price") or 0)
        if not price or price >= under or d.get("lot"):
            continue
        try:
            low = lowest_for(d)
        except ebay.EbayError as e:
            errors.append(f"#{r['id']}: {e}")
            if "allowance" in str(e):
                break
            continue
        floor = d.get("profit_floor") or profit_floor(d.get("market"), cost_of(d))
        new = cheapest_rule(price, low and low["total"], floor, max(price, min(d.get("market") or 0, under - 0.01)))
        if abs(new - price) < 0.005:
            continue
        changes.append((r["id"], d.get("title"), price, new))
        if send:
            try:
                update_live_price(r["id"], new)
            except Exception as e:
                errors.append(f"#{r['id']}: {e}")
    return changes, errors


def price_draft(d, strategy, pct):
    """(Re)compute market, lowest listing and price for a draft dict in place.
    Market = median eBay sold price without postage, as pokepulse quotes it (prices.sold_item_market, 3+ tracked
    sales); else an estimate from a live eBay UK search for '<name> <number>' (prices.searched_market); else from
    stored listings (prices.item_market)."""
    if d.get("own_market"):   # your own figure (e.g. copied from pokepulse): the strategy applies to it, no search
        price, used, warn = priced(strategy, pct, d["own_market"], (d.get("lowest") or {}).get("total"),
                                   profit_floor(d["own_market"], cost_of(d)))
        d.update(market=d["own_market"], market_basis="your figure", comps_n=None,
                 price=price, strategy=used, strategy_warning=warn)
        return None
    card_key, lang = d.get("card_key"), d["language"]
    market, stats, basis = (None, None, None)
    first = d["name"].split(" ")[0]
    pool = ThreadPoolExecutor(1)   # the cheapest-listing lookup runs alongside the market lookup below
    stamp, sealed = bool(d.get("stamp")), bool(d.get("sealed"))   # stamped / still-sealed / reverse holo copies: priced
    rev = d.get("variant") == "reverse_holo"                         # only off listings like them, never the plain card's
    special = stamp or sealed or rev                                 # stored data
    low = pool.submit(lowest_for, d)
    pool.shutdown(wait=False)
    if card_key and not special:
        try:
            prices.refresh(card_key, prices.card_query(d["name"], d["number"], lang, d["variant"]))
        except prices.SoldCompsError as e:
            d.setdefault("errors", []).append(str(e))
        try:
            prices.refresh_card_asks(card_key, d["name"], d["number"], lang)
            prices.infer_sales(card_key)
        except ebay.EbayError as e:
            d.setdefault("errors", []).append(str(e))
        prices.follow(card_key, 3, "draft", d["name"], d["number"])
    grader = d["grader"] if d["graded"] else None
    if card_key and not special:   # eBay solds (weighted more) blended with today's listings, item price without postage
        market, stats, basis = prices.blended_market(card_key, grader, d["grade"], d["condition"])
    if market is None:
        try:   # nothing stored (card not in the catalogue, or no data yet): live eBay search for 'name number'
            market, stats, basis = prices.searched_market(d["name"], d["number"], lang, grader, d["grade"], d["condition"],
                                                          stamp, sealed, rev)
        except (ebay.EbayError, ebay.requests.RequestException) as e:   # eBay down/timeout: fall back, don't crash
            d.setdefault("errors", []).append(str(e))
    d["price_check"] = (stats or {}).get("check") or ([] if market else ["no eBay data: set the price"])
    lowest = None
    try:
        lowest = low.result()
    except ebay.EbayError as e:
        d.setdefault("errors", []).append(str(e))
    price, used, warn = priced(strategy, pct, market, lowest and lowest["total"], profit_floor(market, cost_of(d)))
    d.update(market=market, market_basis=basis, comps_n=stats and stats["n"], lowest=lowest,
             price=price, strategy=used, strategy_warning=warn)
    return stats


def build_draft(front, back, strategy, pct, card=None):
    """card=(lang, card_id) when the user already chose the card (e.g. 'List this card' on the Prices page):
    photos are still read for slab/grade, but the catalog card is the one given."""
    from . import learn
    learn.apply()   # condition and holo cut-offs learned from your posted cards
    read = vision.read_card(front, back)
    lang = read.language if read.language in ("ja", "zh", "ko") else "en"
    if card:
        lang = card[0]
        cands = [c for c in [catalog.card(*card)] if c]
        if cands:
            read.name_en = catalog.english_name(lang, cands[0]) or cands[0]["name"]
            read.uncertain_fields = [f for f in read.uncertain_fields if f not in ("name", "number", "set_code")]
    elif lang in ("zh", "ko") or getattr(read, "not_tcg", False):   # not in the catalogue: name and number as read
        cands = []
    elif getattr(read, "candidate_ids", None) is not None:     # OCR backend already resolved against the catalog
        cands = [c for c in (catalog.card(lang, i) for i in read.candidate_ids) if c]
    else:
        cands = catalog.find(lang, read.name_en, read.number, read.set_code)
    # several matches: nothing is chosen (or priced) until you pick one; pricing the first guess gave a Mew GG10
    # (worth ~£48) the £475 market of a Pokémon Rumble Mew
    c = cands[0] if len(cands) == 1 else None
    variant, from_photo = vision.foil_variant(front, c) if c and not read.graded else (read.variant, False)
    if read.variant == "first_edition":
        variant, from_photo = "first_edition", False
    d = {"read": read.model_dump(), "candidates": [x["id"] for x in cands], "language": lang,
         "card_key": f"{lang}:{c['id']}" if c else None, "card_id": c and c["id"],
         "image_ref": catalog.image(c) if c else None,
         "name": read.name_en, "number": catalog.printed_number(c) if c else read.number,
         "set_name": (catalog.set_label(lang, c) if c and lang in ("en", "ja") else read.set_name_en) or read.set_code or "",
         "rarity": string.capwords(c.get("rarity") or "") if c else None, "variant": variant, "variant_shown": from_photo, "stamp": read.stamp,
         "sealed": bool(getattr(read, "sealed", False)),
         "graded": read.graded, "grader": read.grader, "grade": read.grade, "cert_number": read.cert_number,
         "condition": None if read.graded else (read.condition or "NM")}
    stats = price_draft(d, strategy, pct)
    d["title"], d["description"], d["aspects"] = title_for(d), description_for(d, read), aspects_for(d)
    d["warnings"] = warnings(d["price"], d["market"], stats, read, bool(c)) + \
        ([d["strategy_warning"]] if d["strategy_warning"] else []) + (["Several catalog matches — pick the right one"] if len(cands) > 1 else []) \
        + ([read.condition_check] if getattr(read, "condition_check", None) else []) \
        + ([f"{VARIANT_NAME[variant]} read from the foil in the photo: check it"] if from_photo else [])
    return d


def set_condition(d, condition):
    """Change a raw draft's condition in place; its title and description follow unless you've written your own.
    NM drops the whitening note the photos gave."""
    read = vision.OcrRead(**d["read"]) if d.get("read") else None
    auto_title = d.get("title") == title_for(d)
    auto_desc = read is not None and d.get("description") == description_for(d, read)
    d["condition"] = condition or "NM"
    if read and d["condition"] == "NM":
        read.condition_notes = []
        d["read"]["condition_notes"] = []
    if auto_title:
        d["title"] = title_for(d)
    if auto_desc:
        d["description"] = description_for(d, read)


def apply_grid_row(d, title, condition, price, strategy, pct):
    """Apply one review-grid row to a draft dict in place (same rules as the form: typed price wins)."""
    old_price = d.get("price")
    changed_cond = (not d.get("graded")) and (condition or "NM") != (d.get("condition") or "NM")
    if title[:80] != d.get("title"):
        d["title"] = title[:80]
    d["price"] = price
    if changed_cond:
        set_condition(d, condition)
    typed_before = bool(d.get("price_typed"))
    note_typed_price(d, old_price, price, False)
    if needs_reprice(old_price, price, False, changed_cond, False, typed_before):
        price_draft(d, strategy, pct)
    d["aspects"] = aspects_for(d)
    return d


UPLOADS = db.DATA / "uploads"


def _store(did, side, src):
    """Copy one photo into UPLOADS as {did}_{side}.ext. src: a file path, or (filename, bytes) from the uploader.
    iPhone HEIC/HEIF becomes JPEG (eBay and the card reader want JPEG), keeping its EXIF (capture time)."""
    import io
    name, data = (src, Path(src).read_bytes()) if isinstance(src, (str, Path)) else src
    ext = Path(str(name)).suffix.lower()
    if ext in (".heic", ".heif"):
        p = UPLOADS / f"{did}_{side}.jpg"
        im = vision.Image.open(io.BytesIO(data))
        im.convert("RGB").save(p, "JPEG", quality=95, exif=im.getexif())
    else:
        p = UPLOADS / f"{did}_{side}{ext}"
        p.write_bytes(data)
    return p


def import_pairs(pairs, strategy, pct, to_sheet=False, card=None, inventory_id=None, progress=None):
    """Photos -> drafts, the same for the List page and watch_photos.py. pairs: [(front, back)], each a file path
    or (filename, bytes). Saves the photos, reads + prices each card (4 at a time) and stores it as 'draft', or
    'failed' with the error. progress(done, total) after each card. Returns ({"ok", "pick", "fail"}, [draft ids])."""
    UPLOADS.mkdir(parents=True, exist_ok=True)
    jobs, crop_flags = [], {}
    from .scans import CROP_FLAGS
    for f, b in pairs:
        did = save_new("", "")
        if isinstance(f, tuple) and CROP_FLAGS:
            import hashlib
            crop_flags[did] = CROP_FLAGS.get(hashlib.md5(f[1]).hexdigest())
        try:
            paths = [_store(did, side, src) for side, src in (("front", f), ("back", b))]
        except Exception as e:
            db.run("UPDATE drafts SET status='failed', error=? WHERE id=?", (f"Couldn't save the photos: {e}", did))
            jobs.append((did, None, None))
            continue
        db.run("UPDATE drafts SET front_path=?, back_path=? WHERE id=?", (str(paths[0]), str(paths[1]), did))
        jobs.append((did, *paths))
    done = {"ok": 0, "pick": 0, "fail": sum(fr is None for _, fr, _ in jobs)}
    todo = [j for j in jobs if j[1] is not None]
    from concurrent.futures import as_completed
    with ThreadPoolExecutor(4) as ex:
        futs = {ex.submit(_draft_job, fr, bk, strategy, pct, card): did for did, fr, bk in todo}
        for i, fut in enumerate(as_completed(futs)):
            did = futs[fut]
            try:
                d = fut.result()
                d["to_sheet"] = bool(to_sheet)
                if crop_flags.get(did):
                    d["warnings"] = d.get("warnings", []) + [f"Crop check: {crop_flags[did]}. Check the photo"]
                if inventory_id:
                    from . import inventory
                    d["inventory_id"] = inventory_id
                    inventory.set_listed(inventory_id, did)
                save(did, d, "draft")
                done["pick" if len(d.get("candidates") or []) > 1 else "ok"] += 1
            except Exception as e:
                db.run("UPDATE drafts SET status='failed', error=? WHERE id=?", (f"Processing failed: {e}", did))
                done["fail"] += 1
            if progress:
                progress(i + 1, len(todo))
    return done, [did for did, _, _ in jobs]


THUMBS = ((0, 160), (0, 480), (1, 480))   # (front/back, edge): what the List page shows


def thumb(path, edge, mtime=None):
    """JPEG thumbnail bytes, kept on disk beside the photo (thumbs/): made while the card is read, so opening the
    List page never decodes full photos (135 drafts took 27 s)."""
    import io
    from PIL import ImageOps
    src = Path(path)
    mtime = src.stat().st_mtime if mtime is None else mtime
    saved = src.parent / "thumbs" / f"{src.stem}_{edge}_{int(mtime)}.jpg"
    if saved.exists():
        return saved.read_bytes()
    im = vision.Image.open(src)
    im.draft("RGB", (edge * 2, edge * 2))   # JPEG: decode at reduced size, several times faster; others ignore it
    im = ImageOps.exif_transpose(im).convert("RGB")
    im.thumbnail((edge, edge))
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=80)
    try:
        saved.parent.mkdir(exist_ok=True)
        saved.write_bytes(buf.getvalue())
    except OSError:
        pass
    return buf.getvalue()


def _draft_job(front, back, strategy, pct, card):
    for side, edge in THUMBS:
        try:
            thumb((front, back)[side], edge)
        except Exception:
            pass   # the page makes it later
    return build_draft(front, back, strategy, pct, card)


def save_new(front, back):
    return db.run("INSERT INTO drafts (front_path, back_path, status, data_json) VALUES (?,?,'processing','{}')",
                  (str(front), str(back)))


def save(draft_id, d, status):
    d["v"] = d.get("v", 0) + 1   # a new version: the List page draws this draft's fields afresh
    db.run("UPDATE drafts SET data_json=?, status=? WHERE id=?", (json.dumps(d), status, draft_id))


UNPOSTED = ("draft", "accepted", "failed", "processing")   # never 'posted'/'ended' (on eBay) or 'posting' (mid-post)
_MARKS = ",".join("?" * len(UNPOSTED))


def unposted_count():
    return db.q(f"SELECT COUNT(*) n FROM drafts WHERE status IN ({_MARKS})", UNPOSTED)[0]["n"]


def delete_drafts(uploads_dir):
    """Delete every draft that never reached eBay, and its uploaded photos (only files directly inside uploads_dir).
    Inventory items being listed from one go back to 'owned'. Live and ended listings are untouched.
    Returns how many drafts were deleted."""
    rows = db.q(f"SELECT id, front_path, back_path FROM drafts WHERE status IN ({_MARKS})", UNPOSTED)
    with db.conn() as c:   # one transaction
        c.execute("UPDATE inventory SET status='owned', draft_id=NULL WHERE status='listed' AND draft_id IN "
                  f"(SELECT id FROM drafts WHERE status IN ({_MARKS}))", UNPOSTED)
        c.execute(f"DELETE FROM drafts WHERE status IN ({_MARKS})", UNPOSTED)
    for r in rows:
        for p in (r["front_path"], r["back_path"]):
            if p and Path(p).parent == Path(uploads_dir):
                Path(p).unlink(missing_ok=True)
                for t in (Path(uploads_dir) / "thumbs").glob(f"{Path(p).stem}_*.jpg"):
                    t.unlink(missing_ok=True)
    return len(rows)


def sync_live_prices():
    """Make the app's price for every posted card equal the price actually on eBay (picks up Seller Hub edits).
    Returns [(draft_id, old, new)] for the ones that changed; listings that ended are marked 'ended'."""
    from concurrent.futures import ThreadPoolExecutor
    rows = db.q("SELECT id, listing_id, data_json FROM drafts WHERE status='posted' AND listing_id IS NOT NULL")
    with ThreadPoolExecutor(4) as ex:
        live = list(ex.map(lambda r: _safe(ebay.listed_price, r["listing_id"]), rows))
    changed = []
    for r, got in zip(rows, live):
        if not got:
            continue
        price, status = got
        d = json.loads(r["data_json"])
        if status and status != "Active":
            db.run("UPDATE drafts SET status='ended' WHERE id=?", (r["id"],))
        if abs((d.get("price") or 0) - price) > 0.004:
            changed.append((r["id"], d.get("price"), price))
            d["price"] = price
            db.run("UPDATE drafts SET data_json=? WHERE id=?", (json.dumps(d), r["id"]))
    return changed


def stale_check(price, market, days, stale_days, pct=5.0, floor=None, above=1.10):
    """Pure. (reason, suggested price) for a live listing that needs a price change, or (None, None).
    Under the profit floor -> up to the floor. Over `above` × market (new listings start at start_pct, so the List page
    passes 1.15) -> the market strategy price; unsold for
    stale_days -> also at least 5 % lower. A suggestion never goes under the floor: a stale listing already at the
    floor is flagged with no lower price (send its watchers an offer instead, or leave it)."""
    if floor and price < floor - 0.004:
        return "below your profit floor", floor
    if market and price > market * above:
        reason = "above market"
    elif days >= stale_days:
        reason = f"unsold {days} d"
    else:
        return None, None
    options = [price * 0.95] + ([market * (1 - pct / 100)] if market else [])
    new = max(round(min(options), 2), 0.99, floor or 0)
    return (reason, new) if new < price - 0.004 else (f"{reason}, at your profit floor", None)


def _safe(fn, *a):
    try:
        return fn(*a)
    except Exception:
        return None


# Weekly steps for a listing that hasn't sold, one a week, whatever the profit floor (your rules). Which list a
# listing follows is stored on it (md_plan) when it's posted:
#   1 (listed before 15 Dec 2026): -5 %, -5 %, watchers offered 5 % off, then 10 % off every week
#   2 (listed from then on, starting at 100 % of market): set to 100 % of that day's market, -5 %, -5 %, then
#     watchers offered 5 % off every week
PLANS = {1: [("cut", 5), ("cut", 5), ("offer", 5), ("offer", 10)],
         2: [("market", 100), ("cut", 5), ("cut", 5), ("offer", 5)]}
STEPS = PLANS[1]
MIN_PRICE = 0.99   # eBay UK's lowest fixed price


def markdown_plan(rows, watched, today=None):
    """Pure. rows: [(draft id, listing id, draft dict)] of live listings; watched: listing ids eBay says have watchers
    to offer to. Each listing's next step is due 7 days after its last one (the first 7 days after it was listed).
    Returns [{id, listing_id, title, price, step, kind, pct, new, due, due_on, why}]: new = the new listed price
    (cut / market) or the offer price; why = why a due step does nothing on eBay ('' when it does). A 'market' step
    here uses the market stored on the listing; markdowns() refreshes it first. No market at all: it lowers 5 %."""
    today = today or datetime.date.today()
    out = []
    for did, lid, d in rows:
        steps = PLANS.get(int(d.get("md_plan") or 1), PLANS[1])
        step = int(d.get("md_step") or 0)
        kind, pct = steps[min(step, len(steps) - 1)]
        since = (d.get("md_at") or d.get("posted_at") or d.get("_created") or today.isoformat())[:10]
        due_on = datetime.date.fromisoformat(since) + datetime.timedelta(days=7)
        price = float(d.get("price") or 0)
        if kind == "market":
            new = round(float(d["market"]) * pct / 100, 2) if d.get("market") else round(price * 0.95, 2)
        else:
            new = round(price * (1 - pct / 100), 2)
        why = ("already at eBay's lowest price" if kind in ("cut", "market") and new < MIN_PRICE
               else "no watchers to send an offer to" if kind == "offer" and str(lid) not in {str(x) for x in watched}
               else "already at market" if kind == "market" and abs(new - price) < 0.005
               else "")
        out.append({"id": did, "listing_id": str(lid), "title": d.get("title"), "price": price, "step": step,
                    "kind": kind, "pct": pct, "new": max(new, MIN_PRICE) if kind != "offer" else new,
                    "due": today >= due_on, "due_on": due_on.isoformat(), "why": why})
    return out


def market_today(d):
    """Today's market value for a live listing's card (fresh eBay data, your own listings left out), or None."""
    if not d.get("card_key") or d.get("stamp") or d.get("sealed") or d.get("variant") == "reverse_holo":
        return None
    try:
        prices.refresh_card_asks(d["card_key"], d["name"], d["number"], d["language"])
        prices.infer_sales(d["card_key"])
    except Exception:
        pass   # stored data still gives a value
    return prices.blended_market(d["card_key"], d["grader"] if d.get("graded") else None, d.get("grade"),
                                 d.get("condition") or "NM")[0]


def markdowns(send=False):
    """Plan (and with send=True, do) the due weekly steps on this app's live listings: set the eBay price (to
    today's market, or 5 % lower) or send watchers an offer. A due step with nothing to do on eBay (no watchers,
    already at the lowest price) still counts as that week's step. A failed eBay call is left due for next time.
    Best Offer amounts move with the price but never under your profit floor. Returns (plan, done, errors)."""
    if send:   # a cut starts from the price actually on eBay (Seller Hub edits) and skips listings that ended
        sync_live_prices()
    rows = []
    for r in db.q("SELECT id, listing_id, data_json, created_at FROM drafts WHERE status='posted' AND listing_id IS NOT NULL"):
        d = json.loads(r["data_json"])
        d["_created"] = r["created_at"]
        rows.append((r["id"], r["listing_id"], d))
    plan = markdown_plan(rows, ebay.watcher_eligible())
    done, errors, today = 0, [], datetime.date.today().isoformat()
    for p in (x for x in plan if x["due"] and send):
        d = json.loads(db.q("SELECT data_json FROM drafts WHERE id=?", (p["id"],))[0]["data_json"])
        note = ""
        if p["kind"] == "market":
            m = market_today(d)
            if m:
                d["market"], d["market_at"] = round(m, 2), today
                p["new"] = max(round(m * p["pct"] / 100, 2), MIN_PRICE)
                p["why"] = "already at market" if abs(p["new"] - p["price"]) < 0.005 else ""
            elif not d.get("market"):
                note = " (no market value: lowered 5 %)"
        try:
            if p["kind"] in ("cut", "market") and not p["why"]:
                ebay.set_price(f"PP-{p['id']}", p["new"], d.get("profit_floor") or profit_floor(d.get("market"), cost_of(d)))
            elif p["kind"] == "offer" and not p["why"]:
                ebay.send_watcher_offer(p["listing_id"], p["pct"])
        except Exception as e:
            errors.append(f"#{p['id']}: {e}")
            continue
        if p["kind"] in ("cut", "market") and not p["why"]:
            d["price"] = p["new"]
        d["md_step"], d["md_at"] = p["step"] + 1, today
        d.setdefault("md_log", []).append(f"{today} {p['kind']} {p['pct']:g}%" + (f" (none: {p['why']})" if p["why"] else
                                                                                  f" -> £{p['new']:.2f}{note}"))
        db.run("UPDATE drafts SET data_json=? WHERE id=?", (json.dumps(d), p["id"]))
        done += 1
    return plan, done, errors


def relist(draft_id):
    """Put a card that came back (order cancelled before posting, or returned) on sale again: same eBay listing,
    the price it had, its weekly steps carry on a week from today. Spreadsheet note gets ', relisted <day>'."""
    d = json.loads(db.q("SELECT data_json FROM drafts WHERE id=?", (draft_id,))[0]["data_json"])
    listing_id = ebay.restock(f"PP-{draft_id}")
    today = datetime.date.today()
    d["back"] = {**(d.get("back") or {}), "relisted": today.isoformat()}
    d["md_at"] = today.isoformat()
    if d.get("note") and "relisted" not in d["note"]:
        d["note"] += f", relisted {today.day} {today:%b}"
    for k in ("outcome", "case"):   # refund and note stay (Refunds tile, spreadsheet note)
        d.pop(k, None)
    db.run("UPDATE drafts SET status='posted', listing_id=?, data_json=? WHERE id=?",
           (listing_id, json.dumps(d), draft_id))
    if d.get("inventory_id"):
        from . import inventory
        inventory.set_listed(d["inventory_id"], draft_id)
    return listing_id


def came_back():
    """Drafts whose sale was cancelled or returned and that aren't on sale again: [(id, draft dict)]."""
    out = []
    for r in db.q("SELECT id, data_json FROM drafts WHERE status='ended'"):
        d = json.loads(r["data_json"])
        if d.get("back") and not d["back"].get("relisted"):
            out.append((r["id"], d))
    return out


def relist_due():
    """Relist every card whose order was cancelled before you posted it (the daily job). Returns (done, errors)."""
    done, errors = 0, []
    for did, d in came_back():
        if d["back"].get("relist") != "auto":
            continue
        try:
            relist(did)
            done += 1
        except Exception as e:
            errors.append(f"#{did}: {e}")
    return done, errors


def tidy_live_offers(send=False):
    """Every live listing's eBay offer checked against its price: the postage policy for that price (tracked from
    `tracked_over`) and the Best Offer amounts (answer every offer, never under your floor). With send=True the
    ones that differ are fixed. Returns (listings that differ [(id, title, price)], errors)."""
    rows = db.q("SELECT id, data_json FROM drafts WHERE status='posted' AND listing_id IS NOT NULL")
    def get(r):
        try:
            return ebay.call("GET", "/sell/inventory/v1/offer",
                             params={"sku": f"PP-{r['id']}", "marketplace_id": ebay.MARKET}).json()["offers"][0]
        except Exception:
            return None
    with ThreadPoolExecutor(4) as ex:
        offers = list(ex.map(get, rows))
    off, errors = [], []
    for r, o in zip(rows, offers):
        if not o or o.get("status") != "PUBLISHED":
            continue
        d = json.loads(r["data_json"])
        price = float(o["pricingSummary"]["price"]["value"])
        floor = d.get("profit_floor") or profit_floor(d.get("market"), cost_of(d))
        if not ebay.offer_differs(o, price, floor):
            continue
        off.append((r["id"], d.get("title"), price))
        if send:
            try:
                ebay.tidy_offer(o, price, floor)
                ebay.put_offer(o)
            except Exception as e:
                errors.append(f"#{r['id']}: {e}")
    return off, errors


THANKS_SUBJECT = "Thanks for your order!"
THANKS = ("Hi {name},\n\nThanks so much for buying {what} from us! We hope it arrived safely and you're happy with it.\n\n"
          "If you have a moment and haven't already, we'd really appreciate it if you could leave us feedback. It makes "
          "a big difference to a small seller. And if anything isn't right, just message us and we'll sort it out.\n\n"
          "Thanks again!")


def thank_plan(orders, done_orders, recent_buyers, now, days, max_days=30, left_feedback=frozenset()):
    """Pure. One thank-you per buyer for paid, uncancelled orders bought between `days` and `max_days` days ago that
    weren't thanked yet; buyers thanked in the last 30 days (recent_buyers) are skipped, and so is an order whose
    buyer already left feedback on any of its items (left_feedback: {(buyer lower-case, item id)}).
    -> [{'order_ids', 'item_id', 'buyer', 'subject', 'body'}]"""
    by = {}
    for o in orders:
        bought = datetime.datetime.fromisoformat(o["creationDate"].replace("Z", "+00:00"))
        buyer, items = (o.get("buyer") or {}).get("username"), o.get("lineItems") or []
        if (o["orderId"] in done_orders or buyer in recent_buyers or not buyer or not items
                or not days <= (now - bought).days <= max_days or o.get("orderPaymentStatus") != "PAID"
                or (o.get("cancelStatus") or {}).get("cancelState") not in (None, "NONE_REQUESTED")
                or any((buyer.lower(), str(li.get("legacyItemId"))) in left_feedback for li in items)):
            continue
        ship = ((o.get("fulfillmentStartInstructions") or [{}])[0].get("shippingStep") or {}).get("shipTo") or {}
        p = by.setdefault(buyer, {"order_ids": [], "item_id": items[0].get("legacyItemId"), "buyer": buyer,
                                  "name": (ship.get("fullName") or "").split(" ")[0].capitalize() or "there",
                                  "titles": []})
        p["order_ids"].append(o["orderId"])
        p["titles"] += [li.get("title") or "" for li in items]
    out = []
    for p in by.values():
        t = p.pop("titles")
        what = "the " + re.sub(r"\s*\b(?:NM|LP|MP|HP)?\s*Pokemon Card$", "", t[0], flags=re.I) if len(t) == 1 \
            else f"your {len(t)} cards"
        out.append({**p, "subject": THANKS_SUBJECT, "body": THANKS.format(name=p.pop("name"), what=what)})
    return out


def thank_buyers(send=False):
    """Plan (and with send=True, send) thank-you + feedback-request messages a few days after each purchase
    (Settings: thank_after_days). Each order is messaged at most once. Returns (plan, sent, errors)."""
    now = datetime.datetime.now(datetime.timezone.utc)
    done = {r["order_id"] for r in db.q("SELECT order_id FROM thanked")}
    recent = {r["buyer"] for r in db.q("SELECT buyer FROM thanked WHERE at >= ?",
                                       ((now - datetime.timedelta(days=30)).isoformat(),))}
    orders = ebay.orders((now - datetime.timedelta(days=31)).strftime("%Y-%m-%dT%H:%M:%S.000Z"))
    # no feedback list, no messages: never ask someone who's already left feedback
    plan = thank_plan(orders, done, recent, now, int(db.setting("thank_after_days")),
                      left_feedback=ebay.feedback_received())
    sent, errors = 0, []
    for p in (plan if send else []):
        try:
            ebay.send_buyer_message(p["item_id"], p["buyer"], p["subject"], p["body"])
        except Exception as e:
            errors.append(f"{p['buyer']}: {e}")
            continue
        db.many("INSERT OR IGNORE INTO thanked VALUES (?,?,?)", [(o, p["buyer"], now.isoformat()) for o in p["order_ids"]])
        sent += 1
    return plan, sent, errors


FEEDBACK = "Great buyer, quick payment. Thank you!"


def feedback_plan(awaiting, orders, returns=(), inquiries=(), done=frozenset()):
    """Pure. Which sales awaiting your feedback get it: the order line is paid with nothing refunded, cancelled or
    under an open return / not-received claim. awaiting: ebay.awaiting_feedback(); orders: Fulfillment orders.
    A sale is matched to its order line by item number (by eBay's order line id when a relisted card sold twice);
    no match, or more than one: skipped. -> [awaiting entry + order_id, line_id]."""
    by_item = {}
    for o in orders:
        for li in o.get("lineItems", []):
            by_item.setdefault(str(li.get("legacyItemId")), []).append((o, li))
    out = []
    for a in awaiting:
        if not a.get("buyer") or a.get("line") in done:
            continue
        lines = by_item.get(str(a["item_id"]), [])
        if len(lines) > 1:
            lines = [(o, li) for o, li in lines if o.get("legacyOrderId") == a.get("line")]
        if len(lines) != 1:
            continue
        o, li = lines[0]
        kind, _, _, case = prices.outcome(o, li, returns, inquiries)
        if kind == "sold" and not case and o.get("orderPaymentStatus") == "PAID":
            out.append({**a, "order_id": o["orderId"], "line_id": li["lineItemId"]})
    return out


def leave_feedback(send=False, days=60):
    """Positive feedback for every buyer whose order (last `days`) is paid and clean. Returns (plan, sent, errors)."""
    since = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    orders = ebay.orders(since)
    try:
        rets, inqs = ebay.returns(since), ebay.inquiries(since)
    except ebay.EbayError:
        return [], 0, ["couldn't read returns / claims, so no feedback left today"]
    done = {r["line_id"] for r in db.q("SELECT line_id FROM feedback_left")}
    plan = feedback_plan(ebay.awaiting_feedback(), orders, rets, inqs, done)
    sent, errors = 0, []
    for p in plan if send else []:
        try:
            ebay.leave_feedback(p["item_id"], p["transaction_id"], p["buyer"], FEEDBACK)
        except ebay.EbayError as e:
            errors.append(f"{p['item_id']}: {e}")
            continue
        db.run("INSERT OR REPLACE INTO feedback_left VALUES (?,?,?)",
               (p["line"], p["order_id"], datetime.datetime.now().isoformat(timespec="seconds")))
        sent += 1
    return plan, sent, errors


def check_questions(notify=True):
    """Unanswered buyer questions -> setting 'questions' (shown in the app); a Windows notification for new ones."""
    qs = ebay.unanswered_questions()
    seen = set(db.setting("questions_seen") or [])
    new = [q for q in qs if q["id"] not in seen]
    db.set_setting("questions", {"at": datetime.datetime.now().isoformat(timespec="seconds"), "list": qs})
    db.set_setting("questions_seen", sorted(seen | {q["id"] for q in qs})[-500:])
    if new and notify and db.setting("message_alerts"):
        from . import deals
        deals.notify(f"{len(new)} new buyer question(s)", new[0]["subject"][:120], "https://mesg.ebay.co.uk/mesgweb/ViewMessages/0")
    return qs


def update_live_price(draft_id, price):
    """Set the price on the live eBay listing, then record it (only after eBay accepted it)."""
    d = json.loads(db.q("SELECT data_json FROM drafts WHERE id=?", (draft_id,))[0]["data_json"])
    ebay.set_price(f"PP-{draft_id}", price, d.get("profit_floor") or profit_floor(d.get("market"), cost_of(d)))
    d["price"] = round(price, 2)
    db.run("UPDATE drafts SET data_json=? WHERE id=?", (json.dumps(d), draft_id))


def revise(draft_id):
    """Push a posted draft's current title, description, item specifics and condition to its live listing
    (post_listing is idempotent by SKU and never re-publishes or re-prices a live offer)."""
    row = db.q("SELECT * FROM drafts WHERE id=?", (draft_id,))[0]
    d = json.loads(row["data_json"])
    d["image_urls"] = d.get("image_urls") or [ebay.upload_image(row["front_path"]), ebay.upload_image(row["back_path"])]
    ebay.post_listing(f"PP-{draft_id}", d, d["image_urls"])
    db.run("UPDATE drafts SET data_json=? WHERE id=?", (json.dumps(d), draft_id))
    return row["listing_id"]


def post(draft_id):
    row = db.q("SELECT * FROM drafts WHERE id=?", (draft_id,))[0]
    if row["status"] == "posted":
        return row["listing_id"]
    d = json.loads(row["data_json"])
    db.run("UPDATE drafts SET status='posting', error=NULL WHERE id=?", (draft_id,))
    try:
        urls = d.get("image_urls") or [ebay.upload_image(row["front_path"]), ebay.upload_image(row["back_path"])]
        d["image_urls"] = urls  # keep, so a retry doesn't re-upload
        d["profit_floor"] = profit_floor(d.get("market"), cost_of(d))   # Best Offer never accepts under it
        listing_id = ebay.post_listing(f"PP-{draft_id}", d, urls)
    except Exception as e:
        db.run("UPDATE drafts SET status='failed', error=?, data_json=? WHERE id=?", (str(e)[:2000], json.dumps(d), draft_id))
        raise
    d["posted_at"] = datetime.date.today().isoformat()   # stale-listing age (older posts fall back to created_at)
    d["md_plan"] = 2   # weekly steps: 100 % of market after a week, then -5 %, -5 %, watcher offers (PLANS)
    db.run("UPDATE drafts SET status='posted', listing_id=?, data_json=? WHERE id=?", (listing_id, json.dumps(d), draft_id))
    return listing_id


def shop_stats(rows, today=None):
    """Pure. rows: [(status, created_at, draft dict)] for posted / ended drafts. Totals for the List page tiles:
    live count and value, sold count, gross (item prices), net (what you kept), the last 30 days, and the average
    days from listing to sale."""
    today = today or datetime.date.today()
    since = (today - datetime.timedelta(days=30)).isoformat()
    out = {"live": 0, "live_value": 0.0, "sold": 0, "gross": 0.0, "net": 0.0, "sold30": 0, "gross30": 0.0,
           "net30": 0.0, "days": [], "refunded30": 0.0, "refunds30": 0}
    for status, created, d in rows:
        if d.get("refund") and (d.get("refund_at") or "") >= since:
            out["refunded30"] += float(d["refund"])
            out["refunds30"] += 1
        if status == "posted":
            out["live"] += 1
            out["live_value"] += float(d.get("price") or 0)
        elif d.get("sold_gross") is not None and d.get("outcome") != "gone":
            out["sold"] += 1
            out["gross"] += float(d["sold_gross"])
            out["net"] += float(d.get("sold_net") or 0)
            if (d.get("sold_at") or "") >= since:
                out["sold30"] += 1
                out["gross30"] += float(d["sold_gross"])
                out["net30"] += float(d.get("sold_net") or 0)
            listed = (d.get("posted_at") or created or "")[:10]
            if listed and d.get("sold_at"):
                out["days"].append((datetime.date.fromisoformat(d["sold_at"][:10]) - datetime.date.fromisoformat(listed)).days)
    days = out.pop("days")
    out["avg_days"] = round(sum(days) / len(days), 1) if days else None
    return out
