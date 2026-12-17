"""Keep your Excel workbook's Pokemon sheet in step with the cards this app lists and sells.

Columns (as in the workbook): A card, B buy price, C listing price, D sold price; this app also writes the eBay
SKU (PP-<draft id>) in column E so it finds the same row again, and a note in column F when a sale was refunded,
returned or cancelled. Cards ticked "Add to spreadsheet" get a new row
(A name, C listing price). A sale goes in where you'd type it: column C of 'Unsold Stuff', next to the card; your
sheet's macro then moves it into that card's C and D on the Pokemon tab. Sold prices are net (what eBay pays you
after fees, minus your posting cost). Writing goes through Excel itself (COM), which
keeps the workbook's macros, stock data types, FILTER formulas and pictures intact (openpyxl would drop them).
"""
import datetime
import json
import re
import shutil
import threading
import time
from pathlib import Path

from . import db

ROOT = Path(__file__).resolve().parent.parent
SHEET, FIRST_ROW = "Pokemon", 18          # card rows start under the totals block
UNSOLD = "Unsold Stuff"                   # FILTER of unsold rows; column D = the Pokemon row number
A, B, C, D, E, F = 1, 2, 3, 4, 5, 6
_lock = threading.Lock()


def workbook_path():
    p = db.setting("sheet_path")
    if p:
        return Path(p)
    found = sorted(ROOT.glob("*.xlsm"))
    return found[0] if found else None


def name_from_title(d):
    """Pure. The card name in a title you wrote yourself: the title without what the automatic title adds after
    the card (set, rarity, language, condition, 'Pokemon Card'). 'Mega Abomasnow ex 157/132 NM Pokemon Card' ->
    'Mega Abomasnow ex 157/132'; your own extras stay ('Slowpoke 55/62 Fossil 1ST EDITION Common LP' ->
    'Slowpoke 55/62 1ST EDITION')."""
    t = f" {d.get('title') or ''} "
    drop = ["Pokemon Card", "Pokémon Card", "Japanese", "Chinese", "Korean", d.get("set_name"), d.get("rarity"),
            d.get("graded") and f"{d.get('grader') or ''} {d.get('grade') or ''}".strip(), "NM", "LP", "MP", "HP"]
    for w in sorted({w for w in drop if w}, key=len, reverse=True):
        t = re.sub(rf"(?i)(?<!\S){re.escape(w)}(?!\S)", " ", t)
    return " ".join(t.split())


def card_label(d):
    """Pure. How the workbook names a card: 'Charizard ex 183/165', graded 'Rayquaza VMAX TG20/TG30 ACE 9'.
    A title you've written yourself names the card instead (you fixed a misread name in it)."""
    from .listing import title_for
    try:
        own = bool(d.get("title") and d.get("name") and d.get("number")) and d["title"] != title_for(d)
    except KeyError:   # not a full draft
        own = False
    if own:
        s = name_from_title(d)
        if s:
            return s + (f" {d['grader'].upper()} {d.get('grade') or ''}".rstrip() if d.get("graded") and d.get("grader") else "")
    if not (d.get("name") and d.get("number")):   # card not identified: the listing title says what it is
        t = re.sub(r"(?i)\s+(?:NM|LP|MP|HP)?\s*Pok[eé]mon Card$", "", d.get("title") or "")
        return (t or d.get("name") or "")[:60]
    s = f"{d['name']} {d['number']}".strip() + (f" {d['stamp']}" if d.get("stamp") else "") + (" Sealed" if d.get("sealed") else "")
    if d.get("graded") and d.get("grader"):
        s += f" {d['grader'].upper()} {d.get('grade') or ''}".rstrip()
    return s


def items():
    """[{sku, name, listing, sold, gross, add, was, note, back}] for every card this app posted that is live or sold,
    or came back after a cancelled / returned sale. sold = net £ (0 for a card refunded and gone); was = net
    figures the app recorded before a refund changed them; note = what happened (column F).
    A listing taken down unsold is left out: it never gets a row (or a price update) in the sheet again."""
    out = []
    rows = [(r, json.loads(r["data_json"])) for r in
            db.q("SELECT id, status, data_json FROM drafts WHERE status IN ('posted', 'ended') AND listing_id IS NOT NULL")]
    lots = {r["id"]: d for r, d in rows if d.get("lot")}
    members = {}   # a card sold in a lot: its row shows its share of the lot's price / sale, by its own last price
    for r, d in rows:
        if d.get("bundled_into") in lots:
            members.setdefault(d["bundled_into"], []).append((r["id"], float(d.get("price") or 0)))
    shares = {}    # draft id -> {field: its share}, shares adding up to the lot's figure to the penny
    for lot_id, ms in members.items():
        for k in ("price", "sold_net", "sold_gross"):
            for (did, _), v in zip(ms, split(lots[lot_id].get(k), [w for _, w in ms])):
                shares.setdefault(did, {})[k] = v
    for r, d in rows:
        if d.get("lot"):
            continue   # the lot itself has no row: its cards' rows carry it
        if d.get("bundled_into") in lots:
            lot = lots[d["bundled_into"]]
            d = {**d, **shares[r["id"]], "sold_was": [], "back": None,
                 "note": f"In the 30th Celebration Pikachu lot PP-{d['bundled_into']} (£{lot.get('price'):.2f})"
                 if "Pikachu" in (lot.get("title") or "") else f"In lot PP-{d['bundled_into']} (£{lot.get('price'):.2f})"}
        elif r["status"] == "ended" and d.get("sold_net") is None and not d.get("back"):
            continue
        auto = card_label({**d, "title": None}) if d.get("name") and d.get("number") else None
        out.append({"sku": f"PP-{r['id']}", "name": card_label(d), "auto": auto, "listing": d.get("price"),
                    "sold": d.get("sold_net"), "gross": d.get("sold_gross"), "add": bool(d.get("to_sheet")),
                    "was": d.get("sold_was") or [], "note": d.get("note"), "back": bool(d.get("back"))})
    return out


def split(total, weights):
    """Pure. `total` £ shared by weights, rounded to pennies that add up to it exactly (the last share takes the
    rounding). None stays None for every share."""
    if total is None:
        return [None] * len(weights)
    s = sum(weights) or 1
    out = [round(total * w / s, 2) for w in weights[:-1]]
    return out + [round(total - sum(out), 2)] if weights else []


def match_key(s):
    """Pure. 'Kingdra TG03/TG30' and 'Kingdra TG03' -> 'kingdra tg03'; 'Mega Greninja ex 114/083' == '... 114/83'."""
    s = re.sub(r"/\S*", "", str(s or "").lower())
    s = re.sub(r"\b(?:svp|mep|swsh|sm|xy|bw|hgss|dp)\s?(?=\d)", "", s)   # promos: 'Oricorio ex MEP024' == '... 024'
    return " ".join(re.sub(r"\b([a-z]*)0+(\d)", r"\1\2", s).split())


VARIANT = re.compile(r"\b(?:reverse holo|rev holo|reverse|holo)\b")


def loose_key(s):
    """Pure. match_key without the print variant you sometimes add ('Magnemite 66/109 REV HOLO' == 'Magnemite
    66/109'); grader and grade still have to match."""
    return " ".join(VARIANT.sub(" ", match_key(s)).split())


def plan(rows, items, first_row=FIRST_ROW):
    """Pure. rows: the sheet's A..F values from first_row down ([[a, b, c, d, e, f], ...]; F optional).
    Returns (writes [(row, col, value)], sells [(row, net £)], kept [card names]).
    A row tagged with the SKU is this card's row; else the first untagged, unsold row with the same card name is
    claimed (you typed it in yourself). No row: a new one at the end, only for cards ticked "Add to spreadsheet".
    Unsold: C follows the eBay price. Sold with D empty: a sale to enter via Unsold Stuff. A sold row still showing
    the gross price an earlier sync wrote gets the net price instead. Never touches your buy price.
    Refunds (the one time a sold figure changes): only on a row tagged with the card's SKU, and only while D still
    shows a figure this app wrote (it["was"]): a part refund or a card gone after a refund gets the new figure in C
    and D, a card that came back has D cleared (back in Unsold Stuff) and C = its listing price. D showing anything
    else (your own figure) is left alone and the card is returned in `kept`. Column F gets the note."""
    tagged = {str(r[4]).strip(): i for i, r in enumerate(rows) if r[4] not in (None, "")}
    claimed, writes, sells, kept = set(tagged.values()), [], [], []
    end = first_row + max([i for i, r in enumerate(rows) if any(v not in (None, "") for v in r)], default=-1) + 1
    for it in items:
        i = tagged.get(it["sku"])
        if i is None and not it["add"]:   # ticked cards always get their own new row, even when the name's a dupe
            if it["sold"] is None:
                continue   # not ticked, unsold, no row: left alone
            same = lambda v: isinstance(v, (int, float)) and any(abs(v - x) < 0.006 for x in (it["sold"], it["gross"]) if x)
            # already entered (its tag lost): the row showing this very sale
            i = next((j for j, r in enumerate(rows) if j not in claimed and r[4] in (None, "") and same(r[3])
                      and loose_key(r[0]) == loose_key(it["name"])), None)
            if i is None:
                free = [j for j, r in enumerate(rows) if j not in claimed and r[4] in (None, "") and r[3] in (None, "")]
                i = next((j for j in free if match_key(rows[j][0]) == match_key(it["name"])), None)   # exact name first
                if i is None:
                    i = next((j for j in free if loose_key(rows[j][0]) == loose_key(it["name"])), None)
            if i is None:
                continue   # sold, not ticked, no row for this card in the sheet: left alone (reported by sync)
            writes.append((first_row + i, E, it["sku"]))
        if i is None:   # new row
            row, r = end, [it["name"], None, it["listing"], None, it["sku"]]
            writes += [(row, A, it["name"]), (row, E, it["sku"])] + ([(row, C, it["listing"])] if it["listing"] else [])
            end += 1
        else:
            claimed.add(i)
            row, r = first_row + i, rows[i]
            if it.get("auto") and r[0] == it["auto"] != it["name"]:   # still the misread name this app wrote
                writes.append((row, A, it["name"]))
        ours = lambda v: isinstance(v, (int, float)) and any(abs(v - x) < 0.006 for x in it.get("was") or [] if x is not None)
        if it["sold"] is None:
            if r[3] not in (None, "") and it.get("back"):   # sale cancelled / returned: card back to unsold
                if ours(r[3]):
                    writes += [(row, D, None)] + ([(row, C, it["listing"])] if it["listing"] is not None else [])
                else:
                    kept.append(it["name"])
            elif it["listing"] is not None and r[3] in (None, "") and r[2] != it["listing"]:
                writes.append((row, C, it["listing"]))
        elif r[3] in (None, ""):
            sells.append((row, it["sold"]))
        elif it["gross"] is not None and r[3] == it["gross"] and it["sold"] != it["gross"]:
            writes += [(row, C, it["sold"]), (row, D, it["sold"])]
        elif it.get("was") and not (isinstance(r[3], (int, float)) and abs(r[3] - it["sold"]) < 0.006):   # refunded
            if ours(r[3]):
                writes += [(row, C, it["sold"]), (row, D, it["sold"])]
            else:
                kept.append(it["name"])
        if it.get("note") and (r[5] if len(r) > 5 else None) != it["note"]:
            writes.append((row, F, it["note"]))
    return writes, sells, kept


def _save(wb):
    """wb.Save(), whichever way pywin32 bound it: late-bound COM runs a no-argument method as soon as it's read
    and hands back its result (True), so it's only called when it's still a method."""
    s = wb.Save
    return s() if callable(s) else s


def _retry(fn, wait=120):
    """Excel answers 'call was rejected' (RPC_E_CALL_REJECTED / SERVERCALL_RETRYLATER) while it's busy, e.g.
    refreshing the workbook's stock data on open: try again for up to `wait` seconds."""
    import pywintypes
    end = time.time() + wait
    while True:
        try:
            return fn()
        except pywintypes.com_error as e:
            if e.args[0] not in (-2147418111, -2147417846) or time.time() > end:
                raise
            time.sleep(0.5)


def sync():
    """Write items() into the workbook and save it. If you have it open in Excel, the changes go into the open window
    and it's saved there (with any edits of yours); otherwise Excel opens it hidden, writes, saves and closes. A dated backup is kept before the first
    write each day (data/sheet_backups). Returns a one-line summary."""
    import pythoncom
    import win32com.client
    path = workbook_path()
    if not path or not path.exists():
        return "No .xlsm workbook found (Settings → spreadsheet path)."
    its = items()
    backup(path)
    with _lock:
        pythoncom.CoInitialize()
        try:
            xl, wb, opened = None, None, False
            try:
                xl = win32com.client.GetActiveObject("Excel.Application")
                wb = next((w for w in xl.Workbooks if Path(w.FullName).resolve() == path.resolve()), None)
            except Exception:
                pass
            if wb is None:
                xl = win32com.client.DispatchEx("Excel.Application")
                xl.Visible, xl.DisplayAlerts = False, False
                xl.AutomationSecurity = 1          # macros on, so your Unsold Stuff macro handles sales
                wb, opened = _retry(lambda: xl.Workbooks.Open(str(path))), True
            try:
                ws = _retry(lambda: wb.Worksheets(SHEET))
                last = max(_retry(lambda: ws.Cells(ws.Rows.Count, A).End(-4162).Row), FIRST_ROW)   # -4162 = xlUp
                vals = _retry(lambda: ws.Range(ws.Cells(FIRST_ROW, A), ws.Cells(last, F)).Value)
                rows = [list(r) for r in (vals if isinstance(vals[0], tuple) else (vals,))]
                writes, sells, kept = plan(rows, its)
                for row, col, v in writes:
                    _retry(lambda: setattr(ws.Cells(row, col), "Value", v))
                for row, v in sells:
                    _sell(xl, wb, ws, row, v)
                if opened or writes or sells:   # open in Excel too: saved, your own unsaved edits with it
                    _retry(lambda: _save(wb))
            finally:
                if opened:
                    _retry(lambda: wb.Close(False))
                    xl.Quit()
        finally:
            pythoncom.CoUninitialize()
    n_rows = len({r for r, _, _ in writes} | {r for r, _ in sells})
    found = {str(r[4]).strip() for r in rows if r[4]} | {v for _, c, v in writes if c == E}
    missing = [it["name"] for it in its if it["sold"] is not None and it["sku"] not in found]
    msg = (f"Spreadsheet: {n_rows} row(s) updated, {len(sells)} sale(s) entered"
           + (f"; {len(missing)} sold card(s) have no unsold row with that name in the sheet: "
              + ", ".join(missing[:8]) + ("…" if len(missing) > 8 else "") if missing else "")
           + (f"; {len(kept)} refunded sale(s) left as you typed them (Sold isn't a figure this app wrote): "
              + ", ".join(kept[:8]) if kept else ""))
    db.set_setting("sheet_last", {"at": datetime.datetime.now().isoformat(timespec="seconds"), "msg": msg})
    return msg


def _sell(xl, wb, ws, row, v):
    """Type the net sale price into Unsold Stuff column C on the line for Pokemon row `row`, as you would; the
    sheet's macro copies it to that row's C and D and clears the cell. If macros didn't run, do the same here."""
    us = _retry(lambda: wb.Worksheets(UNSOLD))
    _retry(xl.Calculate)
    last = max(_retry(lambda: us.Cells(us.Rows.Count, D).End(-4162).Row), 2)
    col = _retry(lambda: us.Range(us.Cells(2, D), us.Cells(last, D)).Value)
    col = [c[0] for c in col] if isinstance(col, tuple) else [col]
    k = next((j for j, x in enumerate(col) if isinstance(x, (int, float)) and int(x) == row), None)
    if k is not None:
        xl.EnableEvents = True
        _retry(lambda: setattr(us.Cells(2 + k, C), "Value", v))
        if _retry(lambda: us.Cells(2 + k, C).Value) in (None, ""):
            return                                   # macro moved it
        _retry(lambda: us.Cells(2 + k, C).ClearContents())
    for c in (C, D):                                 # macros off, or the row isn't in the filter yet
        _retry(lambda: setattr(ws.Cells(row, c), "Value", v))


def backup(path):
    folder = ROOT / "data" / "sheet_backups"
    folder.mkdir(parents=True, exist_ok=True)
    dest = folder / f"{path.stem} {datetime.date.today().isoformat()}{path.suffix}"
    if not dest.exists():
        shutil.copy2(path, dest)


def sync_quiet():
    """sync() that never raises (for after posting / price pushes / the daily job). Returns the summary or error."""
    if not db.setting("sheet_auto"):
        return None
    try:
        return sync()
    except Exception as e:
        msg = f"Spreadsheet update failed: {e}"
        db.set_setting("sheet_last", {"at": datetime.datetime.now().isoformat(timespec="seconds"), "msg": msg})
        return msg
