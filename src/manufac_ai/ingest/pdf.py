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


@dataclass(frozen=True)
class PdfContent:
    sha256: str
    pages: tuple[Page, ...]
    metadata: dict[str, str] = field(default_factory=dict)

    @property
    def has_text(self) -> bool:
        return any(p.chars for p in self.pages)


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


def extract(data: bytes, *, max_pages: int = MAX_PAGES,
            timeout: float = PARSE_TIMEOUT_S) -> PdfContent:
    check_upload(data)
    pages, meta = _run(_extract_worker, (data, max_pages), timeout)
    return PdfContent(sha256(data), pages, meta)


def render_page_png(data: bytes, page_number: int, *, scale: float = 2.0,
                    timeout: float = RENDER_TIMEOUT_S) -> bytes:
    check_upload(data)
    return _run(_render_worker, (data, page_number - 1, scale), timeout)
