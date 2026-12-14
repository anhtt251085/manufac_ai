"""Safe PDF intake (Technical Spec v0.2 §03 ingest, E7 malicious-file limits).

Untrusted files are checked for size and type, then parsed and rendered in a
separate process with a timeout, so a hostile or pathological PDF cannot hang or
crash the server. Nothing in this module makes network calls.
"""

from __future__ import annotations

import hashlib
import io
import multiprocessing as mp
import queue
import re
import time
from dataclasses import dataclass, field
from typing import Any

MAX_BYTES = 25 * 1024 * 1024
MAX_PAGES = 20
PARSE_TIMEOUT_S = 60.0
RENDER_TIMEOUT_S = 30.0
MAX_RENDER_PIXELS = 40_000_000


class IntakeError(ValueError):
    """The file is rejected. The message is safe to show to the user."""


@dataclass(frozen=True)
class Char:
    text: str
    x0: float
    top: float
    x1: float
    bottom: float
    matrix: tuple[float, float, float, float, float, float]
    size: float


@dataclass(frozen=True)
class Page:
    number: int  # 1-based
    width: float
    height: float
    rotation: int
    chars: tuple[Char, ...]
    line_count: int = 0  # vector strokes; 0 with no chars suggests a scan
    ocr: bool = False  # chars came from OCR of a rendered image, not the text layer


@dataclass(frozen=True)
class PdfContent:
    sha256: str
    pages: tuple[Page, ...]
    metadata: dict[str, str] = field(default_factory=dict)

    @property
    def has_text(self) -> bool:
        return any(p.chars for p in self.pages)

    @property
    def ocr_pages(self) -> tuple[int, ...]:
        return tuple(p.number for p in self.pages if p.ocr)


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def check_upload(data: bytes, *, max_bytes: int = MAX_BYTES) -> None:
    if not data:
        raise IntakeError("empty file")
    if len(data) > max_bytes:
        raise IntakeError(f"file is larger than {max_bytes // (1024 * 1024)} MB")
    if not data[:1024].lstrip().startswith(b"%PDF-"):
        raise IntakeError("not a PDF file")


# ----------------------------------------------------------- worker functions
def _extract_worker(data: bytes, max_pages: int, out: Any) -> None:
    try:
        import pdfplumber

        pages = []
        with pdfplumber.open(io.BytesIO(data)) as pdf:
            if len(pdf.pages) > max_pages:
                out.put(("error", f"PDF has {len(pdf.pages)} pages; the limit is {max_pages}"))
                return
            meta = {str(k): str(v)[:200] for k, v in (pdf.metadata or {}).items()}
            for i, p in enumerate(pdf.pages, start=1):
                chars = tuple(
                    Char(c["text"], float(c["x0"]), float(c["top"]), float(c["x1"]),
                         float(c["bottom"]), tuple(float(v) for v in c["matrix"]),
                         float(c.get("size") or 0.0))
                    for c in p.chars)
                pages.append(Page(i, float(p.width), float(p.height), int(p.rotation or 0),
                                  chars, len(p.lines) + len(p.curves) + len(p.rects)))
        out.put(("ok", (tuple(pages), meta)))
    except Exception as exc:  # report, never crash the parent
        out.put(("error", f"could not read PDF: {type(exc).__name__}"))


def _render_worker(data: bytes, page_index: int, scale: float, out: Any) -> None:
    try:
        import pypdfium2 as pdfium

        pdf = pdfium.PdfDocument(data)
        page = pdf[page_index]
        w, h = page.get_size()
        if w * h * scale * scale > MAX_RENDER_PIXELS:
            scale = (MAX_RENDER_PIXELS / (w * h)) ** 0.5
        img = page.render(scale=scale).to_pil()
        buf = io.BytesIO()
        img.save(buf, format="PNG", optimize=True)
        out.put(("ok", buf.getvalue()))
    except Exception as exc:
        out.put(("error", f"could not render page: {type(exc).__name__}"))


def _run(target: Any, args: tuple[Any, ...], timeout: float) -> Any:
    ctx = mp.get_context("spawn")
    q = ctx.Queue()
    proc = ctx.Process(target=target, args=(*args, q), daemon=True)
    proc.start()
    deadline = time.monotonic() + timeout
    try:
        while True:
            try:
                status, payload = q.get(timeout=0.2)
                break
            except queue.Empty:
                if not proc.is_alive() and q.empty():
                    raise IntakeError("PDF processing failed") from None
                if time.monotonic() > deadline:
                    raise IntakeError("PDF processing timed out") from None
    finally:
        proc.join(timeout=2)
        if proc.is_alive():
            proc.kill()
    if status != "ok":
        raise IntakeError(payload)
    return payload


def extract(data: bytes, *, max_pages: int = MAX_PAGES, timeout: float = PARSE_TIMEOUT_S,
            ocr: bool = True) -> PdfContent:
    """Extract text with coordinates. Pages without a text layer are OCR'd when
    ``ocr`` is set and Tesseract is installed; such pages are marked ``ocr=True``."""
    check_upload(data)
    pages, meta = _run(_extract_worker, (data, max_pages), timeout)
    if ocr and ocr_available():
        out = []
        for p in pages:
            if not p.chars:
                chars = _run(_ocr_worker, (data, p.number - 1), OCR_TIMEOUT_S)
                p = Page(p.number, p.width, p.height, p.rotation, chars, p.line_count, True)
            out.append(p)
        pages = tuple(out)
    return PdfContent(sha256(data), pages, meta)


# ------------------------------------------------------------------------ OCR
OCR_TIMEOUT_S = 120.0
OCR_DPI = 300
OCR_MIN_CONF = 45.0


def ocr_available() -> bool:
    import shutil

    if shutil.which("tesseract") is None:
        return False
    try:
        import pytesseract  # noqa: F401
    except ImportError:
        return False
    return True


def _ocr_words(img: Any, lang: str) -> list[tuple[str, float, float, float, float, float]]:
    """Words as (text, conf, x0, y0, x1, y1) in image pixels.

    Words on one Tesseract line share the line's top and bottom, so character
    heights are uniform along a line (parentheses and digits differ otherwise).
    A leading ``+`` that has a separate bar under it is read as ``±``.
    """
    import pytesseract

    d = pytesseract.image_to_data(img, lang=lang, config="--psm 11",
                                  output_type=pytesseract.Output.DICT)
    raw = []
    lines: dict[tuple[int, int, int], list[float]] = {}
    for i, text in enumerate(d["text"]):
        text = (text or "").strip()
        conf = float(d["conf"][i])
        if not text or conf < OCR_MIN_CONF:
            continue
        x, y, w, h = d["left"][i], d["top"][i], d["width"][i], d["height"][i]
        key = (d["block_num"][i], d["par_num"][i], d["line_num"][i])
        span = lines.setdefault(key, [float(y), float(y + h)])
        span[0], span[1] = min(span[0], y), max(span[1], y + h)
        raw.append((key, text, conf, float(x), float(x + w)))
    words = []
    for key, text, conf, x0, x1 in raw:
        y0, y1 = lines[key]
        if "+" in text:
            text = _fix_plus_minus(img, text, x0, y0, x1, y1)
        # Tesseract reads the diameter sign as "@" or "©"; before a number it is Ø.
        text = re.sub(r"^[@©](?=\d)", "Ø", text)
        words.append((text, conf, x0, y0, x1, y1))
    return words


def _fix_plus_minus(img: Any, text: str, x0: float, y0: float, x1: float, y1: float) -> str:
    """Tesseract often reads ``±`` as ``+``. Look at each ``+`` glyph's pixels: a
    ``±`` has a horizontal bar below the cross, separated by a blank row."""
    import numpy as np

    h = y1 - y0
    pad = int(h * 0.25)
    crop = np.asarray(img.convert("L").crop((int(x0), int(y0), int(x1) + 1,
                                             int(y1) + pad + 1)))
    dark = crop < 128
    cols = dark.any(axis=0)
    # Split the word image into glyph column groups.
    groups: list[tuple[int, int]] = []
    start = None
    for x, on in enumerate(cols):
        if on and start is None:
            start = x
        elif not on and start is not None:
            groups.append((start, x))
            start = None
    if start is not None:
        groups.append((start, len(cols)))
    out = list(text)
    for k, ch in enumerate(text):
        if ch != "+":
            continue
        if len(groups) == len(text) or (k == 0 and groups):
            a, b = groups[k]
        else:
            continue  # cannot align glyphs to characters; leave the reading as it is
        rows = dark[:, a:b].any(axis=1)
        bands, prev = 0, False
        for on in rows:
            if on and not prev:
                bands += 1
            prev = on
        if bands == 2:
            out[k] = "±"
    return "".join(out)


def _ocr_worker(data: bytes, page_index: int, out: Any) -> None:
    """Render one page and OCR it at 0° and 90°; returns pseudo-characters.

    Each word box is divided evenly between its characters. Positions are in PDF
    points with a top-left origin, like the text layer.
    """
    try:
        import pypdfium2 as pdfium
        import pytesseract

        pdf = pdfium.PdfDocument(data)
        page = pdf[page_index]
        w_pt, h_pt = page.get_size()
        scale = OCR_DPI / 72
        if w_pt * h_pt * scale * scale > MAX_RENDER_PIXELS:
            scale = (MAX_RENDER_PIXELS / (w_pt * h_pt)) ** 0.5
        img = page.render(scale=scale, grayscale=True).to_pil()
        langs = set(pytesseract.get_languages(config=""))
        lang = "+".join(x for x in ("eng", "vie") if x in langs) or "eng"
        H = img.height

        chars: list[Char] = []
        boxes0: list[tuple[float, float, float, float]] = []
        for text, _conf, x0, y0, x1, y1 in _ocr_words(img, lang):
            boxes0.append((x0, y0, x1, y1))
            cw = (x1 - x0) / len(text)
            size = (y1 - y0) / scale
            for k, ch in enumerate(text):
                cx0 = (x0 + k * cw) / scale
                chars.append(Char(ch, cx0, y0 / scale, cx0 + cw / scale, y1 / scale,
                                  (size, 0.0, 0.0, size, cx0, (H - y1) / scale), size))

        # Text reading bottom-to-top: rotate the image 90° clockwise so it is horizontal.
        rot = img.rotate(-90, expand=True)
        for text, _conf, rx0, ry0, rx1, ry1 in _ocr_words(rot, lang):
            # rotated (x', y') -> original (x = y', y = H - x')
            ox0, ox1, oy0, oy1 = ry0, ry1, H - rx1, H - rx0
            if any(_overlap((ox0, oy0, ox1, oy1), b) > 0.3 for b in boxes0):
                continue
            ch_len = (rx1 - rx0) / len(text)
            size = (ry1 - ry0) / scale
            for k, ch in enumerate(text):
                top = (H - (rx0 + (k + 1) * ch_len)) / scale
                bottom = (H - (rx0 + k * ch_len)) / scale
                chars.append(Char(ch, ox0 / scale, top, ox1 / scale, bottom,
                                  (0.0, size, -size, 0.0, ox1 / scale, (H - bottom) / scale),
                                  size))
        out.put(("ok", tuple(chars)))
    except Exception as exc:
        out.put(("error", f"could not OCR page: {type(exc).__name__}"))


def _overlap(a: tuple[float, float, float, float], b: tuple[float, float, float, float]) -> float:
    ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = ix * iy
    area = min((a[2] - a[0]) * (a[3] - a[1]), (b[2] - b[0]) * (b[3] - b[1])) or 1.0
    return inter / area


def render_page_png(data: bytes, page_number: int, *, scale: float = 2.0,
                    timeout: float = RENDER_TIMEOUT_S) -> bytes:
    check_upload(data)
    return _run(_render_worker, (data, page_number - 1, scale), timeout)
