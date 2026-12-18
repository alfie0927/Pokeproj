"""Scanner pages of cards (a page of fronts, then a page of the same cards' backs, usually 9 to a page) -> one
front and one back photo per card, following the card-scan-cropper rules (.claude/card-scan-cropper/SKILL.md):
each card cut tight to its own edges, straightened, outside its rounded corners black, turned 180 degrees
(scans come in upside down), a black border round it, and each back matched to the front in the same grid
position. Pages pair up in scan order (1+2, 3+4...); in each pair the page whose cards all look alike is the backs.
Photos of single cards are left alone."""
import io
import re
import threading

import cv2
import numpy as np

from . import card_fit, scan_edge as edge

_lock = threading.Lock()   # scan_edge keeps the batch's card size in module globals


def pages(name, data):
    """[(label, BGR image)] for an uploaded file: every page of a PDF, or the image itself."""
    if name.lower().endswith(".pdf"):
        import pypdfium2 as pdfium
        doc, out = pdfium.PdfDocument(data), []
        for i, pg in enumerate(doc, 1):
            scale = 300 / 72
            imgs = [o for o in pg.get_objects() if o.type == pdfium.raw.FPDF_PAGEOBJ_IMAGE]
            if len(imgs) == 1:   # one scanned image per page: render at its own resolution
                scale = max(scale, imgs[0].get_px_size()[0] / pg.get_width())
            rgb = np.asarray(pg.render(scale=scale).to_pil().convert("RGB"))
            out.append((f"{name} p{i}", cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)))
        return out
    from PIL import Image, ImageOps
    rgb = np.asarray(ImageOps.exif_transpose(Image.open(io.BytesIO(data))).convert("RGB"))
    return [(name, cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR))]


def card_count(img):
    """How many separate card-shaped things lie on a plain dark background (a scanner page has several; a photo
    of one card has one or none)."""
    small = cv2.resize(img, None, fx=800 / max(img.shape[:2]), fy=800 / max(img.shape[:2]), interpolation=cv2.INTER_AREA)
    mk = edge.card_mask(small, edge.bg_colour(small)).astype(np.uint8)
    mk = cv2.morphologyEx(mk, cv2.MORPH_OPEN, np.ones((5, 5), np.uint8))
    n, _, st, _ = cv2.connectedComponentsWithStats(mk, connectivity=8)
    area = small.shape[0] * small.shape[1]
    return sum(1 for i in range(1, n) if 0.015 * area < st[i, cv2.CC_STAT_AREA] < 0.3 * area
               and 0.6 < min(st[i, 2], st[i, 3]) / max(st[i, 2], st[i, 3]) < 0.8)


def is_sheet(img):
    return card_count(img) >= 2


def _maybe_sheet(data):
    """Cheap first look: a scanner page is big (A4 at 300 dpi is 2480 px across) and holds several cards. Photos of
    one card are mostly smaller and are passed over without decoding (a few hundred photos stay quick)."""
    from PIL import Image
    im = Image.open(io.BytesIO(data))
    if min(im.size) < 2300:
        return False
    im.draft("RGB", (1200, 1200))   # JPEG: decode small
    rgb = np.asarray(im.convert("RGB"))
    return is_sheet(cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR))


def _sig(im):
    h, w = im.shape[:2]
    c = im[int(h * .08):int(h * .92), int(w * .08):int(w * .92)]
    g = cv2.cvtColor(cv2.resize(c, (48, 66), interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2GRAY).astype(float)
    g -= g.mean()
    return g / (np.linalg.norm(g) + 1e-6)


def sameness(cards):
    """Median likeness of the cards on a page: card backs all look alike, fronts don't."""
    s = [_sig(c) for c in cards]
    if len(s) < 2:
        return 0.0
    return float(np.median([float((s[i] * s[j]).sum()) for i in range(len(s)) for j in range(i + 1, len(s))]))


def _size(page):
    return card_fit.card_size(page, edge.bg_colour(page))   # per scan: the scanner's stretch varies scan to scan


def _crop_page(page, size):
    """([card images], [what looks wrong with each cut, '' when fine])."""
    W, H = size
    return card_fit.crop_page(page, W, H, W / 63.0, refine=False)


def _natural(label):
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", label)]


def crop_sheets(sheets):
    """sheets: [(label, BGR page)] in scan order. Returns ([(label, front PNG bytes, back PNG bytes)], notes)."""
    if not sheets:
        return [], []
    if any(re.search(r"\d{3,}", lab) for lab, _ in sheets):   # scanner numbering (IMG_..._0001): that's the order
        sheets = sorted(sheets, key=lambda s: _natural(s[0]))
    out, notes, cuts = [], [], []
    if len(sheets) % 2:
        notes.append(f"{sheets[-1][0]}: no partner page (fronts and backs come as two pages), left out")
    png = lambda im: cv2.imencode(".png", im)[1].tobytes()
    with _lock:   # scan_edge keeps the card size it measures in module globals
        for i in range(0, len(sheets) - 1, 2):
            (la, pa), (lb, pb) = sheets[i], sheets[i + 1]
            # fronts and backs are the same cards: one size for both, the larger measure (a black border on a dark
            # backing sheet reads as background, measuring that page's cards short; the backs' blue border doesn't)
            sa, sb = _size(pa), _size(pb)
            W = max(sa[0], sb[0])
            size = (W, max(card_fit.page_height(p, W, max(sa[1], sb[1])) for p in (pa, pb)))
            (ca, wa), (cb, wb) = _crop_page(pa, size), _crop_page(pb, size)
            if sameness(ca) > sameness(cb):          # the backs page came first
                ca, cb, la, lb, wa, wb = cb, ca, lb, la, wb, wa
            if len(ca) != len(cb):
                notes.append(f"{la} + {lb}: found {len(ca)} fronts but {len(cb)} backs, so these pages were left "
                             "out. Check nothing on that page is covered or off the glass, or add those cards as "
                             "single photos")
                continue
            for k, (f, b) in enumerate(zip(ca, cb), 1):
                out.append((f"{la} card {k}", png(f), png(b)))
                cuts += [f, b]
                for side, why in (("front", wa[k - 1]), ("back", wb[k - 1])):
                    if why:   # the cut didn't sit on its card: always said, and on the draft too (CROP_FLAGS)
                        _flag(out[-1][1], f"{side}: {why}")
                        notes.append(f"{la} card {k}: the {side} cut-out looks off ({why}). Check it, or add that "
                                     "card as single photos")
    notes += check_cuts(out, cuts)
    return out, notes


CROP_FLAGS = {}   # md5 of a front PNG -> what Claude saw wrong with that card's cut; read by listing.import_pairs


def _flag(front_png, msg):
    import hashlib
    key = hashlib.md5(front_png).hexdigest()
    CROP_FLAGS[key] = (CROP_FLAGS.get(key, "") + "; " if key in CROP_FLAGS else "") + msg


def check_cuts(out, cuts):
    """Claude (Sonnet, only with a key and under the spend cap) looks over every cut front and back. A bad one gets a
    note here and a warning on its draft. Any API error: no check, one note, never blocks the upload."""
    from . import vision
    import hashlib
    if not cuts or not vision.claude_ok():
        return []
    try:
        bad = vision.check_crops(cuts)
    except Exception as e:
        return [f"Couldn't double-check the cut-outs ({type(e).__name__}); look over them before posting"]
    notes = []
    for i, problem in sorted(bad.items()):
        label, front = out[i // 2][0], out[i // 2][1]
        msg = f"{'front' if i % 2 == 0 else 'back'}: {problem}"
        _flag(front, msg)
        notes.append(f"{label}: the cut-out looks wrong ({msg}). Check it, or add that card as single photos")
    return notes


def split_uploads(named):
    """named: [(name, bytes)] as uploaded. Returns (scan_cards, singles, notes): scan_cards [(label, front PNG,
    back PNG)] cut from scanner pages, singles = indexes of the uploads that are ordinary card photos."""
    sheets, singles = [], []
    for i, (name, data) in enumerate(named):
        try:
            if name.lower().endswith(".pdf") or _maybe_sheet(data):
                pgs = pages(name, data)
                if name.lower().endswith(".pdf") or is_sheet(pgs[0][1]):
                    sheets += pgs
                    continue
        except Exception:
            pass
        singles.append(i)
    cards, notes = crop_sheets(sheets)
    return cards, singles, notes
