"""Group PDF characters into text runs, independent of rotation.

CAD exports draw dimension text at 0/90/180/270 degrees and often place
tolerances as smaller stacked text next to the nominal. pdfplumber's word
grouping assumes horizontal text, so this module works from each character's
text matrix instead:

1. Find each character's writing direction from its matrix.
2. Express positions in a local frame: ``along`` the text and ``perp`` across it.
3. Cluster characters into lines, then split lines into runs at large gaps.
4. Merge stacked deviations (``+0.10`` over ``-0.05``) into the run on their left.

All boxes are returned in page coordinates with a top-left origin, in PDF points.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass

from manufac_ai.ingest.pdf import Char, Page

GAP_SPLIT = 0.9  # gap (in char heights) that ends a run
GAP_SPACE = 0.12  # gap that implies a missing space character
_DEVIATION = re.compile(r"^\s*[+\-−±]?\s*\d*[.,]?\d+\s*$")
_ENDS_NUMERIC = re.compile(r"\d\s*$")


@dataclass(frozen=True)
class Run:
    text: str
    page: int
    bbox: tuple[float, float, float, float]  # x0, top, x1, bottom
    angle: int  # degrees, counter-clockwise as read on the page, 0 = horizontal
    height: float
    along0: float
    along1: float
    perp: float
    stacked: tuple[str, ...] = ()  # merged stacked deviations, upper first
    # One box per character of ``text`` (None for inferred spaces), for splitting.
    boxes: tuple[tuple[float, float, float, float] | None, ...] = ()

    @property
    def full_text(self) -> str:
        return self.text + ("" if not self.stacked else " " + "/".join(self.stacked))

    def slice(self, start: int, end: int) -> Run | None:
        """Sub-run for ``text[start:end]`` with an exact box (needs ``boxes``)."""
        if self.stacked or len(self.boxes) != len(self.text):
            return None
        while start < end and self.text[start] == " ":
            start += 1
        while end > start and self.text[end - 1] == " ":
            end -= 1
        bs = [b for b in self.boxes[start:end] if b is not None]
        if not bs:
            return None
        bbox = (min(b[0] for b in bs), min(b[1] for b in bs), max(b[2] for b in bs),
                max(b[3] for b in bs))
        return Run(self.text[start:end], self.page, bbox, self.angle, self.height, self.along0,
                   self.along1, self.perp, (), self.boxes[start:end])


@dataclass
class _C:
    ch: Char
    ux: float
    uy: float
    along0: float
    along1: float
    perp: float
    height: float


def _direction(ch: Char) -> tuple[float, float, int]:
    a, b = ch.matrix[0], ch.matrix[1]
    n = math.hypot(a, b) or 1.0
    ux, uy = a / n, -b / n  # PDF y-up -> page y-down
    deg = round(math.degrees(math.atan2(-uy, ux)) / 5.0) * 5 % 360
    return ux, uy, int(deg)


def _local(ch: Char) -> _C:
    ux, uy, _ = _direction(ch)
    cx, cy = (ch.x0 + ch.x1) / 2, (ch.top + ch.bottom) / 2
    w, h = ch.x1 - ch.x0, ch.bottom - ch.top
    ext_along = abs(ux) * w + abs(uy) * h
    ext_perp = abs(uy) * w + abs(ux) * h
    along = cx * ux + cy * uy
    perp = cx * -uy + cy * ux
    return _C(ch, ux, uy, along - ext_along / 2, along + ext_along / 2, perp, ext_perp)


def _bbox(cs: list[_C]) -> tuple[float, float, float, float]:
    return (round(min(c.ch.x0 for c in cs), 2), round(min(c.ch.top for c in cs), 2),
            round(max(c.ch.x1 for c in cs), 2), round(max(c.ch.bottom for c in cs), 2))


def _make_run(cs: list[_C], page: int, angle: int) -> Run | None:
    chars: list[str] = []
    boxes: list[tuple[float, float, float, float] | None] = []

    def push(ch: str, box: tuple[float, float, float, float] | None) -> None:
        for sub in ch:  # ligatures can carry several characters
            if sub.isspace():
                if not chars or chars[-1] == " ":
                    continue
                chars.append(" ")
                boxes.append(None)
            else:
                chars.append(sub)
                boxes.append(box)

    prev: _C | None = None
    for c in cs:
        if prev is not None:
            gap = c.along0 - prev.along1
            if gap > GAP_SPACE * max(c.height, prev.height):
                push(" ", None)
        push(c.ch.text, (c.ch.x0, c.ch.top, c.ch.x1, c.ch.bottom))
        prev = c
    while chars and chars[-1] == " ":
        chars.pop()
        boxes.pop()
    if not chars:
        return None
    return Run("".join(chars), page, _bbox(cs), angle, max(c.height for c in cs),
               cs[0].along0, cs[-1].along1, sum(c.perp for c in cs) / len(cs), (), tuple(boxes))


def runs_for_page(page: Page) -> list[Run]:
    groups: dict[int, list[_C]] = {}
    for ch in page.chars:
        if not ch.text:
            continue
        _, _, deg = _direction(ch)
        groups.setdefault(deg, []).append(_local(ch))

    runs: list[Run] = []
    for deg, cs in groups.items():
        cs.sort(key=lambda c: (c.perp, c.along0))
        lines: list[list[_C]] = []
        for c in cs:
            for line in lines:
                ref = line[0]
                if abs(c.perp - ref.perp) < 0.45 * max(ref.height, c.height) and \
                        abs(c.height - ref.height) < 0.2 * ref.height:
                    line.append(c)
                    break
            else:
                lines.append([c])
        for line in lines:
            line.sort(key=lambda c: c.along0)
            current: list[_C] = []
            for c in line:
                if current and c.along0 - current[-1].along1 > GAP_SPLIT * current[-1].height:
                    if (r := _make_run(current, page.number, deg)) is not None:
                        runs.append(r)
                    current = []
                current.append(c)
            if current and (r := _make_run(current, page.number, deg)) is not None:
                runs.append(r)
    return merge_stacked(runs)


def merge_stacked(runs: list[Run]) -> list[Run]:
    """Attach small stacked deviation runs to the numeric run on their left."""
    used: set[int] = set()
    out: list[Run] = []
    for i, base in enumerate(runs):
        if i in used or not _ENDS_NUMERIC.search(base.text):
            continue
        devs = []
        for j, r in enumerate(runs):
            if j == i or j in used or r.angle != base.angle or r.page != base.page:
                continue
            if not _DEVIATION.match(r.text) or r.height > 0.9 * base.height:
                continue
            gap = r.along0 - base.along1
            if -0.2 * base.height <= gap <= 1.2 * base.height and \
                    abs(r.perp - base.perp) <= 0.8 * base.height:
                devs.append((j, r))
        if devs:
            devs.sort(key=lambda jr: jr[1].perp)  # smaller perp = higher on the text
            used.update(j for j, _ in devs)
            boxes = [base.bbox] + [r.bbox for _, r in devs]
            bbox = (min(b[0] for b in boxes), min(b[1] for b in boxes),
                    max(b[2] for b in boxes), max(b[3] for b in boxes))
            out.append(Run(base.text, base.page, bbox, base.angle, base.height, base.along0,
                           max(r.along1 for _, r in devs), base.perp,
                           tuple(r.text.strip() for _, r in devs)))
            used.add(i)
    out.extend(r for k, r in enumerate(runs) if k not in used)
    out.sort(key=lambda r: (r.page, round(r.bbox[1] / 4), r.bbox[0]))
    return out
