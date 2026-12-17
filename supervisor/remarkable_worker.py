"""Read one reMarkable document back: the operator's annotations as text, pages and one annotated PDF.

Run by supervisor/remarkable.py with the Python of `.supervisor/remarkable/venv` (rmscene and PyMuPDF), as
`python -I remarkable_worker.py <document.rmdoc> <out dir>`; it imports nothing of SHAFT. It prints one JSON object:

  {"ok": true, "kind": "pdf"|"epub"|"notebook", "pages": N,
   "annotated": [{"page": 3, "text": "...", "highlights": ["..."], "strokes": 12, "image": "page-003.png"}],
   "pdf": "annotated.pdf" or null}

or {"ok": false, "error": "..."}. Typed text and highlighted passages are text in the file (rmscene); pen strokes are
geometry only, so every page with strokes is drawn (over its PDF page, when it has one) as `page-NNN.png` for a model
that sees images to read the handwriting.

Coordinates: a page's strokes are in screen units (226 per inch) with x = 0 at the middle of a 1404-unit-wide page
(rmc's convention); a PDF page is shown fitted to that page's width, so units map to the PDF page by its width."""
from __future__ import annotations

import json
import sys
import zipfile
from pathlib import Path

SCREEN_W, SCREEN_H, SCREEN_DPI = 1404, 1872, 226
UNIT_PT = 72.0 / SCREEN_DPI                                  # one screen unit in points on the tablet's own page
RM_PAGE_W_PT, RM_PAGE_H_PT = SCREEN_W * UNIT_PT, SCREEN_H * UNIT_PT
IMAGE_DPI = 150
MAX_PAGES = 2000

# The tablet's palette (rmscene PenColor) in RGB 0..1; highlights carry their own color_rgba from 3.x.
COLORS = {0: (0, 0, 0), 1: (0.5, 0.5, 0.5), 2: (1, 1, 1), 3: (1, 0.92, 0.23), 4: (0.3, 0.8, 0.3), 5: (1, 0.4, 0.7),
          6: (0.2, 0.4, 0.95), 7: (0.9, 0.15, 0.15), 8: (0.6, 0.6, 0.6), 9: (1, 0.92, 0.23), 10: (0.4, 0.85, 0.4),
          11: (0.2, 0.8, 0.9), 12: (0.85, 0.3, 0.85), 13: (1, 0.92, 0.23)}
HIGHLIGHTERS = {5, 18}
ERASERS = {6, 8}


def _members(z: zipfile.ZipFile) -> dict[str, str]:
    """Names in the archive by their last two path parts, so `<doc>.content` and `<doc>/<page>.rm` are found whatever
    folder the archive puts them in."""
    return {"/".join(Path(n).parts[-2:]) if n.endswith(".rm") else Path(n).name: n for n in z.namelist()
            if not n.endswith("/")}


def _content(z: zipfile.ZipFile, names: dict[str, str]) -> tuple[str, dict]:
    hits = [k for k in names if k.endswith(".content") and "/" not in k]
    if len(hits) != 1:
        raise ValueError(f"expected one .content file in the document, found {len(hits)}")
    doc_id = hits[0][:-len(".content")]
    return doc_id, json.loads(z.read(names[hits[0]]).decode("utf-8"))


def _pages(content: dict) -> list[tuple[str, int | None]]:
    """(page id, PDF page index or None for a page added on the tablet), in the order the tablet shows them."""
    c_pages = content.get("cPages")
    if isinstance(c_pages, dict) and isinstance(c_pages.get("pages"), list):
        out = []
        for p in c_pages["pages"]:
            if not isinstance(p, dict) or not isinstance(p.get("id"), str) or p.get("deleted"):
                continue
            redir = p.get("redir")
            index = redir.get("value") if isinstance(redir, dict) else None
            out.append((p["id"], index if isinstance(index, int) else None))
        return out
    pages = content.get("pages")
    if isinstance(pages, list):   # older documents: one id per page, in PDF order
        kind = content.get("fileType")
        return [(p, i if kind in ("pdf", "epub") else None) for i, p in enumerate(pages) if isinstance(p, str)]
    return []


def _text_of(text_item) -> str:
    from rmscene.text import TextDocument
    try:
        doc = TextDocument.from_scene_item(text_item)
        return "\n".join(str(p) for p in doc.contents).strip()
    except Exception:  # noqa: BLE001 — a text block rmscene cannot lay out: its raw characters, in order
        return "".join(v for v in text_item.items.values() if isinstance(v, str)).strip()


def _read_page(data: bytes) -> tuple[list, str, list[str]]:
    """(strokes, typed text, highlighted passages) of one page's .rm file."""
    import io
    from rmscene import read_tree
    from rmscene import scene_items as si
    tree = read_tree(io.BytesIO(data))
    strokes, highlights, marks = [], [], []
    for item in tree.walk():
        if isinstance(item, si.Line) and item.points and int(item.tool) not in ERASERS:
            strokes.append(item)
        elif isinstance(item, si.GlyphRange):
            marks.append(item)
            if (said := " ".join((item.text or "").split())) and said not in highlights:
                highlights.append(said)
    text = _text_of(tree.root_text) if tree.root_text is not None else ""
    return strokes + marks, text, highlights


def _color(line) -> tuple[tuple[float, float, float], float]:
    rgba = getattr(line, "color_rgba", None)
    if rgba:
        r, g, b, a = rgba
        return (r / 255, g / 255, b / 255), (a / 255 if a else 1.0)
    return COLORS.get(int(line.color), (0, 0, 0)), 1.0


def _draw(page, strokes) -> None:
    """Draw strokes on a PyMuPDF page: tablet units → the tablet's page in points → this page as shown, fitted by
    width. A page stored rotated (/Rotate) is shown turned, while PyMuPDF draws in the unrotated page's coordinates:
    every point goes through the page's derotation matrix."""
    import pymupdf
    rect = page.rect                                   # the page as shown (rotation applied)
    fit = rect.width / RM_PAGE_W_PT
    unturn = page.derotation_matrix

    def at(x: float, y: float) -> tuple[float, float]:
        shown = pymupdf.Point((x * UNIT_PT + RM_PAGE_W_PT / 2) * fit + rect.x0, y * UNIT_PT * fit + rect.y0)
        stored = shown * unturn
        return stored.x, stored.y

    for line in strokes:
        if not hasattr(line, "points"):   # a highlighted passage (GlyphRange): its rectangles, see-through
            color, _ = _color(line)
            for r in line.rectangles:
                shape = page.new_shape()
                x0, y0 = at(r.x, r.y)
                x1, y1 = at(r.x + r.w, r.y + r.h)
                shape.draw_rect(pymupdf.Rect(x0, y0, x1, y1).normalize())
                shape.finish(color=None, fill=color, fill_opacity=0.35)
                shape.commit(overlay=True)
            continue
        pts = [at(p.x, p.y) for p in line.points]
        if len(pts) == 1:
            pts.append((pts[0][0] + 0.1, pts[0][1]))
        color, alpha = _color(line)
        highlighter = int(line.tool) in HIGHLIGHTERS
        widths = [p.width for p in line.points if p.width]
        # a point's width already carries the pen's size (thickness_scale): measured on a real rM2, fineliner
        # 2.0 → 16, 2.75 → 22; a fifth of it, in screen units, draws the line as thin as the tablet shows it
        width = (sum(widths) / len(widths) / 5 if widths else 2) * UNIT_PT * fit
        if highlighter:
            width, alpha = max(width, 10 * fit), min(alpha, 0.35)
        shape = page.new_shape()
        shape.draw_polyline(pts)
        shape.finish(color=color, width=max(width, 0.4), closePath=False, lineCap=1, lineJoin=1,
                      stroke_opacity=alpha)
        shape.commit(overlay=True)


def main(rmdoc: str, out_dir: str) -> dict:
    import pymupdf
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(rmdoc) as z:
        names = _members(z)
        doc_id, content = _content(z, names)
        kind = content.get("fileType") or "notebook"
        pages = _pages(content)[:MAX_PAGES]
        source = names.get(f"{doc_id}.pdf")
        pdf = pymupdf.open(stream=z.read(source), filetype="pdf") if source else pymupdf.open()
        result = pymupdf.open()
        annotated = []
        for number, (page_id, index) in enumerate(pages, start=1):
            if index is not None and 0 <= index < pdf.page_count:
                result.insert_pdf(pdf, from_page=index, to_page=index)
            else:   # a page written on the tablet: the tablet's own page size, blank
                result.new_page(width=RM_PAGE_W_PT, height=RM_PAGE_H_PT)
            member = names.get(f"{doc_id}/{page_id}.rm")
            if member is None:
                continue
            strokes, text, highlights = _read_page(z.read(member))
            if not (strokes or text or highlights):
                continue
            ink = sum(1 for s in strokes if hasattr(s, "points"))
            row = {"page": number, "text": text, "highlights": highlights, "strokes": ink, "image": None}
            if strokes:   # pen strokes or highlighted passages: drawn, and a picture when there is ink to read
                page = result[-1]
                _draw(page, strokes)
                if ink:
                    image = f"page-{number:03d}.png"
                    page.get_pixmap(dpi=IMAGE_DPI).save(str(out / image))
                    row["image"] = image
            annotated.append(row)
        if not pages and source:   # a PDF never opened on the tablet: no page list yet, nothing written on it
            result.insert_pdf(pdf)
        pdf_name = None
        if result.page_count:
            pdf_name = "annotated.pdf"
            result.save(str(out / pdf_name), garbage=3, deflate=True)
    return {"ok": True, "kind": kind, "pages": len(pages) or (pdf.page_count if source else 0),
            "annotated": annotated, "pdf": pdf_name}


if __name__ == "__main__":
    try:
        answer = main(sys.argv[1], sys.argv[2])
    except Exception as e:  # noqa: BLE001 — one line the supervisor shows the instance
        answer = {"ok": False, "error": f"{type(e).__name__}: {e}"[:500]}
    print(json.dumps(answer, ensure_ascii=False))
