#!/usr/bin/env python3
"""Crop trading cards out of scans, tight to each card's real edge, and pair fronts with backs.

Usage: python3 -I edge_crop.py OUT_DIR scan1.pdf [scan2.pdf ...] [--start 1] [--per-set 9]

This is the main cropper. Each card's four edges are found against the plain scanner
background using texture (printed card = textured; background and scanner shadow = smooth),
so dark, black and silver-bordered cards crop as cleanly as yellow-bordered ones, and the
shadow some scanners leave down one side of every card is left out. Any side that touches
a neighbouring card or can't be seen is set from the opposite side using the card size,
which is measured from the batch itself.

Pages are taken in the order given and paired 1st+2nd, 3rd+4th... In each pair the page
whose cards look most alike is taken as the backs page. Fronts and backs are matched by
grid position. Output: 1.png (front of card 1), 2.png (back of card 1), 3.png ...,
all turned 180 degrees, with a black border. The folder is zipped next to it
(split into parts of under ~290 MB). A report and one contact sheet per set are written
next to the folder.
"""
import argparse, os, sys, tempfile, zipfile
import cv2, numpy as np
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import edge
from crop_cards import page_images


def sig(im):
    h, w = im.shape[:2]
    c = im[int(h * .08):int(h * .92), int(w * .08):int(w * .92)]
    g = cv2.cvtColor(cv2.resize(c, (48, 66), interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2GRAY).astype(float)
    g -= g.mean(); return g / (np.linalg.norm(g) + 1e-6)


def sameness(cards):
    s = [sig(c) for c in cards]
    if len(s) < 2: return 0.0
    v = [float((s[i] * s[j]).sum()) for i in range(len(s)) for j in range(i + 1, len(s))]
    return float(np.median(v))


def crop_page(path):
    page = cv2.imread(path)
    mk = edge.card_mask(page, edge.bg_colour(page))
    cards, notes = [], []
    for k, box in enumerate(edge.page_boxes(mk)):
        ln, nt, _ = edge.measure(page, mk, box)
        cards.append(edge.cut(page, ln)); notes.append(nt)
    return page, mk, cards, notes


def contact(files, labels, out):
    t = []
    for f, lab in zip(files, labels):
        c = cv2.resize(cv2.imread(f), (200, 272))
        c = cv2.copyMakeBorder(c, 16, 0, 0, 3, cv2.BORDER_CONSTANT, value=(255, 255, 255))
        cv2.putText(c, lab, (3, 13), 0, 0.5, (0, 0, 200), 1); t.append(c)
    if not t: return
    per = 6
    rows = [cv2.hconcat(t[i:i + per] + [np.full_like(t[0], 255)] * (per - len(t[i:i + per])))
            for i in range(0, len(t), per)]
    cv2.imwrite(out, cv2.vconcat(rows))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("out"); ap.add_argument("inputs", nargs="+")
    ap.add_argument("--start", type=int, default=1)
    ap.add_argument("--per-set", type=int, default=9, help="file numbers reserved per set = 2x this; 0 = none")
    ap.add_argument("--no-autodetect", action="store_true", help="first page of each pair is always fronts")
    a = ap.parse_args()
    out = os.path.abspath(a.out); os.makedirs(out, exist_ok=True)
    work = os.path.dirname(out)
    sheets = os.path.join(work, "contact_sheets"); os.makedirs(sheets, exist_ok=True)
    tmp = tempfile.mkdtemp()
    pages = []
    for p in a.inputs:
        for f in page_images(p, tmp): pages.append((os.path.basename(p), f))
    if len(pages) % 2: print(f"WARNING: odd number of pages ({len(pages)}); the last page has no partner")

    # calibrate card size from the first few pages
    first = cv2.imread(pages[0][1])
    masks = []
    for _, f in pages[:4]:
        pg = cv2.imread(f); masks.append(edge.card_mask(pg, edge.bg_colour(pg)))
    W, H = edge.calibrate(masks, first.shape[1])
    print(f"card size on these scans: {W} x {H} px (border {edge.M} px)")

    report = []; n = a.start; written = []
    for si in range(0, len(pages) - 1, 2):
        set_no = si // 2 + 1
        (na, fa), (nb, fb) = pages[si], pages[si + 1]
        _, _, ca, nta = crop_page(fa)
        _, _, cb, ntb = crop_page(fb)
        swap = (not a.no_autodetect) and sameness(ca) > sameness(cb)
        if swap:
            ca, cb, nta, ntb, na, nb = cb, ca, ntb, nta, nb, na
        line = f"Set {set_no} ({na} fronts, {nb} backs): {len(ca)} fronts, {len(cb)} backs"
        if swap: line += " (backs page came first)"
        print(line); report.append(line)
        if len(ca) != len(cb):
            msg = f"  RETAKE: front/back count differs ({len(ca)} vs {len(cb)}); set not cropped"
            print(msg); report.append(msg)
            if a.per_set: n = a.start + set_no * 2 * a.per_set
            continue
        files, labels = [], []
        for k, (f, b) in enumerate(zip(ca, cb)):
            for img, side_notes, tag in ((f, nta[k], "F"), (b, ntb[k], "B")):
                fn = os.path.join(out, f"{n}.png"); cv2.imwrite(fn, img); written.append(n)
                files.append(fn); labels.append(str(n))
                if side_notes:
                    report.append(f"  {n}.png: {', '.join(side_notes)} (side set from card size - worth a look)")
                n += 1
        contact(files, labels, os.path.join(sheets, f"set_{set_no:02d}.jpg"))
        if a.per_set: n = a.start + set_no * 2 * a.per_set

    with open(os.path.join(work, "report.txt"), "w") as fh:
        fh.write("\n".join(report) + "\n")

    # zip, split under ~290 MB
    fs = sorted(os.listdir(out), key=lambda x: int(os.path.splitext(x)[0]) if x[:-4].isdigit() else 0)
    parts, cur, sz = [], [], 0
    for f in fs:
        s = os.path.getsize(os.path.join(out, f))
        if cur and sz + s > 290e6: parts.append(cur); cur, sz = [], 0
        cur.append(f); sz += s
    if cur: parts.append(cur)
    base = os.path.basename(out)
    for i, p in enumerate(parts, 1):
        zp = os.path.join(work, f"{base}.zip" if len(parts) == 1 else f"{base}_part{i}_{p[0][:-4]}-{p[-1][:-4]}.zip")
        with zipfile.ZipFile(zp, "w", zipfile.ZIP_DEFLATED) as z:
            for f in p: z.write(os.path.join(out, f), os.path.join(base, f))
        print("zipped:", zp)
    print(f"done: {len(written)} files, report: {os.path.join(work, 'report.txt')}")


if __name__ == "__main__":
    main()
