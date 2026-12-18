import json
"""Plain-assert checks for the money/pricing logic. Run: .venv\\Scripts\\python tests\\test_core.py"""
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import ev, listing, prices  # noqa: E402


def test_bucket():
    b = prices.bucket
    assert b("Charizard ex 199/165 PSA 10 Gem Mint Pokemon 151") == "PSA 10"
    assert b("Charizard ex 199/165 PSA GEM MT 10") == "PSA 10"
    assert b("Beckett 9.5 Charizard ex 199/165") == "BGS 9.5"
    assert b("CGC Pristine 10 Charizard ex") == "CGC 10"
    assert b("Charizard ex 199/165 SIR Pokemon 151 NM") == "Raw"
    assert b("Charizard ex 199/165 creased damaged") == "Raw played"
    assert b("Charizard ex 199/165 Lightly Played LP") == "Raw played"
    assert b("Charizard ex 199/165 330 HP card") == "Raw"  # card HP isn't 'heavily played'


def test_clean():
    items = [
        {"item_id": "1", "title": "Charizard PSA 10", "sold_price": {"value": 300}, "shipping": {"value": 5}, "sold_at": "2026-11-01", "flags": []},
        {"item_id": "2", "title": "lot of cards", "sold_price": {"value": 30}, "shipping": None, "sold_at": "2026-11-01", "flags": ["lot"]},
        {"item_id": "3", "title": "Charizard", "sold_price": {"value": 99}, "shipping": {"value": 0}, "sold_at": "2026-11-01", "flags": ["outlier"], "best_offer_price_known": True},
        {"item_id": "4", "title": "Charizard", "sold_price": {"value": 120}, "shipping": {"value": 0}, "sold_at": "2026-11-01", "flags": [], "best_offer_price_known": False},
    ]
    rows = prices.clean(items)
    assert [r[0] for r in rows] == ["1", "3"]  # lot + hidden best offer dropped, mixed-condition outlier kept
    assert rows[0][1] == "PSA 10" and rows[0][4] == 5


def test_summarize():
    today = date(2026, 11, 7)
    sales = [(10.0, "2026-11-06"), (11.0, "2026-11-05"), (12.0, "2026-11-01"), (11.5, "2026-10-20"),
             (10.5, "2026-09-01"), (500.0, "2026-11-04")]  # 500 = typo outlier
    s = prices.summarize(sales, today)
    assert s["n"] == 5 and s["market"] == 11.25 and s["window"] == "30 d", s   # 4 sales in 30 days: their median
    assert s["d7"] == 11.0 and s["last_sold"] == "2026-11-06"
    assert prices.summarize([(5.0, "2026-11-01")], today)["low_confidence"]
    assert prices.summarize([], today) is None
    # Best Offer (true price hidden, <= list): dropped when 3+ clean sales exist, else kept and flagged
    bo = [(10.0, "2026-11-06", 0), (10.0, "2026-11-05", 0), (10.0, "2026-11-04", 0), (14.0, "2026-11-03", 1)]
    s = prices.summarize(bo, today)
    assert s["market"] == 10.0 and s["n"] == 3 and not s["incl_best_offer"]
    s = prices.summarize(bo[:2] + bo[3:], today)
    assert s["n"] == 3 and s["incl_best_offer"]
    # only old sales: still used, flagged stale, window = latest N
    s = prices.summarize([(20.0, "2026-01-01"), (22.0, "2026-02-01"), (24.0, "2026-03-01")], today)
    assert s["stale"] and s["market"] == 22.0 and s["window"] == "last 3"


def test_target_price():
    tp = listing.target_price
    assert tp("market", 10, 100.0, None, 0) == (90.0, "market", None)
    assert tp("lowest", 5, 100.0, 80.0, 1.5) == (74.5, "lowest", None)   # 80*0.95 - 1.5 postage
    p, used, warn = tp("lowest", 5, 100.0, None, 0)
    assert (p, used) == (95.0, "market") and warn                         # no listing -> market fallback
    assert tp("market", 5, None, None, 0)[0] is None                      # no data -> manual
    assert tp("market", 50, 1.0, None, 0.85)[0] == 0.99                   # floor
    d = {"own_market": 100.0, "name": "Charizard ex", "number": "183/165", "language": "en", "graded": False,
         "grader": None, "grade": None, "condition": "NM"}
    assert listing.price_draft(d, "market", 5) is None                   # your own figure: no eBay search
    assert (d["market"], d["price"], d["market_basis"]) == (100.0, listing.priced("market", 5, 100.0, None)[0], "your figure")


def test_post_cost_for():
    from core.prices import post_cost_for
    o = lambda code, paid: {"fulfillmentStartInstructions": [{"shippingStep": {"shippingServiceCode": code}}],
                            "pricingSummary": {"deliveryCost": {"value": str(paid), "currency": "GBP"}}}
    assert post_cost_for(o("UK_RoyalMail2ndClassLetter", 0), 0.91, 2.9) == 0.91      # free postage, 2nd class
    assert post_cost_for(o("UK_RoyalMail2ndClassLetter", 1.55), 0.91, 2.9) == 0.91
    assert post_cost_for(o("UK_RoyalMailTracked", 2.9), 0.91, 2.9) == 2.9            # tracked: what the buyer paid
    assert post_cost_for(o("UK_RoyalMailNextDay", 3.9), 0.91, 2.9) == 3.9
    assert post_cost_for(o("UK_RoyalMailTracked", 0), 0.91, 2.9) == 2.9              # nothing paid: tracked cost
    assert post_cost_for({}, 0.91, 2.9) == 0.91
    from core.prices import net_share
    # 5 cards in one order, £10 paid, 91p post + 15p packing taken ONCE and shared by price: £1 card gets 1/10 of it
    assert net_share(10.0, 0.91 + 0.15, 1.0, 10.0) == 0.89
    assert round(sum(net_share(10.0, 1.06, p, 10.0) for p in (1, 2, 2, 2, 3)), 2) == 8.94


def test_sheet_lot_shares():
    db = _fresh_db()
    from core import sheet
    add = lambda st, d: db.run("INSERT INTO drafts (status, listing_id, data_json) VALUES (?, '1', ?)", (st, json.dumps(d)))
    add("posted", {"lot": True, "title": "30th Celebration Pikachu Lot x2", "price": 3.0})
    lot = db.q("SELECT MAX(id) m FROM drafts")[0]["m"]
    for p in (1.0, 2.0):
        add("ended", {"name": "Pikachu", "number": "025/128", "set_name": "30th Celebration", "price": p,
                      "bundled_into": lot, "title": "Pikachu 025/128 30th Celebration"})
    its = sheet.items()
    assert [i["listing"] for i in its] == [1.0, 2.0] and all("lot" in i["note"] for i in its)   # lot itself: no row
    db.run("UPDATE drafts SET data_json=? WHERE id=?", (json.dumps({"lot": True, "title": "x Pikachu", "price": 3.0,
                                                                    "sold_net": 1.5, "sold_gross": 3.0}), lot))
    assert [i["sold"] for i in sheet.items()] == [0.5, 1.0]                                      # sale shared by price
    assert sheet.split(24.99, [1.0] * 20)[-1] == 1.24 and round(sum(sheet.split(24.99, [1.0] * 20)), 2) == 24.99
    assert sheet.split(None, [1, 2]) == [None, None]


def test_crop_recentre_and_check():
    import cv2
    import numpy as np
    from core import card_fit
    mk = np.zeros((400, 300), np.uint8)
    mk[100:300, 80:220] = 1                     # one card, 140 x 200 (at 1/4 scale)
    mk[0:6, :] = 1                              # the white strip at the top of a scan: an edge that isn't a card
    W, H, f = 140 * 4, 200 * 4, 4
    c = card_fit.recentre(mk, (150 * f, 174 * f, 0.0, 1.0), W, H, f)      # found 74 px (a third of a card) too high
    assert abs(c[0] / f - 150) <= 1 and abs(c[1] / f - 200) <= 1 and c[2:] == (0.0, 1.0)
    ii = cv2.integral(mk).astype(np.int64)
    box = lambda cx, cy: [(cx - 70, cy - 100), (cx + 70, cy - 100), (cx + 70, cy + 100), (cx - 70, cy + 100)]
    assert card_fit.bad_cut(ii, [(x * f, y * f) for x, y in box(150, 200)], f) == ""
    assert "down" in card_fit.bad_cut(ii, [(x * f, y * f) for x, y in box(150, 174)], f)  # Mew V's old cut: card lies lower


def test_tracked_postage():
    db = _fresh_db()
    from core import ebay
    for k, v in {"fulfillment_policy": "LETTER", "postage": 1.55, "postage_tracked": 3.5, "tracked_over": 20.0}.items():
        db.set_setting(k, v)
    assert ebay.postage_for(50.0) == ("LETTER", 1.55)                     # no tracked policy chosen: always letter
    db.set_setting("tracked_policy", "TRACKED")
    assert ebay.postage_for(19.99) == ("LETTER", 1.55) and ebay.postage_for(20.0) == ("TRACKED", 3.5)
    assert listing.priced("market", 5, 40.0, None)[0] == 38.0            # market has no postage in it: just 5 % off
    pr = lambda t: listing.priced("lowest", 0, None, t)[0]               # cheapest listing is a total: postage off
    assert pr(15.0) == 13.45                                              # 15 - 1.55 letter
    assert pr(40.0) == 36.5                                               # 40 - 3.50 tracked
    assert pr(22.0) == 19.99                  # 22-3.50 = 18.50 drops under the line: letter, just under it
    assert listing.priced("market", 0, None, None)[0] is None
    db.set_setting("cheap_policy", "CHEAP")                              # cheap-card policy under £5 at £0.99
    assert ebay.postage_for(4.99) == ("CHEAP", 0.99) and ebay.postage_for(5.0) == ("LETTER", 1.55)
    assert ebay.postage_for(None) == ("LETTER", 1.55)
    assert pr(4.0) == 3.01                    # 4 - 0.99 cheap postage (no floor known: the rule never lowers)
    assert pr(6.0) == 4.45                    # 6-1.55 = 4.45 is cheap-card side; 6-0.99 = 5.01 isn't: keeps 4.45
    db.set_setting("postage_cheap", 0.0)                                  # free postage on cards under £5
    cr = listing.cheapest_rule
    assert cr(3.00, 2.50, 1.00) == 2.49                                   # 1p under the cheapest copy
    assert cr(3.00, 2.50, 2.80) == 2.80                                   # never under the floor
    assert cr(3.00, 0.50, 0.50) == 0.99                                   # never under eBay's lowest price
    assert cr(2.00, 4.00, 1.00) == 2.00                                   # already cheapest: listing price kept
    assert cr(2.00, 4.00, 1.00, ceiling=3.50) == 3.50                     # morning job: back up to market
    assert cr(6.00, 2.50, 1.00) == 6.00                                   # £5 and over: rule doesn't apply
    assert cr(3.00, None, 1.00) == 3.00                                   # no other copy found
    assert cr(3.00, 1.50, None) == 3.00                                   # no floor known: never lowered
    assert cr(2.00, 4.00, None, ceiling=3.50) == 3.50                     # ...but may rise back to market
    assert listing.priced("market", 0, 3.0, 2.50, 1.0)[0] == 2.49         # a new listing follows the rule too
    db.set_setting("cheap_policy", "")
    assert cr(3.00, 2.50, 1.00) == 3.00                                   # off without a cheap-card policy
    assert pr(22.0) == 19.99


def test_draft_save_keeps_typed_price():
    ck, nr = listing.cond_key, listing.needs_reprice
    # raw card: the form's default grader/grade boxes ('PSA', '10') vs saved None/None is NOT a change
    assert ck(False, "PSA", "10", "NM") == ck(False, None, None, "NM")
    assert ck(False, None, None, "LP") != ck(False, None, None, "NM")          # real raw-condition change
    assert ck(True, "PSA", "10", None) != ck(True, "PSA", "9", None)            # real grade change
    assert not nr(13.03, 11.50, False, False, False)     # typed a price, Save & accept: keep 11.50
    assert nr(13.03, 13.03, False, True, False)          # condition changed, price untouched: re-price
    assert not nr(13.03, 11.50, False, True, False)      # condition changed AND typed price: typed wins
    assert nr(13.03, 11.50, False, False, True)          # 'Save & re-price' clicked: re-price
    # fields save one at a time: £3 typed, THEN Sealed ticked (PP-613 went up at £50.07 this way): £3 stays
    d = {"price": 50.07}
    listing.note_typed_price(d, 50.07, 3.0, False)
    assert d["price_typed"] and not nr(3.0, 3.0, False, True, False, d["price_typed"])
    listing.note_typed_price(d, 3.0, 3.0, False)         # a later save that doesn't touch the price: still yours
    assert d["price_typed"]
    listing.note_typed_price(d, 3.0, 3.0, True)          # Re-price now: the app's price again
    assert "price_typed" not in d and nr(3.0, 3.0, False, True, False, False)


def test_parse_search():
    from core.catalog import parse_search as ps
    assert ps("charizard 199") == {"lang": "en", "name": "charizard", "number": "199", "set": ""}
    assert ps("sv08 238") == {"lang": "en", "name": "", "number": "238", "set": "sv08"}
    assert ps("199/165")["number"] == "199" and ps("TG05")["number"] == "TG05"
    assert ps("charizard ex 199/165") == {"lang": "en", "name": "charizard ex", "number": "199", "set": ""}
    assert ps("pikachu sv08")["set"] == "sv08" and ps("pikachu sv08")["name"] == "pikachu"
    assert ps("リザードン 201")["lang"] == "ja" and ps("リザードン 201")["number"] == "201"
    assert ps("mew")["name"] == "mew" and ps("mew")["number"] == ""               # 'mew' is a name, not a set
    assert ps("Kingdra TG03/TG30") == {"lang": "en", "name": "Kingdra", "number": "TG03", "set": ""}


def test_xml_first():
    from core import ebay
    xml = ('<GetItemResponse><Ack>Success</Ack><Item><StartPrice currencyID="GBP">9.0</StartPrice>'
           '<SellingStatus><ListingStatus>Active</ListingStatus></SellingStatus></Item></GetItemResponse>')
    assert ebay.xml_first(xml, "StartPrice") == "9.0" and ebay.xml_first(xml, "ListingStatus") == "Active"
    assert ebay.xml_first(xml, "Missing") is None


def test_ev():
    rates = {"SIR": 0.05, "IR": 0.1}
    vals = {"SIR": [100.0, 50.0], "IR": [10.0, 20.0, 30.0]}
    ev_pack, contrib = ev.ev_per_pack(rates, vals, bulk=0.2)
    assert round(ev_pack, 4) == round(0.2 + 0.05 * 75 + 0.1 * 20, 4)  # 5.95
    m = ev.product_metrics(packs=36, price=180.0, ev_pack=ev_pack, promo_value=0)
    assert m["gbp_per_pack"] == 5.0 and m["score"] == 0.95 and m["product_ev"] == 214.2
    assert ev.product_metrics(9, 0, 5.0)["score"] is None


def test_ev_eras():
    from core import catalog
    assert [catalog.era_of(s) for s in ("sv08", "swsh12.5gg", "sm115", "xy7", "SV2a", "zzz", "me02.5", "30th")] == \
        ["sv", "swsh", "sm", "xy", "sv", None, "me", "me"]
    cfg = {"eras": {"sv": {"bulk_per_pack": 0.15, "rates": {"Rare": 1.0, "Double rare": 0.2}}},
           "sets": {"sv03.5": {"rates": {"Rare": 1.0, "Hyper rare": 0.019}}}}
    assert ev.rates_for("sv08", cfg) == ({"Rare": 1.0, "Double rare": 0.2}, 0.15, {})       # era default
    assert ev.rates_for("sv03.5", cfg)[0] == {"Rare": 1.0, "Hyper rare": 0.019}             # per-set override
    kinds = lambda sid, name, rel="": [k for k, *_ in ev.products_for(sid, name, rel)]
    assert kinds("sv08", "Surging Sparks", "2024-11-08") == ["Booster Box", "ETB", "Bundle"]
    assert kinds("sv03.5", "151", "2023-09-22") == ["ETB", "Bundle"]                        # no booster box
    assert kinds("sm12", "Cosmic Eclipse", "2019-11-01") == ["Booster Box", "ETB"]           # no bundles then
    assert next(p for k, n, p, q in ev.products_for("sm12", "Cosmic Eclipse") if k == "ETB") == 8
    # One Piece (TCGCSV) and price trends
    assert ev.op_rarity("Shanks (004) (Manga)", "SR") == "Manga rare"
    assert ev.op_rarity("Nami (SP)", "SR") == "SP"
    assert ev.op_rarity("Buggy (051) (Wanted Poster)", "R") == "R alt art"
    assert ev.op_rarity("Monkey.D.Luffy (Parallel)", "L") == "L alt art"
    assert ev.op_rarity("Shanks (004)", "SR") == "SR" and ev.op_rarity("Booster Box", None) is None
    assert ev.op_rarity("Gum-Gum Pistol (Alternate Art)", "DON!!") == "DON!!"
    assert ev.rates_for("OP09", {"eras": {"op": {"rates": {"SR": 0.33}}}}, "op") == ({"SR": 0.33}, 0.1, {})
    assert prices.sealed_title_ok("One Piece OP-09 Emperors in the New World Booster Box Sealed English",
                                  ["one piece", "booster box", "(OP09,OP-09)", "sealed"], ["case"], "en")
    assert not prices.sealed_title_ok("One Piece OP-10 Royal Blood Booster Box Sealed", ["one piece", "booster box", "(OP09,OP-09)", "sealed"], [], "en")
    assert not prices.sealed_title_ok("One Piece OP09 Booster Box Sealed Japanese", ["one piece", "booster box", "(OP09,OP-09)", "sealed"], [], "en")
    t = date(2026, 11, 17)
    h = [("2026-11-09", 90.0), ("2026-11-10", 100.0), ("2026-11-13", 104.0), ("2026-11-17", 110.0)]
    assert ev.trend7(h, t) == 10.0 and ev.trend30(h, t) == 22.2       # week: 10th -> 17th; month: 9th -> 17th
    assert ev.trend7([("2026-11-15", 100.0), ("2026-11-17", 120.0)], t) is None   # only 2 days apart: too soon
    assert next(p for k, n, p, q in ev.products_for("sv08", "Surging Sparks") if k == "ETB") == 9
    assert '"pokemon 151"' in ev.products_for("sv03.5", "151")[0][3]
    assert ev.open_label(1.2) == "Worth opening" and ev.open_label(0.5) == "Avoid opening" and ev.open_label(None) == "No price"
    assert ev.overall(0.8, 12.0) == "Hold / invest" and ev.overall(1.3, 0.0) == "Open it"
    assert ev.overall(0.13, None) == "Don't open"        # e.g. Evolving Skies box: priced for collectors, not opening
    assert ev.overall(0.6, -8.0) == "Avoid"              # poor to open AND price falling
    assert ev.overall(None, 3.0) == "No UK price"
    today = date(2026, 11, 10)
    hist = [("2026-10-20", 100.0), ("2026-11-01", 110.0), ("2026-11-10", 120.0)]
    assert ev.trend30(hist, today) == 20.0
    assert ev.trend30(hist[-2:], today) == 9.1
    assert ev.trend30([("2026-11-08", 100.0), ("2026-11-10", 150.0)], today) is None          # < 7 days of history
    assert ev.kind_of("Surging Sparks Elite Trainer Box") == "ETB"


def test_sealed_filter():
    junk = prices.SEALED_JUNK
    assert not prices.title_ok("Surging Sparks Elite Trainer Box Sleeves Sealed", ["Surging Sparks"], junk)
    assert prices.title_ok("Pokemon Surging Sparks Elite Trainer Box ETB Sealed", ["Surging Sparks"], junk)
    q, inc, exc = prices.parse_query(next(p[3] for p in ev.products_for("sv08", "Surging Sparks") if p[0] == "Bundle"))
    ok = lambda t: prices.sealed_title_ok(t, inc, exc)
    assert ok("Pokémon TCG Scarlet & Violet Surging Sparks Booster Bundle 6 Packs, New Sealed")    # real listing
    assert not ok("Pokemon TCG Costco Surging Sparks ETB & Booster Bundle - New and Sealed")       # combo deal
    assert not ok("2x Surging Sparks English Pokémon Booster Bundle Boxes, New & Sealed")
    assert not ok("Pokemon Surging Sparks Booster Bundle Sealed Box X25")
    assert not ok("Pokémon TCG Sealed Booster Bundle 2-Pack Surging Sparks Etb And Booster Bundle")
    q, inc, exc = prices.parse_query(next(p[3] for p in ev.products_for("sv08", "Surging Sparks") if p[0] == "ETB"))
    assert not prices.sealed_title_ok("Surging Sparks Pokemon Centre Elite Trainer Box SEALED", inc, exc)
    assert prices.sealed_title_ok("Pokemon TCG Surging Sparks Elite Trainer Box - New & Sealed", inc, exc)
    rows = [("a", 8.0), ("b", 11.0), ("c", 95.0), ("d", 99.0), ("e", 105.0)]
    assert [r[0] for r in prices.drop_cheap(rows, 1)] == ["c", "d", "e"]                   # sleeves at £8/£11 dropped
    assert prices.drop_cheap(rows[:2], 1) == rows[:2]                                       # too few to judge


def test_sealed_wrong_products_and_fakes():
    names = ("Evolutions", "Prismatic Evolutions", "Team Up", "151", "Pokémon Card 151 (Japanese)", "Sword & Shield",
             "Darkness Ablaze", "Brilliant Stars", "XY")
    ex = ev.conflicts("Evolutions", "xy", names)
    assert "prismatic evolutions" in ex and "mega evolutions" in ex and "scarlet & violet" in ex and "xy" not in ex
    pe = ev.conflicts("Prismatic Evolutions", "sv", names)
    assert "evolutions" not in pe and "prismatic evolutions" not in pe                       # part of its own name
    assert "scarlet & violet" not in pe and "team up" in pe                                  # own series / other set
    assert "sword & shield" not in ev.conflicts("Brilliant Stars", "swsh", names)             # series, not a product
    assert ev.conflicts("Pokémon Card 151 (Japanese)", "ja", names) == []

    def ok(name, era, kind, title, lang="en"):
        q, inc, exc = prices.parse_query(next(p[3] for p in ev.products_for("x", name) if p[0] == kind))
        return prices.sealed_title_ok(title, inc, exc + ev.conflicts(name, era, names), lang)
    # real titles stored under XY Evolutions / Team Up before this check existed
    assert not ok("Evolutions", "xy", "Booster Box", "*New & Sealed* Pokemon TCG - Mega Evolutions Chaos Rising Booster Box (36 Packs)")
    assert not ok("Evolutions", "xy", "ETB","Pokémon TCG Prismatic Evolutions Elite Trainer Box ETB Sealed")
    assert not ok("Evolutions", "xy", "ETB", "Pokemon TCG: Ascended Heroes Elite Trainer Box - ETB - Mega Evolutions")
    assert ok("Evolutions", "xy", "ETB", "Pokemon TCG - XY Evolutions Elite Trainer Box 2016 ETB Blastoise New Sealed")
    assert not ok("Team Up", "sm", "Booster Box", "Sealed Indonesian Team Up Booster Box - Tag Bolt SM9 AC3a Rare Sun & Moon GX")
    assert ok("Team Up", "sm", "Booster Box", "Pokemon Sun & Moon Team Up Booster Box Factory Sealed")
    # base sets named like their series: other sets' ETBs say 'Sword and Shield' too
    assert not ok("Sword & Shield", "swsh", "ETB", "Pokémon Sword and Shield Darkness Ablaze ETB Elite Trainer Box Eternatus Sealed")
    assert ok("Sword & Shield", "swsh", "ETB", "Pokemon TCG Sword and Shield Elite Trainer Box ETB Plus Zamazenta New Sealed")
    assert ok("Brilliant Stars", "swsh", "ETB", "Pokémon TCG Sword & Shield Brilliant Stars Elite Trainer Box ETB New Sealed")
    # a lone £150 'vintage box' against £900 of sales is not the product
    assert prices.drop_cheap([("a", 150.0)], 1, ref=900.0) == []
    assert prices.drop_cheap([("a", 850.0)], 1, ref=900.0) == [("a", 850.0)]
    risky = prices.risky_seller
    assert risky({"seller": {"feedbackScore": 2, "feedbackPercentage": "100.0"}}, 400.0)        # new account, £400
    assert not risky({"seller": {"feedbackScore": 2, "feedbackPercentage": "100.0"}}, 12.0)     # new account, £12 card
    assert risky({"seller": {"feedbackScore": 900, "feedbackPercentage": "91.2"}}, 12.0)        # poor feedback
    assert not risky({"seller": {"feedbackScore": 900, "feedbackPercentage": "99.8"}}, 1500.0)
    assert not risky({}, 1500.0)                                                                # no seller info


def test_condition_and_risk():
    from core import ebay
    cfi = ebay.condition_from_item
    cc = lambda text, *info: {"conditionDescriptors": [{"name": "Card Condition", "values": [{"content": text, "additionalInfo": list(info)}]}]}
    assert cfi({**cc("Near mint or better", "Minor corner and edge wear"), "description": "<p>No creases at all.</p>"}) == \
        {"graded": False, "condition": "NM", "downgraded": False}      # eBay's own NM preset text is not damage
    assert cfi(cc("Moderately played (Very good)", "Moderate creasing"))["condition"] == "MP"
    assert cfi(cc("Lightly played (Excellent)"))["condition"] == "LP"
    assert cfi(cc("Damaged"))["condition"] == "HP"
    assert cfi({**cc("Near mint or better"), "description": "Small crease on the back, see photo 3"}) == \
        {"graded": False, "condition": "MP", "downgraded": True}       # declared NM, admits a crease
    assert cfi({**cc("Near mint or better"), "description": "Crease-free, no bends, never played"})["condition"] == "NM"
    g = cfi({"conditionDescriptors": [{"name": "Professional Grader", "values": [{"content": "Professional Sports Authenticator (PSA)"}]},
                                      {"name": "Grade", "values": [{"content": "10"}]},
                                      {"name": "Certification Number", "values": [{"content": "99061238"}]}]})
    assert g == {"graded": True, "grader": "PSA", "grade": "10", "cert": "99061238"}
    assert cfi({"title": "x"}) is None                                 # no descriptors: title decides
    risk = ebay.listing_risk
    base = {"seller": {"feedbackScore": 300, "feedbackPercentage": "99.6"}, "image": {"imageUrl": "u"},
            "additionalImages": [{}, {}], "title": "Charizard ex 199/165", "description": "<p>Lovely card, see photos</p>"}
    assert risk(base, 80.0, 100.0) == ([], [])
    assert risk({**base, "seller": {"feedbackScore": 3, "feedbackPercentage": "100.0"}}, 80.0, 100.0)[0] == ["new seller (3 feedback) at £80"]
    assert risk({**base, "seller": {"feedbackScore": 3, "feedbackPercentage": "100.0"}}, 20.0, 25.0) == ([], [])   # cheap card, fine
    assert risk({**base, "seller": {"feedbackScore": 30, "feedbackPercentage": "100.0"}}, 40.0, 50.0) == ([], ["seller has 30 feedback"])
    assert risk({**base, "description": "High quality proxy card for casual play"}, 80.0, 100.0)[0] == ["description says 'proxy'"]
    assert risk({**base, "lotSize": 4}, 80.0, 100.0)[0] == ["lot of 4"]
    assert risk(base, 15.0, 100.0)[0] == ["15% of market: too cheap to be real"]
    assert risk({**base, "additionalImages": []}, 30.0, 100.0) == ([], ["only 30% of market", "1 photo"])
    asks, track = prices.rebucket_played([("a", "d", "k", "Raw", "t", 9.0, "", ""), ("b", "d", "k", "Raw", "t", 9.0, "", "")],
                                         [("a", "k", "Raw", "t", 9.0), ("b", "k", "PSA 10", "t", 9.0)], {"a", "b"})
    assert [a[3] for a in asks] == ["Raw played", "Raw played"] and [t[2] for t in track] == ["Raw played", "PSA 10"]


def test_listing_photos():
    from PIL import Image, ImageDraw
    from core import vision

    def photo(card_rgb, bg_rgb):
        im = Image.new("RGB", (300, 400), bg_rgb)
        ImageDraw.Draw(im).rectangle((40, 40, 260, 360), fill=card_rgb)
        return im
    back_dark, back_white = photo((30, 70, 170), (40, 40, 40)), photo((30, 70, 170), (245, 245, 245))
    front_dark = photo((230, 200, 60), (40, 40, 40))
    assert vision.is_card_back(back_dark) and vision.is_card_back(back_white) and not vision.is_card_back(front_dark)
    assert not vision.on_white(back_dark) and vision.on_white(back_white) and not vision.on_white(front_dark)
    v = vision.photo_verdict
    assert v([False], [False], None, "NM") == ("no photo of the back", "NM", [])
    assert v([False, True], [False, True], None, "NM")[0].startswith("photos on a white background")
    assert v([False, True], [True, False], None, "NM") == (None, "NM", [])     # front on white, back not: fine
    base = {"front_seen": True, "back_seen": True, "white_background": False, "condition": None, "notes": []}
    g = lambda **k: vision.PhotoGrade(**{**base, **k})
    assert v([True], [False], g(condition="LP", notes=["whitening on back corners"]), "NM") == (None, "LP", ["whitening on back corners"])
    assert v([True], [False], g(condition="NM"), "LP") == (None, "LP", [])      # photos never upgrade a seller's own grade
    assert v([True], [False], g(back_seen=False), "NM")[0] == "no photo of the back"   # Claude overrides the heuristic
    assert v([True], [False], g(white_background=True), "NM")[0].startswith("photos on a white")
    assert vision.photo_urls({"image": {"imageUrl": "https://i.ebayimg.com/images/g/x/s-l225.jpg"},
                              "additionalImages": [{"imageUrl": "https://i.ebayimg.com/images/g/y/s-l1600.jpg"}]}) == \
        ["https://i.ebayimg.com/images/g/x/s-l1600.jpg", "https://i.ebayimg.com/images/g/y/s-l1600.jpg"]
    assert vision.photo_urls({}) == []


def test_ev_breakdown():
    info = {"cards": [{"card": "Charizard ex", "id": "x-1", "rarity": "Special illustration rare", "value": 200.0, "source": "sold ×5"},
                      {"card": "Mew ex", "id": "x-2", "rarity": "Special illustration rare", "value": 50.0, "source": "asks ×9"},
                      {"card": "Pikachu", "id": "x-3", "rarity": "Illustration rare", "value": 10.0, "source": "sold ×4"}],
            "rates": {"Special illustration rare": 0.02, "Illustration rare": 0.1}, "bulk": 0.15}
    cards, rar, tot = ev.breakdown(info, 36)
    assert tot == {"ev_pack": 3.65, "product_ev": 131.4, "bulk": 5.4}          # 0.15 + 0.02×125 + 0.1×10 = 3.65 per pack
    assert [(c["card"], c["pulls"], c["gbp"]) for c in cards] == [("Charizard ex", 0.36, 72.0), ("Pikachu", 3.6, 36.0), ("Mew ex", 0.36, 18.0)]
    assert rar[0] == {"rarity": "Special illustration rare", "cards": 2, "avg_value": 125.0, "rate": 0.02, "one_in": 50,
                      "per_pack": 2.5, "per_product": 90.0}
    assert ev.breakdown({"cards": [], "rates": {}, "bulk": 0}, 9) == ([], [], {"ev_pack": 0, "product_ev": 0, "bulk": 0})
    r, bulk, extra = ev.rates_for("sv05")
    assert r["Special illustration rare"] == 0.0116 and r["ACE SPEC Rare"] == 0.05 and bulk == 0.15     # 2024 standard
    assert ev.rates_for("sv01")[0]["Special illustration rare"] == 0.031                                 # 2023 sets, 1 in 32
    assert "Illustration rare" not in ev.rates_for("sv08.5")[0]                                         # Prismatic: all SIR
    assert ev.rates_for("swsh4.5")[2]["swsh4.5sv"]["Shiny rare"] == 0.25                                 # Shiny Vault keyed right


def test_title_ok():
    ok = prices.title_ok
    assert ok("Charizard ex 199/165 SIR Pokemon 151 NM", ["Charizard"], number="199/165", lang="en")
    assert not ok("Charizard ex 199/165 SIR Japanese", ["Charizard"], number="199/165", lang="en")
    assert ok("Charizard ex 201/165 SV2a Japanese SAR", ["Charizard"], number="201/165", lang="ja")
    assert not ok("Charizard ex 201/165 SAR", ["Charizard"], number="201/165", lang="ja")
    assert not ok("Charizard ex 1199/165 custom proxy", ["Charizard"], number="199/165", lang="en")
    assert ok("Pikachu 25/165 Pokemon 151", ["Pikachu"], number="025/165", lang="en")       # unpadded seller
    assert not ok("Pikachu 125/165", ["Pikachu"], number="025/165", lang="en")
    q, inc, exc = prices.parse_query('"151" "booster bundle" sealed -opened -"pokemon center"')
    assert q == "151 booster bundle sealed" and exc == ["opened", "pokemon center"]
    assert ok("Pokemon 151 Booster Bundle Sealed New", inc, prices.SEALED_JUNK + tuple(exc))
    assert not ok("Pokemon 151 Booster Bundle Pokemon Center", inc, prices.SEALED_JUNK + tuple(exc))


def test_ask_bucket():
    ab = prices.ask_bucket
    assert ab({"title": "Charizard ex 199/165 PSA 10", "conditionId": "2750"}) == "PSA 10"
    assert ab({"title": "Charizard ex 199/165 graded slab", "conditionId": "2750"}) is None
    assert ab({"title": "Charizard ex 199/165 NM", "conditionId": "4000"}) == "Raw"
    assert ab({"title": "Charizard ex 199/165 PSA 10 ready", "conditionId": "4000"}) is None


def _fresh_db():
    import tempfile
    from core import db
    db.DB, db._ready = Path(tempfile.mkdtemp()) / "t.db", False
    return db


def test_market_priority():
    db = _fresh_db()
    k = "en:test-1"
    assert prices.market_for(k) == (None, None, "Raw")                                   # no eBay data: no value
    db.many("INSERT INTO asks (item_id, seen_on, card_key, bucket, title, total, url) VALUES (?,?,?,?,?,?,?)",
            [(f"a{i}", "2026-11-07", k, "Raw", "t", v, "") for i, v in enumerate([90.0, 95.0, 100.0])])
    v, st_, basis = prices.market_for(k)
    assert v == 92.5 and st_["kind"] == "asks" and "asks ×3 (low quartile)" in basis, basis   # cheaper asks sell
    assert prices.market_for(k, condition="LP")[0] == round(92.5 * prices.COND_DEFAULT[30]["LP"], 2)   # NM £30-100
    assert not prices.solid(st_)                                                         # 3 asks: not enough for deals
    db.many(prices.SALE_INSERT,
            [(f"s{i}", k, "Raw", "t", v, 0, "2026-11-0" + str(i + 1), "", "", "ebay", 0) for i, v in enumerate([80.0, 82.0, 84.0])])
    v, st_, basis = prices.market_for(k)
    assert v == 82.0 and "sold ×3" in basis and "ebay" in basis and prices.solid(st_), basis   # sold beats asks
    assert prices.market_for(k, "PSA", "10")[0] is None                                  # no PSA data
    k2 = "en:test-2"
    db.run(prices.SALE_INSERT, ("t1", k2, "Raw", "t", 30.0, 0, "2026-11-05", "", "", "ebay", 0))
    v, st_, basis = prices.market_for(k2)
    assert v == 30.0 and st_["kind"] == "thin" and "thin: 1 sale" in basis and not prices.solid(st_)
    db.set_setting(f"override:{k}:Raw", {"value": 50.0})
    assert prices.market_for(k) == (50.0, {"kind": "override", "n": None}, "Raw · manual override")
    assert prices.market_for(k, condition="LP")[0] == round(50 * prices.COND_DEFAULT[30]["LP"], 2)


def test_item_market():
    """List cards market = sold median WITHOUT postage (pokepulse's way); asks × SOLD_PER_ASK until 3 sales exist."""
    db = _fresh_db()
    k, today = "en:test-3", date.today().isoformat()
    assert prices.item_market(k) == (None, None, None)
    db.many("INSERT INTO asks (item_id, seen_on, card_key, bucket, title, total, url) VALUES (?,?,?,?,?,?,?)",
            [(f"a{i}", today, k, "Raw", "t", v, "") for i, v in enumerate([38.0, 40.0, 42.0])])
    v, st_, basis = prices.item_market(k)
    assert v == round(40.0 * prices.SOLD_PER_ASK, 2) and st_["kind"] == "estimate" and "no solds yet" in basis
    db.many(prices.SALE_INSERT, [(f"s{i}", k, "Raw", "t", p, 2.7, today, "", "", "ebay", 0)
                                 for i, p in enumerate([29.3, 29.82, 31.9])])
    v, st_, basis = prices.item_market(k)
    assert v == 29.82 and "without postage" in basis                    # not 32.52 (with postage)
    assert prices.item_market(k, condition="LP")[0] == round(29.82 * prices.COND_DEFAULT[10]["LP"], 2)


def test_title_junk():
    ok = lambda t: prices.title_ok(t, ["Umbreon"], number="215/203", lang="en")
    assert ok("Umbreon VMAX 215/203 Evolving Skies Secret Rare Full Art Holo")
    assert ok("2021 POKEMON EVOLVING SKIES 215/203 UMBREON VMAX SECRET RARE")
    assert not ok("Umbreon VMAX 215/203 Evolving Skies Extended Art Binder Insert 9-Pocket")
    assert not ok("METAL Card Umbreon VMAX Evolving Skies 215/203 For Display")
    assert not ok("Pokemon Modern Chase Cards Sticker Pack Umbreon 215/203")
    assert not ok("Umbreon VMAX 215/203 Evolving Skies Secret Rare Full Art Holo Spanish")
    assert not ok("Umbreon VMAX 215/163 Fusao de Golpe Ultra Rare Holo 2021")          # same number, other set
    assert prices.title_ok("Mew ex 232/091 Paldean Fates", ["Mew"], number="232/91", lang="en")   # 091 == 91
    assert prices.junk_title("Charizard ex 199/165 Keyring") and not prices.junk_title("Charizard ex 199/165 NM")


def test_condition_mults():
    tc = prices.title_condition
    assert tc("Charizard 4/102 Base Set") == "NM" and tc("Charizard 4/102 LP") == "LP"
    assert tc("Charizard Moderately Played") == "MP" and tc("Charizard damaged crease") == "HP"
    assert tc("Charizard Heavily Played") == "HP" and tc("Charizard 120 HP holo") == "NM"   # HP stat, not a grade
    assert tc("Charizard played") is None and tc("Charizard LP/MP") is None
    # 10 cards worth ~£50 NM: LP at 90 %, MP at 60 %; nothing in the other bands -> defaults / band below
    rows = [(f"c{i}", t, v) for i in range(10) for t, v in (("x NM", 50), ("x", 50), ("x", 50), ("x LP", 45), ("x MP", 30))]
    table, n = prices.condition_mults_from(rows)
    assert n == 10 and table[30] == {"LP": 0.9, "MP": 0.6, "HP": 0.6}    # HP <= MP
    assert table[0] == prices.COND_DEFAULT[0] and table[100] == table[30]
    import unittest.mock as um
    with um.patch.object(prices.db, "setting", lambda k, d=None: None):
        assert prices.condition_mult("NM", 50) == (1.0, "")
        assert prices.condition_mult("MP", 50)[0] == prices.COND_DEFAULT[30]["MP"]
        assert prices.condition_mult("MP", 5)[0] == prices.COND_DEFAULT[0]["MP"]
        assert prices._cond(50.0, "MP")[0] == round(50 * prices.COND_DEFAULT[30]["MP"], 2)
        assert prices._cond(50.0, "MP", graded=True) == (50.0, "")


def test_sealed_titles():
    sc = prices.sealed_card
    assert sc("Flareon EX 014/131 Stamped Sealed Promo") and sc("Pikachu SVP 101 promo sealed")
    assert not sc("Charizard ex 199/165 pulled from sealed packs") and not sc("fresh from sealed booster NM")
    assert prices.title_ok("Pikachu 101 sealed promo", ["Pikachu"], sealed=True)
    assert not prices.title_ok("Pikachu 101 promo", ["Pikachu"], sealed=True)
    assert not prices.title_ok("Pikachu 101 sealed promo", ["Pikachu"], sealed=False)   # plain card: not sealed ones
    assert prices.title_ok("Pikachu 101 promo from sealed pack", ["Pikachu"], sealed=False)
    from core import sheet
    d = {"name": "Pikachu", "number": "101", "set_name": "SVP", "language": "en", "graded": False, "condition": "NM",
         "sealed": True}
    assert "Pikachu 101 Sealed SVP" in listing.title_for(d) and sheet.card_label(d) == "Pikachu 101 Sealed"


def test_japanese_sets_and_counterparts():
    from core import catalog
    assert catalog.set_label("ja", {"set": {"id": "SV4K"}}) == "Ancient Roar SV4K"
    assert catalog.set_label("ja", {"set": {"id": "SV-P"}}) == "SV-P Promo"
    assert catalog.set_label("ja", {"set": {"id": "XX9"}}) == "XX9"          # unknown code: the code alone
    assert catalog.set_label("en", {"set": {"id": "sv08", "name": "Surging Sparks"}}) == "Surging Sparks"
    jp = {"category": "Pokemon", "hp": 210, "types": ["Fighting"], "retreat": 1, "attacks": [{"damage": 140}]}
    en = {**jp, "name": "Cornerstone Mask Ogerpon ex", "attacks": [{"damage": "140"}]}
    assert catalog._print_id(jp) == catalog._print_id(en)
    assert catalog._print_id(jp) != catalog._print_id({**en, "hp": 220})


def test_lazy_session_state():
    from streamlit.runtime.state.session_state import SessionState
    from ui import common  # noqa: F401  (patches filtered_state)
    s = SessionState()
    s["price"] = 5.0
    v = s.filtered_state
    assert "price" in v and v["price"] == 5.0 and "title" not in v and dict(v) == {"price": 5.0}


def test_condition_from_photos():
    import tempfile, os, numpy as np
    from PIL import Image, ImageDraw
    from core import vision

    def back(specks=0, wrapper=False):
        im = Image.new("RGB", (1000, 1300), (20, 20, 20))
        dr = ImageDraw.Draw(im)
        dr.rounded_rectangle((250, 250, 750, 950), 18, fill=(30, 50, 170))        # blue border
        dr.rectangle((280, 280, 720, 920), fill=(150, 170, 210))                   # the art
        rng = np.random.default_rng(1)
        for _ in range(specks):                                                    # whitening on the edge
            x, y = rng.integers(250, 750), rng.choice([251, 948])
            dr.ellipse((x - 3, y - 2, x + 3, y + 2), fill=(235, 235, 235))
        if wrapper:                                                                # glare streaks on the plastic
            for _ in range(150):
                x, y = rng.integers(240, 760), rng.integers(240, 960)
                dr.line((x, y, x + rng.integers(-60, 60), y + rng.integers(-60, 60)), fill=(240, 240, 240), width=3)
        f = tempfile.NamedTemporaryFile(suffix=".png", delete=False)
        im.save(f.name)
        return f.name

    clean, worn, worse, wrapped = back(), back(40), back(300), back(wrapper=True)
    try:
        assert vision.condition_from_wear(vision.back_wear(clean))[0] == "NM"
        assert vision.condition_from_wear(vision.back_wear(worn))[0] == "LP"
        c, _, warn = vision.condition_from_wear(vision.back_wear(worse))
        assert c == "LP" and "may be MP" in warn                    # never MP by itself
        assert not vision.looks_sealed(vision.back_border(clean)) and vision.looks_sealed(vision.back_border(wrapped))
        assert not vision.looks_sealed(vision.back_border(worse))           # whitening stays at the edge
    finally:
        for f in (clean, worn, worse, wrapped):
            os.unlink(f)
    assert vision.condition_from_wear(None)[0] == "NM" and "check" in vision.condition_from_wear(None)[2].lower()
    # nicks and flecks along the border's sides (a scanned Ditto with almost no white area): LP, never MP by itself
    assert vision.condition_from_wear(0.0, 6.0)[0] == "NM" and vision.condition_from_wear(0.0, 13.0)[0] == "LP"
    c, _, warn = vision.condition_from_wear(0.0, 700.0)
    assert c == "LP" and "may be MP" in warn
    # a condition change carries into the title (and an LP note back to NM is dropped)
    read = vision.OcrRead(pair_ok=True, language="en", name_en="Mew", name_printed="Mew", number="53/108",
                          set_code=None, set_name_en=None, variant="normal", graded=False, grader=None, grade=None,
                          cert_number=None, condition="LP", condition_notes=["Light whitening"], condition_summary="x",
                          uncertain_fields=[])
    d = {"name": "Mew", "number": "53/108", "set_name": "Roaring Skies", "language": "en", "graded": False,
         "grader": None, "grade": None, "condition": "LP", "read": read.model_dump()}
    d["title"], d["description"] = listing.title_for(d), listing.description_for(d, read)
    listing.set_condition(d, "MP")
    assert " MP " in d["title"] and "Moderately Played" in d["description"]
    listing.set_condition(d, "NM")
    assert " NM " in d["title"] and "whitening" not in d["description"]
    d["title"] = "My own title"
    listing.set_condition(d, "HP")
    assert d["title"] == "My own title"


def test_refresh_plan():
    from datetime import datetime, timedelta, timezone
    db = _fresh_db()
    now = datetime(2026, 11, 12, 12, tzinfo=timezone.utc)
    prices.follow("en:a", 1, "scanner", now=now)
    prices.follow("en:b", 3, "watched", now=now - timedelta(days=2))
    prices.follow("en:c", 2, "viewed", now=now)
    prices.follow("en:old", 3, "watched", now=now - timedelta(days=40))                 # unseen 30+ days: dropped
    prices.follow("en:a", 2, "viewed", now=now)                                           # higher priority wins
    prices.follow("en:a", 1, "scanner", now=now)                                          # ...and is kept
    db.run("INSERT INTO fetches VALUES (?,?)", ("ask:en:c", (now - timedelta(hours=1)).isoformat()))   # fresh: skip
    plan = [(r["card_key"], r["priority"]) for r in prices.refresh_plan(now)]
    assert plan == [("en:b", 3), ("en:a", 2)], plan
    assert not db.q("SELECT 1 FROM followed WHERE card_key='en:old'")


def test_judge():
    from datetime import datetime, timezone
    now = datetime(2026, 11, 9, 12, tzinfo=timezone.utc)
    auc, fix = {"buying": "AUCTION", "qty_sold": 0}, {"buying": "FIXED_PRICE", "qty_sold": 0}
    ship = {"shippingOptions": [{"shippingCost": {"value": "1.50"}}]}
    assert prices.judge(auc, None, now) == ("gone", None)
    assert prices.judge(auc, {"itemEndDate": "2026-11-10T00:00:00.000Z", "bidCount": 3}, now) == ("active", None)
    assert prices.judge(auc, {"itemEndDate": "2026-11-09T10:00:00.000Z", "bidCount": 0}, now) == ("ended", None)
    assert prices.judge(auc, {"itemEndDate": "2026-11-09T10:00:00.000Z", "bidCount": 5,
                              "currentBidPrice": {"value": "41.00"}, **ship}, now) == ("sold", (41.0, 1.5, "2026-11-09", False))
    sold_out = {"price": {"value": "99.99"}, "itemEndDate": "2026-11-08T20:00:00.000Z",
                "estimatedAvailabilities": [{"estimatedSoldQuantity": 1, "estimatedAvailabilityStatus": "OUT_OF_STOCK"}]}
    assert prices.judge(fix, sold_out, now) == ("sold", (99.99, 0.0, "2026-11-08", False))
    assert prices.judge(fix, {**sold_out, "buyingOptions": ["FIXED_PRICE", "BEST_OFFER"]}, now)[1][3] is True
    seller_ended = {"price": {"value": "99.99"}, "itemEndDate": "2026-11-08T20:00:00.000Z",
                    "estimatedAvailabilities": [{"estimatedSoldQuantity": 0, "estimatedAvailabilityStatus": "IN_STOCK"}]}
    assert prices.judge(fix, seller_ended, now) == ("ended", None)
    still_live = {"price": {"value": "99.99"}, "estimatedAvailabilities": [{"estimatedAvailabilityStatus": "IN_STOCK"}]}
    assert prices.judge(fix, still_live, now) == ("active", None)
    # multi-quantity listing that sold out before its end date: out of stock counts as sold today
    multi = {"price": {"value": "5.00"}, "estimatedAvailabilities": [{"estimatedSoldQuantity": 7, "estimatedAvailabilityStatus": "OUT_OF_STOCK"}]}
    assert prices.judge(fix, multi, now) == ("sold", (5.0, 0.0, "2026-11-09", False))


def test_parse_lines():
    from core import vision
    L = lambda t, cy, h=0.03: (t, 0.5, cy, h)
    p = vision.parse_lines([L("Charizard ex", 0.05, 0.06), L("HP 330", 0.05), L("Burning Darkness", 0.6),
                            L("199/165", 0.95), L("MEW", 0.96), L("Illustration rare", 0.97)])
    assert (p["number"], p["set_codes"], p["name"], p["language"], p["graded"]) == ("199/165", ["MEW"], "Charizard ex", "en", False)
    p = vision.parse_lines([L("Pikachu", 0.05, 0.06), L("HP 60/", 0.05), L("025/", 0.95), L("165", 0.95)])   # split number
    assert p["number"] == "025/165" and p["set_codes"] == []
    p = vision.parse_lines([L("リザードンeX", 0.05, 0.06), L("m330", 0.06), L("G", 0.95), L("sv2a", 0.95), L("201/165SAR", 0.96)])
    assert (p["number"], p["set_codes"], p["language"], p["name"]) == ("201/165", ["SV2a"], "ja", "リザードンeX")   # real OCR output
    p = vision.parse_lines([L("Pikachuex", 0.05, 0.06), L("SSPE", 0.95), L("238/191", 0.95), L("MEWEN", 0.96)])
    assert p["set_codes"] == ["SSPE", "SSP", "MEW"]                                                # language mark stripped
    p = vision.parse_lines([L("PSA", 0.05), L("2023 POKEMON SV EN-151", 0.08), L("#199 CHARIZARD EX", 0.1, 0.02),
                            L("GEM MT 10", 0.12), L("81234567", 0.13), L("Charizard ex", 0.4, 0.05), L("199/165", 0.9)])
    assert (p["graded"], p["grader"], p["grade"], p["cert"], p["number"]) == (True, "PSA", "10", "81234567", "199/165")
    assert vision.parse_lines([L("HP 330", 0.05), L("330/", 0.05)])["number"] is None              # HP is not a number
    # stage labels and evolution lines are never the name, even when OCR makes them the tallest text
    assert vision.parse_lines([L("STAGEZ", 0.03, 0.08), L("Charizard ex", 0.06, 0.05)])["name"] == "Charizard ex"
    assert vision.parse_lines([L("リザードか5進化", 0.03, 0.08), L("リザードンeX", 0.06, 0.05)])["name"] == "リザードンeX"
    # raw TAG TEAM / ACE SPEC cards are not slabs; a wrapped two-line name is joined (real OCR output)
    p = vision.parse_lines([("Moltres&", 0.27, 0.05, 0.034), ("QX300", 0.72, 0.07, 0.066), ("BASIC", 0.1, 0.06, 0.021),
                            ("Zapdos&Articuno", 0.39, 0.08, 0.038), ("TAG", 0.11, 0.12, 0.026), ("TEAM", 0.27, 0.12, 0.029),
                            L("TAG TEAM rule", 0.9), L("When your TAG TEAM is", 0.92), L("SM210", 0.93)])
    assert (p["name"], p["graded"], p["grader"], p["number"], p["set_codes"]) == ("Moltres & Zapdos & Articuno", False, None, None, [])
    assert vision.parse_lines([L("Prime Catcher", 0.05, 0.06), L("ACE SPEC", 0.1), L("157/162", 0.95)])["graded"] is False
    p = vision.parse_lines([L("TAG", 0.04), L("9", 0.06), L("POKEMON 2019", 0.08), L("Charizard", 0.4, 0.05)])   # a TAG slab
    assert (p["graded"], p["grader"], p["grade"]) == (True, "TAG", "9")
    assert vision.parse_lines([L("PSA", 0.05), L("Charizard", 0.4, 0.05)])["graded"] is False   # stray word, no grade/cert


def test_pick_card():
    from core import vision
    mk = lambda i, local, total, date: {"id": i, "localId": local, "set": {"cardCount": {"official": total}, "releaseDate": date}}
    assert vision.printed_full(mk("x", "TG03", 30, "")) == "TG03/TG30"
    assert vision.printed_full(mk("x", "GG34", 70, "")) == "GG34/GG70"
    assert vision.printed_full(mk("x", "033", 163, "")) == "033/163"
    kingdra = [mk("swsh10tg-TG03", "TG03", 30, "2022-05-27"), mk("swsh5-33", "033", 163, "2021-03-19"),
               mk("neo1-8", "8", 111, "2000-12-16"), mk("dp6-7", "7", 100, "2008-08-20")]
    # real OCR reads from the user's photos, look-alike characters and all
    best, cands = vision.pick_card(kingdra, ["E TG03/1G30020222", "0"])
    assert best["id"] == "swsh10tg-TG03" and cands == [best]
    snorlax = [mk("swsh11tg-TG10", "TG10", 30, "2022-09-09"), mk("swsh11-143", "143", 196, "2022-09-09"),
               mk("ex15-10", "10", 100, "2006-11-01")]
    assert vision.pick_card(snorlax, ["G TGIO/TGBO★"])[0]["id"] == "swsh11tg-TG10"
    mareep = [mk("swsh12.5gg-GG34", "GG34", 70, "2023-01-20"), mk("swsh7-54", "054", 203, "2021-08-27")]
    assert vision.pick_card(mareep, ["EGGB4/GG70★"])[0]["id"] == "swsh12.5gg-GG34"
    best, cands = vision.pick_card(kingdra, ["Pokemon/Nintendo"])        # nothing useful read: no pick, newest first
    assert best is None and [c["id"] for c in cands][:2] == ["swsh10tg-TG03", "swsh5-33"]
    # the first full read already has the gallery number: its bottom lines pick the card with no extra OCR pass
    L = lambda t, cy: (t, 0.5, cy, 0.02)
    lines = [L("Miltank", 0.05), L("Miltankproduces highlynutritious milk,", 0.84), L("M", 0.955), L("GG24/GG70", 0.957),
             L("and", 0.96), L("©2023 Pokemon/Nintendo/Creotures/", 0.975), L("GAMEFREAK", 0.98)]
    assert vision.bottom_reads(lines) == ["M", "GG24/GG70", "and", "©2023 Pokemon/Nintendo/Creotures/", "GAMEFREAK"]
    miltank = [mk("swsh12.5gg-GG24", "GG24", 70, "2023-01-20"), mk("sv04-147", "147", 182, "2023-11-03"),
               mk("swsh10-126", "126", 189, "2022-05-27")]
    assert vision.pick_card(miltank, vision.bottom_reads(lines))[0]["id"] == "swsh12.5gg-GG24"
    assert vision.pick_card(miltank, ["GGPAVGG70★", "1GCPAIGG70★"])[0] is None   # the number bands alone misread it
    # promos print an id with no total: 'SM210' picks the Black Star promo over the set cards
    birds = [mk("smp-SM210", "SM210", 248, "2019-08-23"), mk("sm115-44", "44", 68, "2019-08-23"), mk("sm115-66", "66", 68, "2019-08-23")]
    birds[0]["set"]["id"] = "smp"
    assert vision.printed_full(birds[0]) == "SM210"   # TCGdex counts the promo set (248) but the card says SM210
    assert vision.pick_card(birds, ["IUus.HYOGONOSUKE", "SM210", "©2019Pokemon"])[0]["id"] == "smp-SM210"


def test_card_quad():
    import numpy as np
    import cv2
    from core import vision
    img = np.full((2800, 2000, 3), 20, np.uint8)
    rect = ((1000, 1400), (1300, 1800), 8)                               # card-shaped bright box, slightly rotated
    cv2.fillPoly(img, [cv2.boxPoints(rect).astype(np.int32)], (200, 190, 60))
    q = vision.card_quad(img)
    assert q is not None and vision.warp_card(img, q).shape == (2100, 1500, 3)
    assert vision.card_quad(np.full((2800, 2000, 3), 20, np.uint8)) is None


def test_pair_photos():
    import numpy as np
    from PIL import Image
    from core import vision
    rng = np.random.default_rng(1)
    back = rng.integers(0, 255, (64, 48, 3))
    mk = lambda a: Image.fromarray(np.clip(a, 0, 255).astype("uint8"))
    backs = [mk(back * s + rng.normal(0, 12, back.shape)) for s in (0.8, 1.0, 1.1, 0.9, 1.05)]  # exposure + noise
    fronts = [mk(rng.integers(0, 255, back.shape)) for _ in range(5)]
    # the user's real upload order: F B B F B F B F B F (backs before fronts from card 2 on)
    seq = [("a1", fronts[0]), ("a2", backs[0]), ("b1", backs[1]), ("b2", fronts[1]), ("c1", backs[2]),
           ("c2", fronts[2]), ("d1", backs[3]), ("d2", fronts[3]), ("e1", backs[4]), ("e2", fronts[4])]
    pairs = vision.pair_photos(seq)
    assert [(seq[f][0], seq[b][0]) for f, b in pairs] == [("a1", "a2"), ("b2", "b1"), ("c2", "c1"), ("d2", "d1"), ("e2", "e1")]
    # neighbour pairing: front/back decided inside each pair, either way round; a non card-by-card batch is refused
    s = {i: float(i in (1, 2, 5)) for i in range(6)}
    f = {i: i in (1, 2, 5) for i in range(6)}
    assert vision.order_pairs([0, 1, 2, 3, 4, 5], s, f)[0] == [(0, 1), (3, 2), (4, 5)]
    assert vision.order_pairs([0, 3, 4, 1, 2, 5], s, f)[0] is None
    # one card: nothing to compare, so filename order decides (natural sort: IMG_9 before IMG_10)
    assert vision.pair_photos([("IMG_10", backs[0]), ("IMG_9", fronts[0])]) == [(1, 0)]
    # slab backs through plastic score as low as 4 (real batch): decided against their neighbour, not the cutoff
    real = [0, 38, 0, 49, 0, 51, 4, 31, 0, 4, 0, 149, 0, 79, 0, 5, 5, 47, 0, 5, 0, 82, 0, 34, 0, 531, 0, 473]
    import unittest.mock as um
    with um.patch.object(vision, "back_points", side_effect=real):
        _, fl = vision.back_scores([None] * len(real))
    assert fl == [j % 2 == 1 for j in range(len(real))]
    ff = [0, 0, 5, 0, 0, 4, 0, 0, 500, 480, 470, 510]   # all fronts first, then backs: not paired as neighbours
    with um.patch.object(vision, "back_points", side_effect=ff), um.patch.object(
            vision, "_similar_backs", return_value=([0.0] * 12, [False] * 12)):
        _, fl = vision.back_scores([None] * len(ff))
    assert fl == [False] * 12
    assert vision.numbered(["IMG_4522.jpeg", "IMG_4521.jpeg"])
    assert vision.numbered(["IMG-20261123-WA0012.jpg", "IMG-20261123-WA0003.jpg"])
    wa = ["WhatsApp Image 2026-11-24 at 08.31.45 (2).jpeg", "WhatsApp Image 2026-11-24 at 08.31.45.jpeg",
          "WhatsApp Image 2026-11-24 at 08.31.46.jpeg", "WhatsApp Image 2026-11-24 at 08.31.45 (1).jpeg"]
    assert vision.numbered(wa) and sorted(wa, key=vision._natural) == [wa[1], wa[3], wa[0], wa[2]]
    assert not vision.numbered(["4f0515df-4e3d-4b43-ade5-1c77d1b096ff.jpeg", "dd1a68e0-235a-4a61-85ea-b396765ca4c4.jpeg"])
    assert not vision.numbered(["image.jpg", "image (1).jpg"]) and not vision.numbered(["image.jpg", "image.jpg"])
    assert not vision.numbered(["3F2A9C1E.jpeg", "photo.jpeg"]) and vision.numbered(["21_front.jpg", "21_back.jpg"])


def test_deal_helpers():
    from core import deals
    briefs = [{"id": "a", "name": "Pikachu V"}, {"id": "b", "name": "Pikachu VMAX"}, {"id": "c", "name": "Pikachu"}]
    assert [b["id"] for b in deals.title_candidates("Pokemon Pikachu VMAX 044/185 Vivid Voltage NM", briefs)] == ["b"]
    assert [b["id"] for b in deals.title_candidates("Pikachu 044/185 near mint", briefs)] == ["c"]
    assert [b["id"] for b in deals.title_candidates("Pikachu-V 043/185", briefs)] == ["a"]
    assert deals.title_candidates("Charizard 004/102", briefs) == []
    assert deals.condition_of({"title": "Pikachu 044/185 PSA 10", "conditionId": "2750"}) == ("PSA", "10", None)
    assert deals.condition_of({"title": "Pikachu 044/185 played", "conditionId": "4000"}) == (None, None, "LP")
    assert deals.condition_of({"title": "Pikachu 044/185", "conditionId": "4000"}) == (None, None, "NM")
    assert deals.condition_of({"title": "Pikachu 044/185 PSA 10", "conditionId": "4000"}) is None
    assert all(deals.is_modern(s) for s in ("sv03.5", "swsh7", "sm115", "xy7", "S12a", "SV2a"))
    assert not any(deals.is_modern(s) for s in ("base1", "ex14", "dp1", "bw11", "neo1", None))


def test_judge_qty():
    item = lambda n: {"estimatedAvailabilities": [{"estimatedSoldQuantity": n}]}
    assert prices.judge_qty(None, item(12)) == (12, 0)            # first look: baseline only
    assert prices.judge_qty(12, item(15)) == (15, 3)              # 3 units sold since
    assert prices.judge_qty(15, item(15)) == (15, 0)
    assert prices.judge_qty(15, item(14)) == (14, 0)              # eBay's estimate went down: never negative


def test_sealed_market():
    db = _fresh_db()
    k = "sealed:en:sv03.5:151 Elite Trainer Box"
    db.many("INSERT INTO asks (item_id, seen_on, card_key, bucket, title, total, url) VALUES (?,?,?,?,?,?,?)",
            [(f"a{i}", "2026-11-12", k, "Sealed", "151 ETB", v, "") for i, v in enumerate([100.0, 110.0, 120.0, 130.0])])
    v, st_, basis = prices.market_for(k, bucket="Sealed")
    assert st_["kind"] == "asks" and v == 107.5 and "Sealed ·" in basis, basis            # estimate, no multiplier
    db.many(prices.SALE_INSERT, [(f"s{i}", k, "Sealed", "151 ETB", p, 0, "2026-11-1" + str(i), "", "", "ebay", 0)
                                 for i, p in enumerate([95.0, 98.0, 101.0])])
    v, st_, basis = prices.market_for(k, bucket="Sealed")
    assert st_["kind"] == "sold" and v == 98.0 and "sold ×3" in basis, basis


def test_pick_stock():
    prods = [{"name": "Evolving Skies Booster Box Case", "imageUrl": "case_200w.jpg"},
             {"name": "Evolving Skies Half Booster Box", "imageUrl": "half_200w.jpg"},
             {"name": "Code Card - Evolving Skies Elite Trainer Box [Glaceon]", "imageUrl": "code_200w.jpg"},
             {"name": "Evolving Skies Pokemon Center Elite Trainer Box [Umbreon] (Exclusive)", "imageUrl": "pc_200w.jpg"},
             {"name": "Evolving Skies Elite Trainer Box [Set of 2]", "imageUrl": "two_200w.jpg"},
             {"name": "Evolving Skies Elite Trainer Box [Flareon/Jolteon/Umbreon/Leafeon]", "imageUrl": "etb_200w.jpg"},
             {"name": "Evolving Skies Booster Box", "imageUrl": "box_200w.jpg"}]
    assert ev.pick_stock(prods, "Booster Box") == "box_400w.jpg"
    assert ev.pick_stock(prods, "ETB") == "etb_400w.jpg"
    assert ev.pick_stock(prods, "Bundle") is None
    assert ev._group_key("SWSH07: Evolving Skies") == "evolving skies" and ev._group_key("SM - Team Up") == "team up"
    assert ev._norm("Pokémon GO") == "pokemon go"


def test_rank_order():
    rows = [{"price": None, "ratio": None, "product_ev": 300, "packs": 36},
            {"price": 100, "ratio": 1.2, "product_ev": 120, "packs": 9},
            {"price": 200, "ratio": 1.2, "product_ev": 240, "packs": 36},
            {"price": 100, "ratio": 0.8, "product_ev": 80, "packs": 9}]
    order = sorted(rows, key=ev.rank_key)
    assert [r["product_ev"] for r in order] == [240, 120, 80, 300]   # same ratio: bigger £ profit first; unpriced last


def test_flip_and_max_bid():
    from core import deals
    assert deals.flip(40.0, 100.0, postage_out=1.55, fee_pct=0) == (58.45, 1.46)
    assert deals.flip(40.0, 100.0, postage_out=1.55, fee_pct=10) == (48.45, 1.21)
    assert deals.max_bid(100.0, 0.7, 2.5) == 67.5
    assert deals.max_bid(3.0, 0.5, 2.5) == 0.0


def test_inventory_pnl():
    from core import inventory
    rows = [{"cost": 40.0, "status": "owned", "sold_price": None, "market": 70.0},
            {"cost": 10.0, "status": "listed", "sold_price": None, "market": None},      # no value yet: not in unrealised
            {"cost": 20.0, "status": "sold", "sold_price": 35.0, "market": None}]
    p = inventory.pnl(rows)
    assert p == {"items": 3, "held": 2, "sold": 1, "cost_held": 50.0, "value_held": 70.0, "unrealised": 30.0,
                 "realised": 15.0}, p


def test_word_lists():
    titles = ["charizard ex 199/165 sleeves included", "pikachu sleeve", "umbreon vmax 215/203 near mint", "mew code card",
              "lugia v alt art (not a proxy)", "gengar 24k gold plated", "eevee lottery", "snorlax español 143", ""]
    for t in titles:   # one compiled pattern per list must answer exactly like a search per word
        for words in (prices.TITLE_JUNK, prices.OTHER_LANG, prices.SEALED_JUNK + ("pokemon center",), ()):
            assert prices._has_any(t, words) == any(prices._has(t, w) for w in words), (t, words[:2])


def test_get_items_and_lowest():
    from core import ebay
    real = ebay.get_item, ebay.search_active
    asked = []
    nm = {"conditionDescriptors": [{"name": "Card Condition", "values": [{"content": "Near Mint or Better"}]}]}

    def fake_item(i):
        asked.append(i)
        if i == "bad":
            raise ebay.EbayError("boom")
        return None if i == "gone" else (nm if i in ("c2", "c6") else {"conditionDescriptors": []})
    try:
        ebay.get_item = fake_item
        got = ebay.get_items(["c1", "gone", "bad", "c2"])
        assert got[0] == {"conditionDescriptors": []} and got[1] is None and isinstance(got[2], ebay.EbayError) and got[3] == nm
        assert ebay.get_items([]) == []
        ebay.search_active = lambda *a, **k: [{"itemId": f"c{n}", "title": "Pikachu 25", "price": {"value": str(10 - n)}}
                                              for n in range(1, 8)]          # c7 is cheapest (£3) ... c1 dearest (£9)
        asked.clear()
        low = ebay.lowest_listing("pikachu 25", lambda t: True)
        assert low["total"] == 4.0, low                                    # c6: the cheapest listing that is NM
        assert sorted(asked) == ["c3", "c4", "c5", "c6", "c7"]              # first batch of 5 only
        ebay.search_active = lambda *a, **k: [{"itemId": "x", "title": "t", "price": {"value": "1"}}]
        assert ebay.lowest_listing("q", lambda t: True) is None
    finally:
        ebay.get_item, ebay.search_active = real


def test_ask_daily():
    from datetime import date as d_, timedelta
    db = _fresh_db()
    today, yday = d_.today().isoformat(), (d_.today() - timedelta(days=1)).isoformat()
    k = "en:test-9"
    rows = [(f"y{i}", yday, k, "Raw", "t", v, "") for i, v in enumerate([10.0, 12.0, 14.0])] + \
           [(f"t{i}", today, k, "Raw", "t", v, "") for i, v in enumerate([20.0, 22.0, 24.0, 26.0, 500.0])] + \
           [("p1", today, k, "PSA 10", "t", 90.0, "")]
    db.many("INSERT INTO asks (item_id, seen_on, card_key, bucket, title, total, url) VALUES (?,?,?,?,?,?,?)", rows)
    assert prices._daily_rows([(k, today, "Raw", v) for v in (20.0, 22.0, 24.0, 26.0, 500.0)]) == [(k, today, "Raw", 24.0, 5)]
    prices._ensure_rollup(force=True)                                     # build from stored snapshots
    assert prices.ask_history(k) == [(yday, "Raw", 12.0), (today, "PSA 10", 90.0), (today, "Raw", 24.0)]
    up, down = prices.movers()
    assert [(m[0], m[1], m[2]) for m in up] == [(k, 100.0, 24.0)] and down == []
    assert prices.tracking_stats() == (1, 2)
    db.run("DELETE FROM asks WHERE item_id='t4'")                         # a later snapshot of the same day rewrites it
    prices.rollup_day(k, today)
    assert prices.ask_history(k)[-1] == (today, "Raw", 23.0) and db.q("SELECT n FROM ask_daily WHERE seen_on=? AND bucket='Raw'", (today,))[0]["n"] == 4


def test_infer_sales_asks_once():
    from datetime import datetime, timedelta, timezone
    from core import ebay
    db = _fresh_db()
    now = datetime.now(timezone.utc)
    k, yday = "en:test-7", (now - timedelta(days=1)).isoformat()
    db.many(prices.TRACK_UPSERT, [(i, k, "Raw", "t", 5.0, 1.0, "", "FIXED_PRICE", None, yday, yday) for i in ("live", "sold", "bad")])
    db.run("INSERT INTO fetches VALUES (?,?)", ("ask:" + k, now.isoformat()))      # today's snapshot: none of them in it
    asked, real = [], ebay.get_item

    def fake(i):
        asked.append(i)
        if i == "bad":
            raise ebay.EbayError("timeout")
        av = {"estimatedAvailabilityStatus": "OUT_OF_STOCK", "estimatedSoldQuantity": 1} if i == "sold" else \
            {"estimatedAvailabilityStatus": "IN_STOCK", "estimatedSoldQuantity": 0}
        return {"price": {"value": "5.00"}, "estimatedAvailabilities": [av]}
    try:
        ebay.get_item = fake
        assert prices.infer_sales(k) == {"active": 1, "sold": 1, "error": 1} and sorted(asked) == ["bad", "live", "sold"]
        assert [r["price"] for r in db.q("SELECT price FROM sales WHERE card_key=?", (k,))] == [5.0]
        asked.clear()
        assert prices.infer_sales(k) == {"error": 1} and asked == ["bad"]   # still-live one isn't asked about again today
    finally:
        ebay.get_item = real


def test_delete_drafts():
    import tempfile
    db = _fresh_db()
    up, other = Path(tempfile.mkdtemp()), Path(tempfile.mkdtemp())
    for i, status in enumerate(["draft", "accepted", "failed", "processing", "posted", "ended", "skipped", "posting"], 1):
        f = (other if i == 2 else up) / f"{i}_front.jpg"      # draft 2's photo lives outside the uploads folder
        f.write_bytes(b"x")
        db.run("INSERT INTO drafts (id, front_path, back_path, status, data_json) VALUES (?,?,?,?,'{}')", (i, str(f), None, status))
    db.run("INSERT INTO inventory (id, card_key, name, cost, status, draft_id) VALUES (1, 'en:a', 'A', 1, 'listed', 1)")
    db.run("INSERT INTO inventory (id, card_key, name, cost, status, draft_id) VALUES (2, 'en:b', 'B', 1, 'listed', 5)")
    assert listing.unposted_count() == 4 and listing.delete_drafts(up) == 4
    assert [r["status"] for r in db.q("SELECT status FROM drafts ORDER BY id")] == ["posted", "ended", "skipped", "posting"]
    assert sorted(p.name for p in up.iterdir()) == ["5_front.jpg", "6_front.jpg", "7_front.jpg", "8_front.jpg"]
    assert (other / "2_front.jpg").exists()                   # never deletes files outside the uploads folder
    inv = {r["id"]: (r["status"], r["draft_id"]) for r in db.q("SELECT id, status, draft_id FROM inventory")}
    assert inv == {1: ("owned", None), 2: ("listed", 5)}      # back to owned; the live listing's item is untouched
    assert listing.delete_drafts(up) == 0


def test_scan_helpers():
    from core import deals
    a, b = {"id": "sv1-1"}, {"id": "sv1-2"}
    hits = [("i1", a, "en", None), ("i2", b, "en", None), ("i3", a, "en", None), ("i4", a, "ja", None)]
    assert [[h[0] for h in g] for g in deals.by_card(hits)] == [["i1", "i3"], ["i2"], ["i4"]]   # one lookup per card
    take = deals.allowance(2)
    assert [take(), take(), take(), take()] == [True, True, False, False]
    assert deals.pace(3000) == (True, 60) and deals.pace(1500) == (True, 180) and deals.pace(800) == (False, 180)


def test_searched_value():
    it = lambda title, price, ship=0, cond="4000", fb=500: {
        "title": title, "price": {"value": str(price)}, "conditionId": cond,
        "shippingOptions": [{"shippingCost": {"value": str(ship)}}],
        "seller": {"feedbackScore": fb, "feedbackPercentage": "99.9"}}
    items = [it("Charizard ex 183/165 151 Ultra Rare NM", 20, 1),
             it("Charizard ex 183/165 Pokemon 151", 22),
             it("Charizard ex 183/165 151 Ultra Rare", 24),
             it("Charizard ex 183/165 PSA 10", 90, cond="2750"),       # graded: other bucket
             it("Charizard ex 183/165 creased", 8),                    # played
             it("Charizard ex 183/165 Japanese", 15),                  # other language
             it("Charizard ex 199/165 SIR", 300),                      # other card number
             it("Charizard ex 183/165 sticker", 2),                    # accessory
             it("Charizard ex 183/165 NM", 60, fb=3)]                  # new seller at £50+
    assert prices.searched_value(items, "Raw", "Charizard ex", "183/165", "en") == (22.0, 3)
    assert prices.searched_value(items, "PSA 10", "Charizard ex", "183/165", "en") == (90.0, 1)
    assert prices.searched_value(items, "Raw", "Pikachu", "1/1", "en") == (None, 0)
    tag = [it("Solgaleo & Lunala GX 254/236 Cosmic Eclipse", 80), {"title": "Solgaleo & Lunala 254/236"}]  # no price
    assert prices.searched_value(tag, "Raw", "Solgaleo&Lunala", "254/236", "en") == (80.0, 1)
    assert prices.searched_market("", "183/165", "en") == (None, None, None)
    assert prices.searched_market("Charizard ex", None, "en") == (None, None, None)
    assert prices.searched_market("Charizard ex", "183/165", "en", "PSA", None) == (None, None, None)


def test_blend():
    from datetime import date as D
    t = D(2026, 11, 22)
    r = lambda a: 0.72
    # solds only: weighted median, the recent sale counts most; one fake £400 sale is left out
    s = [(30.0, "2026-11-20", 0), (29.0, "2026-11-10", 0), (31.0, "2026-10-01", 0), (400.0, "2026-11-21", 0)]
    b = prices.blend(s, [], r, t)
    assert b["market"] in (29.0, 30.0) and b["rejected"] == 1 and b["n_sold"] == 3
    # listings only: median x ratio, capped weight
    b = prices.blend([], [40.0, 42.0, 44.0, 200.0, 5.0], r, t)
    assert b["market"] == round(42.0 * 0.72, 2) and b["m"] == 3 and b["k"] == 0.75
    # solds outweigh listings: 3 fresh sales at £30 vs listings implying £36
    b = prices.blend([(30.0, "2026-11-21", 0)] * 3, [50.0] * 8, r, t)
    assert 30 < b["market"] < 32.5 and not b["check"]
    # Best Offer sale counts at 90 % and half weight
    b = prices.blend([(100.0, "2026-11-21", 1)], [], r, t)
    assert b["market"] == 90.0
    # a lone stale sale far from listings barely counts; sold vs listing disagreement is flagged
    b = prices.blend([(10.0, "2026-06-01", 0)], [100.0] * 6, r, t)
    assert b["market"] > 60
    b = prices.blend([(10.0, "2026-11-21", 0)] * 4, [100.0] * 6, r, t)
    assert any("disagree" in c for c in b["check"])
    assert prices.blend([], [], r, t) is None
    assert prices._legacy_id("v1|123456|0") == "123456"


def test_wrong_card_titles():
    nc = prices.number_conflict
    # real stored sales attached to the wrong card
    assert nc("The Pokémon Company Blastoise 017/078 Pokémon GO Holo Rare Stage 2 170 HP ENG", "2/102")
    assert nc("Pikachu Hyper Rare Prismatic Evolutions Pokemon Card YCG 179/131 Raw", "131/131")
    assert nc("Pokémon Run Pikachu MEP 131 Stamped Asia Exclusive Promo", "131/131")
    assert nc("2007 Pokémon POP Series 5 | Pikachu | 13/17 | Non Holo", "12/17")
    # the right card, however it's written
    assert not nc("Charizard ex 183/165 151 Ultra Rare NM", "183/165")
    assert not nc("Pikachu SVP 027 Pokemon Center Promo", "027")
    assert not nc("Kingdra TG03/TG30 Astral Radiance", "TG03")
    assert not nc("Mew ex 053/165 Pokemon 151", "53/165") and not nc("Venusaur Stage 2 Base Set", "15/102")
    assert prices.junk_title("x10 Pokemon RUN Pikachu MEP Promo 131", "en")
    assert prices.junk_title("Nidoking 174/165 Art Rare Jap 2023", "en")
    assert not prices.junk_title("Charizard ex 183/165 NM", "en", "183/165")
    assert prices.junk_title("Pikachu 179/131 Prismatic", "en", "131/131")


def test_ratios_by_band():
    pairs = [(5, 0.6)] * 9 + [(5, 0.7)] + [(30, 0.8)] * 3          # 10 cheap cards, 3 mid-price
    assert prices.ratios_by_band(pairs) == {0: 0.6}                    # too few 25-60 cards: left to SOLD_PER_ASK
    assert prices._band(9.99) == 0 and prices._band(10) == 1 and prices._band(60) == 3


def test_best_offer_terms():
    from core import ebay
    assert ebay.best_offer_terms(20, enabled=False) is None
    t = ebay.best_offer_terms(20, True, 92, 80)
    assert t == {"bestOfferEnabled": True, "autoAcceptPrice": {"value": "18.40", "currency": "GBP"},
                 "autoDeclinePrice": {"value": "16.00", "currency": "GBP"}}
    assert "autoDeclinePrice" not in ebay.best_offer_terms(20, True, 92, 0)


def test_stale_check():
    assert listing.stale_check(20, 20, 3, 14) == (None, None)
    assert listing.stale_check(25, 20, 3, 14) == ("above market", 19.0)      # market × 0.95
    assert listing.stale_check(20, 22, 15, 14) == ("unsold 15 d", 19.0)       # at least 5 % under today's price
    assert listing.stale_check(1.0, None, 30, 14) == ("unsold 30 d", 0.99)


def test_sheet_plan():
    from core import sheet
    assert sheet.card_label({"name": "Rayquaza VMAX", "number": "TG20/TG30", "graded": True, "grader": "ace",
                             "grade": 9}) == "Rayquaza VMAX TG20/TG30 ACE 9"
    rows = [["Mew 53/108", 5, 10, None, None],                 # typed by you, unsold: claimed
            ["Gulpin 154/142", None, 7, 7, None],               # sold already: left alone
            [None, None, None, None, None],
            ["Pikachu 1/1", None, 4, None, "PP-2"],             # tagged by an earlier sync, now sold
            ["Eevee 1/1", 2, 8, 8, "PP-5"]]                     # sold; an earlier sync wrote the gross £8
    it = lambda sku, name, listing, sold=None, gross=None, add=True:         {"sku": sku, "name": name, "listing": listing, "sold": sold, "gross": gross, "add": add}
    items = [it("PP-1", "mew 53/108", 12.0), it("PP-2", "Pikachu 1/1", 4, 3.1, 4.5, add=False),
             it("PP-3", "Gulpin 154/142", 6.0), it("PP-4", "Zubat 1/1", 3.0, add=False),
             it("PP-5", "Eevee 1/1", 8, 6.2, 8.0, add=False), it("PP-6", "Onix 2/2", 5.0, 3.5, 5.0)]
    w, sells, _ = sheet.plan(rows, items, first_row=18)
    assert not any(r == 18 for r, _, _ in w)                              # ticked dupe: your Mew row untouched
    assert (23, 1, "mew 53/108") in w and (23, 5, "PP-1") in w and (23, 3, 12.0) in w   # ...it gets its own row
    assert (21, 3.1) in sells and not any(r == 21 for r, _, _ in w)        # sale goes via Unsold Stuff
    assert (24, 1, "Gulpin 154/142") in w and (24, 5, "PP-3") in w and (24, 3, 6.0) in w   # new row at the end
    assert not any(v == "PP-4" for _, _, v in w)                          # not ticked: no new row
    assert (22, 3, 6.2) in w and (22, 4, 6.2) in w                        # gross corrected to net
    assert (25, 1, "Onix 2/2") in w and (25, 3.5) in sells                # added and already sold
    w2, s2, _ = sheet.plan([], [it("PP-9", "Ditto 1/1", 6.0, 4.8, 6.0, add=False)], first_row=18)
    assert w2 == [] and s2 == []                       # sold, not ticked, no row for it: no new row
    rows3 = [["Oricorio ex MEP024", None, 12, None, None], ["Magnemite 66/109 REV HOLO", None, 10, None, None],
             ["Magnemite 66/109", None, 9, None, None], ["Mewtwo V 72/78 ACE 9", None, 50, None, None]]
    w3, s3, _ = sheet.plan(rows3, [it("PP-71", "Oricorio ex 024", 11, 11.0, 11.0, add=False),
                                it("PP-72", "Magnemite 66/109", 10, 10.0, 10.0, add=False),
                                it("PP-73", "Mewtwo V 072/78 ACE 9", 45, 45.0, 45.0, add=False),
                                it("PP-74", "Mewtwo V 072/78", 45, 45.0, 45.0, add=False)], first_row=18)
    assert (18, 11.0) in s3 and (20, 10.0) in s3        # promo prefix; the exact name before the REV HOLO row
    assert (21, 45.0) in s3 and len(s3) == 3            # graded row only for the graded copy
    assert not any(v == "PP-74" for _, _, v in w3)
    # a sale already in the sheet whose tag was lost is recognised, not entered again on another copy
    rows4 = [["Zapdos ex 202/165", None, 65, 65, None], ["Zapdos ex 202/165", None, 60, None, None]]
    w4, s4, _ = sheet.plan(rows4, [it("PP-39", "Zapdos ex 202/165", 65, 65.0, 65.0, add=False)], first_row=18)
    assert w4 == [(18, 5, "PP-39")] and s4 == []
    # refunds: only tagged rows still showing a figure this app wrote change; F gets the note
    rr = lambda sku, sold, back=False, was=(), note=None, listing=9.0: {**it(sku, "x", listing, sold, sold, False),
                                                                        "was": list(was), "note": note, "back": back}
    rows5 = [["A", None, 46.95, 46.95, "PP-44", None], ["B", None, 14.7, 14.7, "PP-81", None],
             ["C", None, 70, 70, "PP-61", None], ["D", None, 60.63, 60.63, "PP-62", None], ["E", None, 5, 5, "PP-90", "x"]]
    w5, s5, kept = sheet.plan(rows5, [rr("PP-44", 42.5, was=[46.95], note="Part refund £4.45, 14 Dec"),
                                      rr("PP-81", None, True, [14.7], "Order cancelled 14 Dec, relisted", 12.0),
                                      rr("PP-61", 0.0, was=[69.08], note="Not received, refunded £70.63, 12 Dec"),
                                      rr("PP-62", 0.0, was=[60.63], note="n"),
                                      rr("PP-90", 5.0)], first_row=18)
    assert (18, 3, 42.5) in w5 and (18, 4, 42.5) in w5 and (18, 6, "Part refund £4.45, 14 Dec") in w5
    assert (19, 4, None) in w5 and (19, 3, 12.0) in w5                    # card back: D cleared, C = listing
    assert not any(r == 20 and c in (3, 4) for r, c, _ in w5) and "x" in kept   # D isn't the app's figure: kept
    assert (21, 4, 0.0) in w5 and not any(r == 22 for r, _, _ in w5) and not s5   # gone: 0; unchanged sale
    assert not any(r == 19 for r, _, _ in w)
    assert sheet.match_key("Kingdra TG03/TG30") == sheet.match_key("Kingdra TG3") == "kingdra tg3"
    assert sheet.card_label({"name": "HPL", "number": "", "title": "Meowth 0207/07 Chinese"}) == "Meowth 0207/07 Chinese"
    assert sheet.match_key("Mega Greninja ex 114/083") == sheet.match_key("mega greninja ex 114/83")
    assert sheet.match_key("Snorlax SVP051") == sheet.match_key("Snorlax SVP51")
    assert sheet.match_key("Snorlax 15/112 ACE 7") != sheet.match_key("Snorlax 15/112")


def test_chinese_and_ranked_names():
    from core import vision
    # real first read of the Simplified Chinese Meowth (CBB3C 0207/07): 2-character name, no kana -> zh
    lines = [("基础", .4, .041, .025), ("喵喵", .3, .061, .060), ("700", .8, .057, .071), ("HP", .7, .073, .027),
             ("招财猫", .5, .585, .043), ("抛掷1次硬币如果为正面，则选择对手的1只备战宝可梦，将其", .5, .631, .029),
             ("与战斗宝可梦互换。", .3, .662, .029), ("CBB3C", .2, .945, .026), ("0207/07★★", .3, .951, .032)]
    p = vision.parse_lines(lines)
    assert p["name"] == "喵喵" and p["language"] == "zh"
    assert vision.ZH_NUMBER.search("0207/07★★").group(0) == "0207/07"
    assert vision.parse_lines([("ニャース", .3, .06, .06), ("たね", .1, .04, .02), ("ねこにばん", .5, .6, .03),
                               ("ワザ", .5, .7, .03)])["language"] == "ja"
    # Mew GG10/GG70: 166 Mew cards; the one whose number was read must come before the fetch limit
    briefs = [{"id": f"x-{i}", "localId": str(i)} for i in range(1, 150)] + [{"id": "swsh12.5-GG10", "localId": "GG10"}]
    assert vision.rank_briefs(briefs, ["GG10/GG70", "★"])[0]["id"] == "swsh12.5-GG10"
    assert listing.title_for({"name": "Meowth", "number": "0207/07", "set_name": "", "language": "zh", "graded": False,
                              "condition": "NM"}) == "Meowth 0207/07 Chinese NM Pokemon Card"
    assert prices.title_ok("Meowth 0207/07 Chinese CBB3C", ["Meowth"], lang="zh")
    assert not prices.title_ok("Meowth 0207/07 Japanese", ["Meowth"], lang="zh")


def test_name_year_narrowing():
    from core import vision
    c = lambda i, name, date: {"id": i, "name": name, "set": {"releaseDate": date}, "localId": i.split("-")[1]}
    balls = [c("bw5-102", "Ultra Ball", "2012-02-08"), c("xy12-102", "Ultra Ball", "2016-11-02")]
    assert [x["id"] for x in vision.narrow(balls, "Ultra Ball", 2016)] == ["xy12-102"]
    pair = [c("sm11-241", "Raichu & Alolan Raichu GX", "2019-08-02"), c("sm12-241", "Ultra Prism Trainer", "2019-11-01")]
    assert [x["id"] for x in vision.narrow(pair, "Raichu & AlolanRaichu", 2019)] == ["sm11-241"]
    assert len(vision.narrow(balls, "Ultra Ball", None)) == 2                    # no year read: still a choice
    lines = [("Pikachuv.18", .3, .06, .05), ("SUPPDRTER", .2, .04, .02), ("©2014 Pokemon.", .5, .98, .02)]
    p = vision.parse_lines(lines)
    assert p["name"] == "Pikachu" and p["year"] == 2014
    assert vision.parse_lines([("©1995, 96, 98 Nintendo ©1999 Wizards", .5, .97, .02), ("Mew", .3, .06, .05)])["year"] == 1999
    assert vision.parse_lines([("Mr. Mime", .3, .06, .05)])["name"] == "Mr. Mime"
    assert vision.number_similarity("SVPe 148 ★", "148") == 1.0                 # bare promo number, whole word
    assert vision.number_similarity("1148", "148") == 0.0 and vision.number_similarity("-20 +10", "20") == 0.0
    assert vision.number_similarity("RC18/RC25•", "RC18") == 1.0 and vision.number_similarity("bonGrphisXY04", "XY04") == 0.0
    assert vision.parse_lines([("33/34", .9, .95, .02), ("3", .95, .96, .02)])["number"] == "33/34"
    assert vision.parse_lines([("199/", .2, .95, .02), ("165", .25, .95, .02)])["number"] == "199/165"
    assert vision.parse_lines([("Special", .2, .05, .03), ("2014 Pokamon", .3, .97, .02)]) \
        == {**vision.parse_lines([("2014 Pokamon", .3, .97, .02)]), "name": ""}
    assert vision.parse_lines([("2014 Pokamon", .3, .97, .02)])["year"] == 2014
    assert vision.parse_lines([("1S6/128", .3, .96, .02)])["number"] == "156/128"
    assert vision.number_variants("88/950")[:2] == ["88/950", "88/95"]
    assert "073/088" in vision.number_variants("ORE073/088") and vision.number_variants("199/165") == ["199/165"]
    assert vision.digits_fixed("2O1/165") == "201/165" and vision.digits_fixed("199/l65") == "199/165"
    assert vision.digits_fixed("SV2a 2014 Pokemon") == "SV2a 2014 Pokemon"
    assert vision.parse_lines([("Ho-Oh", .3, .05, .04), ("BASIC", .2, .07, .02)])["name"] == "Ho-Oh"
    potion = [("ENERGY", .4, .07, .05), ("Potion Energy", .3, .52, .03), ("Special Energy Card", .6, .52, .018),
              ("If you play this card from your hand, remove", .5, .56, .02), ("1 damage counter from the", .5, .58, .02),
              ("attach it to, if it has any.", .5, .6, .02)]
    assert vision.parse_lines(potion)["name"] == "Potion Energy"
    holo = [("STAGE 2", .1, .03, .02), ("Flower Pokémon. Length: 3' 11\", Weight: 41 lbs.", .5, .45, .02),
            ("Paradise Pollen", .3, .5, .03)]
    assert vision.parse_lines(holo)["name"] == ""    # a Pokémon card: never a mid-card line as its name
    assert vision.parse_lines([("Morpekoex180C", .3, .06, .05)])["name"] == "Morpekoex"
    assert vision.one_char_off("135", "155") and vision.one_char_off("010", "16") and not vision.one_char_off("2", "125")
    assert not vision.one_char_off("135", "135")
    assert vision.parse_lines([("Kommo-0", .3, .06, .05)])["name"] == "Kommo-o"
    assert vision.parse_lines([("Porygon2", .3, .06, .05)])["name"] == "Porygon2"
    assert vision.parse_lines([("HP110A", .8, .05, .05), ("Porygon2", .3, .06, .04)])["name"] == "Porygon2"
    noisy = [("Golem ex", .3, .08, .05), ("一二", .5, .95, .01), ("三四", .6, .95, .01), ("五六", .7, .95, .01)]
    assert vision.parse_lines(noisy)["language"] == "en"
    g = vision.parse_lines([("Gallade 四", .3, .06, .05), ("Psychic Cut", .5, .6, .03)])
    assert g["language"] == "en" and g["name"] == "Gallade"
    from core import catalog
    assert catalog.physical([{"id": "A1-131"}, {"id": "P-A-041"}, {"id": "sv03-223"}]) in ([{"id": "sv03-223"}],
                                                                                          [{"id": "A1-131"}, {"id": "P-A-041"}, {"id": "sv03-223"}])


def test_labels():
    from core import labels
    de = {"fullName": "Max Muster", "contactAddress": {"addressLine1": "Hauptstr. 1", "addressLine2": "", "city": "Berlin",
          "stateOrProvince": "BE", "postalCode": "10115", "countryCode": "DE"}}
    assert labels.address_lines(de) == ["Max Muster", "Hauptstr. 1", "Berlin", "BE", "10115", "GERMANY"]
    uk = {"fullName": "A B", "contactAddress": {"addressLine1": "1 St", "city": "London", "stateOrProvince": "Greater London",
          "postalCode": "se1 1aa", "countryCode": "GB"}}
    assert labels.address_lines(uk) == ["A B", "1 St", "London", "SE1 1AA"]
    o = lambda i, f="NOT_STARTED", pay="PAID", c="NONE_REQUESTED": {"orderId": i, "orderFulfillmentStatus": f,
        "orderPaymentStatus": pay, "cancelStatus": {"cancelState": c}}
    got = labels.due([o("a"), o("b", "FULFILLED"), o("c", pay="PENDING"), o("d", c="CANCELED"), o("e"), o("f", "IN_PROGRESS")], {"e"})
    assert [x["orderId"] for x in got] == ["a", "f"]
    pdf = labels.render(labels.address_lines(de) + ["A very long extra line that must shrink the font to fit"], "Me, 2 Road, X1 1XX", "eBay 105")
    assert pdf[:4] == b"%PDF"


def test_slab_labels():
    from core import vision
    L = lambda *rows: [(t, x, y, 0.06) for t, x, y in rows]
    # real label reads (IMG_9781..9791): PSA with its name, ACE with only a logo, OCR slips and split names
    psa = vision.parse_label(L(("200O POKEMON ROCKET", .4, .37), ("#11", .75, .37), ("DARK MAGNETON-HOLO", .4, .44),
                               ("NM-MT", .72, .44), ("1STEDITION", .31, .5), ("8", .76, .51), ("PSA", .5, .58),
                               ("73672583", .7, .57)))
    assert (psa["grader"], psa["grade"], psa["cert"], psa["name"], psa["number"], psa["first_edition"]) ==         ("PSA", "8", "73672583", "DARK MAGNETON", "11", True)
    ace = vision.parse_label(L(("2018GXULTRASHINY", .37, .28), ("EEVEE", .28, .32), ("HOLO", .27, .37),
                               ("#201JPN", .29, .42), ("NMHMT", .67, .41), ("1531428", .67, .54)))
    assert (ace["grader"], ace["grade"], ace["name"], ace["number"], ace["year"], ace["lang"]) ==         ("ACE", "8", "EEVEE", "201", 2018, "ja")
    split = vision.parse_label(L(("2022POKEMON", .34, .25), ("SWSH", .5, .25), ("#TG15", .73, .24), ("FA/SYLVEON", .33, .3),
                                 ("VMAX", .46, .302), ("MINT", .74, .3), ("BRILLIANT", .31, .35), ("9", .77, .35),
                                 ("125740529", .7, .4), ("PA", .5, .41)))
    assert (split["grader"], split["grade"], split["name"], split["number"]) == ("PSA", "9", "SYLVEON VMAX", "TG15")
    big = vision.parse_label(L(("2021 CHILLING REIGN", .4, .37), ("ZERAORAV", .37, .44), ("10", .71, .45),
                               ("SPECIALART", .35, .51), ("GEMMINT", .71, .55), ("#166", .3, .57), ("1531429", .7, .72)))
    assert (big["grader"], big["grade"], big["name"]) == ("ACE", "10", "ZERAORAV")
    six = vision.parse_label(L(("2000TEAM ROCKET", .4, .36), ("DARK CHARIZARD", .43, .43), ("EX-MT", .72, .54),
                               ("#4", .29, .56), ("1644854", .71, .71)))   # big '6' not read: the word gives it
    assert six["grade"] == "6" and six["grader"] == "ACE"
    # a raw card's top (name, HP, attack text) is no label
    assert vision.parse_label(L(("Altaria", .3, .1), ("m90", .7, .1), ("STAGE1", .2, .05), ("Evolves from Swablu", .4, .15))) is None
    assert vision.parse_label(L(("Pikachu", .3, .1), ("60", .7, .1))) is None


def test_watch_no_duplicates():
    """watch_photos: re-scanning (and restarting on) the same folder never makes a second draft of a photo; a photo
    whose partner hasn't arrived waits instead of failing. Uses real photos from data/uploads when present."""
    import shutil
    import tempfile
    import unittest.mock as um
    from core import db
    import watch_photos
    up = db.DATA / "uploads"
    src = [next(iter(up.glob(f"{i}_{s}.*")), up / "missing") for i, s in
           ((21, "front"), (21, "back"), (22, "front"), (22, "back"), (23, "front"))]
    if not all(p.exists() for p in src):
        print("skip test_watch_no_duplicates: no sample photos in data/uploads")
        return
    tmp = Path(tempfile.mkdtemp())
    old_db = db.DB
    try:
        db.DB, db._ready = tmp / "t.db", False
        folder, out = tmp / "album", tmp / "uploads"
        folder.mkdir()
        out.mkdir()
        for k, p in enumerate(src[:4]):
            shutil.copy(p, folder / f"IMG_{100 + k}.jpeg")
        stub = lambda fr, bk, s, p, c=None: {"title": f"card {Path(fr).name}", "candidates": []}
        with um.patch.object(listing, "build_draft", stub), um.patch.object(listing, "UPLOADS", out):
            w = watch_photos.Watcher(folder)
            assert w.scan("market", 5, False) == []          # first look: sizes not settled yet
            ids = w.scan("market", 5, False)
            assert len(ids) == 2
            assert not list(folder.iterdir())                 # drafts made: photos removed from the folder
            for k, p in enumerate(src[:4]):                   # iCloud puts them back: still no new drafts
                shutil.copy(p, folder / f"IMG_{100 + k}.jpeg")
            assert w.scan("market", 5, False) == []          # same folder again: nothing new
            w2 = watch_photos.Watcher(folder)                 # restarted watcher
            w2.scan("market", 5, False)
            assert w2.scan("market", 5, False) == []
            assert not list(folder.iterdir())                 # ...and they're removed again
            shutil.copy(src[4], folder / "IMG_200.jpeg")      # a front whose back isn't here yet
            w2.scan("market", 5, False)
            assert w2.scan("market", 5, False) == []          # waits, not failed
            assert (folder / "IMG_200.jpeg").exists()         # and isn't deleted while it waits
            assert db.q("SELECT COUNT(*) n FROM drafts")[0]["n"] == 2
            assert db.q("SELECT COUNT(*) n FROM imported_photos")[0]["n"] == 4
            assert {r["status"] for r in db.q("SELECT status FROM drafts")} == {"draft"}
    finally:
        db.DB, db._ready = old_db, False
        shutil.rmtree(tmp, ignore_errors=True)


def test_profit_floor():
    from core import ebay
    f = listing.profit_floor
    assert f(100, buy_pct=80, min_profit_pct=5, fee_pct=0) == 84.0            # buy at 80 % + 5 % profit
    assert f(100, cost=50, buy_pct=80, min_profit_pct=5, fee_pct=0) == 52.5   # real cost beats the rule
    assert f(100, buy_pct=80, min_profit_pct=5, fee_pct=10) == 93.33          # selling fee covered
    assert f(None, buy_pct=80, min_profit_pct=5, fee_pct=0) is None
    assert f(1, buy_pct=80, min_profit_pct=5, fee_pct=0) == 0.99
    # a cheaper listing never drags the price under the floor
    price, _, warn = listing.target_price("lowest", 5, 100, 70, 2.9, floor=84)
    assert price == 84 and "floor" in warn
    assert listing.target_price("market", 5, 100, None, 2.9, floor=84)[0] == 95.0
    # stale listings: suggestions stop at the floor; under the floor -> raise to it
    assert listing.stale_check(95, 100, 20, 14, 5, floor=84) == ("unsold 20 d", 90.25)
    assert listing.stale_check(86, 100, 20, 14, 5, floor=84) == ("unsold 20 d", 84)
    assert listing.stale_check(84, 100, 20, 14, 5, floor=84) == ("unsold 20 d, at your profit floor", None)
    assert listing.stale_check(75, 100, 2, 14, 5, floor=84) == ("below your profit floor", 84)
    assert listing.stale_check(95, 100, 2, 14, 5, floor=84) == (None, None)
    # Best Offer: eBay never auto-accepts, and always declines, under the floor
    t = ebay.best_offer_terms(95, True, 92, 80, floor=84)
    assert float(t["autoDeclinePrice"]["value"]) == 84.0 and float(t["autoAcceptPrice"]["value"]) == 87.4
    t = ebay.best_offer_terms(86, True, 92, 80, floor=84)
    assert float(t["autoAcceptPrice"]["value"]) == 84.0 and float(t["autoDeclinePrice"]["value"]) == 83.99
    t = ebay.best_offer_terms(100, True, 92, 80, floor=95)   # floor above the accept %: decline under it
    assert float(t["autoAcceptPrice"]["value"]) == 95.0 and float(t["autoDeclinePrice"]["value"]) == 94.99
    assert float(ebay.best_offer_terms(100, True, 92, 80)["autoDeclinePrice"]["value"]) == 80.0   # no floor: as set


def test_thank_plan():
    from datetime import datetime, timezone
    now = datetime(2026, 11, 27, 12, tzinfo=timezone.utc)
    o = lambda oid, buyer, day, title="Charizard ex 183/165 151 Ultra Rare NM Pokemon Card", pay="PAID", cancel=None: {
        "orderId": oid, "creationDate": f"2026-11-{day:02d}T10:00:00.000Z", "orderPaymentStatus": pay,
        "cancelStatus": {"cancelState": cancel} if cancel else {}, "buyer": {"username": buyer},
        "lineItems": [{"legacyItemId": "123", "title": title}],
        "fulfillmentStartInstructions": [{"shippingStep": {"shipTo": {"fullName": "JANE DOE"}}}]}
    orders = [o("1", "jane", 20), o("2", "jane", 21, "Pikachu 25/102 PSA 10 Pokemon Card"),   # same buyer: one message
              o("3", "new", 26),                                       # bought yesterday: too soon
              o("4", "refund", 20, pay="FULLY_REFUNDED"), o("5", "cxl", 20, cancel="CANCELED"),
              o("6", "done", 20), o("7", "recent", 20), o("8", "old", 1, title="x")]   # 26 days: still in window
    plan = listing.thank_plan(orders, {"6"}, {"recent"}, now, 4)
    assert [(p["buyer"], p["order_ids"]) for p in plan] == [("jane", ["1", "2"]), ("old", ["8"])]
    assert plan[0]["body"].startswith("Hi Jane,") and "your 2 cards" in plan[0]["body"]
    one = listing.thank_plan([o("1", "jane", 20)], set(), set(), now, 4)[0]["body"]
    assert "buying the Charizard ex 183/165 151 Ultra Rare from us" in one and "feedback" in one
    assert listing.thank_plan([o("9", "x", 1)], set(), set(), datetime(2026, 12, 15, tzinfo=timezone.utc), 4) == []
    # already left feedback on the item (any case): no message; feedback on someone else's item doesn't count
    assert listing.thank_plan([o("1", "Jane", 20)], set(), set(), now, 4, left_feedback={("jane", "123")}) == []
    assert len(listing.thank_plan([o("1", "jane", 20)], set(), set(), now, 4, left_feedback={("bob", "123")})) == 1


def test_pokemon_center_stamp():
    from core import vision, prices, sheet
    # real first read of a stamped Fennekin MEP 080 (Pokémon Center stamp low right of the attacks)
    lines = [("BASIC", .09, .05, .02), ("Fennekin", .32, .06, .04), ("m70", .81, .06, .04),
             ("Call for Family", .47, .60, .03), ("Steady", .40, .75, .03), ("Firebreathing", .62, .75, .03),
             ("Pokemon Center", .85, .82, .02), ("weakness", .11, .88, .01), ("MEPU080六", .17, .96, .01)]
    assert vision.parse_lines(lines)["stamp"] == "Pokemon Center"
    assert vision.parse_lines([l for l in lines if "Center" not in l[0]])["stamp"] is None
    # another photo of it read only 'Center' (draft #243)
    assert vision.parse_lines([l if "Center" not in l[0] else ("Center", .93, .82, .02) for l in lines])["stamp"]
    assert vision.parse_lines(lines + [("move it to the center of", .5, .7, .02)])["stamp"]   # attack text: not it
    assert not vision.parse_lines([l for l in lines if "Center" not in l[0]] + [("the center of", .5, .7, .02)])["stamp"]
    # the old trainer card called 'Pokémon Center' isn't a stamp
    assert vision.parse_lines([("TRAINER", .2, .05, .02), ("Pokémon Center", .4, .1, .05), ("85/102", .9, .95, .01),
                               ("Pokémon Center", .5, .7, .02)])["stamp"] is None
    t_pc, t_plain = "Fennekin MEP 080 Pokemon Center Stamp Promo NM", "Fennekin MEP 080 Mega Evolution Promo NM"
    assert prices.title_ok(t_pc, ["Fennekin"], stamp=True) and not prices.title_ok(t_plain, ["Fennekin"], stamp=True)
    assert prices.title_ok(t_plain, ["Fennekin"]) and not prices.title_ok(t_pc, ["Fennekin"])   # plain: no stamped
    assert prices.junk_title(t_pc) and not prices.junk_title(t_plain)                          # stored data too
    d = {"name": "Fennekin", "number": "080", "set_name": "MEP Black Star Promos", "language": "en", "graded": False,
         "condition": "NM", "stamp": "Pokemon Center"}
    assert "Fennekin 080 Pokemon Center Stamp" in listing.title_for(d)
    assert sheet.card_label(d) == "Fennekin 080 Pokemon Center"
    assert "Center" not in listing.title_for({**d, "stamp": None})


def test_condition_curve():
    cr = prices.curve_ratio
    nm = lambda n=3: [("Mew 53/108 NM", 100.0)] * n
    # this card's own copies: NM 100, LP 90, HP 50 (2 copies each played)
    pts = prices.condition_points(nm() + [("Mew LP", 90.0)] * 2 + [("Mew heavily played", 50.0)] * 2)
    assert pts == {0: (1.0, 3), 1: (0.9, 2), 3: (0.5, 2)}
    r, how = cr(pts, "MP")                               # between LP 0.9 and HP 0.5, from a quadratic through all 3
    assert 0.5 <= r <= 0.9 and "LP" in how and "HP" in how
    # only NM and HP: a line, so LP sits a third of the way down (nearer NM), MP two thirds
    pts2 = prices.condition_points(nm() + [("Mew damaged", 40.0)] * 2)
    assert cr(pts2, "LP")[0] == 0.8 and cr(pts2, "MP")[0] == 0.6
    # 3+ copies in my condition: their median, no curve needed
    assert cr(prices.condition_points(nm() + [("Mew LP", 70.0), ("Mew LP", 80.0), ("Mew LP", 75.0)]), "LP")[0] == 0.75
    # nothing worse than MP: no curve (falls back to the set share of NM)
    assert cr(prices.condition_points(nm() + [("Mew LP", 90.0)] * 2), "MP") is None
    assert prices.condition_points([("Mew LP", 90.0)] * 5) == {}        # no NM copies to compare with
    # LP / MP dearer than NM (a cheaper printing mixed into the plain titles): no curve
    assert prices.condition_points([("Venusaur 15/102", 24.0)] * 5 + [("Venusaur 15/102 LP", 40.0)] * 3) == {}
    # titles that say NM win over titles that say nothing
    assert prices.condition_points([("Venusaur 15/102", 24.0)] * 5 + [("Venusaur 15/102 NM", 50.0)] * 3
                                   + [("Venusaur 15/102 LP", 40.0)] * 3) == {0: (1.0, 3), 1: (0.8, 3)}
    import unittest.mock as um
    with um.patch.object(prices.db, "setting", lambda k, d=None: None):
        assert prices._cond(100.0, "MP", points=pts2) == (60.0, " × 0.60 MP from this card's NM×3/HP×2 copies")
        assert prices._cond(100.0, "MP")[0] == round(100 * prices.COND_DEFAULT[100]["MP"], 2)   # fallback


def test_shop_stats():
    import datetime
    from core import listing
    rows = [("posted", "2026-12-01", {"price": 10}), ("posted", "2026-12-02", {"price": 5.5}),
            ("ended", "2026-12-01", {"sold_gross": 19, "sold_net": 17.45, "sold_at": "2026-12-04"}),
            ("ended", "2026-10-01", {"sold_gross": 8, "sold_net": 7, "sold_at": "2026-10-03"}),
            ("ended", "2026-12-01", {"price": 3})]                        # ended unsold: not counted
    s = listing.shop_stats(rows, today=datetime.date(2026, 12, 8))
    assert (s["live"], s["live_value"], s["sold"], s["gross"], s["net"]) == (2, 15.5, 2, 27.0, 24.45)
    assert (s["sold30"], s["gross30"], s["avg_days"]) == (1, 19.0, 2.5)
    assert listing.shop_stats([])["avg_days"] is None


def test_markdown_plan():
    from datetime import date
    from core import listing
    today = date(2026, 12, 11)
    rows = [(1, "11", {"title": "A", "price": 10.0, "posted_at": "2026-12-01"}),              # 10 days, never marked down
            (2, "22", {"title": "B", "price": 10.0, "posted_at": "2026-12-08"}),              # 3 days: not yet
            (3, "33", {"title": "C", "price": 9.5, "md_step": 1, "md_at": "2026-12-04"}),     # second cut due
            (4, "44", {"title": "D", "price": 9.03, "md_step": 2, "md_at": "2026-12-04"}),    # offer 5 %, has watchers
            (5, "55", {"title": "E", "price": 9.03, "md_step": 3, "md_at": "2026-12-04"}),    # offer 10 %, no watchers
            (6, "66", {"title": "F", "price": 9.03, "md_step": 7, "md_at": "2026-12-04"}),    # weeks later: still 10 %
            (7, "77", {"title": "G", "price": 1.0, "md_step": 0, "posted_at": "2026-12-01"})]  # can't go under 0.99
    p = {x["id"]: x for x in listing.markdown_plan(rows, ["44", "66"], today)}
    assert (p[1]["due"], p[1]["kind"], p[1]["new"]) == (True, "cut", 9.5)
    assert not p[2]["due"] and p[2]["due_on"] == "2026-12-15"
    assert (p[3]["kind"], p[3]["new"]) == ("cut", 9.03)
    assert (p[4]["kind"], p[4]["pct"], p[4]["why"]) == ("offer", 5, "")
    assert (p[5]["kind"], p[5]["pct"]) == ("offer", 10) and "no watchers" in p[5]["why"]
    assert (p[6]["kind"], p[6]["pct"], p[6]["why"]) == ("offer", 10, "")
    assert p[7]["new"] == 0.99 and "lowest" in p[7]["why"]


def test_scan_split_leaves_photos_alone():
    import io
    from PIL import Image
    from core import scans
    buf = io.BytesIO(); Image.new("RGB", (1200, 1600), (200, 50, 50)).save(buf, "JPEG")
    cards, singles, notes = scans.split_uploads([("a.jpg", buf.getvalue()), ("b.jpg", buf.getvalue())])
    assert (cards, singles, notes) == ([], [0, 1], [])
    assert scans._natural("IMG_0010.jpg") > scans._natural("IMG_0002.jpg")


def test_second_read_merge():
    from core import vision
    base = dict(pair_ok=True, language="en", name_en="Mega", name_printed="Mega", number="", set_code=None,
                set_name_en=None, variant="normal", graded=False, grader=None, grade=None, cert_number=None,
                condition="LP", condition_notes=[], condition_summary="", uncertain_fields=["number"])
    ocr = vision.OcrRead(**base, candidate_ids=[], condition_check="chips")
    assert vision.unsure(ocr) and not vision.unsure(ocr.model_copy(update={"candidate_ids": ["a"], "number": "113/217"}))
    assert vision.unsure(ocr.model_copy(update={"candidate_ids": ["a"], "number": "013"}))   # no total: check
    one = ocr.model_copy(update={"candidate_ids": ["a"], "number": "113/217"})
    assert not vision.unsure(one.model_copy(update={"language": "ja"}))   # Japanese on one card: no paid read
    assert vision.unsure(one.model_copy(update={"language": "ko"}))
    import os
    old, spent = os.environ.get("ANTHROPIC_API_KEY"), vision.claude_spent
    try:   # the spend cap stops the second read
        os.environ["ANTHROPIC_API_KEY"] = "x"; vision.claude_spent = lambda: 1e9
        assert not vision.claude_ok()
        vision.claude_spent = lambda: 0.0
        assert vision.claude_ok()
    finally:
        vision.claude_spent = spent
        if old is None: os.environ.pop("ANTHROPIC_API_KEY", None)
        else: os.environ["ANTHROPIC_API_KEY"] = old
    cl = vision.CardRead(**{**base, "name_en": "Mega Lucario ex", "name_printed": "Mega Lucario ex",
                            "number": "113/217", "condition": "NM", "uncertain_fields": []})
    m = vision.merge_reads(ocr, cl)
    assert (m.name_en, m.number, m.candidate_ids) == ("Mega Lucario ex", "113/217", None)
    assert (m.condition, m.condition_check) == ("LP", "chips")      # the local photo checks stay
    assert "number" not in m.uncertain_fields


def test_sheet_name_from_own_title():
    from core import sheet
    d = {"name": "bomasnow", "number": "157/132", "title": "Mega Abomasnow ex 157/132 NM Pokemon Card",
         "set_name": "Mega Evolution", "rarity": "", "language": "en", "graded": False, "grader": None,
         "grade": None, "condition": "NM"}
    assert sheet.card_label(d) == "Mega Abomasnow ex 157/132"
    assert sheet.card_label({**d, "title": "Slowpoke 55/62 Fossil 1ST EDITION Common LP Pokemon Card",
                             "set_name": "Fossil", "rarity": "Common", "condition": "LP"}) == "Slowpoke 55/62 1ST EDITION"
    assert sheet.card_label({"name": "", "number": "", "title": "Mega Lucario ex 113/217 NM Pokemon Card"})         == "Mega Lucario ex 113/217"


def test_korean_titles():
    from core import prices
    assert prices.title_ok("Mew ex 327/190 Korean Pokemon", ["Mew"], number="327/190", lang="ko")
    assert not prices.title_ok("Mew ex 327/190 Japanese", ["Mew"], number="327/190", lang="ko")
    assert prices.title_ok("Ditto 132/165 Reverse Holo", ["Ditto"], number="132/165", reverse=True)
    assert not prices.title_ok("Ditto 132/165 Holo", ["Ditto"], number="132/165", reverse=True)


def test_card_fit_tilted_touching():
    import cv2
    import numpy as np
    from core import card_fit
    W, H = 300, 419                                     # a card at ~4.8 px/mm
    rng = np.random.default_rng(0)
    page = np.clip(rng.normal(48, 2, (1300, 1000, 3)), 0, 255).astype(np.uint8)
    def card(cx, cy, deg, colour):
        tex = np.clip(rng.normal(colour, 30, (H, W, 3)), 0, 255).astype(np.uint8)
        M = cv2.getRotationMatrix2D((W / 2, H / 2), deg, 1.0)
        M[:, 2] += (cx - W / 2, cy - H / 2)
        warped = cv2.warpAffine(tex, M, page.shape[1::-1])
        mask = cv2.warpAffine(np.full((H, W), 255, np.uint8), M, page.shape[1::-1]) > 128
        page[mask] = warped[mask]
    card(260, 330, 3.0, 150)
    card(260 + W + 2, 330, 0.0, 90)                     # touching its neighbour on the right
    card(500, 900, -2.0, 200)
    bg = np.array([48, 48, 48], float)
    found = card_fit.find_cards(page, W, H, bg, f=4)
    assert len(found) == 3, found
    for cx, cy, d, _ in found:
        corners, seen = card_fit.fit(page, cx, cy, W, H, bg, d)
        c = corners.mean(0)
        want = min([(260, 330), (562, 330), (500, 900)], key=lambda p: np.hypot(p[0] - c[0], p[1] - c[1]))
        assert np.hypot(want[0] - c[0], want[1] - c[1]) < 4, (c, want)


def test_crop_check_flags():
    from core import scans, listing, vision
    out = [("p1 card 1", b"f1", b"b1"), ("p1 card 2", b"f2", b"b2")]
    old_ok, old_check = vision.claude_ok, vision.check_crops
    try:
        vision.claude_ok = lambda: True
        vision.check_crops = lambda cuts: {3: "top cut off"}       # card 2's back
        notes = scans.check_cuts(out, ["a", "b", "c", "d"])
        assert len(notes) == 1 and "p1 card 2" in notes[0] and "back: top cut off" in notes[0]
        import hashlib
        assert scans.CROP_FLAGS[hashlib.md5(b"f2").hexdigest()] == "back: top cut off"
        vision.check_crops = lambda cuts: (_ for _ in ()).throw(RuntimeError("down"))
        assert "Couldn't double-check" in scans.check_cuts(out, ["a"])[0]   # an API error never blocks
        vision.claude_ok = lambda: False
        assert scans.check_cuts(out, ["a"]) == []
    finally:
        vision.claude_ok, vision.check_crops = old_ok, old_check
        scans.CROP_FLAGS.clear()



def test_card_fit_drops_empty_boxes():
    import numpy as np
    from core import card_fit
    rng = np.random.default_rng(0)
    page = np.full((1200, 1000, 3), (70, 60, 70), np.uint8)                       # dark, even background
    page[100:500, 100:390] = rng.integers(0, 255, (400, 290, 3), dtype=np.uint8)   # a printed card
    bg = np.array([70, 60, 70])
    full, empty = card_fit.filled(page, [(245, 300, 0.0), (700, 800, 0.0)], 290, 400, bg)
    assert full > 0.9 and empty < 0.1


def test_net_share_postage_once_per_order():
    from core import prices
    # the 7-card order: paid 13.64 (12.09 cards + 1.55 postage); a 1.41 card is 1.25, not -0.14
    lines = [3.55, 1.81, 1.41, 1.76, 1.57, 1.74, 1.80]
    nets = [prices.net_share(13.64, 1.55, x, 13.64) for x in lines]
    assert nets[2] == 1.25 and min(nets) > 0 and abs(sum(nets) - (13.64 - 1.55)) < 0.05
    assert prices.net_share(10.0, 1.55, 10.0, 10.0) == 8.45      # one card: the whole posting cost


def test_card_fit_select_straddle():
    from core import card_fit
    W, H = 100, 140
    # two touching cards at x=100 and 200; a box straddling both (x=150) scores best but holds less card than the two
    straddle, a, b = (150, 100, 0, 5.0, 0.9), (100, 100, 0, 20.0, 0.95), (200, 100, 0, 21.0, 0.95)
    assert sorted(c[0] for c in card_fit.select([straddle, a, b], W, H)) == [100, 200]
    # one lone card: two boxes half on it and half on background never replace it
    lone, l2, r2 = (150, 100, 0, 5.0, 0.98), (90, 100, 0, 25.0, 0.5), (210, 100, 0, 26.0, 0.45)
    assert [c[0] for c in card_fit.select([lone, l2, r2], W, H)] == [150]


def test_skyridge_h_numbers():
    from core import vision
    h32 = {"id": "ecard3-H32", "localId": "H32", "set": {"id": "ecard3", "cardCount": {"official": 144}}}
    r35 = {"id": "ecard3-35", "localId": "35", "set": {"id": "ecard3", "cardCount": {"official": 144}}}
    assert vision.printed_full(h32) == "H32/H32" and vision.printed_full(r35) == "35/144"
    best, _ = vision.pick_card([r35, h32], ["1304H32"])          # debris glued in front of the H number
    assert best and best["id"] == "ecard3-H32"
    assert vision.number_similarity("x 148 y", "48") == 0.0     # a bare digits number still needs the whole word


def _order(pay="PAID", cancel="NONE_REQUESTED", ful="FULFILLED", total=12.1, due=12.1, refunds=(), line_ref=(),
           item="840", created="2026-12-01T10:00:00.000Z", lines=None):
    li = lines or [{"legacyItemId": item, "lineItemId": "L1", "sku": "PP-1", "lineItemCost": {"value": str(total)},
                    "total": {"value": str(total)}, "refunds": [{"amount": {"value": str(a)}} for a in line_ref]}]
    return {"orderId": "O1", "legacyOrderId": f"{item}-1", "creationDate": created, "orderPaymentStatus": pay,
            "cancelStatus": {"cancelState": cancel}, "orderFulfillmentStatus": ful, "lineItems": li,
            "pricingSummary": {"total": {"value": str(total)}},
            "paymentSummary": {"totalDueSeller": {"value": str(due)},
                               "refunds": [{"amount": {"value": str(a)}, "refundDate": "2026-12-14T09:00:00.000Z"}
                                           for a in refunds]}}


def test_sale_outcomes():
    """Shapes of your real orders (PP-44, PP-278, PP-90, PP-61, PP-46, PP-68), anonymised."""
    ret = lambda state: {"state": state, "status": state, "creationInfo": {"item": {"itemId": "840"},
                         "creationDate": {"value": "2026-12-08T00:00:00.000Z"}},
                         "sellerTotalRefund": {"estimatedRefundAmount": {"value": 32.55}},
                         "sellerResponseDue": {"respondByDate": {"value": "2026-12-30T07:00:00.000Z"}}}
    inq = {"itemId": 840, "inquiryStatusEnum": "CLOSED", "creationDate": {"value": "2026-12-02T00:00:00.000Z"}}
    o = lambda **k: (lambda x: (x, x["lineItems"][0]))(_order(**k))
    assert prices.outcome(*o())[0] == "sold"
    assert prices.outcome(*o(pay="PENDING"))[0] == "pending"
    part = o(pay="PARTIALLY_REFUNDED", total=48.5, due=44.05, refunds=[4.45], line_ref=[4.45])
    assert prices.outcome(*part)[:3] == ("part", 4.45, "2026-12-14T09:00:00.000Z")
    assert prices.line_net(*part, 1.55) == 42.5                       # 48.50 - 1.55 postage - 4.45 refund
    assert prices.line_net(*o(total=10, due=10), 1.55) == 8.45
    cancelled = dict(pay="FULLY_REFUNDED", cancel="CANCELED", due=0, refunds=[11.74], line_ref=[12.1])
    assert prices.outcome(*o(ful="NOT_STARTED", **cancelled))[0] == "cancelled"     # card still with you
    assert prices.outcome(*o(**cancelled))[0] == "gone"                              # cancelled after posting
    refunded = dict(pay="FULLY_REFUNDED", due=0, refunds=[6.93], line_ref=[6.93])
    assert prices.outcome(*o(**refunded), returns=[ret("CLOSED")])[0] == "returned"
    assert prices.outcome(*o(**refunded), returns=[ret("CLOSED")], inquiries=[inq])[0] == "gone"
    assert prices.outcome(*o(**refunded))[0] == "gone"                               # refunded, no return
    k, _, _, case = prices.outcome(*o(), returns=[ret("ITEM_READY_TO_SHIP")])
    assert k == "sold" and case["kind"] == "return" and case["respond_by"] == "2026-12-30" and case["amount"] == 32.55
    old_ret = ret("CLOSED")   # a return from before this order (the card sold again later) doesn't count
    old_ret["creationInfo"]["creationDate"]["value"] = "2026-11-01T00:00:00.000Z"
    assert prices.outcome(*o(**refunded), returns=[old_ret])[0] == "gone"
    assert prices._day("2026-12-04T09:00:00.000Z") == "4 Dec"
    # eBay payout records: fee credits count, return labels are kept apart
    t = lambda kind, amt, entry="CREDIT": {"transactionType": kind, "amount": {"value": str(amt)}, "bookingEntry": entry}
    assert prices.paid_out([t("SALE", 12.0), t("REFUND", 12.0, "DEBIT"), t("CREDIT", 0.3),
                            t("SHIPPING_LABEL", 3.2, "DEBIT")]) == (0.3, 3.2)


def test_markdown_plan_2():
    """Listed from 15 Dec 2026: 110 % of market, then market after a week, -5 %, -5 %, watcher offers 5 % weekly."""
    today = date(2026, 12, 30)
    row = lambda i, step, price, market=20.0, at="2026-12-20": (i, f"L{i}", {"md_plan": 2, "md_step": step,
                                                                            "md_at": at, "price": price, "market": market})
    plan = {p["id"]: p for p in listing.markdown_plan(
        [row(1, 0, 22.0), row(2, 1, 20.0), row(3, 2, 19.0), row(4, 3, 18.05), row(5, 9, 18.05), row(6, 0, 22.0, None),
         row(7, 0, 20.0), row(8, 0, 22.0, at="2026-12-28")], {"L4"}, today)}
    assert (plan[1]["kind"], plan[1]["new"], plan[1]["why"]) == ("market", 20.0, "")
    assert (plan[2]["kind"], plan[2]["new"]) == ("cut", 19.0)
    assert (plan[3]["kind"], plan[3]["new"]) == ("cut", 18.05)
    assert (plan[4]["kind"], plan[4]["pct"], plan[4]["why"]) == ("offer", 5, "")
    assert (plan[5]["kind"], plan[5]["pct"], plan[5]["why"]) == ("offer", 5, "no watchers to send an offer to")
    assert plan[6]["new"] == 20.9                                  # no market at all: 5 % lower
    assert plan[7]["why"] == "already at market"                   # nothing to change, still counts as the step
    assert not plan[8]["due"] and plan[8]["due_on"] == "2027-01-04"
    old = listing.markdown_plan([(9, "L9", {"md_step": 3, "md_at": "2026-12-20", "price": 10.0})], {"L9"}, today)[0]
    assert (old["kind"], old["pct"]) == ("offer", 10)              # listed before: the old schedule, unchanged
    assert listing.stale_check(22, 20, 3, 14, 0, None, 1.15) == (None, None)       # 110 % start isn't flagged
    assert listing.stale_check(24, 20, 3, 14, 0, None, 1.15)[0] == "above market"


def test_answer_every_offer():
    from core import ebay
    t = ebay.best_offer_terms(20, True, 90)
    assert t["autoAcceptPrice"]["value"] == "18.00" and t["autoDeclinePrice"]["value"] == "17.99"
    t = ebay.best_offer_terms(20, True, 90, floor=19)                # never accepts under the floor
    assert t["autoAcceptPrice"]["value"] == "19.00" and t["autoDeclinePrice"]["value"] == "18.99"
    t = ebay.best_offer_terms(10.45, True, 90, floor=34.78)          # price under the floor: every offer declined
    assert "autoAcceptPrice" not in t and t["autoDeclinePrice"]["value"] == "10.44"


def test_feedback_plan():
    good = _order(item="1")
    refunded = _order(item="2", pay="FULLY_REFUNDED", due=0, refunds=[5], line_ref=[12.1])
    waiting = lambda item, line, buyer="b": {"item_id": item, "transaction_id": "9", "line": line, "buyer": buyer}
    resold = [_order(item="3"), {**_order(item="3", pay="FULLY_REFUNDED", cancel="CANCELED", due=0, refunds=[1],
                                          line_ref=[12.1]), "legacyOrderId": "3-2"}]
    plan = listing.feedback_plan([waiting("1", "1-1"), waiting("2", "2-1"), waiting("4", "4-1"),
                                  waiting("1", "1-1", None), waiting("3", "3-2"), waiting("3", "3-1")],
                                 [good, refunded] + resold)
    assert [(p["item_id"], p["line"]) for p in plan] == [("1", "1-1"), ("3", "3-1")]
    assert listing.feedback_plan([waiting("1", "1-1")], [good], done={"1-1"}) == []


def test_after_sale_pages():
    from core import traffic
    from ui import post_page
    assert traffic.flag({"seen": 900, "views": 30}, 10) == "seen, not bought"
    assert traffic.flag({"seen": 40, "views": 1}, 10) == "hardly seen"
    assert traffic.flag({"seen": 40}, 3) is None and traffic.flag({}, 10) is None
    o = lambda price, svc="UK_RoyalMail2ndClassLetter", ful="NOT_STARTED", by="2026-12-16": {
        **_order(total=price, ful=ful), "fulfillmentStartInstructions": [{"shippingStep": {"shippingServiceCode": svc}}],
        "lineItems": [{"lineItemCost": {"value": str(price)}, "lineItemFulfillmentInstructions": {"shipByDate": by}}]}
    assert post_page.must_track(o(25), 20) and post_page.must_track(o(5, "UK_RoyalMailTracked"), 20)
    assert not post_page.must_track(o(5), 20)
    todo = post_page.to_post([o(5, by="2026-12-17"), o(6, ful="FULFILLED"), o(7, by="2026-12-15")])
    assert [post_page.post_by(x) for x in todo] == ["2026-12-15", "2026-12-17"]


def test_shop_statistics():
    """What sells, what the numbers on an unsold listing show, and the comparison with other sellers."""
    import datetime
    from core import insights, traffic
    today = datetime.date(2026, 12, 15)
    row = lambda i, status, d: insights.card_row(i, status, str(i), "2026-12-01 10:00:00", d, today)
    sold = row(1, "ended", {"posted_at": "2026-12-01", "sold_at": "2026-12-03", "sold_gross": 12.0, "outcome": "sold",
                            "card_id": "sv08-123", "rarity": "Illustration Rare", "condition": "NM", "name": "Pikachu"})
    assert sold["sold"] and sold["days"] == 2 and sold["Price"] == "£10 to £20" and sold["Era"] == "Scarlet & Violet"
    live = row(2, "posted", {"posted_at": "2026-12-10", "price": 3.0, "language": "ja", "card_id": "SV2a-1", "graded": True,
                             "grader": "PSA", "grade": 10})
    assert not live["sold"] and live["live"] and live["days"] == 5 and live["Era"] == "Japanese" and live["Condition"] == "Graded"
    assert row(3, "ended", {"posted_at": "2026-12-01", "sold_at": "2026-12-02", "sold_gross": 5, "outcome": "returned"}) is None
    assert row(4, "ended", {"posted_at": "2026-12-01"}) is None                      # taken down unsold
    # sold within a week: True / False once a week has passed / None while it's too new to say
    assert insights.known(sold, 7) is True and insights.known(live, 7) is None
    assert insights.known({**live, "days": 9}, 7) is False and insights.known({**sold, "days": 9}, 7) is False

    card = lambda sold, days, rarity: {"sold": sold, "days": days, "Rarity": rarity, "Price": None, "Condition": None,
                                       "Era": None, "Set": None, "Pokémon": None}
    cards = [card(True, 2, "Holo")] * 18 + [card(False, 20, "Holo")] * 2 + [card(True, 3, "Common")] * 4 \
        + [card(False, 20, "Common")] * 26 + [card(False, 3, "Common")] * 5 + [card(True, 1, "Promo")] * 3
    p = insights.patterns(cards)
    assert (p["listed"], p["sold"]) == (53, 25)                                      # the 5 new cards don't count yet
    by = {r["group"]: r for r in p["rows"]}
    assert set(by) == {"Holo", "Common"}                                             # 3 promos: too few to say
    assert by["Holo"]["rate"] == 0.9 and by["Holo"]["z"] >= 2 and by["Common"]["z"] <= -2 and by["Holo"]["days"] == 2
    assert insights.findings(cards)[0].startswith("Holo (rarity): 90% sold within a week against 21%")
    first, second, later = insights.age_rates([card(True, 0, ""), card(True, 10, ""), card(False, 21, "")])
    assert (first[1], second[1], later[1]) == (1, 1, 0) and first[2] == round((0.5 + 7 + 7) / 7, 1) and later[3] == 0

    # the sign on an unsold listing and what it shows
    r = lambda **c: insights.reading({"price": 10.0, "market": 10.0, "cheaper": 0, "others": 10, **c})[0]
    assert r(watchers=2, cheaper=6) == "Looked at, cheaper elsewhere"
    assert r(watchers=1, price=11.0) == "Looked at, over market" and r(views=20) == "Looked at, fairly priced"
    assert r(seen=40, views=1) == "Hardly shown in search" and r(seen=2000, views=4) == "Shown but not opened"
    assert r(cheaper=7) == "No one watching, cheaper elsewhere" and r(price=12.0) == "No one watching, over market"
    assert r() == "No one watching" and r(market=None, others=0) == "No one watching"

    # what a morning's numbers led to: only mornings a week or more ago count
    snaps = [("2026-12-01", "a", None, None, 2), ("2026-12-01", "b", None, None, 0), ("2026-12-02", "b", 50, 3, 0),
             ("2026-12-12", "a", None, None, 2)]
    got = {s: (n, rate) for s, n, rate in insights.sign_rates(snaps, {"a": "2026-12-05", "b": "2026-12-20"}, today)}
    assert got["2 or more watchers"] == (1, 1.0) and got["No watchers"] == (2, 0.0)
    assert got["Under 5 views"] == (1, 0.0) and got["Seen under 100 times"] == (1, 0.0)

    # you against other sellers: sold ÷ listing-weeks, new listings apart, and by price against the typical ask
    others = [("k", "Raw", 8.0, True, "2026-12-03", "2026-12-10"), ("k", "Raw", 10.0, False, "2026-12-01", "2026-12-15"),
              ("k", "Raw", 14.0, False, "2026-12-01", "2026-12-15"), ("k", "Raw", 9.0, False, "2026-12-05", "2026-12-05")]
    pr = insights.peer_rates(others, {("k", "Raw"): 10.0}, {"k": "2026-12-01"},
                             [("k", "Raw", 10.5, True, 7, False), ("k", "Raw", 15.0, False, 14, True)])
    assert pr["new"] == {"sold": 1, "weeks": 1.0, "n": 1, "rate": 1.0} and pr["old"]["rate"] == 0 and pr["old"]["n"] == 2
    assert abs(pr["you"]["rate"] - 1 / 3) < 1e-9
    bands = {b["band"]: b for b in pr["bands"]}
    assert bands["10 %+ under the typical price"]["others"] == 1.0 and bands["within 10 % of typical"]["you"] == 1.0
    assert bands["30 %+ over"]["you_live"] == 1 and bands["30 %+ over"]["others"] == 0

    # shop totals from eBay's day records, and eBay's comparison read wherever the fields sit
    keys = ["LISTING_IMPRESSION_TOTAL", "LISTING_IMPRESSION_SEARCH_RESULTS_PAGE", "LISTING_VIEWS_TOTAL",
            "LISTING_VIEWS_SOURCE_SEARCH_RESULTS_PAGE", "TRANSACTION"]
    rec = lambda *v: {"metricValues": [{"value": x} for x in v]}
    t = traffic.shop_totals(keys, [rec(1000, 800, 60, 16, 2), rec(1000, 800, 40, 16, 1)])
    assert t == {"seen": 2000, "views": 100, "sales": 3, "ctr": 2.0, "conversion": 3.0}
    assert traffic.shop_totals(keys, [])["conversion"] is None
    rows, level = traffic.compare_rows({
        "not_received": {"metricBenchmarks": [{"basis": "PEER_BENCHMARK", "rating": "VERY_HIGH", "metadata": {"benchmarkAverage": "0.9"}}]},
        "standards": {"standardsProfiles": [{"program": "PROGRAM_US", "cycle": {"cycleType": "CURRENT"}, "standardsLevel": "TOP_RATED"},
                                            {"program": "PROGRAM_UK", "cycle": {"cycleType": "CURRENT"}, "standardsLevel": "ABOVE_STANDARD"}]}})
    assert rows == [("Item not received claims", "Very high", "0.9")] and level == "Above standard"
    assert traffic.compare_rows(None) == ([], None)


def test_search_position():
    from core import rank
    assert rank.query_for({"name": "Charizard ex", "number": "183/165", "language": "en"}) == "Charizard ex 183"
    assert rank.query_for({"title": "N’s Reshiram 159/167 Journey Together NM Pokemon Card", "name": "NsReshiram",
                           "number": ""}) == "N’s Reshiram 159"
    assert rank.query_for({"title": "Galarian Articuno SWSH282 NM Pokemon Card"}) == "Galarian Articuno SWSH282"
    assert rank.query_for({"name": "Pikachu", "number": "025", "language": "ja", "graded": True, "grader": "PSA",
                           "grade": 10}) == "Pikachu 025 japanese PSA 10"
    it = lambda i, p, ship=0: {"itemId": f"v1|{i}|0", "price": {"value": str(p)},
                               "shippingOptions": [{"shippingCost": {"value": str(ship)}}]}
    items = [it(1, 5, 1), it(2, 9), it(3, 3, 0.5), it(4, 4)]
    assert rank.position(items, "4", 6.0) == (4, 1)          # 1 (£6) isn't cheaper than £6; 3 (£3.50) is
    assert rank.position(items, "1", 6.0) == (1, 0) and rank.position(items, "9", 6.0) == (None, None)
    assert [rank.band(x) for x in (1, 11, 61, 121, 200, None)] == [
        "1: top 10", "2: rest of page 1", "3: page 2", "4: page 3", "5: page 4", "6: not in top 200"]
    assert rank.why_low(5, 3000, 4, 2.0, 2.9, "Pikachu 033") is None                # on page 1: nothing to explain
    w = rank.why_low(150, 3000, 120, 1.5, 2.9, "Pikachu 033")
    assert w.startswith("120 of the 149 listings above it cost less") and "crowded search: 3,000" in w
    assert rank.why_low(None, 500, None, 1.5, 2.9, "x").startswith("most copies of this card cost less")
    assert "other signals" in rank.why_low(90, 300, 3, 20.0, 0.0, "x")


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)

