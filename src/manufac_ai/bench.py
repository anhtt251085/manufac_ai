"""Parser benchmark against labelled drawings (Technical Spec v0.2 E1/E2).

Matching: each predicted requirement is paired with at most one label by box
overlap (IoU >= ``iou_min``), greedily by best overlap. Then each labelled field
is compared exactly (Decimal equality, so ``6.50`` == ``6.5`` but ``6.5`` != ``6.6``).

Reported, in the spec's terms:

* detection precision / recall (requirements found vs labelled);
* exact field precision = correct fields / predicted fields;
* field recall = correct fields / labelled fields;
* unit errors (must be zero) and inferred-but-not-flagged (must be zero).

On synthetic data these numbers measure parser regressions only; they are not
factory accuracy.
"""

from __future__ import annotations

import json
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from manufac_ai.ingest.pdf import extract
from manufac_ai.mir.models import Provenance, Requirement, ReviewerState
from manufac_ai.parse.drawing import UnitsNotFound, parse_drawing
from manufac_ai.units import Unit

FIELDS = ("type", "nominal", "lower", "upper", "unit", "quantity")


def iou(a: tuple[float, ...], b: tuple[float, ...]) -> float:
    ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = ix * iy
    union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / union if union > 0 else 0.0


@dataclass
class Score:
    labelled: int = 0
    predicted: int = 0
    matched: int = 0
    fields_labelled: int = 0
    fields_predicted: int = 0
    fields_correct: int = 0
    unit_errors: int = 0
    unflagged_inferred: int = 0
    per_field_correct: dict[str, int] = field(default_factory=lambda: dict.fromkeys(FIELDS, 0))
    per_field_total: dict[str, int] = field(default_factory=lambda: dict.fromkeys(FIELDS, 0))
    errors: list[str] = field(default_factory=list)

    def add(self, other: Score) -> None:
        for k in ("labelled", "predicted", "matched", "fields_labelled", "fields_predicted",
                  "fields_correct", "unit_errors", "unflagged_inferred"):
            setattr(self, k, getattr(self, k) + getattr(other, k))
        for f in FIELDS:
            self.per_field_correct[f] += other.per_field_correct[f]
            self.per_field_total[f] += other.per_field_total[f]
        self.errors.extend(other.errors)

    @staticmethod
    def _ratio(a: int, b: int) -> float:
        return round(a / b, 4) if b else 1.0

    def summary(self) -> dict[str, object]:
        return {
            "detection_precision": self._ratio(self.matched, self.predicted),
            "detection_recall": self._ratio(self.matched, self.labelled),
            "field_precision": self._ratio(self.fields_correct, self.fields_predicted),
            "field_recall": self._ratio(self.fields_correct, self.fields_labelled),
            "per_field_accuracy": {f: self._ratio(self.per_field_correct[f],
                                                  self.per_field_total[f]) for f in FIELDS},
            "unit_errors": self.unit_errors,
            "unflagged_inferred": self.unflagged_inferred,
            "labelled": self.labelled, "predicted": self.predicted, "matched": self.matched,
        }


def _present(r: Requirement, f: str) -> bool:
    return getattr(r, f) is not None


def score(pred: list[Requirement], gold: list[Requirement], *, inferred_ids: set[str] = frozenset(),
          iou_min: float = 0.5, name: str = "") -> Score:
    s = Score(labelled=len(gold), predicted=len(pred))
    pairs = sorted(((iou(p.source.bbox, g.source.bbox), i, j)
                    for i, p in enumerate(pred) for j, g in enumerate(gold)
                    if p.source.page == g.source.page and p.source.bbox and g.source.bbox),
                   reverse=True)
    used_p: set[int] = set()
    used_g: set[int] = set()
    for ov, i, j in pairs:
        if ov < iou_min or i in used_p or j in used_g:
            continue
        used_p.add(i)
        used_g.add(j)
        s.matched += 1
        p, g = pred[i], gold[j]
        for f in FIELDS:
            if not _present(g, f) and not _present(p, f):
                continue
            s.per_field_total[f] += 1
            if _present(g, f):
                s.fields_labelled += 1
            if _present(p, f):
                s.fields_predicted += 1
            if getattr(p, f) == getattr(g, f):
                s.fields_correct += 1
                s.per_field_correct[f] += 1
            else:
                s.errors.append(f"{name} {g.id} {f}: got {getattr(p, f)!r}, "
                                f"want {getattr(g, f)!r} ({g.original_text!r})")
                if f == "unit" and _present(p, f) and _present(g, f):
                    s.unit_errors += 1
        # An inferred label must never come back looking explicit: it must be flagged
        # for review, and any limits the parser filled in must be marked inferred.
        has_limits = p.lower is not None or p.upper is not None
        if g.id in inferred_ids and (p.reviewer_state is not ReviewerState.NEEDS_REVIEW
                                     or (has_limits and p.provenance is not Provenance.INFERRED)):
            s.unflagged_inferred += 1
            s.errors.append(f"{name} {g.id}: inferred value not flagged for review")
    for j, g in enumerate(gold):
        if j not in used_g:
            s.errors.append(f"{name} missed {g.id} {g.original_text!r}")
            s.fields_labelled += sum(_present(g, f) for f in FIELDS)
    for i, p in enumerate(pred):
        if i not in used_p:
            s.errors.append(f"{name} extra {p.id} {p.original_text!r}")
            s.fields_predicted += sum(_present(p, f) for f in FIELDS)
    return s


def run_directory(directory: Path) -> Score:
    total = Score()
    for lab_path in sorted(directory.glob("*.labels.json")):
        lab = json.loads(lab_path.read_text(encoding="utf-8"))
        pdf = lab_path.with_name(lab_path.name.replace(".labels.json", ".pdf"))
        content = extract(pdf.read_bytes())
        try:
            result = parse_drawing(content)
        except UnitsNotFound:
            # The app would ask the user; answer with the labelled units.
            total.errors.append(f"{lab_path.stem}: units not found, asked the user")
            result = parse_drawing(content, units=Unit(lab["part"]["units"]))
        gold = [Requirement.model_validate(r) for r in lab["requirements"]]
        total.add(score(result.requirements, gold, inferred_ids=set(lab.get("inferred_ids", [])),
                        name=lab_path.stem.replace(".labels", "")))
    return total


def run_synthetic(count: int, seed: int, *, scan: bool = False) -> Score:
    """Generate and score. ``scan`` replaces each PDF with a simulated scan (OCR path)."""
    from manufac_ai.synthetic import generate, scan_pdf

    with tempfile.TemporaryDirectory() as tmp:
        generate(Path(tmp), count, seed=seed)
        if scan:
            for i, pdf in enumerate(sorted(Path(tmp).glob("*.pdf"))):
                pdf.write_bytes(scan_pdf(pdf.read_bytes(), seed + i))
        return run_directory(Path(tmp))
