---
name: "card-scan-cropper"
description: Crop trading cards (e.g. Pokémon) out of scanned PDFs (a page of fronts, then a page of backs), turn them upright, pair each front with its back and save them as numbered PNGs (1, 2, 3...).
---

# Card scan cropper

Use this when the user uploads scans of trading cards laid out in a grid (usually 9 per page):
PDFs or images (JPG/PNG/TIFF), with a page of fronts and a page of the matching backs.
The scanner background can be black or dark grey.

## What the user wants
- Every card cut out individually, front **and** back, straightened, with a black border
  (about 3.5 mm, 82 px at 600 dpi) around each card.
- Each card cropped **tight** to its own four edges, with the area outside its rounded corners
  black. **No scanner grey anywhere**: not in the corners and not as a strip down any side.
  This matters most on dark, black and silver-bordered cards (full arts, SIRs, V/VMAX/ex) –
  the user checks those closely.
- **Never cut off any part of a card.**
- **Overlapping or touching cards: don't ask for a rescan.** Crop each one as close to the
  full card as possible (the script sets a hidden side from the card size).
- **Sealed cards** (still in their plastic wrapper, e.g. sealed promos): keep the plastic in.
  Crop to the outside edges of the wrapper, not the card, for both the front and the back
  (see step 4).
- Never change any pixel of the card itself: no recolouring or lighting changes. The only
  black added is outside the card's outline.
- Fronts and backs turned 180° so they're upright (the scans come in upside down).
- Each back matched to the front in the **same grid position** on its page.
- Saved as PNGs named `1.png, 2.png, 3.png…`: front of card 1, back of card 1, front of
  card 2, and so on. Odd = fronts, even = backs.
- All the PNGs in one folder that the user downloads as a zip.
- With several files, scan order decides the order: pages are paired 1+2, 3+4, … Within each
  pair the script works out which page is the backs (all the backs look alike), so it doesn't
  matter if a backs page came first. Numbering carries on across PDFs, 18 numbers per set
  (set 2 is always 19–36.png).

## How the cropping works (scripts/edge.py)
Each card's edges are found against the plain scanner background by **texture**: printed card
surface (even a dark or silver border) is textured, while the background and the soft scanner
shadow beside a card are smooth. So the shadow some scanners leave down one side of every card
is left out, and dark borders aren't mistaken for background. For every side, many scanlines
come in from outside; a robust line fit (RANSAC) gives the edge, so a neighbour poking in along
part of a side doesn't move it. The card size is measured from the batch itself; a side that
touches a neighbour or can't be seen is set from the opposite side using that size, and is
listed in the report as "worth a look". The crop is straightened, the area outside the rounded
corners is blacked, then the black border is added.

## Steps
1. List the uploaded files in order. If they carry the scanner's numbering
   (e.g. `IMG_20261205_0001`, `_0002`, …), use that scan order: uploads often arrive in
   reverse. Otherwise use the order they appear in the message. Uploads with the same file
   name from an earlier batch can sit in the same uploads folder, so always use the exact
   paths given in the message. If you can't tell the order, ask.
2. Run the cropper with the files in that order (PDFs and images can be mixed):
   ```
   python3 -I <skill-dir>/scripts/edge_crop.py <workdir>/<folder-name> file1.pdf file2.pdf ...
   ```
   Options: `--start 1` (first file number; to redo one set run it alone with `--start` set to
   that set's first number), `--per-set 9` (numbers reserved per set = 2×; 0 = none),
   `--no-autodetect` (first page of each pair is always fronts).
   Needs `pdfimages`/`pdftoppm` (poppler) and `opencv-python` + `numpy`
   (`pip install --break-system-packages opencv-python-headless` if missing).
   Name the folder something useful, e.g. `cards_2026-12-05` (today's date) or the name the
   user gives; use a fresh workdir per batch. It writes the PNGs, zips the folder next to it
   (split into `<folder>_partN_<first>-<last>.zip` parts if over ~290 MB),
   `<workdir>/report.txt` and one contact sheet per set in `<workdir>/contact_sheets/`.
3. **Check the output.** Look at every contact sheet. Check that:
   - each set has the same number of fronts and backs (a "RETAKE" line means the counts
     differ and that set wasn't cropped – look at both pages, usually two cards are so close
     the page grid split them wrongly; crop those by hand as in the note below rather than
     asking for a rescan);
   - odd numbers are fronts and even numbers are backs (if a whole set is the wrong way
     round, rerun that set with `--no-autodetect` and the pages swapped);
   - fronts and backs are upright (Pokémon backs: top logo reads normally, red half of the
     ball on top);
   - every card listed in the report as "side set from card size" is whole – zoom on it.
   Then zoom on the corners and sides of the dark/silver-bordered cards to confirm no grey
   strip and nothing cut off.
4. **Sealed cards** (hazy or crinkly edges, a shiny band across the back on the contact
   sheet): redo front and back by hand. Cut a generous window around the card from the
   full-res page; boost the contrast (`(px - 25) * 4`) so the faint plastic shows; read the
   bag's left/right/top/bottom edges off it; cut a straight box along those edges with
   `edge.cut`-style straightening but **no** corner rounding (the bag is square); turn it
   180° and add the black border. Replace the two PNGs and re-zip.
   Hand fix for any other card: measure its edges on the full-res page (brightness/texture
   profiles across each side), then `edge.cut(page, lines)` with those lines, where
   `lines = {'L': (x, 0), 'R': (x, 0), 'T': (y, 0), 'B': (y, 0)}` for a straight card
   (call `edge.configure(...)` with the batch's ppm first).
5. Send the zip (or all the parts) to the user with SendUserFile (`display: "attach"`).
   Send the individual PNGs as well only if the batch is small (18 files or fewer) or the
   user asks for them. Send `report.txt` too if it lists anything worth a look.
6. Tell the user how many cards were done and anything worth a look (sealed cards kept in
   their wrapper, different back designs such as Japanese backs, cards fixed by hand).
   Don't recap the steps.

## Files
- `scripts/edge_crop.py` – the cropper to run.
- `scripts/edge.py` – edge finding, straightening and cutting (used by edge_crop.py).
- `scripts/crop_cards.py`, `scripts/tight.py` – the older cropper. edge_crop.py borrows its
  PDF page loader; don't use it for cropping (it cuts into dark/silver cards and leaves grey
  strips).
