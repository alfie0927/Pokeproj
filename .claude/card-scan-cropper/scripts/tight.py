import cv2, numpy as np

def side_profile(im, valid, side, band=(0.15, 0.85), depth=0.14, angles=np.arange(-0.8, 0.81, 0.05)):
    """Mean |signed colour step| profile across one side, best over small tilts.
    Returns list of (pos_from_outside, strength, angle) peaks, outside->inside."""
    if side in ('top', 'bottom'):
        im = im.transpose(1, 0, 2); valid = valid.T
    if side in ('right', 'bottom'):
        im = im[:, ::-1]; valid = valid[:, ::-1]
    H, W = valid.shape
    cols = np.where(valid.any(axis=0))[0]; rows = np.where(valid.any(axis=1))[0]
    x0 = cols[0]; y0, y1 = rows[0], rows[-1]
    hh = y1 - y0
    ya, yb = int(y0 + band[0] * hh), int(y0 + band[1] * hh)
    D = int(depth * (cols[-1] - cols[0])) + 40
    strip = im[ya:yb, max(0, x0 - 20):x0 + D].astype(np.float32)
    vstrip = valid[ya:yb, max(0, x0 - 20):x0 + D]
    off = max(0, x0 - 20)
    d = 3
    g = strip[:, 2 * d:] - strip[:, :-2 * d]                      # signed step, per channel
    vg = vstrip[:, 2 * d:] & vstrip[:, :-2 * d]
    g[~vg] = 0
    yc = (yb - ya) / 2
    best = None
    for a in angles:
        sh = np.round(np.tan(np.radians(a)) * (np.arange(yb - ya) - yc)).astype(int)
        acc = np.zeros((g.shape[1] + 80, 3), np.float64); cnt = np.zeros(g.shape[1] + 80)
        for i in range(0, yb - ya, 2):
            s = sh[i] + 40
            acc[s:s + g.shape[1]] += g[i]; cnt[s:s + g.shape[1]] += vg[i]
        prof = np.linalg.norm(acc / np.maximum(cnt, 1)[:, None], axis=1)
        prof[cnt < 0.6 * (yb - ya) / 2] = 0
        pk = prof.max()
        if best is None or pk > best[0]:
            best = (pk, a, prof)
    # peaks of the best-angle profile... but evaluate each peak at its own best angle
    profs = []
    for a in angles:
        sh = np.round(np.tan(np.radians(a)) * (np.arange(yb - ya) - yc)).astype(int)
        acc = np.zeros((g.shape[1] + 80, 3)); cnt = np.zeros(g.shape[1] + 80)
        for i in range(0, yb - ya, 2):
            s = sh[i] + 40
            acc[s:s + g.shape[1]] += g[i]; cnt[s:s + g.shape[1]] += vg[i]
        prof = np.linalg.norm(acc / np.maximum(cnt, 1)[:, None], axis=1)
        prof[cnt < 0.6 * (yb - ya) / 2] = 0
        profs.append(prof)
    P = np.array(profs)                    # angles x pos
    pm = P.max(axis=0); am = angles[P.argmax(axis=0)]
    peaks = []
    for x in range(2, len(pm) - 2):
        if pm[x] >= pm[x - 1] and pm[x] > pm[x + 1] and pm[x] >= pm[x-2] and pm[x] > pm[x+2] and pm[x] > 3.0:
            # position in original (flipped) coords at row center: x - 40 + off + d
            peaks.append((x - 40 + off + d, float(pm[x]), float(am[x])))
    return peaks, (ya + yb) / 2, W, H

def fit_lines(im, ppm, minstr=4.0, tol=0.012, exp_wh=None):
    """Return dict side->(c,k) lines (left/right: x=c+k*y, top/bottom: y=c+k*x) or None per axis."""
    valid = im.max(axis=2) > 0
    H, W = valid.shape
    res, info = {}, {}
    ew, eh = exp_wh if exp_wh else (63.0 * ppm, 88.0 * ppm)
    for (a, b, exp, n) in (('left', 'right', ew, W), ('top', 'bottom', eh, H)):
        pa, rca, _, _ = side_profile(im, valid, a)
        pb, rcb, _, _ = side_profile(im, valid, b)
        pa = [p for p in pa if p[1] >= minstr]; pb = [p for p in pb if p[1] >= minstr]
        best = None
        for i, A in enumerate(pa):
            for j, B in enumerate(pb):
                size = n - A[0] - B[0]
                dev = abs(size - exp)
                if dev <= tol * exp:
                    # closest to the expected size wins; near-ties go to the outermost pair
                    key = (round(dev / 3), A[0] + B[0])
                    if best is None or key < best[0]:
                        best = (key, A, B, size)
        if best is None:
            res[a] = res[b] = None; info[a + b] = None; continue
        _, A, B, size = best
        info[a + b] = (size, A, B)
        for side, P, rc in ((a, A, rca), (b, B, rcb)):
            p, s_, ang = P
            t = np.tan(np.radians(ang))
            # in side coords: pos = p - t*(r - rc)  (r = row along the side)
            if side in ('left', 'top'):
                c, k = p + t * rc, -t
            else:
                c, k = (n - 1 - p) - t * rc, t
            res[side] = (c, k)
    return res, info

def _isect(v, h):
    # v: x = c1 + k1*y ; h: y = c2 + k2*x
    c1, k1 = v; c2, k2 = h
    y = (c2 + k2 * c1) / (1 - k2 * k1); x = c1 + k1 * y
    return x, y

def tighten(im, ppm, margin, radius_mm=2.8, safety=2, exp_wh=None):
    """Crop tight to the card's own edges; black outside its rounded outline; black margin.
    Returns (image, note) — image None if edges couldn't be found reliably."""
    lines, info = fit_lines(im, ppm, exp_wh=exp_wh)
    if any(lines[s] is None for s in ('left', 'right', 'top', 'bottom')):
        return None, info
    L, R, T, B = lines['left'], lines['right'], lines['top'], lines['bottom']
    # push every edge out by `safety` px so nothing of the card is lost
    L = (L[0] - safety, L[1]); R = (R[0] + safety, R[1])
    T = (T[0] - safety, T[1]); B = (B[0] + safety, B[1])
    tl = _isect(L, T); tr = _isect(R, T); bl = _isect(L, B); br = _isect(R, B)
    src = np.float32([tl, tr, br, bl])
    w = int(round((np.hypot(*np.subtract(tr, tl)) + np.hypot(*np.subtract(br, bl))) / 2))
    h = int(round((np.hypot(*np.subtract(bl, tl)) + np.hypot(*np.subtract(br, tr))) / 2))
    dst = np.float32([[0, 0], [w - 1, 0], [w - 1, h - 1], [0, h - 1]])
    tilt = max(abs(L[1]), abs(R[1]), abs(T[1]), abs(B[1]))
    if tilt * max(w, h) < 0.6:     # already straight: plain slice, no resampling
        x0, y0 = int(round(tl[0])), int(round(tl[1]))
        card = im[y0:y0 + h, x0:x0 + w].copy()
    else:
        Mx = cv2.getPerspectiveTransform(src, dst)
        card = cv2.warpPerspective(im, Mx, (w, h), flags=cv2.INTER_CUBIC, borderValue=(0, 0, 0))
    h, w = card.shape[:2]
    r = int(round(radius_mm * ppm)) + safety
    mask = np.zeros((h, w), np.uint8)
    cv2.rectangle(mask, (r, 0), (w - 1 - r, h - 1), 255, -1)
    cv2.rectangle(mask, (0, r), (w - 1, h - 1 - r), 255, -1)
    for cx, cy in ((r, r), (w - 1 - r, r), (r, h - 1 - r), (w - 1 - r, h - 1 - r)):
        cv2.circle(mask, (cx, cy), r, 255, -1, lineType=cv2.LINE_8)
    card[mask == 0] = 0
    out = cv2.copyMakeBorder(card, margin, margin, margin, margin, cv2.BORDER_CONSTANT, value=(0, 0, 0))
    return out, info
