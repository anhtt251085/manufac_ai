"""``inspect.v1`` -- P0 Core + Inspect adapter.

FR04: number characteristics with nominal/limits/source links; actuals blank;
      inspection method is a *suggestion*; the reviewer chooses the instrument.
FR05: compare measured results only for confirmed simple dimensions, with
      explicit unit conversion. Output is a range comparison, not a
      certification or acceptance decision.
"""

from __future__ import annotations

import csv
import io
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum
from typing import Any

from manufac_ai.adapters.base import (
    Abstention,
    AdapterManifest,
    Estimate,
    Flag,
    ProcessAdapter,
    Scope,
    ValidationReport,
)
from manufac_ai.mir.models import (
    CandidatePlan,
    Capability,
    Measurement,
    Operation,
    PartRevision,
    Provenance,
    Requirement,
    RequirementType,
    ReviewerState,
)
from manufac_ai.units import Unit, UnitError, convert, dimension_of

_METHOD_HINTS: dict[RequirementType, str] = {
    RequirementType.LINEAR: "caliper / height gauge (reviewer to confirm)",
    RequirementType.DIAMETER: "bore gauge / pin gauge / CMM (reviewer to confirm)",
    RequirementType.RADIUS: "radius gauge / optical comparator (reviewer to confirm)",
    RequirementType.ANGLE: "protractor / CMM (reviewer to confirm)",
}

# Rule of thumb (10:1 gauge-maker's rule relaxed to ~4:1 for shop instruments): the
# instrument's resolution should be well under the tolerance band. These are
# suggestions only; the reviewer chooses the instrument (FR04).
_BANDS_MM = ((Decimal("0.01"), "CMM / air gauge / comparator with gauge blocks"),
             (Decimal("0.04"), "micrometer / bore gauge / CMM"),
             (Decimal("0.2"), "digital caliper (0.01) or micrometer"),
             (None, "caliper / steel rule"))


def suggest_method(r: Requirement, flags: tuple[str, ...] | list[str] = ()) -> str:
    """A short instrument suggestion. Always ends with 'reviewer to confirm'."""
    tail = " (reviewer to confirm)"
    if r.type is RequirementType.GDT:
        return "CMM or functional gauge per the feature control frame" + tail
    if r.type is RequirementType.FINISH:
        if r.original_text.strip().upper().startswith(("RA", "RZ")):
            return "surface roughness tester" + tail
        return "visual check against the finish specification / certificate" + tail
    if r.type is RequirementType.MATERIAL:
        return "material certificate / mill test report" + tail
    if r.type is RequirementType.NOTE:
        if any(f == "thread" for f in flags) or r.original_text.strip().upper().startswith("M"):
            return "thread plug / ring gauge (GO/NO-GO)" + tail
        return "visual / document check" + tail
    if r.type is RequirementType.ANGLE:
        return "bevel protractor / CMM" + tail
    if r.lower is None or r.upper is None or r.unit is None:
        return _METHOD_HINTS.get(r.type, "") or ("instrument to be chosen" + tail)
    try:
        band = convert(r.upper - r.lower, r.unit, Unit.MM)
    except UnitError:
        return _METHOD_HINTS.get(r.type, "")
    for limit, name in _BANDS_MM:
        if limit is None or band <= limit:
            pick = name
            break
    if r.type is RequirementType.DIAMETER and band <= Decimal("0.04"):
        pick = "pin gauges or bore gauge (hole) / micrometer (shaft) / CMM"
    if r.type is RequirementType.RADIUS:
        pick = "radius gauge / optical comparator" + (" / CMM" if band <= Decimal("0.1") else "")
    return f"{pick} — tolerance band {band.normalize()} mm{tail}"


@dataclass(frozen=True)
class Characteristic:
    number: int
    requirement_id: str
    type: RequirementType
    original_text: str
    nominal: Decimal | None
    lower: Decimal | None
    upper: Decimal | None
    unit: Unit | None
    page: int | None
    bbox: tuple[float, float, float, float] | None
    method_suggestion: str | None
    actual: None = None  # always blank in the draft


class Verdict(StrEnum):
    WITHIN_RANGE = "within_range"
    OUTSIDE_RANGE = "outside_range"
    NOT_COMPARED = "not_compared"


@dataclass(frozen=True)
class Comparison:
    requirement_id: str
    verdict: Verdict
    measured: Decimal | None
    unit: Unit | None
    note: str = ""


class InspectAdapter(ProcessAdapter):
    manifest = AdapterManifest(
        key="inspect.v1",
        units=(Unit.MM, Unit.INCH, Unit.UM, Unit.DEG),
        operations=("inspection_draft", "measurement_comparison"),
        evidence_requirements=("source page/bbox for each characteristic",),
        notes=("No automated part acceptance.", "GD&T is flagged, not evaluated."),
    )

    # ----------------------------------------------------------------- contract
    def supports(self, part: PartRevision, requirements: list[Requirement],
                 capability: Capability | None = None) -> Scope | Abstention:
        if not requirements:
            return Abstention(("no requirements extracted",))
        supported: list[str] = []
        unsupported: dict[str, str] = {}
        for r in requirements:
            if r.type is RequirementType.GDT:
                unsupported[r.id] = "GD&T requires human review (FR02)"
            elif r.type in (RequirementType.NOTE, RequirementType.MATERIAL,
                            RequirementType.FINISH):
                supported.append(r.id)  # listed as a characteristic, not compared
            elif r.unit is not None and r.unit not in self.manifest.units:
                unsupported[r.id] = f"unit {r.unit} not supported"
            else:
                supported.append(r.id)
        if not supported:
            return Abstention(tuple(f"{k}: {v}" for k, v in unsupported.items()))
        return Scope(tuple(supported), unsupported)

    def analyze(self, part: PartRevision, requirements: list[Requirement]) -> list[Flag]:
        flags: list[Flag] = []
        for r in requirements:
            if r.reviewer_state is ReviewerState.NEEDS_REVIEW:
                flags.append(Flag("needs_review", "flagged for human review", r.id))
            if r.is_simple_dimension and r.nominal is None and (
                    r.lower is None or r.upper is None):
                flags.append(Flag("missing_nominal", "dimension has no value", r.id,
                                  critical=True))
            if r.is_simple_dimension and r.nominal is not None and (
                    r.lower is None or r.upper is None):
                flags.append(Flag("missing_tolerance",
                                  "no explicit limits; check title-block general tolerance",
                                  r.id, critical=True))
            if r.provenance is Provenance.INFERRED:
                flags.append(Flag("inferred_value", "value was inferred, not read", r.id))
            if r.confidence < 0.9:
                flags.append(Flag("low_confidence", f"confidence {r.confidence:.2f}", r.id))
            if r.unit is not None and part.units is not r.unit and \
                    dimension_of(r.unit) is dimension_of(part.units):
                flags.append(Flag("unit_mismatch",
                                  f"requirement in {r.unit}, drawing default {part.units}", r.id))
        texts: dict[str, list[str]] = {}
        for r in requirements:
            texts.setdefault(r.original_text.strip(), []).append(r.id)
        for text, ids in texts.items():
            if len(ids) > 1:
                flags.append(Flag("duplicate_text", f"{text!r} appears {len(ids)} times: {ids}"))
        return flags

    def propose(self, part: PartRevision, requirements: list[Requirement],
                capability: Capability | None = None) -> list[CandidatePlan] | Abstention:
        scope = self.supports(part, requirements, capability)
        if isinstance(scope, Abstention):
            return scope
        plan = CandidatePlan(
            id=f"{part.job_id}.inspect.1",
            job_id=part.job_id,
            process="inspect",
            plan_revision=1,
            operations=tuple(Operation(id=f"char.{i}", name=f"inspect {rid}")
                             for i, rid in enumerate(scope.supported, start=1)),
            objective="complete, traceable inspection characteristic list",
            assumptions=("instrument selection is the reviewer's decision",),
            blocked_requirements=tuple(scope.unsupported),
            evidence_refs=scope.supported,
        )
        return [plan]

    def estimate(self, plan: CandidatePlan) -> Estimate | Abstention:
        return Abstention(("inspect.v1 does not estimate time/cost without site baseline data",))

    def validate(self, plan: CandidatePlan) -> ValidationReport:
        return ValidationReport(
            checks={"has_characteristics": bool(plan.operations),
                    "no_blocked_requirements": not plan.blocked_requirements},
            unknowns=tuple(f"blocked:{r}" for r in plan.blocked_requirements),
        )

    def export(self, plan: CandidatePlan, *, approved: bool) -> dict[str, Any]:
        if not approved:
            raise PermissionError("export requires an APPROVED_ADVISORY review")
        return {"format": "inspect.v1", "executable": False, "plan_id": plan.id,
                "plan_revision": plan.plan_revision,
                "characteristics": [op.name for op in plan.operations]}

    # ------------------------------------------------------------ FR04 / FR05
    def draft_characteristics(self, requirements: list[Requirement], *,
                              start: int = 1) -> list[Characteristic]:
        out: list[Characteristic] = []
        for n, r in enumerate((r for r in requirements if r.type is not RequirementType.GDT),
                              start=start):
            out.append(Characteristic(
                number=n, requirement_id=r.id, type=r.type, original_text=r.original_text,
                nominal=r.nominal, lower=r.lower, upper=r.upper, unit=r.unit,
                page=r.source.page, bbox=r.source.bbox,
                method_suggestion=suggest_method(r)))
        return out

    @staticmethod
    def characteristics_csv(chars: list[Characteristic]) -> str:
        buf = io.StringIO()
        w = csv.writer(buf, lineterminator="\n")
        w.writerow(["no", "requirement_id", "type", "original_text", "nominal", "lower", "upper",
                    "unit", "page", "bbox", "method_suggestion", "instrument", "actual"])
        for c in chars:
            w.writerow([c.number, c.requirement_id, c.type.value, c.original_text,
                        "" if c.nominal is None else str(c.nominal),
                        "" if c.lower is None else str(c.lower),
                        "" if c.upper is None else str(c.upper),
                        "" if c.unit is None else c.unit.value,
                        "" if c.page is None else c.page,
                        "" if c.bbox is None else " ".join(f"{v:g}" for v in c.bbox),
                        c.method_suggestion or "", "", ""])
        return buf.getvalue()

    @staticmethod
    def compare(requirements: list[Requirement],
                measurements: list[Measurement]) -> list[Comparison]:
        by_id = {r.id: r for r in requirements}
        results: list[Comparison] = []
        for m in measurements:
            r = by_id.get(m.characteristic_id)
            if r is None:
                results.append(Comparison(m.characteristic_id, Verdict.NOT_COMPARED, m.value,
                                          m.unit, "unknown characteristic"))
                continue
            if not r.is_simple_dimension:
                results.append(Comparison(r.id, Verdict.NOT_COMPARED, m.value, m.unit,
                                          "only simple dimensions are compared"))
                continue
            if r.reviewer_state is not ReviewerState.APPROVED:
                results.append(Comparison(r.id, Verdict.NOT_COMPARED, m.value, m.unit,
                                          "requirement not confirmed by reviewer"))
                continue
            if not r.is_fully_toleranced:
                results.append(Comparison(r.id, Verdict.NOT_COMPARED, m.value, m.unit,
                                          "requirement has unknown limits"))
                continue
            assert r.unit is not None and r.lower is not None and r.upper is not None
            try:
                value = convert(m.value, m.unit, r.unit)
            except UnitError as exc:
                results.append(Comparison(r.id, Verdict.NOT_COMPARED, m.value, m.unit, str(exc)))
                continue
            note = "" if m.unit is r.unit else f"converted {m.value} {m.unit} -> {r.unit}"
            if m.uncertainty is not None:
                u = convert(m.uncertainty, m.unit, r.unit)
                if value - u < r.lower <= value + u or value - u <= r.upper < value + u:
                    note = (note + "; " if note else "") + \
                        "measurement uncertainty straddles a limit"
            within = r.lower <= value <= r.upper
            results.append(Comparison(r.id, Verdict.WITHIN_RANGE if within
                                      else Verdict.OUTSIDE_RANGE, value, r.unit, note))
        return results
