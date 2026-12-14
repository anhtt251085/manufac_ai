"""Drawing-level completeness and consistency checks (spec §05: "identify missing
or conflicting requirements").

These are warnings for the reviewer. They never change a value. Each finding names
the requirements involved so the UI can point at them.
"""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass

from manufac_ai.mir.models import SIMPLE_DIMENSION_TYPES, Requirement, RequirementType

_REV_IN_TITLE = re.compile(r"\bREV(?:ISION)?\.?\s*[:#]?\s*([A-Z0-9]{1,3})\b", re.I)


@dataclass(frozen=True)
class Finding:
    code: str
    severity: str  # "warning" | "info"
    message: str
    requirement_ids: tuple[str, ...] = ()


def check_requirements(reqs: list[Requirement], *, texts: list[str] | None = None,
                       revision_label: str | None = None,
                       general_tolerance: str | None = None) -> list[Finding]:
    out: list[Finding] = []
    types = {r.type for r in reqs}
    if RequirementType.MATERIAL not in types:
        out.append(Finding("missing_material", "warning",
                           "no material callout found; confirm the material with the customer"))
    if RequirementType.FINISH not in types:
        out.append(Finding("missing_finish", "info", "no finish or surface treatment found"))

    untoleranced = [r.id for r in reqs if r.type in SIMPLE_DIMENSION_TYPES
                    and r.nominal is not None and (r.lower is None or r.upper is None)]
    if untoleranced and general_tolerance is None:
        out.append(Finding("untoleranced_dimensions", "warning",
                           f"{len(untoleranced)} dimension(s) have no tolerance and the drawing "
                           "states no general tolerance", tuple(untoleranced)))

    # Same feature size called out with different limits is a conflict on the drawing.
    groups: dict[tuple[RequirementType, str, str], list[Requirement]] = defaultdict(list)
    for r in reqs:
        if r.type in SIMPLE_DIMENSION_TYPES and r.nominal is not None:
            groups[(r.type, str(r.nominal.normalize()), str(r.unit))].append(r)
    for (rtype, nominal, _), rs in groups.items():
        limits = {(r.lower, r.upper) for r in rs if r.lower is not None and r.upper is not None}
        if len(limits) > 1:
            out.append(Finding("conflicting_tolerances", "warning",
                               f"{rtype.value} {nominal} appears with different limits: "
                               + "; ".join(f"{lo}…{hi}" for lo, hi in sorted(limits)),
                               tuple(r.id for r in rs)))

    if revision_label and texts:
        stated = {m.group(1).upper() for t in texts for m in _REV_IN_TITLE.finditer(t)}
        if stated and revision_label.strip().upper() not in stated:
            out.append(Finding("revision_mismatch", "warning",
                               f"you entered revision {revision_label!r} but the drawing says "
                               f"{', '.join(sorted(stated))}"))
    return out
