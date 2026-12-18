"""Find and cut every card on a scanner page by fitting a card-sized rectangle to it.

Only the places where the plain scanner background meets a card count as edges, and each side must face the right
way (the left side of a card has background on its left and card on its right), so lines inside the artwork, the
scanner lid's light strip and tape can't pull a box off. The four sides are fitted together at the card's real size,
so a side that touches a neighbour is held in place by the other three. Tilt up to 6 degrees is straightened."""
from concurrent.futures import ThreadPoolExecutor

import cv2
import numpy as np

from . import scan_edge as edge

FAR = 10.0   # distances are capped: a side with no edge near it scores this


def side_pts(w, h, n, inset=0.1):
    t = np.linspace(-0.5 + inset, 0.5 - inset, n)   # rounded corners left out
    return {"L": np.c_[np.full(n, -w / 2), t * h], "R": np.c_[np.full(n, w / 2), t * h],
            "T": np.c_[t * w, np.full(n, -h / 2)], "B": np.c_[t * w, np.full(n, h / 2)]}


def rot(p, th):
    c, s = np.cos(th), np.sin(th)
    return np.c_[p[:, 0] * c - p[:, 1] * s, p[:, 0] * s + p[:, 1] * c]


def edge_maps(img, bg, f=1):
    """Per side, the distance (px, capped at FAR) to the nearest background/card edge facing that way."""
    g = min(f, 4)   # background found at 1/4 size at most: the dark gap between two cards close together is
    if g > 1:       # only 15-30 px, and at 1/12 size it blurs away, so neighbours look like one wide card
        img = cv2.resize(img, None, fx=1 / g, fy=1 / g, interpolation=cv2.INTER_AREA)
    card = edge.card_mask(img, bg).astype(np.uint8)
    bgm = cv2.morphologyEx(1 - card, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))   # dark specks in a card aren't background
    if f > g:       # then shrunk keeping any background in a block, so a gap stays a gap
        h, w = bgm.shape
        bgm = (cv2.resize(bgm.astype(np.float32), (int(round(w * g / f)), int(round(h * g / f))),
                          interpolation=cv2.INTER_AREA) > 0).astype(np.uint8)
    card = 1 - bgm
    k = 2 if f == 1 else 1
    sh = lambda m, dx, dy: np.roll(np.roll(m, -dy, 0), -dx, 1)   # out[y, x] = m[y + dy, x + dx]
    edges = {"L": sh(bgm, -k, 0) & sh(card, k, 0), "R": sh(card, -k, 0) & sh(bgm, k, 0),
             "T": sh(bgm, 0, -k) & sh(card, 0, k), "B": sh(card, 0, -k) & sh(bgm, 0, k)}
    return {sd: np.minimum(cv2.distanceTransform((1 - e).astype(np.uint8), cv2.DIST_L2, 3), FAR).astype(np.float32)
            for sd, e in edges.items()}


def chamfer(dts, cx, cy, th, w, h, offs, n=48):
    """(K,) for each centre offset: summed over the sides, the mean distance from the side to an edge facing the right
    way, over its best 70% (a stretch touching a neighbour doesn't count against it). Lower is better."""
    tot = 0
    for sd, p in side_pts(w, h, n).items():
        if sd not in dts:
            continue
        dt = dts[sd]
        hh, ww = dt.shape
        q = rot(p, th) + (cx, cy)
        X = np.rint(q[None, :, 0] + offs[:, None, 0]).astype(int)
        Y = np.rint(q[None, :, 1] + offs[:, None, 1]).astype(int)
        off = (X < 0) | (X >= ww) | (Y < 0) | (Y >= hh)
        v = np.where(off, FAR, dt[np.clip(Y, 0, hh - 1), np.clip(X, 0, ww - 1)])
        tot = tot + np.sort(v, axis=1)[:, : int(n * 0.7)].mean(1)
    return tot


def _side_kernel(w, h, th, sd):
    m = int(np.ceil(np.hypot(w, h) / 2)) + 2
    k = np.zeros((2 * m + 1, 2 * m + 1), np.float32)
    q = np.rint(rot(side_pts(w, h, int(max(w, h)))[sd], th) + m).astype(int)
    k[q[:, 1], q[:, 0]] = 1
    return k / k.sum()


def find_cards(page, W, H, bg, f=12, maxdeg=4.5, step=1.5, thr=32.0):
    """Every card on the page, as [(cx, cy, degrees, score)] at full resolution. A card-sized outline is slid over the
    page at each tilt; a card is where it lies along background/card edges."""
    pad = int(np.hypot(W, H) / f / 2) + 4   # off the page counts as no edge
    dts = {sd: cv2.copyMakeBorder(v, pad, pad, pad, pad, cv2.BORDER_CONSTANT, value=FAR)
           for sd, v in edge_maps(page, bg, f).items()}
    best = ang = None
    for d in np.arange(-maxdeg, maxdeg + 1e-9, step):
        s = sum(cv2.filter2D(dts[sd], -1, _side_kernel(W / f, H / f, np.deg2rad(d), sd)) for sd in "LRTB")
        s = s[pad:-pad, pad:-pad]
        if best is None:
            best, ang = s, np.full(s.shape, d, np.float32)
        else:
            m = s < best
            best[m], ang[m] = s[m], d
    hh, ww = best.shape
    ry, rx = int(H / f / 2) - 2, int(W / f / 2) - 2   # a whole card must lie on the page
    best[:ry], best[hh - ry:], best[:, :rx], best[:, ww - rx:] = 99, 99, 99, 99
    cands = []   # every good place, a third of a card apart (touching cards are a whole card apart)
    sy, sx = int(H / f * 0.3), int(W / f * 0.3)
    while True:
        y, x = np.unravel_index(np.argmin(best), best.shape)
        if best[y, x] > thr:
            break
        cands.append((float(x * f), float(y * f), float(ang[y, x]), float(best[y, x])))
        best[max(0, y - sy):y + sy + 1, max(0, x - sx):x + sx + 1] = 99
    cands = [(*c, v) for c, v in zip(cands, filled(page, cands, W, H, bg)) if v >= 0.3]   # not empty background
    return [c[:4] for c in select(cands, W, H)]


def select(cands, W, H):
    """Pure. cands: (cx, cy, degrees, score, share of the box that is card). Cards that don't overlap, best score
    first; then a box that alone blocks two boxes which fit side by side and hold about a card more between them
    (it straddles two touching cards, half of each) is swapped for those two, until nothing changes. Two boxes each
    half on one lone card hold no more card than it, so they never replace it."""
    clash = lambda a, b: abs(a[0] - b[0]) < 0.8 * W and abs(a[1] - b[1]) < 0.8 * H
    cands = sorted(cands, key=lambda c: c[3])
    out = []
    for c in cands:
        if not any(clash(c, o) for o in out):
            out.append(c)
    changed = True
    while changed:
        changed = False
        for c in out:
            free = [u for u in cands if u not in out and [o for o in out if clash(u, o)] == [c]]
            pair = next(((a, b) for i, a in enumerate(free) for b in free[i + 1:]
                         if not clash(a, b) and a[4] + b[4] - c[4] >= 0.5), None)
            if pair:
                out = [o for o in out if o is not c] + list(pair)
                changed = True
                break
    return out


def _grid(r, step=1.0):
    v = np.arange(-r, r + 1e-9, step)
    return np.array([(a, b) for a in v for b in v], np.float32)


def _best_height(page, c, th, W, H, bg, f=4):
    """The card's height on this scan within 3% of H (the scanner's stretch along its travel varies a little)."""
    m = max(W, H) * 0.53 + 40
    x0, y0 = int(max(0, c[0] - m)), int(max(0, c[1] - m))
    dts = edge_maps(page[y0:int(c[1] + m), x0:int(c[0] + m)], bg, f)
    cc, offs = (c - (x0, y0)) / f, _grid(32 / f)
    best = min(((float(chamfer(dts, cc[0], cc[1], th + np.deg2rad(d), W / f, h / f, offs).min()), h)
                for h in H * np.arange(0.97, 1.0301, 0.005) for d in (-1, 0, 1)))
    return best[1]


def fit(page, cx, cy, W, H, bg, deg=0.0):
    """Refine one card: centre and tilt, coarse to fine. Returns (corners TL, TR, BR, BL in page px, score)."""
    th, c = np.deg2rad(deg), np.array([cx, cy], float)
    for f, r, dr, dstep in ((4, 32, 1.5, 0.25), (2, 6, 0.3, 0.1), (1, 2, 0.1, 0.05)):
        m = max(W, H) / 2 + r + 24
        x0, y0 = int(max(0, c[0] - m)), int(max(0, c[1] - m))
        x1, y1 = int(min(page.shape[1], c[0] + m)), int(min(page.shape[0], c[1] + m))
        dts = edge_maps(page[y0:y1, x0:x1], bg, f)
        offs = _grid(r / f)
        cc = (c - (x0, y0)) / f
        res = []
        for d in np.arange(-dr, dr + 1e-9, dstep):
            s = chamfer(dts, cc[0], cc[1], th + np.deg2rad(d), W / f, H / f, offs)
            k = int(np.argmin(s))
            res.append((float(s[k]), th + np.deg2rad(d), offs[k]))
        score, th, o = min(res, key=lambda z: z[0])
        c = c + o * f
    cc = c - (x0, y0)   # how close each side lies to an edge (px; FAR = none seen, e.g. touching a neighbour)
    sides = {sd: float(chamfer({sd: dts[sd]}, cc[0], cc[1], th, W, H, np.zeros((1, 2), np.float32))[0]) for sd in "LRTB"}
    move = _snap(page[y0:y1, x0:x1], cc, th, W, H, [sd for sd in "LRTB" if sides[sd] > 2])
    loc = np.array([(-W / 2 - move["L"], -H / 2 - move["T"]), (W / 2 + move["R"], -H / 2 - move["T"]),
                    (W / 2 + move["R"], H / 2 + move["B"]), (-W / 2 - move["L"], H / 2 + move["B"])])
    seen = {sd: sides[sd] <= 2 or sd in move["snapped"] for sd in "LRTB"}
    return rot(loc, th) + c, seen


NORMAL = {"L": (-1, 0), "R": (1, 0), "T": (0, -1), "B": (0, 1)}


def _snap(img, cc, th, W, H, todo, reach=12, n=96):
    """Sides with no background beside them (touching a neighbour): moved, within `reach` px, onto the sharpest
    straight colour change along them, which is where this card's edge meets the next card. {side: px outward}."""
    out = {"L": 0, "R": 0, "T": 0, "B": 0, "snapped": set()}
    if not todo:
        return out
    lab = cv2.GaussianBlur(cv2.cvtColor(img, cv2.COLOR_BGR2LAB).astype(np.float32), (3, 3), 0)
    g = {"x": np.zeros(lab.shape[:2], np.float32), "y": np.zeros(lab.shape[:2], np.float32)}
    g["x"][:, 2:-2] = np.abs(lab[:, 4:] - lab[:, :-4]).sum(2)
    g["y"][2:-2] = np.abs(lab[4:] - lab[:-4]).sum(2)
    pts = side_pts(W, H, n)
    for sd in todo:
        q = rot(pts[sd], th) + cc
        nv = rot(np.array([NORMAL[sd]], float), th)[0]
        gm = g["x" if sd in "LR" else "y"]
        ds = np.arange(-reach, reach + 1)
        v = []
        for d in ds:
            X = np.clip(np.rint(q[:, 0] + d * nv[0]).astype(int), 0, gm.shape[1] - 1)
            Y = np.clip(np.rint(q[:, 1] + d * nv[1]).astype(int), 0, gm.shape[0] - 1)
            v.append(np.median(gm[Y, X]))
        v = np.array(v)
        k = int(np.argmax(v))
        if v[k] > 20 and v[k] > 2 * np.median(v):   # a clear, straight edge
            out[sd] = int(ds[k])
            out["snapped"].add(sd)
    return out


def cut(page, corners, ppm, trim=2, rotate=True):
    """The card straightened to its real 63 x 88 shape (scanners stretch one way a little), outside its rounded corners
    black, turned 180 degrees (scans come in upside down), with a black border."""
    tl, tr, br, bl = (np.asarray(p, float) for p in corners)
    ux, uy = (tr - tl) / np.linalg.norm(tr - tl), (bl - tl) / np.linalg.norm(bl - tl)
    w = int(round((np.linalg.norm(tr - tl) + np.linalg.norm(br - bl)) / 2)) - 2 * trim
    h = int(round(w * 88 / 63))
    src = np.float32([tl + trim * (ux + uy), tr + trim * (-ux + uy), br - trim * (ux + uy), bl + trim * (ux - uy)])
    dst = np.float32([[0, 0], [w - 1, 0], [w - 1, h - 1], [0, h - 1]])
    card = cv2.warpPerspective(page, cv2.getPerspectiveTransform(src, dst), (w, h), flags=cv2.INTER_CUBIC)
    r = int(round(2.8 * ppm))
    mk = np.zeros((h, w), np.uint8)
    cv2.rectangle(mk, (r, 0), (w - 1 - r, h - 1), 255, -1)
    cv2.rectangle(mk, (0, r), (w - 1, h - 1 - r), 255, -1)
    for x, y in ((r, r), (w - 1 - r, r), (r, h - 1 - r), (w - 1 - r, h - 1 - r)):
        cv2.circle(mk, (x, y), r, 255, -1, lineType=cv2.LINE_AA)
    card[mk == 0] = 0
    if rotate:
        card = cv2.rotate(card, cv2.ROTATE_180)
    b = int(round(3.47 * ppm))
    return cv2.copyMakeBorder(card, b, b, b, b, cv2.BORDER_CONSTANT, value=(0, 0, 0))


def grid_order(found, H):
    """Cards in reading order on the page as scanned (rows top to bottom, then left to right)."""
    rows = []
    for c in sorted(found, key=lambda c: c[1]):
        if rows and c[1] - rows[-1][-1][1] < H / 2:
            rows[-1].append(c)
        else:
            rows.append([c])
    return [c for row in rows for c in sorted(row, key=lambda c: c[0])]


def card_size(page, bg):
    """(W, H) of a card on this page in px: measured from the cards, else 63 x 88 mm at the page's resolution."""
    small = cv2.resize(page, None, fx=0.5, fy=0.5, interpolation=cv2.INTER_AREA)   # half size: plenty, 4x quicker
    W, H = edge.calibrate([edge.card_mask(small, bg)], small.shape[1])
    return 2 * W, 2 * H


def filled(page, found, W, H, bg, f=4):
    """Pure. Share of each found box's inner 80 % that is card (printed texture or not background colour). Empty
    background framed by tape or the lid's edge scores 0-0.08; real cards 0.62+ (14 real scan pages)."""
    small = cv2.resize(page, None, fx=1 / f, fy=1 / f, interpolation=cv2.INTER_AREA)
    mk = edge.card_mask(small, bg)
    out = []
    for cx, cy, deg, *_ in found:
        box = cv2.boxPoints(((cx / f, cy / f), (W * 0.8 / f, H * 0.8 / f), deg)).astype(np.int32)
        m = np.zeros(mk.shape, np.uint8)
        cv2.fillPoly(m, [box], 1)
        out.append(float(mk[m > 0].mean()) if m.any() else 0.0)
    return out


def _rect_sums(ii, x0, y0, x1, y1):
    """Card pixels in axis-aligned boxes (arrays of edges, clipped to the page) from an integral image, and areas."""
    h, w = ii.shape[0] - 1, ii.shape[1] - 1
    x0, x1 = np.clip(np.rint(x0), 0, w).astype(int), np.clip(np.rint(x1), 0, w).astype(int)
    y0, y1 = np.clip(np.rint(y0), 0, h).astype(int), np.clip(np.rint(y1), 0, h).astype(int)
    return ii[y1, x1] - ii[y0, x1] - ii[y1, x0] + ii[y0, x0], np.maximum((x1 - x0) * (y1 - y0), 1)


def box_fit(ii, cx, cy, w, h, ring):
    """How well a w x h box at (cx, cy) sits on one card in a card mask (integral image ii, same scale): the share of
    the box that is card, less the share of a `ring` px band just outside it that is card. A box on its card scores
    near 1 (card inside, background or a gap outside); one half on the backing sheet, or cutting into the card,
    scores far lower."""
    s_in, a_in = _rect_sums(ii, cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2)
    s_out, a_out = _rect_sums(ii, cx - w / 2 - ring, cy - h / 2 - ring, cx + w / 2 + ring, cy + h / 2 + ring)
    return s_in / a_in - (s_out - s_in) / np.maximum(a_out - a_in, 1)


def _best_box(ii, cx, cy, w, h, reach=0.25):
    """Pure. Within `reach` of the card's size around (cx, cy), at the mask's scale: (best x, best y, its box_fit,
    box_fit at (cx, cy)). Ties stay put."""
    ring = max(3.0, 0.04 * w)
    dx, dy = np.arange(-reach * w, reach * w + 1), np.arange(-reach * h, reach * h + 1)
    X, Y = np.meshgrid(cx + dx, cy + dy)
    fit_ = box_fit(ii, X, Y, w, h, ring)
    k = np.unravel_index(int(np.argmax(fit_ - 1e-4 * np.hypot(X - cx, Y - cy))), fit_.shape)
    return float(X[k]), float(Y[k]), float(fit_[k]), float(box_fit(ii, np.array(cx), np.array(cy), w, h, ring))


def recentre(mk, c, W, H, f=4):
    """Pure. A found card (cx, cy, deg, ...) moved, within a quarter of the card's size, to where a card-sized box
    best sits on card in the mask `mk` (1/f scale): box_fit. find_cards places a card by its edges alone, so a
    strong edge that isn't the card's (the white strip at the top of a scan, the backing sheet's border) can drag
    the box a third of a card off a black-bordered card on a dark sheet (Mew V, 18 Dec); fit() only fine-tunes
    +-32 px."""
    ii = cv2.integral(mk.astype(np.uint8)).astype(np.int64)
    x, y, _, _ = _best_box(ii, c[0] / f, c[1] / f, W / f, H / f)
    return (x * f, y * f, *c[2:])


def bad_cut(ii, corners, f):
    """'' for a cut that sits on its card, else what's wrong: a card-sized box more than a twentieth of a card
    away sits clearly better on card in the mask (box_fit), so this cut is off its card. Checked on every cut,
    so a bad one is never passed silently."""
    c = np.asarray(corners, float) / f
    cx, cy = c.mean(0)
    w = (np.linalg.norm(c[1] - c[0]) + np.linalg.norm(c[2] - c[3])) / 2
    h = (np.linalg.norm(c[3] - c[0]) + np.linalg.norm(c[2] - c[1])) / 2
    x, y, best, here = _best_box(ii, cx, cy, w, h)
    if best - here < 0.1 or np.hypot((x - cx) / w, (y - cy) / h) < 0.05:
        return ""
    way = [d for d, v in (("right", (x - cx) / w), ("left", (cx - x) / w),   # page directions; the cut is turned
                          ("down", (y - cy) / h), ("up", (cy - y) / h)) if v > 0.03]   # 180 degrees afterwards
    return f"it sits about {max(abs(x - cx) / w, abs(y - cy) / h):.0%} of a card off the card ({' and '.join(way)} on the scan)"

def page_height(page, W, H, found=None, bg=None, ex=None):
    """The card height on this scan: H refined within 3% on up to 5 of its cards."""
    bg = edge.bg_colour(page) if bg is None else bg
    found = find_cards(page, W, H, bg) if found is None else found
    run = (ex.map if ex else map)
    return float(np.median(list(run(lambda c: _best_height(page, np.array(c[:2]), np.deg2rad(c[2]), W, H, bg),
                                    found[:5])) or [H]))


def crop_page(page, W, H, ppm, refine=True):
    """([card images] in grid order, [what looks wrong with each cut, '' when fine: bad_cut]). Any number of cards:
    a box that's mostly empty background is dropped before anything is measured from it. Each box is re-centred on
    the card mask (recentre) before fit() fine-tunes it."""
    bg = edge.bg_colour(page)
    small = cv2.resize(page, None, fx=0.25, fy=0.25, interpolation=cv2.INTER_AREA)
    mk = edge.card_mask(small, bg)
    found = [recentre(mk, c, W, H) for c in find_cards(page, W, H, bg)]
    with ThreadPoolExecutor(4) as ex:   # OpenCV lets the threads run side by side
        if refine:
            H = page_height(page, W, H, found, bg, ex)
        found = grid_order(found, H)
        fits = list(ex.map(lambda c: fit(page, c[0], c[1], W, H, bg, c[2]), found))
    ii = cv2.integral(mk.astype(np.uint8)).astype(np.int64)
    return [cut(page, corners, ppm) for corners, _ in fits], [bad_cut(ii, corners, 4) for corners, _ in fits]
