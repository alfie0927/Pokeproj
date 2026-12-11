"""Learns condition and holo type from the cards you accepted and posted.

Every posted card is a label: the photos the app measured, and the condition and printing you settled on. The daily
refresh re-measures any new ones (kept in `photo_measures`, so each photo is measured once), then re-fits the cut-offs
the photo reading uses (vision.WEAR_LP, CHIPS_LP, REVERSE_AT, HOLO_AT). A new cut-off is only taken when it agrees
with your calls on at least MIN_GAIN more cards than the current one, with enough cards on both sides; otherwise the
hand-set one stays. Settings -> "Learned from your posts" shows the counts.
"""
import json
from datetime import datetime, timezone

from . import catalog, db, vision

MIN_SIDE, MIN_GAIN = 8, 2   # cards needed on each side of a cut-off; cards better than the current cut-off before a move
KEYS = ("WEAR_LP", "CHIPS_LP", "REVERSE_AT", "HOLO_AT", "SETS_OFF")
_DEFAULTS = {k: getattr(vision, k) for k in KEYS}   # the hand-set values, before any learned ones are applied


def apply():
    """Put the learned cut-offs (if any) into vision. Cheap: call before reading photos."""
    got = (db.setting("learned_cutoffs") or {}).get("cutoffs") or {}
    for k in KEYS:
        setattr(vision, k, got.get(k, _DEFAULTS[k]))


def _measure(row, d):
    m = {}
    try:
        b = vision.back_border(row["back_path"])
        if b:
            m["edge"], m["chips"] = b["edge"], b.get("chips")
    except Exception:
        pass
    c = d.get("card_id") and catalog.card(d.get("language") or "en", d["card_id"])
    if c and len(vision.foil_options(c)) > 1:
        m["options"] = vision.foil_options(c)
        try:
            m["body"], m["art"] = vision.foil_measure(row["front_path"], c)
        except Exception:
            pass
    return m


def rows(measure=True):
    """[{id, name, guess_cond, cond, guess_var, var, var_labelled, edge, chips, body, art, options}] for raw posted cards."""
    db.run("CREATE TABLE IF NOT EXISTS photo_measures (draft_id INTEGER PRIMARY KEY, data_json TEXT)")
    have = {r["draft_id"]: json.loads(r["data_json"]) for r in db.q("SELECT * FROM photo_measures")}
    out = []
    for r in db.q("SELECT id, front_path, back_path, data_json FROM drafts WHERE status IN ('posted','ended') ORDER BY id"):
        d = json.loads(r["data_json"])
        if d.get("graded") or d.get("sealed") or not d.get("condition"):
            continue
        if r["id"] not in have and measure:
            have[r["id"]] = _measure(r, d)
            db.run("INSERT OR REPLACE INTO photo_measures VALUES (?,?)", (r["id"], json.dumps(have[r["id"]])))
        read = d.get("read") or {}
        guess_var = d.get("variant_auto") or next(
            (k for k, n in VARIANT_WORDS.items() for w in d.get("warnings") or [] if w.startswith(n + " read from the foil")),
            None)
        out.append({"id": r["id"], "name": f'{d.get("name")} {d.get("number") or ""}'.strip(),
                    "set": (d.get("card_id") or "").rpartition("-")[0],
                    "guess_cond": read.get("condition") or "NM", "cond": d["condition"],
                    # printings were only chosen on purpose once the app offered the choice (variant_shown set)
                    "guess_var": guess_var, "var": d.get("variant"), "var_labelled": d.get("variant_shown") is not None,
                    **have.get(r["id"], {})})
    return out


VARIANT_WORDS = {"reverse_holo": "Reverse Holo", "holo": "Holo", "normal": "Non Holo"}


def photo_call(r, cut):
    """The printing vision.foil_variant would pick from this card's measurements, cut-offs as given."""
    if "reverse_holo" in r["options"] and r["body"] >= cut["REVERSE_AT"]:
        return "reverse_holo"
    rest = [o for o in r["options"] if o != "reverse_holo"]
    return rest[0] if len(rest) == 1 else ("holo" if r["art"] > cut["HOLO_AT"] else "normal")


def say_lp(r, wear_lp, chips_lp):
    """The app's NM / LP call from the back's border (vision.condition_from_wear's rule, cut-offs as given)."""
    chips = r.get("chips")
    return (chips is not None and chips >= chips_lp and r["edge"] < vision.WEAR_MP) or r["edge"] >= wear_lp


def fit(rows_):
    """Pure. -> report: per question, the cards, how often the app's first call and the cut-offs agree with you, and
    the cut-offs to use (learned or kept)."""
    cur = dict(_DEFAULTS)
    rep, cut = {}, dict(cur)

    # 1. condition: NM against played (LP or worse), from the back's whitening and chips
    cs = [r for r in rows_ if r.get("edge") is not None]
    worn = lambda r: r["cond"] != "NM"
    errs = lambda w, c: sum(say_lp(r, w, c) != worn(r) for r in cs)
    n_worn = sum(map(worn, cs))
    best = (errs(cur["WEAR_LP"], cur["CHIPS_LP"]), cur["WEAR_LP"], cur["CHIPS_LP"])
    if min(n_worn, len(cs) - n_worn) >= MIN_SIDE:
        edges = sorted({cur["WEAR_LP"], *(round(r["edge"] + 1e-4, 4) for r in cs if r["edge"] < vision.WEAR_MP)})
        chips = sorted({cur["CHIPS_LP"], *(r["chips"] + 0.1 for r in cs if r.get("chips") is not None)})
        for w in edges:
            for c in chips:
                e = errs(w, c)
                if e < best[0] or (e == best[0] and abs(w - cur["WEAR_LP"]) + abs(c - cur["CHIPS_LP"]) / 1000
                                   < abs(best[1] - cur["WEAR_LP"]) + abs(best[2] - cur["CHIPS_LP"]) / 1000):
                    best = (e, w, c)
        if errs(cur["WEAR_LP"], cur["CHIPS_LP"]) - best[0] >= MIN_GAIN:
            cut["WEAR_LP"], cut["CHIPS_LP"] = round(best[1], 4), round(best[2], 1)
    rep["condition"] = {"cards": len(cs), "played": n_worn,
                        "first_call_right": sum((r["guess_cond"] != "NM") == worn(r) for r in cs),
                        "hand_set_right": len(cs) - errs(_DEFAULTS["WEAR_LP"], _DEFAULTS["CHIPS_LP"]),
                        "now_right": len(cs) - errs(cut["WEAR_LP"], cut["CHIPS_LP"]),
                        "worse_than_lp": sum(r["cond"] in ("MP", "HP", "DMG") for r in cs),
                        "missed": [(r["name"], r["cond"], r["edge"], r.get("chips")) for r in cs
                                   if say_lp(r, cut["WEAR_LP"], cut["CHIPS_LP"]) != worn(r)][:12]}

    # 2. reverse holo or not, from the text box's glitter (cards printed both ways, printing chosen on purpose)
    def one_cut(sample, key, feat, yes):
        pos = [r[feat] for r in sample if yes(r)]
        neg = [r[feat] for r in sample if not yes(r)]
        err = lambda t: sum(x < t for x in pos) + sum(x >= t for x in neg)
        res = {"cards": len(sample), "yes": len(pos), "hand_set_right": len(sample) - err(_DEFAULTS[key])}
        if min(len(pos), len(neg)) >= MIN_SIDE:
            xs = sorted(pos + neg)
            t = min(((a + b) / 2 for a, b in zip(xs, xs[1:])), key=lambda t: (err(t), abs(t - cur[key])), default=cur[key])
            if err(cur[key]) - err(t) >= MIN_GAIN:
                cut[key] = round(t, 2)
        res["now_right"] = len(sample) - err(cut[key])
        return res

    vs = [r for r in rows_ if r["var_labelled"] and r.get("body") is not None]
    rep["reverse_holo"] = one_cut([r for r in vs if "reverse_holo" in r["options"]], "REVERSE_AT", "body",
                                  lambda r: r["var"] == "reverse_holo")
    rep["holo"] = one_cut([r for r in vs if {"holo", "normal"} <= set(r["options"]) and r["var"] != "reverse_holo"],
                          "HOLO_AT", "art", lambda r: r["var"] == "holo")
    # 3. sets where the photo has been wrong more often than right: use the printing you post most from that set
    # (old sets' patterned text boxes glitter like foil: Skyridge normals measure 3-8, its reverse Xatu 6.4)
    off = {}
    for sid in {r.get("set") for r in vs if r.get("set")}:
        got = [r for r in vs if r.get("set") == sid]
        common = max({r["var"] for r in got}, key=lambda v: sum(r["var"] == v for r in got))
        if len(got) >= 3 and sum(photo_call(r, cut) == r["var"] for r in got) < sum(r["var"] == common for r in got):
            off[sid] = common
    cut["SETS_OFF"] = off
    rep["sets_off"] = {k: f"{v} ({sum(r.get("set") == k for r in vs)} cards)" for k, v in sorted(off.items())}
    rep["printing_right_now"] = sum((off.get(r.get("set")) or photo_call(r, cut)) == r["var"] for r in vs)
    rep["printing_cards"] = len(vs)
    rep["printing_first_call_right"] = sum(r["guess_var"] == r["var"] for r in vs if r["guess_var"])
    rep["printing_first_calls"] = sum(1 for r in vs if r["guess_var"])
    return {"cutoffs": cut, "report": rep}


def run():
    """Measure new posted cards, re-fit, save, apply. -> one line for the log."""
    for k in KEYS:
        setattr(vision, k, _DEFAULTS[k])
    res = fit(rows())
    res["at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    db.set_setting("learned_cutoffs", res)
    apply()
    c = res["report"]["condition"]
    return (f"learned from posts: condition {c['now_right']}/{c['cards']} right (first calls {c['first_call_right']}), "
            f"printing {res['report']['printing_right_now']}/{res['report']['printing_cards']} "
            f"(first calls {res['report']['printing_first_call_right']}); cut-offs {res['cutoffs']}")


def demo():
    base = dict(guess_cond="NM", guess_var=None, var="normal", var_labelled=False, chips=0.0)
    nm = [dict(base, id=i, name="a", cond="NM", edge=0.01 + i * 0.001) for i in range(20)]
    lp = [dict(base, id=100 + i, name="b", cond="LP", edge=0.035 + i * 0.002) for i in range(10)]
    out = fit(nm + lp)   # your LP cards start at 0.035, under the hand-set 0.055: the cut-off moves down to them
    assert 0.029 < out["cutoffs"]["WEAR_LP"] <= 0.035 and out["report"]["condition"]["now_right"] == 30, out
    assert fit(nm[:5] + lp[:3])["cutoffs"]["WEAR_LP"] == _DEFAULTS["WEAR_LP"]   # too few cards: hand-set kept
    rv = [dict(base, id=200 + i, name="r", cond="NM", edge=0.0, var_labelled=True, options=["normal", "reverse_holo"],
               var="reverse_holo" if i % 2 else "normal", body=(1.6 + i * 0.01) if i % 2 else (0.5 + i * 0.05), art=0.0)
          for i in range(20)]
    assert 1.4 < fit(rv)["cutoffs"]["REVERSE_AT"] < 1.62   # your reverse holos glitter less than 2.3: it follows them
    old = [dict(r, set="ecard3", body=5 + (r["id"] % 3), var="reverse_holo" if r["id"] == 200 else "normal") for r in rv[:6]]
    assert fit(old)["cutoffs"]["SETS_OFF"] == {"ecard3": "normal"}   # glitter useless in this set: your usual printing
    print("ok")


if __name__ == "__main__":
    import sys
    demo() if sys.argv[1:] == ["demo"] else print(run())
