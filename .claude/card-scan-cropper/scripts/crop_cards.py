#!/usr/bin/env python3
"""Crop trading cards out of scans and pair fronts with backs.

Usage: python3 crop_cards.py OUT_DIR scan1.pdf [scan2.jpg ...] [--margin 40]
       [--front-rotate 180] [--back-rotate 180] [--start 1] [--no-autodetect]

Inputs can be PDFs (every page is used) or images (JPG/PNG/TIFF, one page each).
All pages are taken in the order given and paired: 1st+2nd, 3rd+4th, ...
In each pair, the page whose cards all look alike is taken as the backs page
(so it doesn't matter whether fronts or backs came first). Use --no-autodetect to
force first = fronts, second = backs.
Cards are matched front<->back by the same grid position on the page.
Output: 1.png (front of card 1), 2.png (back of card 1), 3.png ...
The output folder is also zipped to OUT_DIR.zip, ready to download.
"""
import argparse, os, subprocess, sys, tempfile, glob, shutil
import cv2, numpy as np
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # for tight.py (python -I drops it)

ROT = {0: None, 90: cv2.ROTATE_90_CLOCKWISE, 180: cv2.ROTATE_180,
       270: cv2.ROTATE_90_COUNTERCLOCKWISE}
IMG_EXT = {".jpg", ".jpeg", ".png", ".tif", ".tiff", ".bmp", ".webp"}

def page_images(path, tmp):
    """Return paths of full-resolution page images for a PDF or an image file."""
    if os.path.splitext(path)[1].lower() in IMG_EXT:
        if cv2.imread(path) is None: sys.exit(f"Can't read image {path}")
        return [path]
    base = tempfile.mkdtemp(dir=tmp)
    lst = subprocess.run(["pdfimages", "-list", path], capture_output=True, text=True).stdout
    rows = [l.split() for l in lst.splitlines()[2:] if l.strip()]
    pages = [int(r[0]) for r in rows if r[2] == "image"]
    if pages and len(pages) == len(set(pages)):  # one scan image per page: keep original
        subprocess.run(["pdfimages", "-j", path, base + "/i"], check=True)
        files = sorted(glob.glob(base + "/i-*"))
    else:
        subprocess.run(["pdftoppm", "-r", "300", "-png", path, base + "/r"], check=True)
        files = sorted(glob.glob(base + "/r-*.png"))
    return files  # paths: pages are read one pair at a time to save memory

def card_mask(im):
    """White blobs = card cores. Works on black or dark-grey backgrounds."""
    g = im.max(axis=2); s = im.shape[1] / 2480.0  # sizes tuned for A4 @300dpi
    # background brightness: typical value of the darkest 10% of the page
    # (a page full of dark-blue backs can outnumber the background, so not the mode)
    bg = int(np.median(g[g <= np.percentile(g, 10)]))
    m = (g > max(55, bg + 35)).astype(np.uint8) * 255
    k = 3                                        # tiny close only: don't bridge narrow gaps
    m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, np.ones((k, k), np.uint8))
    cs, _ = cv2.findContours(m, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    m = np.zeros_like(m); cv2.drawContours(m, cs, -1, 255, -1)       # fill holes
    filled = m.copy()
    e = max(5, int(31 * s) | 1)
    m = cv2.erode(m, np.ones((e, e), np.uint8))                       # split touching cards
    K = int(200 * s) | 1
    m = cv2.morphologyEx(m, cv2.MORPH_OPEN, np.ones((K, K), np.uint8))  # drop page edges/strips
    return m, e, s, max(55, bg + 35), filled

def find_cards(im, margin):
    """Find every card and crop it so that NO part of the card is cut off.

    Cards are often a bit crooked or miscut, so each card's box is measured from the card
    itself: lots of lines are run outward from inside the card across each of its four
    sides, and each one stops where it meets background. The box goes out to the
    furthest edge found on every side, then a black margin is added. A line that never
    meets background (card pressed against the scanner lid or page edge) is ignored, so
    lids and strips beside a card don't get pulled in.
    """
    core, e, s, thr, filled = card_mask(im)
    cs, _ = cv2.findContours(core, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    cores, odd_blobs = [], []
    for c in cs:
        (cx, cy), (w, h), a = cv2.minAreaRect(c)
        if w > h: w, h = h, w; a -= 90
        a = ((a + 90) % 180) - 90
        if 1.2 < (h + e) / (w + e) < 1.6 and w + e > 400 * s:
            cores.append((cx, cy, w, h, a))
        elif cv2.contourArea(c) > (300 * s) ** 2:
            # big bright shape that isn't card-shaped: overlapping/touching cards, or a card
            # with a dark border that only partly shows up against the background
            odd_blobs.append((cx, cy))
    # a card lying close to a page-edge strip / lid edge can get joined to it and look
    # too wide or tall: cut such a core back to the normal card size, keeping the side
    # that's away from the page edge
    Hi0, Wi0 = core.shape
    if len(cores) >= 3:
        mw = float(np.median([c[2] for c in cores])); mh = float(np.median([c[3] for c in cores]))
        fixed = []
        for (cx, cy, w, h, a) in cores:
            if w > 1.04 * mw:
                d = (w - mw) / 2
                cx = cx + d if cx < Wi0 - cx else cx - d   # strip is on the nearer page edge
                w = mw
            if h > 1.04 * mh:
                d = (h - mh) / 2
                cy = cy + d if cy < Hi0 - cy else cy - d
                h = mh
            fixed.append((cx, cy, w, h, a))
        cores = fixed
    # A card with a dark border (or very dark art) only partly stands out from the background,
    # so it shows up as an odd-shaped blob. If such a blob sits in an empty spot of the grid
    # the other cards make, put a card there: grid position, normal card size, extra room.
    inferred = set()
    if len(cores) >= 4 and odd_blobs:
        mw = float(np.median([c[2] for c in cores])); mh = float(np.median([c[3] for c in cores]))
        ma = float(np.median([c[4] for c in cores]))
        def clusters(vals, gapv):
            vals = sorted(vals); groups = [[vals[0]]]
            for v in vals[1:]:
                if v - groups[-1][-1] > gapv: groups.append([v])
                else: groups[-1].append(v)
            return [float(np.mean(g_)) for g_ in groups]
        colx = clusters([c[0] for c in cores], (mw + e) / 2)
        rowy = clusters([c[1] for c in cores], (mh + e) / 2)
        if len(colx) >= 2 and len(rowy) >= 2:
            left = []
            for (bx_, by_) in odd_blobs:
                gx_ = min(colx, key=lambda x: abs(x - bx_)); gy_ = min(rowy, key=lambda y: abs(y - by_))
                taken = any(abs(c[0] - gx_) < (mw + e) / 2 and abs(c[1] - gy_) < (mh + e) / 2 for c in cores)
                if (not taken and abs(bx_ - gx_) < (mw + e) / 2 and abs(by_ - gy_) < (mh + e) / 2):
                    cores.append((gx_, gy_, mw, mh, ma)); inferred.add((gx_, gy_))
                else:
                    left.append((bx_, by_))
            odd_blobs = left
    # reading order: rows top to bottom, then left to right
    cores.sort(key=lambda r: r[1])
    rows, cur = [], []
    for r in cores:
        if cur and r[1] - cur[-1][1] > (r[3] + e) / 2: rows.append(cur); cur = []
        cur.append(r)
    if cur: rows.append(cur)
    cores = [r for row in rows for r in sorted(row, key=lambda r: r[0])]

    M = int(margin * s)
    inset = int(40 * s)       # start each line this far inside the expected edge
    reach = int(90 * s)       # and look this far outside it for the real edge
    gap = max(2, int(2 * s))  # background run that counts as "the edge"
    out, warnings, inferred_idx = [], [], []
    off_edge = []
    Hi, Wi = filled.shape
    for k, (cx, cy, w, h, a) in enumerate(cores):
        # does this card run off the edge of the scan? (then part of it was never scanned)
        bx = cv2.boxPoints(((cx, cy), (w + e + 4 * s, h + e + 4 * s), a))
        edge_px = 3
        touches = (bx[:, 0].min() < edge_px or bx[:, 1].min() < edge_px or
                   bx[:, 0].max() > Wi - 1 - edge_px or bx[:, 1].max() > Hi - 1 - edge_px)
        off_edge.append(bool(touches))
        hw, hh = (w + e) / 2, (h + e) / 2          # expected half-size of the card
        Wl, Hl = int(2 * (hw + reach + M)) + 2, int(2 * (hh + reach + M)) + 2
        R = cv2.getRotationMatrix2D((cx, cy), a, 1.0)
        R[0, 2] += Wl / 2 - cx; R[1, 2] += Hl / 2 - cy
        rot = cv2.warpAffine(im, R, (Wl, Hl), flags=cv2.INTER_CUBIC, borderValue=(0, 0, 0))
        F = cv2.warpAffine(filled, R, (Wl, Hl), flags=cv2.INTER_NEAREST, borderValue=0) > 0
        ox, oy = Wl / 2, Hl / 2
        L0, R0, T0, B0 = int(ox - hw), int(ox + hw), int(oy - hh), int(oy + hh)
        cpad = int(0.15 * min(w, h))  # sides: skip the rounded corners (checked below)

        def edge(lines, start, step, limit):
            """Walk each line from `start` outward by `step`; return the furthest card pixel."""
            found, hit = [], 0
            for line in lines:
                pos, last, run = start, start, 0
                while 0 <= pos < len(line) and abs(pos - start) <= limit:
                    if line[pos]: last, run = pos, 0
                    else:
                        run += 1
                        if run >= gap: break
                    pos += step
                else:
                    hit += 1; continue      # never met background: ignore this line
                found.append(last)
            return found, hit

        sides = {}
        rowsF = F[T0 + cpad:B0 - cpad]
        colsF = F[:, L0 + cpad:R0 - cpad].T
        lim = inset + reach
        tol = int(30 * s)  # a real edge (even crooked or miscut) stays within this of its median

        def side(lines, start, step, name, expected):
            f, hit = edge(lines, start, step, lim)
            # the real edge (even crooked or miscut) stays close to where the card's core says
            # it should be; lines that ran on much further went into something beside the card
            keep = [v for v in f if abs(v - expected) <= tol]
            if len(keep) < 0.5 * len(lines):
                # most of this side is pressed against something bright (page-edge strip,
                # scanner lid) so its edge can't be seen: use where the card's own size says
                # the edge is, plus a safety allowance so nothing is cut
                warnings.append(f"card {k+1}: {name} edge is against something bright, "
                                f"placed from the card's size with extra room")
                pad = int(12 * s)
                return (expected - pad if step < 0 else expected + pad), hit, len(lines)
            if len(keep) < len(f):
                # a few lines ran on into something beside the card: ignore those, but say so
                warnings.append(f"card {k+1}: {name} edge - ignored {len(f) - len(keep)} of "
                                f"{len(f)} lines that ran into something beside the card")
            v = (min(keep) if step < 0 else max(keep))
            return v, hit, len(lines)

        sides['left'] = side(rowsF, L0 + inset, -1, 'left', L0)
        sides['right'] = side(rowsF, R0 - inset, +1, 'right', R0)
        sides['top'] = side(colsF, T0 + inset, -1, 'top', T0)
        sides['bottom'] = side(colsF, B0 - inset, +1, 'bottom', B0)
        # corners: make sure the rounded corners are inside too (they can stick out on crooked cards)
        x0 = sides['left'][0] if sides['left'][0] is not None else L0 - reach
        x1 = sides['right'][0] if sides['right'][0] is not None else R0 + reach
        y0 = sides['top'][0] if sides['top'][0] is not None else T0 - reach
        y1 = sides['bottom'][0] if sides['bottom'][0] is not None else B0 + reach
        for name, (v, hit, n) in sides.items():
            if v is None:
                warnings.append(f"card {k+1}: {name} edge touches something bright all along; "
                                f"took a wide crop there")
        is_inferred = (cx, cy) in inferred
        if is_inferred:
            # edges can't be seen properly: normal card size from the grid, with plenty of room
            pad = int(40 * s)
            x0, x1, y0, y1 = L0 - pad, R0 + pad, T0 - pad, B0 + pad
            warnings.append(f"card {k+1}: hard to see against the background (dark border?); "
                            f"placed from the grid with extra room - check it")
            inferred_idx.append(k)
        x0, y0 = max(0, x0), max(0, y0)
        x1, y1 = min(Wl - 1, x1), min(Hl - 1, y1)
        # guard: anything of the card (corners included) poking a little past those
        # edges widens the box too, so no bit of the card is ever cut off
        gx = int(10 * s)
        ex0, ey0 = max(0, x0 - gx), max(0, y0 - gx)
        ex1, ey1 = min(Wl - 1, x1 + gx), min(Hl - 1, y1 + gx)
        zone = F[ey0:ey1 + 1, ex0:ex1 + 1].astype(np.uint8)
        n_, lb = cv2.connectedComponents(zone, connectivity=8)
        cid = lb[int(oy) - ey0, int(ox) - ex0]
        if cid > 0:
            yy, xx = np.nonzero(lb == cid)
            x0, x1 = min(x0, ex0 + xx.min()), max(x1, ex0 + xx.max())
            y0, y1 = min(y0, ey0 + yy.min()), max(y1, ey0 + yy.max())
        crop = np.zeros((y1 - y0 + 1 + 2 * M, x1 - x0 + 1 + 2 * M, 3), np.uint8)
        crop[M:M + y1 - y0 + 1, M:M + x1 - x0 + 1] = rot[y0:y1 + 1, x0:x1 + 1]
        if is_inferred:
            # black out any bits of the neighbouring cards that fall inside the extra room
            others = np.zeros(filled.shape, np.uint8)
            for (ox_, oy_, ow_, oh_, oa_) in cores:
                if (ox_, oy_) == (cx, cy): continue
                bp = cv2.boxPoints(((ox_, oy_), (ow_ + e + 2 * gx, oh_ + e + 2 * gx), oa_))
                cv2.fillPoly(others, [np.round(bp).astype(np.int32)], 255)
            om = cv2.warpAffine(others, R, (Wl, Hl), flags=cv2.INTER_NEAREST, borderValue=0)
            om = om[y0:y1 + 1, x0:x1 + 1]
            inner = crop[M:M + y1 - y0 + 1, M:M + x1 - x0 + 1]
            inner[om > 0] = 0
        # No other clean-up: pixels inside the card's box are never altered. (Flood-filling
        # dark background to black used to eat into dark borders and SIR textures.)
        out.append(crop)
    for wmsg in warnings: print("NOTE:", wmsg)
    sizes = [(w + e, h + e) for (_, _, w, h, _) in cores]
    return out, {"off_edge": off_edge, "odd_blobs": odd_blobs, "sizes": sizes,
                 "inferred": inferred_idx}

def sameness(cards):
    """Average difference between the cards on a page (low = all look alike = backs)."""
    th = [cv2.resize(c, (60, 84), interpolation=cv2.INTER_AREA).astype(float) for c in cards]
    d = [np.abs(th[i] - th[j]).mean() for i in range(len(th)) for j in range(i + 1, len(th))]
    return np.mean(d) if d else 0.0

def thumbs(cards):
    return [cv2.resize(c, (60, 84), interpolation=cv2.INTER_AREA).astype(float) for c in cards]

def page_issues(info, cards, side, per_set):
    """Things on one page that mean it should be rescanned."""
    issues = []
    n = len(cards)
    if per_set and n != per_set:
        issues.append(f"{side}: found {n} cards, expected {per_set} (a card missing, overlapping "
                      f"another or hanging off the glass)")
    if info["odd_blobs"]:
        issues.append(f"{side}: {len(info['odd_blobs'])} spot(s) where cards overlap or touch "
                      f"so much they can't be separated")
    for j in info.get("inferred", []):
        issues.append(f"CHECK {side}: card in position {j+1} was hard to see against the background "
                      f"(dark border?) - cropped from the grid with extra room; check it")
    sz = np.array(info["sizes"]) if info["sizes"] else np.zeros((0, 2))
    if len(sz) >= 3:
        med = np.median(sz, axis=0)
        for j, (w, h) in enumerate(sz):
            if abs(w - med[0]) > 0.06 * med[0] or abs(h - med[1]) > 0.06 * med[1]:
                issues.append(f"{side}: card in position {j+1} is an odd size (probably overlapped "
                              f"by another card or partly covered)")
    return issues

def flipped_cards(fronts, backs):
    """Cards on the backs page that look like fronts, and vice versa (card placed wrong way up)."""
    out = []
    if len(backs) < 3: return out
    tb, tf = thumbs(backs), thumbs(fronts)
    ref = np.median(np.stack(tb), axis=0)               # what a back looks like here
    db = np.array([np.abs(t - ref).mean() for t in tb])
    typical = np.median(db)
    lim = max(25.0, 2.5 * typical)
    for j, d in enumerate(db):
        if d > lim:
            out.append(f"CHECK backs: card in position {j+1} doesn't match the other backs - placed face up, "
                       f"or just a different back design (e.g. a Japanese card)?")
    for j, t in enumerate(tf):
        if np.abs(t - ref).mean() < max(15.0, 1.5 * typical):
            out.append(f"CHECK fronts: card in position {j+1} looks like a card back - placed face down?")
    return out

def sheet(files, labels, path):
    th = [cv2.resize(cv2.imread(f), (150, 210), interpolation=cv2.INTER_AREA) for f in files]
    for t, lab in zip(th, labels):
        cv2.putText(t, lab, (8, 28), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (0, 255, 255), 2)
    while len(th) % 6: th.append(np.zeros_like(th[0]))
    cv2.imwrite(path, np.vstack([np.hstack(th[r:r + 6]) for r in range(0, len(th), 6)]))

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("out"); ap.add_argument("inputs", nargs="+")
    ap.add_argument("--margin", type=int, default=40)
    ap.add_argument("--front-rotate", type=int, default=180, choices=ROT)
    ap.add_argument("--back-rotate", type=int, default=180, choices=ROT)
    ap.add_argument("--start", type=int, default=1)
    ap.add_argument("--no-autodetect", action="store_true")
    ap.add_argument("--per-set", type=int, default=9,
                    help="cards per page; each set gets this many numbers reserved so a retaken "
                         "set slots back in with the same file names (0 = don't reserve)")
    ap.add_argument("--loose", action="store_true",
                    help="skip the tight crop (keep a straight box with scanner background)")
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)
    tmp = tempfile.mkdtemp()
    page_counts, pages = {}, []
    for f in a.inputs:
        ps = page_images(f, tmp); page_counts[f] = len(ps); pages += ps
    if len(pages) % 2:
        sys.exit(f"Odd number of pages ({len(pages)}): every fronts page needs a backs page.")
    problems, retakes, checks, written = [], [], [], []
    scale_of, set_ranges, tight_notes = {}, [], []
    sheet_dir = os.path.join(os.path.dirname(os.path.abspath(a.out)), "contact_sheets")
    os.makedirs(sheet_dir, exist_ok=True)
    import re
    names = [re.sub(r"^[0-9a-f]{8}-", "", os.path.basename(f))   # drop upload-id prefixes
             for f in a.inputs for _ in range(page_counts[f])]
    n = a.start
    for i in range(0, len(pages), 2):
        set_no = i // 2 + 1
        set_start = a.start + (set_no - 1) * 2 * a.per_set if a.per_set else n
        n = set_start
        _pg = cv2.imread(pages[i])
        _M = int(a.margin * _pg.shape[1] / 2480.0)
        (fr, fi), (bk, bi) = (find_cards(_pg, a.margin),
                              find_cards(cv2.imread(pages[i + 1]), a.margin))
        # pixels per mm, from the cards themselves (a card is 63 mm wide); scan dpi/page size vary
        _sz = [w_ for (w_, h_) in fi["sizes"] + bi["sizes"]]
        _ppm = (float(np.median(_sz)) / 63.0) if _sz else 300.0 * (_pg.shape[1] / 2480.0) / 25.4
        swapped = False
        if not a.no_autodetect and fr and bk and sameness(fr) < sameness(bk):
            fr, bk, fi, bi = bk, fr, bi, fi; swapped = True
        print(f"set {set_no} (pages {i+1}/{i+2}): {len(fr)} fronts, {len(bk)} backs"
              + (" (backs page came first - swapped)" if swapped else ""))
        issues = page_issues(fi, fr, "fronts", a.per_set) + page_issues(bi, bk, "backs", a.per_set)
        issues += flipped_cards(fr, bk)
        if len(fr) != len(bk):
            problems.append(f"set {set_no}: {len(fr)} fronts vs {len(bk)} backs - not cropped")
        else:
            for j, (f, b) in enumerate(zip(fr, bk)):
                if fi["off_edge"][j]:
                    issues.append(f"fronts: card in position {j+1} ({n}.png) runs off the edge of the glass")
                if bi["off_edge"][j]:
                    issues.append(f"backs: card in position {j+1} ({n+1}.png) runs off the edge of the glass")
                if ROT[a.front_rotate] is not None: f = cv2.rotate(f, ROT[a.front_rotate])
                if ROT[a.back_rotate] is not None: b = cv2.rotate(b, ROT[a.back_rotate])
                cv2.imwrite(os.path.join(a.out, f"{n}.png"), f)
                cv2.imwrite(os.path.join(a.out, f"{n+1}.png"), b)
                written += [n, n + 1]
                scale_of[n] = scale_of[n + 1] = (_ppm, _M, set_no, j + 1, names[i], names[i + 1])
                n += 2
            set_ranges.append((set_no, set_start, n))
        last = set_start + 2 * (a.per_set or len(fr)) - 1
        head = f"Set {set_no} - {names[i]} + {names[i+1]} (files {set_start}-{last}.png):\n"
        hard = [x for x in dict.fromkeys(issues) if not x.startswith("CHECK ")]
        soft = [x[6:] for x in dict.fromkeys(issues) if x.startswith("CHECK ")]
        if hard:
            retakes.append(head + "\n".join("   - " + x for x in hard + soft))
        elif soft:
            checks.append(head + "\n".join("   - " + x for x in soft))
    # --- tight crop: cut each card exactly along its own edges, black outside its rounded
    # outline. Edges are found from colour steps averaged along the whole side (works on
    # black-bordered and SIR cards); a pair of edges is only accepted if it gives a normal
    # card size, so a scanner-lid strip or an inner frame line can't be mistaken for the edge.
    if not a.loose and written:
        from tight import fit_lines, tighten
        ws, hs = [], []
        for k in written:
            ppm = scale_of[k][0]
            _, info = fit_lines(cv2.imread(os.path.join(a.out, f"{k}.png")), ppm, tol=0.04)
            if info['leftright']: ws.append(info['leftright'][0] / ppm)
            if info['topbottom']: hs.append(info['topbottom'][0] / ppm)
        exp_mm = (float(np.median(ws)) if ws else 63.0, float(np.median(hs)) if hs else 88.0)
        for k in written:
            ppm, M_, set_no, pos, nf, nb = scale_of[k]
            path = os.path.join(a.out, f"{k}.png")
            im = cv2.imread(path)
            out, info = tighten(im, ppm, M_, exp_wh=(exp_mm[0] * ppm, exp_mm[1] * ppm))
            if out is not None:
                cv2.imwrite(path, out)
            else:
                v = im.max(axis=2) > 0
                hh = np.ptp(np.where(v.any(axis=1))[0]) / ppm; ww = np.ptp(np.where(v.any(axis=0))[0]) / ppm
                short = hh < exp_mm[1] * 0.985 or ww < exp_mm[0] * 0.985
                side = "fronts" if k % 2 == a.start % 2 else "backs"
                tight_notes.append(f"Set {set_no}, {side} position {pos} ({k}.png): couldn't find all four "
                                   f"edges for a tight crop, left loose" +
                                   (f" - crop is only {ww:.1f} x {hh:.1f} mm, so part of the card is "
                                    f"probably CUT OFF: crop it by hand from the page" if short else ""))
        print(f"tight crop: {len(written) - len(tight_notes)} of {len(written)} cards")
    for (set_no, st, en) in set_ranges:
        if en > st:
            sheet([os.path.join(a.out, f"{k}.png") for k in range(st, en)],
                  [str(k) for k in range(st, en)], os.path.join(sheet_dir, f"set_{set_no:02d}.jpg"))
    if tight_notes:
        checks.append("Tight crop:\n" + "\n".join("   - " + x for x in tight_notes))
    report = os.path.join(os.path.dirname(os.path.abspath(a.out)), "retakes.txt")
    with open(report, "w") as fh:
        fh.write("RETAKE (rescan both the fronts and the backs page):\n\n")
        fh.write("\n\n".join(retakes) if retakes else "None.")
        fh.write("\n\nWORTH A LOOK (probably fine):\n\n")
        fh.write("\n\n".join(checks) if checks else "None.")
        fh.write("\n")
    print(open(report).read())
    n = max(written) + 1 if written else a.start
    print(f"wrote {len(written)} files ({a.start}.png .. {n-1}.png)")
    out_abs = os.path.abspath(a.out)
    z = shutil.make_archive(out_abs, "zip", os.path.dirname(out_abs), os.path.basename(out_abs))
    print(f"zipped folder: {z}")
    LIMIT = 300 * 1024 * 1024   # uploads to the user are capped (400 MB or less): split big batches
    if os.path.getsize(z) > LIMIT and written:
        os.remove(z)
        import zipfile
        files = sorted(written)
        per_file = os.path.getsize(os.path.join(a.out, f"{files[0]}.png")) or 1
        parts, cur, size = [], [], 0
        for k in files:
            fs = os.path.getsize(os.path.join(a.out, f"{k}.png"))
            # keep each front with its back
            if cur and size + fs > LIMIT * 0.95 and (k - a.start) % 2 == 0:
                parts.append(cur); cur, size = [], 0
            cur.append(k); size += fs
        if cur: parts.append(cur)
        base = os.path.basename(out_abs)
        for pi, part in enumerate(parts, 1):
            zp = f"{out_abs}_part{pi}_{part[0]}-{part[-1]}.zip"
            with zipfile.ZipFile(zp, "w", zipfile.ZIP_DEFLATED) as zf:
                for k in part:
                    zf.write(os.path.join(a.out, f"{k}.png"), f"{base}/{k}.png")
            print(f"zipped part {pi}: {zp}")
    for p in problems: print("PROBLEM:", p)
    print(f"retake list: {report}")

if __name__ == "__main__":
    main()
