"""Synthetic, fully labelled engineering drawings (Technical Spec v0.2 §05).

Generates original parametric parts (rectangular plates with holes, a slot and a
corner radius), their ground-truth MIR requirements, and optional revision edits.
``render_pdf`` draws a vector PDF whose dimension-text bounding boxes match the
labels exactly, so parsers can be scored on precision/recall and localisation.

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
from manufac_ai.units import Unit

PAGE_W, PAGE_H = 842.0, 595.0  # A4 landscape, points
FONT, FONT_SIZE = "Helvetica", 9.0
SCALE = 2.0  # points per mm on the sheet
ORIGIN = (120.0, 140.0)  # plate lower-left corner on the page


@dataclass(frozen=True)
class Hole:
    x: Decimal
    y: Decimal
    d: Decimal
    tol: Decimal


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


def _d(x: float, places: int = 1) -> Decimal:
    return Decimal(f"{x:.{places}f}")


def random_plate(seed: int, part_id: str | None = None) -> PlateSpec:
    rng = random.Random(seed)
    length = _d(rng.choice(range(60, 201, 5)), 0)
    width = _d(rng.choice(range(40, 121, 5)), 0)
    n_holes = rng.randint(1, 4)
    holes = []
    margin = 12
    for i in range(n_holes):
        d = _d(rng.choice([3.2, 4.5, 5.5, 6.6, 8.0, 10.0, 12.0]))
        x = _d(margin + (float(length) - 2 * margin) * (i + 1) / (n_holes + 1), 1)
        y = _d(rng.uniform(margin, float(width) - margin), 1)
        holes.append(Hole(x, y, d, _d(rng.choice([0.05, 0.1, 0.2]), 2)))
    return PlateSpec(
        part_id=part_id or f"SYN-{seed:05d}", revision="A", length=length, width=width,
        thickness=_d(rng.choice([3, 4, 5, 6, 8, 10]), 0),
        corner_r=_d(rng.choice([2, 3, 5]), 0), general_tol=Decimal("0.2"),
        holes=tuple(holes), slot_w=_d(rng.choice([6, 8, 10]), 0),
        slot_l=_d(rng.choice([20, 25, 30]), 0),
        material=rng.choice(["AL6061-T6", "SS304", "S45C", "POM-C"]),
        finish=rng.choice(["Anodize clear", "Passivate", "Black oxide", "As machined"]),
        seed=seed)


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
        holes.append(Hole(spec.length - Decimal("10"), spec.width - Decimal("10"),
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
class Callout:
    req_id: str
    type: RequirementType
    text: str
    x: float  # text baseline-left on page
    y: float
    nominal: Decimal | None
    lower: Decimal | None
    upper: Decimal | None
    unit: Unit | None


def _text_width(text: str) -> float:
    try:
        from reportlab.pdfbase.pdfmetrics import stringWidth
        return float(stringWidth(text, FONT, FONT_SIZE))
    except ImportError:  # deterministic fallback; exact boxes need reportlab
        return 0.5 * FONT_SIZE * len(text)


def layout(spec: PlateSpec) -> list[Callout]:
    ox, oy = ORIGIN
    L, W = float(spec.length) * SCALE, float(spec.width) * SCALE
    gt = spec.general_tol
    c: list[Callout] = [
        Callout("D1", RequirementType.LINEAR, f"{spec.length} ±{gt}", ox + L / 2 - 20, oy - 28,
                spec.length, spec.length - gt, spec.length + gt, Unit.MM),
        Callout("D2", RequirementType.LINEAR, f"{spec.width} ±{gt}", ox - 70, oy + W / 2,
                spec.width, spec.width - gt, spec.width + gt, Unit.MM),
        Callout("D3", RequirementType.LINEAR, f"THK {spec.thickness} ±{gt}", ox + L + 30,
                oy + W + 30, spec.thickness, spec.thickness - gt, spec.thickness + gt, Unit.MM),
        Callout("D4", RequirementType.RADIUS, f"R{spec.corner_r} (4X)", ox + L + 8, oy + W + 8,
                spec.corner_r, spec.corner_r - gt, spec.corner_r + gt, Unit.MM),
        Callout("D5", RequirementType.LINEAR, f"SLOT {spec.slot_w} +0.1/0", ox + 10, oy + W + 22,
                spec.slot_w, spec.slot_w, spec.slot_w + Decimal("0.1"), Unit.MM),
    ]
    for i, h in enumerate(spec.holes, start=1):
        hx, hy = ox + float(h.x) * SCALE, oy + float(h.y) * SCALE
        c.append(Callout(f"H{i}", RequirementType.DIAMETER, f"Ø{h.d} ±{h.tol}", hx + 10, hy + 10,
                         h.d, h.d - h.tol, h.d + h.tol, Unit.MM))
    c.append(Callout("N1", RequirementType.MATERIAL, f"MATERIAL: {spec.material}",
                     PAGE_W - 260, 70, None, None, None, None))
    c.append(Callout("N2", RequirementType.FINISH, f"FINISH: {spec.finish}",
                     PAGE_W - 260, 56, None, None, None, None))
    c.append(Callout("N3", RequirementType.NOTE,
                     f"UNLESS OTHERWISE SPECIFIED: DIMENSIONS IN MM, TOL ±{gt}",
                     PAGE_W - 260, 42, None, None, None, None))
    return c


def _bbox(c: Callout) -> tuple[float, float, float, float]:
    # reportlab uses bottom-left origin; convert to top-left like most PDF parsers.
    w = _text_width(c.text)
    top = PAGE_H - (c.y + FONT_SIZE * 0.8)
    bottom = PAGE_H - (c.y - FONT_SIZE * 0.22)
    return (round(c.x, 2), round(top, 2), round(c.x + w, 2), round(bottom, 2))


def labels(spec: PlateSpec, document_hash: str, tenant: str = "synthetic") -> dict:
    reqs = [
        Requirement(
            id=c.req_id, type=c.type, original_text=c.text, nominal=c.nominal, lower=c.lower,
            upper=c.upper, unit=c.unit,
            source=SourceRef(document_hash=document_hash, page=1, bbox=_bbox(c)),
            confidence=1.0, provenance=Provenance.APPROVED,
            reviewer_state=ReviewerState.APPROVED)
        for c in layout(spec)
    ]
    part = PartRevision(tenant_id=tenant, job_id=f"job-{spec.part_id}", part_id=spec.part_id,
                        revision=spec.revision, source_hash=document_hash, units=Unit.MM,
                        parser_version="synthetic-ground-truth/0.1")
    return {"part": part.model_dump(mode="json"),
            "requirements": [r.model_dump(mode="json") for r in reqs],
            "generator": {"seed": spec.seed, "edits": list(spec.edits)}}


def render_pdf(spec: PlateSpec, path: Path) -> str:
    """Render the drawing; returns the sha256 of the written PDF."""
    from reportlab.lib.pagesizes import landscape
    from reportlab.pdfgen import canvas

    path.parent.mkdir(parents=True, exist_ok=True)
    cv = canvas.Canvas(str(path), pagesize=landscape((PAGE_H, PAGE_W)), invariant=1)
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
    cv.line(ox - 15, oy, ox - 15, oy + W)  # width dimension line
    cv.rect(PAGE_W - 270, 30, 250, 70)  # title block
    cv.setFont(FONT, FONT_SIZE)
    for c in layout(spec):
        cv.drawString(c.x, c.y, c.text)
    cv.drawString(PAGE_W - 260, 84, f"PART {spec.part_id}  REV {spec.revision}  (SYNTHETIC)")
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
