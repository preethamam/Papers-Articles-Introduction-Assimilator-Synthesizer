"""Facts read straight from a PDF, without any model."""
import threading
from dataclasses import dataclass

import pypdfium2 as pdfium
import pypdfium2.raw as pdfium_c

_lock = threading.Lock()  # PDFium is not thread-safe
SCAN_PAGES = 6
SCAN_COVER = 0.8  # share of the page covered by images
SCAN_CHARS = 100
GRID = 20


@dataclass(frozen=True)
class PdfInfo:
    pages: int
    scanned: bool


def inspect(path):
    """Page count, and whether the paper is a scan. Raises PdfiumError if the file can't be opened."""
    with _lock, pdfium.PdfDocument(path) as doc:
        count = len(doc)
        looked = min(count, SCAN_PAGES)
        scans = sum(_is_scan(doc[i]) for i in range(looked))
        return PdfInfo(count, looked > 0 and scans * 2 >= looked)


def _is_scan(page):
    """A scanned page is one big picture. It may still hold text, added later by OCR software."""
    if page.get_textpage().count_chars() < SCAN_CHARS:
        return True
    width, height = page.get_size()
    covered = set()  # squares of a grid, so that overlapping pictures are not counted twice
    for image in page.get_objects(filter=[pdfium_c.FPDF_PAGEOBJ_IMAGE], max_depth=1):
        left, bottom, right, top = image.get_bounds()
        for column in range(GRID):
            for row in range(GRID):
                x, y = (column + 0.5) * width / GRID, (row + 0.5) * height / GRID
                if left <= x <= right and bottom <= y <= top:
                    covered.add((column, row))
    return len(covered) >= SCAN_COVER * GRID * GRID


def stored_text(path, last_page):
    """The text stored in the PDF, up to and including last_page (counted from 1)."""
    with _lock, pdfium.PdfDocument(path) as doc:
        return "\n".join(doc[i].get_textpage().get_text_bounded() for i in range(min(last_page, len(doc))))
