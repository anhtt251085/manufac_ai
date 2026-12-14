"""Turn an extracted PDF into MIR requirements with evidence (FR01/FR02).

Every requirement keeps its verbatim source text and the box it came from.
Nothing the parser produces is approved: explicit callouts are ``extracted`` and
``unreviewed``; anything relying on a general tolerance, a bare number, a fit or
a GD&T frame is ``inferred`` or ``needs_review``.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace

from manufac_ai.ingest.pdf import PdfContent
from manufac_ai.mir.models import Provenance, Requirement, RequirementType, ReviewerState, SourceRef
from manufac_ai.parse.grammar import Callout, DrawingContext, TolSource, parse_callout, read_context
from manufac_ai.parse.iso286 import fit_limits
from manufac_ai.parse.text import Run, runs_for_page
from manufac_ai.units import Unit

PARSER_VERSION = "vector-grammar/0.3"

_REVIEW_FLAGS = {"bare_number", "fit_not_resolved", "one_sided_tolerance", "no_tolerance",
                 "comma_decimal", "gdt", "reference_dimension", "split_from_text", "ocr"}


def split_run(run: Run, ctx: DrawingContext, depth: int = 0) -> list[tuple[Run, Callout]] | None:
    """Split text where two callouts were drawn so close they read as one line.

    Accepted only when every piece is a dimension callout on its own; each piece
    is flagged ``split_from_text`` so a reviewer checks it.
    """
    if depth > 3 or run.stacked:
        return None
    for i, ch in enumerate(run.text):
        if ch != " ":
            continue
        left, right = run.slice(0, i), run.slice(i + 1, len(run.text))
        if left is None or right is None:
            continue
        lc = parse_callout(left.text, ctx)
        if lc is None or not lc.is_dimension or "bare_number" in lc.flags:
            continue
        rc = parse_callout(right.text, ctx)
        rest = ([(right, rc)] if rc is not None and rc.is_dimension
                and "bare_number" not in rc.flags else split_run(right, ctx, depth + 1))
        if rest:
            flagged = replace(lc, flags=(*lc.flags, "split_from_text"))
            return [(left, flagged)] + [(r, replace(c, flags=(*c.flags, "split_from_text"))
                                         if "split_from_text" not in c.flags else c)
                                        for r, c in rest]
    return None


class UnitsNotFound(ValueError):
    pass


@dataclass(frozen=True)
class Issue:
    code: str
    message: str
    page: int | None = None
    bbox: tuple[float, float, float, float] | None = None


@dataclass
class ParseResult:
    requirements: list[Requirement]
    context: DrawingContext
    units: Unit
    issues: list[Issue] = field(default_factory=list)
    unparsed: list[Run] = field(default_factory=list)
    flags: dict[str, tuple[str, ...]] = field(default_factory=dict)  # requirement id -> flags

    @property
    def coverage(self) -> dict[str, int]:
        return {"requirements": len(self.requirements), "unparsed_runs": len(self.unparsed),
                "issues": len(self.issues)}


def _confidence(c: Callout) -> float:
    if "ocr" in c.flags:
        return 0.6
    if c.type in (RequirementType.GDT,):
        return 0.5
    if not c.is_dimension:
        return 0.9
    if "bare_number" in c.flags:
        return 0.6
    if c.tol_source is TolSource.EXPLICIT:
        return 0.97 if "comma_decimal" not in c.flags else 0.9
    if c.tol_source is TolSource.GENERAL:
        return 0.8
    return 0.7


def resolve_fit(c: Callout, units: Unit) -> Callout:
    """Fill ISO 286 limits for a single tolerance class on a mm drawing (still inferred)."""
    if c.tol_source is not TolSource.FIT or c.fit is None or c.nominal is None:
        return c
    if (c.unit or units) is not Unit.MM:
        return c
    lim = fit_limits(c.nominal, c.fit)
    if lim is None:
        return c
    flags = tuple(f for f in c.flags if f != "fit_not_resolved") + (f"fit_limits_iso286:{c.fit}",)
    return replace(c, lower=lim[0], upper=lim[1], flags=flags)


def _to_requirement(rid: str, run: Run, c: Callout, units: Unit, doc_hash: str) -> Requirement:
    unit: Unit | None = None
    if c.is_dimension:
        unit = Unit.DEG if c.type is RequirementType.ANGLE else (c.unit or units)
    inferred = (c.tol_source is TolSource.GENERAL or "bare_number" in c.flags
                or (c.tol_source is TolSource.FIT and c.lower is not None))
    needs_review = inferred or bool(set(c.flags) & _REVIEW_FLAGS) or c.type is RequirementType.GDT
    return Requirement(
        id=rid, type=c.type, original_text=run.full_text,
        nominal=c.nominal, lower=c.lower, upper=c.upper, unit=unit,
        source=SourceRef(document_hash=doc_hash, page=run.page, bbox=run.bbox),
        confidence=_confidence(c),
        provenance=Provenance.INFERRED if inferred else Provenance.EXTRACTED,
        reviewer_state=ReviewerState.NEEDS_REVIEW if needs_review else ReviewerState.UNREVIEWED,
        quantity=c.quantity,
    )


def parse_drawing(content: PdfContent, *, units: Unit | None = None) -> ParseResult:
    """Parse all pages. ``units`` is the user's explicit choice; ``None`` means detect.

    Raises :class:`UnitsNotFound` when the drawing does not state units and the
    user gave none, and when the user's choice contradicts the drawing.
    """
    runs = [r for p in content.pages for r in runs_for_page(p)]
    ctx = read_context([r.full_text for r in runs])
    issues = [Issue("context_conflict", c) for c in ctx.conflicts]
    if units is not None and ctx.units is not None and units is not ctx.units:
        raise UnitsNotFound(f"you chose {units}, but the drawing says {ctx.units} "
                            f"({ctx.units_source!r})")
    final_units = units or ctx.units
    if final_units is None:
        raise UnitsNotFound("the drawing does not state its units; choose mm or inch")

    ocr_pages = set(content.ocr_pages)
    if ocr_pages:
        issues.append(Issue("ocr", "pages " + ", ".join(map(str, sorted(ocr_pages)))
                            + " have no text layer and were read by OCR; every value "
                              "from them must be checked against the drawing"))
    if not content.has_text:
        issues.append(Issue("no_text", "no text found; the PDF may be a scan and OCR "
                                       "found nothing (or is not installed)"))
    for p in content.pages:
        if p.rotation % 90:
            issues.append(Issue("page_rotated", f"page rotation {p.rotation}° is not a "
                                                 "multiple of 90°; check box positions", p.number))

    reqs: list[Requirement] = []
    unparsed: list[Run] = []
    flags: dict[str, tuple[str, ...]] = {}
    pieces: list[tuple[Run, Callout]] = []
    for run in runs:
        c = parse_callout(run.full_text, ctx)
        if c is not None:
            pieces.append((run, c))
        elif (split := split_run(run, ctx)) is not None:
            pieces.extend(split)
        else:
            unparsed.append(run)

    for run, c in pieces:
        c = resolve_fit(c, final_units)
        if run.page in ocr_pages:
            c = replace(c, flags=(*c.flags, "ocr"))
        rid = f"C{len(reqs) + 1}"
        try:
            req = _to_requirement(rid, run, c, final_units, content.sha256)
        except ValueError as exc:  # inconsistent limits etc.: keep the evidence, not a guess
            issues.append(Issue("invalid_callout", f"{run.full_text!r}: {exc.errors()[0]['msg']}"
                                if hasattr(exc, "errors") else str(exc), run.page, run.bbox))
            unparsed.append(run)
            continue
        reqs.append(req)
        flags[rid] = c.flags
    return ParseResult(reqs, ctx, final_units, issues, unparsed, flags)
