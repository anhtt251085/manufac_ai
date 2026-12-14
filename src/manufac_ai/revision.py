"""Revision review (FR03): compare requirements between two drawing revisions.

Matching strategy, in order of trust:

1. Same customer characteristic id and same type (only with ``match_ids=True``;
   parser ids are reading-order numbers and must not be matched across revisions).
2. Same type and source location within ``position_tol``.
3. Same type and identical drawing text, unique in both revisions (a callout that
   moved on the sheet).
4. Otherwise unmatched. If more than one candidate qualifies at step 2 the pair
   is *ambiguous* and must be confirmed by a person; we never pick silently.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from manufac_ai.mir.models import Requirement


class ChangeKind(StrEnum):
    ADDED = "added"
    REMOVED = "removed"
    CHANGED = "changed"
    UNCHANGED = "unchanged"
    AMBIGUOUS = "ambiguous"


COMPARED_FIELDS = ("nominal", "lower", "upper", "unit", "datum_refs", "original_text")


@dataclass(frozen=True)
class RequirementChange:
    kind: ChangeKind
    old: Requirement | None
    new: Requirement | None
    changed_fields: tuple[str, ...] = ()
    candidates: tuple[str, ...] = ()  # for AMBIGUOUS: ids of possible old matches

    @property
    def needs_confirmation(self) -> bool:
        return self.kind is ChangeKind.AMBIGUOUS


def _centre(r: Requirement) -> tuple[int | None, float, float] | None:
    if r.source.bbox is None:
        return None
    x0, y0, x1, y1 = r.source.bbox
    return r.source.page, (x0 + x1) / 2, (y0 + y1) / 2


def _diff_fields(old: Requirement, new: Requirement) -> tuple[str, ...]:
    # Decimal comparison keeps "10.0" == "10.00" numerically; the textual change is
    # still caught through original_text so precision edits are never hidden.
    return tuple(f for f in COMPARED_FIELDS if getattr(old, f) != getattr(new, f))


def diff_requirements(old: list[Requirement], new: list[Requirement], *,
                      position_tol: float = 15.0,
                      match_ids: bool = True) -> list[RequirementChange]:
    changes: list[RequirementChange] = []
    old_by_id = {r.id: r for r in old}
    unmatched_old = dict(old_by_id)
    pending_new: list[Requirement] = []

    for n in new:
        o = unmatched_old.get(n.id) if match_ids else None
        if o is not None and o.type is n.type:
            del unmatched_old[n.id]
            fields = _diff_fields(o, n)
            changes.append(RequirementChange(ChangeKind.CHANGED if fields else ChangeKind.UNCHANGED,
                                             o, n, fields))
        else:
            pending_new.append(n)

    unplaced: list[Requirement] = []
    for n in pending_new:
        nc = _centre(n)
        cands = []
        if nc is not None:
            for o in unmatched_old.values():
                oc = _centre(o)
                if (o.type is n.type and oc is not None and oc[0] == nc[0]
                        and abs(oc[1] - nc[1]) <= position_tol
                        and abs(oc[2] - nc[2]) <= position_tol):
                    cands.append(o)
        if len(cands) == 1:
            o = cands[0]
            del unmatched_old[o.id]
            fields = _diff_fields(o, n)
            changes.append(RequirementChange(ChangeKind.CHANGED if fields else ChangeKind.UNCHANGED,
                                             o, n, fields))
        elif len(cands) > 1:
            changes.append(RequirementChange(ChangeKind.AMBIGUOUS, None, n,
                                             candidates=tuple(sorted(c.id for c in cands))))
        else:
            unplaced.append(n)

    ambiguous_ids = {c for ch in changes for c in ch.candidates}
    for n in unplaced:
        same = [o for o in unmatched_old.values() if o.id not in ambiguous_ids
                and o.type is n.type and o.original_text == n.original_text]
        twins = [m for m in unplaced if m.type is n.type and m.original_text == n.original_text]
        if len(same) == 1 and len(twins) == 1:
            o = same[0]
            del unmatched_old[o.id]
            fields = _diff_fields(o, n)
            changes.append(RequirementChange(ChangeKind.CHANGED if fields else ChangeKind.UNCHANGED,
                                             o, n, fields))
        else:
            changes.append(RequirementChange(ChangeKind.ADDED, None, n))

    ambiguous_ids = {c for ch in changes for c in ch.candidates}
    for o in unmatched_old.values():
        if o.id not in ambiguous_ids:
            changes.append(RequirementChange(ChangeKind.REMOVED, o, None))
    return changes


def summary(changes: list[RequirementChange]) -> dict[str, int]:
    out = {k.value: 0 for k in ChangeKind}
    for c in changes:
        out[c.kind.value] += 1
    return out
