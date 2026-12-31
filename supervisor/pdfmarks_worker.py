"""Compose marked PDFs in the worker's private directory, using PyMuPDF."""
from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

import pymupdf

PICTURE_EDGE = 1568
COUNTER_ROTATION = {
    90: "[0 1 -1 0 0 0]",
    180: "[-1 0 0 -1 0 0]",
    270: "[0 -1 1 0 0 0]",
}


class BadMarks(ValueError):
    pass


class Unreadable(ValueError):
    pass


def _mark(page, data: bytes, rotation: int, stamp: bool) -> None:
    # With rotation set, PyMuPDF's insertion matrix omits the crop box offset.
    page.set_rotation(0)
    try:
        if stamp:
            annot = page.add_stamp_annot(page.rect, stamp=data)
            doc = page.parent
            doc.xref_set_key(annot.xref, "F", str(pymupdf.PDF_ANNOT_IS_PRINT))
            rect = page.rect * ~page.transformation_matrix
            doc.xref_set_key(annot.xref, "Rect", "[" + " ".join(f"{n:.8f}" for n in rect) + "]")
            appearance = int(doc.xref_get_key(annot.xref, "AP/N")[1].split()[0])
            # PyMuPDF draws the picture in a 1 by 1 box. PDFKit (Preview, iPhone, iPad) squeezes that into a square in
            # the middle of the page, so the box takes the shown page's size.
            width, height = page.rect.width, page.rect.height
            if rotation % 180:
                width, height = height, width
            doc.xref_set_key(appearance, "BBox", f"[0 0 {width:.8f} {height:.8f}]")
            doc.update_stream(appearance, f"q {width:.8f} 0 0 {height:.8f} 0 0 cm /I Do Q".encode())
            if rotation:
                # The viewer maps the rotated appearance's bounding box onto the annotation rectangle.
                doc.xref_set_key(appearance, "Matrix", COUNTER_ROTATION[rotation])
        else:
            page.insert_image(page.rect, stream=data, rotate=rotation, keep_proportion=False, overlay=True)
    finally:
        page.set_rotation(rotation)


def _pixmap(page, edge: int):
    scale = min(2, (edge - 0.01) / max(page.rect.width, page.rect.height))
    return page.get_pixmap(matrix=pymupdf.Matrix(scale, scale))


def _size(page) -> tuple:
    return page.rect, page.cropbox, page.mediabox, page.rotation


def _verify_prefix(original: Path, marked: Path) -> None:
    if marked.stat().st_size <= original.stat().st_size:
        raise Unreadable("The marked PDF did not append to the original.")
    with original.open("rb") as before, marked.open("rb") as after:
        while chunk := before.read(1024 * 1024):
            if after.read(len(chunk)) != chunk:
                raise Unreadable("The marked PDF did not preserve the original bytes.")


def _verify_and_render(original: Path, marked: Path, numbers: set[int], count: int, widgets: bool) -> None:
    with pymupdf.open(original) as before, pymupdf.open(marked) as after:
        if after.page_count != count:
            raise Unreadable("The marked PDF changed the number of pages.")
        for number in range(1, count + 1):
            old, new = before[number - 1], after[number - 1]
            if _size(old) != _size(new):
                raise Unreadable(f"The marked PDF changed the size of page {number}.")
            if number not in numbers and (old.read_contents() != new.read_contents()
                                          or _pixmap(old, 512).digest != _pixmap(new, 512).digest):
                raise Unreadable(f"The marked PDF changed the content of unmarked page {number}.")
        old = new = None                # bake leaves the form fields out of a page that is still open
        if widgets:
            # MuPDF draws interactive widgets after stamps. For pictures only, draw their saved appearances as content.
            after.bake(annots=False, widgets=True)
        for number in numbers:
            _pixmap(after[number - 1], PICTURE_EDGE).save(f"page-{number:03d}.png")


def _page_count(pdf) -> int:
    if pdf.needs_pass:
        raise Unreadable("The PDF needs a password.")
    if not pdf.is_pdf or not pdf.page_count:
        raise Unreadable("The original PDF could not be read.")
    return pdf.page_count


def check(limit: int) -> dict:
    with pymupdf.open("original.pdf") as pdf:
        count = _page_count(pdf)
        if count > limit:
            raise Unreadable(f"The PDF has more than {limit} pages.")
        return {"status": "checked", "page_count": count}


def main(count: int, limit: int) -> dict:
    original = Path("original.pdf")
    marked = Path("marked.pdf")
    working = Path("working.pdf")
    shutil.copyfile(original, working)
    marks = {int(path.stem.removeprefix("mark-")): path for path in Path().glob("mark-*.png")}
    widgets = False
    with pymupdf.open(working) as pdf:
        if (actual := _page_count(pdf)) != count:
            raise BadMarks(f"The PDF has {actual} pages. The app reported {count}.")
        for number, path in sorted(marks.items()):
            page = pdf[number - 1]
            data = path.read_bytes()
            try:
                ink = pymupdf.Pixmap(data)
            except Exception:
                raise BadMarks(f"Page {number} needs a readable PNG image.") from None
            if not ink.alpha:
                raise BadMarks(f"Page {number} needs a PNG with transparency.")
            rect = page.rect
            if abs(ink.width * rect.height / (ink.height * rect.width) - 1) > 0.02:
                raise BadMarks(f"The PNG on page {number} does not match the displayed page's aspect ratio.")
            if not any(ink.samples[ink.n - 1::ink.n]):          # the last byte of each pixel is its alpha
                raise BadMarks(f"The picture for page {number} has no marks on it.")
            del ink
            annotations = [a for a in page.annot_xrefs() if a[1] != pymupdf.PDF_ANNOT_LINK]   # links draw no fill
            widgets |= any(kind == pymupdf.PDF_ANNOT_WIDGET for _, kind, _ in annotations)
            _mark(page, data, page.rotation, bool(annotations))
        incremental = pdf.can_save_incrementally()
        if incremental:
            pdf.save(working, incremental=True, encryption=pymupdf.PDF_ENCRYPT_KEEP, deflate=True)
        else:
            pdf.save(marked, encryption=pymupdf.PDF_ENCRYPT_KEEP, deflate=True)
    if incremental:
        working.rename(marked)
        _verify_prefix(original, marked)
    if marked.stat().st_size > limit:
        return {"status": "too_large", "message": f"The marked PDF is larger than {limit / 1024**2:g} MB."}
    _verify_and_render(original, marked, set(marks), count, widgets)
    return {"status": "incremental" if incremental else "full"}


if __name__ == "__main__":
    try:
        result = check(int(sys.argv[2])) if sys.argv[1] == "check" else main(int(sys.argv[1]), int(sys.argv[2]))
    except BadMarks as e:
        result = {"status": "bad_marks", "message": str(e)}
    except Unreadable as e:
        result = {"status": "unreadable", "message": str(e)}
    except Exception:
        result = {"status": "unreadable", "message": "The PDF could not be read, marked, or verified."}
    Path("result.json").write_text(json.dumps(result))
