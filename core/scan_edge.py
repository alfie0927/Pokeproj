"""From the card-scan-cropper skill (.claude/card-scan-cropper/scripts/edge.py), unchanged apart from this line.
Re-crop cards from full-res scans by measuring each card's edges against the plain
scanner background, using the known card size (63 x 88 mm) to settle any side that
touches a neighbour or that blends into the background."""
import cv2, numpy as np

# Card size as the mask measures it, border, trim and corner radius. Defaults are for
# 600 dpi scans; configure()/calibrate() set them for each batch of pages.
W, H = 1491, 2085
TRIM = 2                   # the texture window reaches ~2 px past the card edge
M = 82                     # black border
R_CORNER = int(round(2.8 * W / 63.0))
PAD = 170                  # search window beyond the rough box
MINW, MINH = 900, 1300     # minimum run lengths when finding card columns / rows


def configure(ppm, w=None, h=None):
    """ppm = pixels per mm. w/h = measured card size in px (else 63.1 x 88.3 mm)."""
    global W, H, TRIM, M, R_CORNER, PAD, MINW, MINH
    W = int(round(w)) if w else int(round(63.1 * ppm))
    H = int(round(h)) if h else int(round(88.3 * ppm))
    TRIM = max(1, int(round(0.085 * ppm)))
    M = int(round(3.47 * ppm))
    R_CORNER = int(round(2.8 * ppm))
    PAD = int(round(7.2 * ppm))
    MINW, MINH = int(38 * ppm), int(55 * ppm)


def raw_sizes(mk):
    """measured (width, height) of every card on a page, no repairs"""
    out = []
    for box in page_boxes(mk):
        x0, x1, y0, y1 = box
        X0, Y0 = max(0, x0 - PAD), max(0, y0 - PAD)
        sub = mk[Y0:y1 + PAD, X0:x1 + PAD]; h, w = sub.shape
        L, _ = ransac_line(side_points(sub, 'L')); R, _ = ransac_line(side_points(sub, 'R'))
        T, _ = ransac_line(side_points(sub, 'T')); B, _ = ransac_line(side_points(sub, 'B'))
        out.append((None if not (L and R) else R[0] + R[1] * h / 2 - L[0] - L[1] * h / 2,
                    None if not (T and B) else B[0] + B[1] * w / 2 - T[0] - T[1] * w / 2))
    return out


def calibrate(masks, page_width_px):
    """Set the card size from the cards themselves (median of clean measurements)."""
    configure(page_width_px / 214.0)
    ws, hs = [], []
    for mk in masks:
        for w, h in raw_sizes(mk):
            if w and abs(w - W) < 0.08 * W: ws.append(w)
            if h and abs(h - H) < 0.08 * H: hs.append(h)
    ppm = page_width_px / 214.0
    if len(ws) >= 3 and len(hs) >= 3:
        mw, mh = float(np.median(ws)), float(np.median(hs))
        configure(mw / 63.1, mw, mh)
    return W, H


def bg_colour(page):
    hsv = cv2.cvtColor(page, cv2.COLOR_BGR2HSV)
    g = cv2.cvtColor(page, cv2.COLOR_BGR2GRAY)
    sel = (hsv[..., 1] < 60) & (g > 30) & (g < 75)
    return np.median(page[sel].reshape(-1, 3), axis=0)


def card_mask(page, bg, std_thr=7.0, diff_thr=40):
    """card = textured (printed) OR strongly different from the background colour.
    Scanner shadows and the background itself are smooth, so they drop out."""
    g = cv2.cvtColor(page, cv2.COLOR_BGR2GRAY).astype(np.float32)
    k = (5, 5)
    m = cv2.blur(g, k); sd = np.sqrt(np.maximum(cv2.blur(g * g, k) - m * m, 0))
    d = np.abs(page.astype(np.int16) - bg.astype(np.int16)).max(axis=2).astype(np.uint8)
    d = cv2.blur(d, (5, 5))
    mk = ((sd > std_thr) | (d > diff_thr)).astype(np.uint8)
    mk = cv2.morphologyEx(mk, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
    return mk > 0


def bands(prof, n_expected, size, minlen):
    """runs where profile is high (card present)"""
    on = prof > 0.25
    runs = []; s = None
    for i, v in enumerate(on):
        if v and s is None: s = i
        if not v and s is not None:
            if i - s > minlen: runs.append((s, i))
            s = None
    if s is not None and len(on) - s > minlen: runs.append((s, len(on)))
    return runs


def ransac_line(pts, iters=300, tol=3.0, rng=np.random.default_rng(0)):
    """pts: array of (t, x) - x as a function of t. returns (a, b) for x = a + b*t, inlier frac"""
    if len(pts) < 20: return None, 0
    best = None; bi = 0
    for _ in range(iters):
        i, j = rng.choice(len(pts), 2, replace=False)
        if pts[i, 0] == pts[j, 0]: continue
        b = (pts[j, 1] - pts[i, 1]) / (pts[j, 0] - pts[i, 0])
        if abs(b) > 0.03: continue
        a = pts[i, 1] - b * pts[i, 0]
        inl = np.abs(pts[:, 1] - (a + b * pts[:, 0])) < tol
        if inl.sum() > bi: bi = inl.sum(); best = inl
    if best is None: return None, 0
    p = pts[best]
    b, a = np.polyfit(p[:, 0], p[:, 1], 1)
    return (a, b), bi / len(pts)


def first_edge(line, run=10, gap=6):
    """index of the first card run that doesn't start at the window border; if the line
    starts inside something (a neighbour), skip past it and the gap after it."""
    v = line.astype(np.int32)
    n = len(v)
    c = np.convolve(v, np.ones(run, np.int32), 'valid')
    i = 0
    if v[:8].any():                      # starts on a neighbour: skip it
        # find a gap of `gap` consecutive background px
        g = np.convolve(1 - v, np.ones(gap, np.int32), 'valid')
        k = np.argmax(g >= gap)
        if g[k] < gap: return None
        i = k + gap
    k = np.argmax(c[i:] >= run) if i < len(c) else 0
    if i >= len(c) or c[i + k] < run: return None
    return i + k


def side_points(mk, side, run=10):
    h, w = mk.shape
    pts = []
    if side in 'LR':
        for t in range(int(h * 0.2), int(h * 0.8), 4):
            row = mk[t] if side == 'L' else mk[t][::-1]
            e = first_edge(row, run)
            if e is not None: pts.append((t, e if side == 'L' else w - 1 - e))
    else:
        for t in range(int(w * 0.2), int(w * 0.8), 4):
            col = mk[:, t] if side == 'T' else mk[:, t][::-1]
            e = first_edge(col, run)
            if e is not None: pts.append((t, e if side == 'T' else h - 1 - e))
    return np.array(pts, float)


def measure(page, mk, box, pad=None):
    """box: rough (x0,x1,y0,y1). Returns 4 lines in page coords and notes."""
    pad = PAD if pad is None else pad
    x0, x1, y0, y1 = box
    Hp, Wp = mk.shape
    X0, Y0 = max(0, x0 - pad), max(0, y0 - pad)
    X1, Y1 = min(Wp, x1 + pad), min(Hp, y1 + pad)
    sub = mk[Y0:Y1, X0:X1]
    h, w = sub.shape
    lines = {}; q = {}
    for sd in 'LRTB':
        pts = side_points(sub, sd)
        if len(pts):
            # drop hits at the window border (a neighbour card filling that side)
            lim = w if sd in 'LR' else h
            pts = pts[(pts[:, 1] > 2) & (pts[:, 1] < lim - 3)]
        ln, fr = ransac_line(pts) if len(pts) else (None, 0)
        lines[sd] = ln; q[sd] = fr * (len(pts) / max(1, (0.6 * (h if sd in 'LR' else w)) / 4))
    # check sizes; repair a bad side from its opposite using the known size
    def at(ln, t): return ln[0] + ln[1] * t
    notes = []
    for a, b, size, mid in (('L', 'R', W, h / 2), ('T', 'B', H, w / 2)):
        la, lb = lines[a], lines[b]
        ok = la is not None and lb is not None and abs((at(lb, mid) - at(la, mid)) - size) < max(6, 0.008 * size)
        if not ok:
            if la is None and lb is None:
                notes.append(f'{a}{b}: no edges'); continue
            # trust the better side
            if lb is None or (la is not None and q[a] >= q[b]):
                lines[b] = (la[0] + size, la[1]); notes.append(f'{b} from {a}')
            else:
                lines[a] = (lb[0] - size, lb[1]); notes.append(f'{a} from {b}')
    # back to page coords: L/R are x = a + b*y(sub) ; T/B are y = a + b*x(sub)
    out = {}
    for sd in 'LR':
        a, b = lines[sd]; out[sd] = (a + X0 - b * Y0, b)        # x = a' + b*Y
    for sd in 'TB':
        a, b = lines[sd]; out[sd] = (a + Y0 - b * X0, b)        # y = a' + b*X
    return out, notes, q


def corners(ln):
    def isect(v, hz):
        # x = a1 + b1*y ; y = a2 + b2*x
        a1, b1 = v; a2, b2 = hz
        y = (a2 + b2 * a1) / (1 - b2 * b1); x = a1 + b1 * y
        return x, y
    return [isect(ln['L'], ln['T']), isect(ln['R'], ln['T']), isect(ln['R'], ln['B']), isect(ln['L'], ln['B'])]


def cut(page, ln, rotate=True):
    ln = {'L': (ln['L'][0] + TRIM, ln['L'][1]), 'R': (ln['R'][0] - TRIM, ln['R'][1]),
          'T': (ln['T'][0] + TRIM, ln['T'][1]), 'B': (ln['B'][0] - TRIM, ln['B'][1])}
    tl, tr, br, bl = corners(ln)
    w = int(round((np.hypot(*np.subtract(tr, tl)) + np.hypot(*np.subtract(br, bl))) / 2))
    h = int(round((np.hypot(*np.subtract(bl, tl)) + np.hypot(*np.subtract(br, tr))) / 2))
    src = np.float32([tl, tr, br, bl]); dst = np.float32([[0, 0], [w - 1, 0], [w - 1, h - 1], [0, h - 1]])
    card = cv2.warpPerspective(page, cv2.getPerspectiveTransform(src, dst), (w, h),
                               flags=cv2.INTER_CUBIC, borderValue=(0, 0, 0))
    r = R_CORNER
    mk = np.zeros((h, w), np.uint8)
    cv2.rectangle(mk, (r, 0), (w - 1 - r, h - 1), 255, -1); cv2.rectangle(mk, (0, r), (w - 1, h - 1 - r), 255, -1)
    for cx, cy in [(r, r), (w - 1 - r, r), (r, h - 1 - r), (w - 1 - r, h - 1 - r)]:
        cv2.circle(mk, (cx, cy), r, 255, -1, lineType=cv2.LINE_AA)
    card[mk == 0] = 0
    if rotate: card = cv2.rotate(card, cv2.ROTATE_180)
    return cv2.copyMakeBorder(card, M, M, M, M, cv2.BORDER_CONSTANT, value=(0, 0, 0))


def grid_boxes(mk):
    """rough boxes for every card on the page from column/row occupancy"""
    Hp, Wp = mk.shape
    cols = mk.mean(0); rows = mk.mean(1)
    cb = bands(cols, 3, W, MINW); rb = bands(rows, 3, H, MINH)
    return cb, rb


def split(runs, size, gapv=25):
    out = []
    for a, b in runs:
        n = max(1, int(round((b - a + gapv) / (size + gapv))))
        step = (b - a) / n
        out += [(int(a + i * step), int(a + (i + 1) * step)) for i in range(n)]
    return out


def page_boxes(mk):
    cb, rb = grid_boxes(mk)
    cb = split(cb, W); rb = split(rb, H)
    boxes = []
    for (y0, y1) in rb:
        for (x0, x1) in cb:
            if mk[y0:y1, x0:x1].mean() > 0.5:
                boxes.append((x0, x1, y0, y1))
    return boxes
