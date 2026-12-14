"""Synthetic, fully labelled engineering drawings (Technical Spec v0.2 §05).

Generates original parametric parts (rectangular plates with holes, a slot, a
corner radius and an optional chamfer angle), their ground-truth MIR
requirements, and labelled revision edits. ``render_pdf`` draws a vector PDF;
the label boxes are computed from font metrics, independently of the parser, so
the parser can be scored on detection, field values and localisation (E1).

Styles vary per seed, like real CAD exports do: rotated dimensions, stacked or
asymmetric tolerances, limit dimensions, ``nX`` counts, ISO 2768 title blocks
with untoleranced dimensions, and title-block noise that must be ignored.

Synthetic scores are NOT factory accuracy and must never be presented as such.
"""

from __future__ import annotations

import hashlib
import json
import random
from dataclasses import dataclass, field, replace
from decimal import Decimal
from pathlib import Path

from manufac_ai.mir.models import (
    PartRevision,
    Provenance,
    Requirement,
    RequirementType,
    ReviewerState,
    SourceRef,
)
from manufac_ai.parse.grammar import ISO2768_LINEAR, ISO2768_RADIUS, _lookup
from manufac_ai.units import Unit

PAGE_W, PAGE_H = 842.0, 595.0  # A4 landscape, points
FONT, FONT_SIZE, SMALL = "Helvetica", 9.0, 6.0
ASCENT, DESCENT = 0.79, 0.21  # Helvetica glyph box as reported by pdfminer
SCALE = 2.0  # points per mm on the sheet
ORIGIN = (120.0, 140.0)  # plate lower-left corner on the page (PDF coordinates)


@dataclass(frozen=True)
class Hole:
    x: Decimal
    y: Decimal
    d: Decimal
    tol: Decimal
    style: str = "pm"  # pm | stacked | limit


@dataclass(frozen=True)
class PlateSpec:
    part_id: str
    revision: str
    length: Decimal
    width: Decimal
    thickness: Decimal
    corner_r: Decimal
    general_tol: Decimal
    holes: tuple[Hole, ...]
    slot_w: Decimal
    slot_l: Decimal
    material: str
    finish: str
    seed: int
    edits: tuple[str, ...] = field(default=())
    general_class: str | None = None  # ISO 2768 class instead of a ± value
    rotate_width: bool = False
    chamfer_angle: Decimal | None = None
    hole_count_style: bool = False  # draw identical holes once as "nX Ø.."


def _d(x: float, places: int = 1) -> Decimal:
    return Decimal(f"{x:.{places}f}")


def random_plate(seed: int, part_id: str | None = None) -> PlateSpec:
    rng = random.Random(seed)
    length = _d(rng.choice(range(60, 201, 5)), 0)
    width = _d(rng.choice(range(40, 121, 5)), 0)
    # Keep callouts apart: about 30 mm of plate length per hole callout.
    n_holes = rng.randint(1, max(1, min(4, (int(length) - 24) // 30)))
    holes = []
    margin = 12
    for i in range(n_holes):
        d = _d(rng.choice([3.2, 4.5, 5.5, 6.6, 8.0, 10.0, 12.0]))
        x = _d(margin + (float(length) - 2 * margin) * (i + 1) / (n_holes + 1), 1)
        y = _d(rng.uniform(margin, float(width) - margin - 12), 1)
        holes.append(Hole(x, y, d, _d(rng.choice([0.05, 0.1, 0.2]), 2),
                          rng.choice(["pm", "pm", "stacked", "limit"])))
    return PlateSpec(
        part_id=part_id or f"SYN-{seed:05d}", revision="A", length=length, width=width,
        thickness=_d(rng.choice([3, 4, 5, 6, 8, 10]), 0),
        corner_r=_d(rng.choice([2, 3, 5]), 0), general_tol=Decimal("0.2"),
        holes=tuple(holes), slot_w=_d(rng.choice([6, 8, 10]), 0),
        slot_l=_d(rng.choice([20, 25, 30]), 0),
        material=rng.choice(["AL6061-T6", "SS304", "S45C", "POM-C"]),
        finish=rng.choice(["Anodize clear", "Passivate", "Black oxide", "As machined"]),
        seed=seed,
        general_class=rng.choice([None, None, "m", "f"]),
        rotate_width=rng.random() < 0.5,
        chamfer_angle=rng.choice([None, Decimal("30"), Decimal("45")]),
    )


def apply_revision_edit(spec: PlateSpec, seed: int) -> PlateSpec:
    """Return revision B with one random, labelled edit (FR03 test material)."""
    rng = random.Random(seed)
    kind = rng.choice(["tolerance", "nominal", "add_hole", "remove_hole", "material"])
    holes = list(spec.holes)
    if kind == "remove_hole" and len(holes) < 2:
        kind = "nominal"
    if kind == "tolerance":
        i = rng.randrange(len(holes))
        holes[i] = replace(holes[i], tol=Decimal("0.02") if holes[i].tol != Decimal("0.02")
                           else Decimal("0.05"))
        new = replace(spec, holes=tuple(holes))
    elif kind == "nominal":
        new = replace(spec, length=spec.length + Decimal("5"))
    elif kind == "add_hole":
        holes.append(Hole(spec.length - Decimal("10"), spec.width - Decimal("25"),
                          Decimal("4.5"), Decimal("0.1")))
        new = replace(spec, holes=tuple(holes))
    elif kind == "remove_hole":
        holes.pop()
        new = replace(spec, holes=tuple(holes))
    else:
        new = replace(spec, material="SS316" if spec.material != "SS316" else "SS304")
    return replace(new, revision="B", edits=(*spec.edits, kind))


# ------------------------------------------------------------- labels/layout
@dataclass(frozen=True)
class Piece:
    text: str
    x: float  # baseline start, PDF coordinates
    y: float
    size: float = FONT_SIZE
    angle: int = 0  # 0 or 90


@dataclass(frozen=True)
class Callout:
    req_id: str
    type: RequirementType
    pieces: tuple[Piece, ...]
    nominal: Decimal | None
    lower: Decimal | None
    upper: Decimal | None
    unit: Unit | None
    quantity: int = 1
    inferred: bool = False

    @property
    def text(self) -> str:
        base, *stack = self.pieces
        return base.text + ("" if not stack else " " + "/".join(p.text for p in stack))


def _text_width(text: str, size: float = FONT_SIZE) -> float:
    try:
        from reportlab.pdfbase.pdfmetrics import stringWidth
        return float(stringWidth(text, FONT, size))
    except ImportError:  # deterministic fallback; exact boxes need reportlab
        return 0.5 * size * len(text)


def _piece_box(p: Piece) -> tuple[float, float, float, float]:
    w = _text_width(p.text, p.size)
    if p.angle == 90:
        return (p.x - ASCENT * p.size, PAGE_H - (p.y + w), p.x + DESCENT * p.size, PAGE_H - p.y)
    return (p.x, PAGE_H - (p.y + ASCENT * p.size), p.x + w, PAGE_H - (p.y - DESCENT * p.size))


def _bbox(c: Callout) -> tuple[float, float, float, float]:
    boxes = [_piece_box(p) for p in c.pieces]
    return (round(min(b[0] for b in boxes), 2), round(min(b[1] for b in boxes), 2),
            round(max(b[2] for b in boxes), 2), round(max(b[3] for b in boxes), 2))


def _dim(spec: PlateSpec, rid: str, rtype: RequirementType, prefix: str, nominal: Decimal,
         x: float, y: float, *, angle: int = 0, qty_suffix: str = "",
         quantity: int = 1) -> Callout:
    """A dimension that uses the drawing's general tolerance."""
    if spec.general_class:
        table = ISO2768_RADIUS if rtype is RequirementType.RADIUS else ISO2768_LINEAR
        tol = _lookup(table, spec.general_class, nominal)
        assert tol is not None
        text = f"{prefix}{nominal}{qty_suffix}"
        return Callout(rid, rtype, (Piece(text, x, y, angle=angle),), nominal, nominal - tol,
                       nominal + tol, Unit.MM, quantity, inferred=True)
    gt = spec.general_tol
    text = f"{prefix}{nominal} ±{gt}{qty_suffix}"
    return Callout(rid, rtype, (Piece(text, x, y, angle=angle),), nominal, nominal - gt,
                   nominal + gt, Unit.MM, quantity)


def layout(spec: PlateSpec) -> list[Callout]:
    ox, oy = ORIGIN
    L, W = float(spec.length) * SCALE, float(spec.width) * SCALE
    c: list[Callout] = [
        _dim(spec, "D1", RequirementType.LINEAR, "", spec.length, ox + L / 2 - 20, oy - 28),
        _dim(spec, "D2", RequirementType.LINEAR, "", spec.width,
             *((ox - 22, oy + W / 2 - 15) if spec.rotate_width else (ox - 75, oy + W / 2)),
             angle=90 if spec.rotate_width else 0),
        _dim(spec, "D3", RequirementType.LINEAR, "THK ", spec.thickness, ox + L + 30,
             oy + W + 30),
        _dim(spec, "D4", RequirementType.RADIUS, "R", spec.corner_r, ox + L + 8, oy + W + 8,
             qty_suffix=" (4X)", quantity=4),
        Callout("D5", RequirementType.LINEAR,
                (Piece(f"SLOT {spec.slot_w} +0.1/0", ox + 10, oy + W + 22),),
                spec.slot_w, spec.slot_w, spec.slot_w + Decimal("0.1"), Unit.MM),
    ]
    if spec.chamfer_angle is not None:
        a = spec.chamfer_angle
        c.append(Callout("D6", RequirementType.ANGLE,
                         (Piece(f"{a}° ±0.5°", ox + L + 30, oy - 20),),
                         a, a - Decimal("0.5"), a + Decimal("0.5"), Unit.DEG))
    for i, h in enumerate(spec.holes, start=1):
        hx = ox + float(h.x) * SCALE + 6
        hy = oy + float(h.y) * SCALE + (10 if i % 2 else -16)
        lo, hi = h.d - h.tol, h.d + h.tol
        if h.style == "stacked":
            # Asymmetric: +tol / -tol/2, drawn as small stacked text.
            lo = h.d - h.tol / 2
            base = Piece(f"Ø{h.d}", hx, hy)
            bx = hx + _text_width(base.text) + 2
            pieces = (base, Piece(f"+{h.tol}", bx, hy + 3.5, SMALL),
                      Piece(f"-{h.tol / 2}", bx, hy - 2.5, SMALL))
            c.append(Callout(f"H{i}", RequirementType.DIAMETER, pieces, h.d, lo, hi, Unit.MM))
        elif h.style == "limit":
            c.append(Callout(f"H{i}", RequirementType.DIAMETER,
                             (Piece(f"Ø{lo}-{hi}", hx, hy),), None, lo, hi, Unit.MM))
        else:
            c.append(Callout(f"H{i}", RequirementType.DIAMETER,
                             (Piece(f"Ø{h.d} ±{h.tol}", hx, hy),), h.d, lo, hi, Unit.MM))
    tx = PAGE_W - 290
    c.append(Callout("N1", RequirementType.MATERIAL,
                     (Piece(f"MATERIAL: {spec.material}", tx, 70),), None, None, None, None))
    c.append(Callout("N2", RequirementType.FINISH,
                     (Piece(f"FINISH: {spec.finish}", tx, 56),), None, None, None, None))
    note = (f"GENERAL TOLERANCES ISO 2768-{spec.general_class}" if spec.general_class
            else f"UNLESS OTHERWISE SPECIFIED: TOL ±{spec.general_tol}")
    c.append(Callout("N3", RequirementType.NOTE, (Piece(note, tx, 42),), None, None, None, None))
    c.append(Callout("N4", RequirementType.NOTE, (Piece("DIMENSIONS IN MM", tx, 28),),
                     None, None, None, None))
    return c


# Text that is on the drawing but is not a requirement; the parser must ignore it.
def distractors(spec: PlateSpec) -> list[Piece]:
    tx = PAGE_W - 290
    return [Piece(f"PART {spec.part_id}  REV {spec.revision}  (SYNTHETIC)", tx, 84),
            Piece("SCALE 1:2", tx + 195, 70), Piece("SHEET 1 OF 1", tx + 195, 56),
            Piece(f"DRAWN 2026-12-{1 + spec.seed % 28:02d}", tx + 195, 28)]


def labels(spec: PlateSpec, document_hash: str, tenant: str = "synthetic") -> dict:
    reqs = [
        Requirement(
            id=c.req_id, type=c.type, original_text=c.text, nominal=c.nominal, lower=c.lower,
            upper=c.upper, unit=c.unit, quantity=c.quantity,
            source=SourceRef(document_hash=document_hash, page=1, bbox=_bbox(c)),
            confidence=1.0, provenance=Provenance.APPROVED,
            reviewer_state=ReviewerState.APPROVED)
        for c in layout(spec)
    ]
    part = PartRevision(tenant_id=tenant, job_id=f"job-{spec.part_id}", part_id=spec.part_id,
                        revision=spec.revision, source_hash=document_hash, units=Unit.MM,
                        parser_version="synthetic-ground-truth/0.2")
    return {"part": part.model_dump(mode="json"),
            "requirements": [r.model_dump(mode="json") for r in reqs],
            "inferred_ids": [c.req_id for c in layout(spec) if c.inferred],
            "generator": {"seed": spec.seed, "edits": list(spec.edits),
                          "general_class": spec.general_class,
                          "rotate_width": spec.rotate_width}}


def _draw(cv, p: Piece) -> None:
    cv.setFont(FONT, p.size)
    if p.angle:
        cv.saveState()
        cv.translate(p.x, p.y)
        cv.rotate(p.angle)
        cv.drawString(0, 0, p.text)
        cv.restoreState()
    else:
        cv.drawString(p.x, p.y, p.text)


def render_pdf(spec: PlateSpec, path: Path) -> str:
    """Render the drawing; returns the sha256 of the written PDF."""
    from reportlab.pdfgen import canvas

    path.parent.mkdir(parents=True, exist_ok=True)
    cv = canvas.Canvas(str(path), pagesize=(PAGE_W, PAGE_H), invariant=1)
    cv.setTitle(f"{spec.part_id} rev {spec.revision} (synthetic)")
    ox, oy = ORIGIN
    L, W = float(spec.length) * SCALE, float(spec.width) * SCALE
    cv.setLineWidth(0.8)
    cv.roundRect(ox, oy, L, W, float(spec.corner_r) * SCALE)
    for h in spec.holes:
        cv.circle(ox + float(h.x) * SCALE, oy + float(h.y) * SCALE, float(h.d) * SCALE / 2)
    sw, sl = float(spec.slot_w) * SCALE, float(spec.slot_l) * SCALE
    cv.roundRect(ox + 10, oy + W - sw - 10, sl, sw, sw / 2)
    cv.setLineWidth(0.3)
    cv.line(ox, oy - 15, ox + L, oy - 15)  # length dimension line
    cv.line(ox - 30, oy, ox - 30, oy + W)  # width dimension line
    cv.rect(PAGE_W - 300, 20, 285, 80)  # title block
    for c in layout(spec):
        for p in c.pieces:
            _draw(cv, p)
    for p in distractors(spec):
        _draw(cv, p)
    cv.showPage()
    cv.save()
    return hashlib.sha256(path.read_bytes()).hexdigest()


def generate(out_dir: Path, count: int, *, seed: int = 0, with_revisions: bool = True,
             pdf: bool = True) -> list[Path]:
    """Write ``count`` parts (+ rev B) as PDF + ``.labels.json``. Deterministic per seed."""
    written: list[Path] = []
    for i in range(count):
        a = random_plate(seed + i)
        specs = [a] + ([apply_revision_edit(a, seed + 10_000 + i)] if with_revisions else [])
        for s in specs:
            stem = out_dir / f"{s.part_id}_rev{s.revision}"
            if pdf:
                digest = render_pdf(s, stem.with_suffix(".pdf"))
            else:
                digest = hashlib.sha256(repr(s).encode()).hexdigest()
            lab = stem.with_suffix(".labels.json")
            lab.parent.mkdir(parents=True, exist_ok=True)
            lab.write_text(json.dumps(labels(s, digest), indent=2, ensure_ascii=False) + "\n",
                           encoding="utf-8")
            written.append(lab)
    return written


def scan_pdf(pdf: bytes, seed: int, *, dpi: int = 200, skew_deg: float = 0.4,
             noise: float = 0.04) -> bytes:
    """Simulate a scan: render to grey pixels, add skew, blur and speckle, and wrap
    the image in an image-only PDF of the same page size (no text layer)."""
    import io
    import random

    import pypdfium2 as pdfium
    from PIL import Image, ImageFilter
    from reportlab.lib.utils import ImageReader
    from reportlab.pdfgen import canvas

    rng = random.Random(seed)
    page = pdfium.PdfDocument(pdf)[0]
    w_pt, h_pt = page.get_size()
    img = page.render(scale=dpi / 72, grayscale=True).to_pil().convert("L")
    img = img.rotate(rng.uniform(-skew_deg, skew_deg), resample=Image.BICUBIC, fillcolor=255)
    img = img.filter(ImageFilter.GaussianBlur(radius=rng.uniform(0.3, 0.8)))
    px = img.load()
    for _ in range(int(img.width * img.height * noise / 100)):
        x, y = rng.randrange(img.width), rng.randrange(img.height)
        px[x, y] = rng.choice((0, 255))
    buf = io.BytesIO()
    cv = canvas.Canvas(buf, pagesize=(w_pt, h_pt), invariant=1)
    cv.drawImage(ImageReader(img), 0, 0, width=w_pt, height=h_pt)
    cv.showPage()
    cv.save()
    return buf.getvalue()
