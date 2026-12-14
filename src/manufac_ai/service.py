"""Core + Inspect workflow (Technical Spec v0.2 §05), independent of HTTP.

Rules implemented here:

* Parsing never approves anything. A reviewer confirms or rejects every
  requirement before the job can be approved.
* A new revision is diffed against the previous one. Balloon numbers carry over
  for matched requirements (customer-controlled numbering, FR06); confirmations
  carry over only when the requirement is *unchanged*; ambiguous matches must
  be resolved by a person before approval.
* Approval pins the revision and document hash; any new revision invalidates it.
* Exports are only produced from an approved, current revision.
"""

from __future__ import annotations

import csv
import io
import json
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from manufac_ai.adapters.inspect_v1 import InspectAdapter
from manufac_ai.ingest.pdf import IntakeError, extract
from manufac_ai.lifecycle import JobState, Lifecycle, TransitionError
from manufac_ai.mir.models import (
    SIMPLE_DIMENSION_TYPES,
    Measurement,
    PartRevision,
    Provenance,
    Requirement,
    RequirementType,
    Review,
    ReviewDecision,
    ReviewerState,
    SourceRef,
)
from manufac_ai.parse.checks import check_requirements
from manufac_ai.parse.drawing import PARSER_VERSION, UnitsNotFound, parse_drawing
from manufac_ai.revision import ChangeKind, diff_requirements
from manufac_ai.store import ConflictError, NotFound, Role, Store, User
from manufac_ai.units import Unit, UnitError, parse_unit

ADAPTER = InspectAdapter()


class WorkflowError(ValueError):
    """A request that is valid HTTP but not allowed by the workflow (HTTP 409/422)."""


class Forbidden(PermissionError):
    pass


def require(user: User, role: Role) -> None:
    if not user.role.allows(role):
        raise Forbidden(f"requires role {role.value} (you are {user.role.value})")


def _new_id(prefix: str) -> str:
    return f"{prefix}_{secrets.token_hex(6)}"


# ------------------------------------------------------------------ job state
def _lifecycle(job: dict[str, Any]) -> Lifecycle:
    return Lifecycle(state=JobState(job["state"]), pinned_versions=dict(job["pinned"]))


def _save_lifecycle(store: Store, c: Any, user: User, job: dict[str, Any], lc: Lifecycle,
                    expected: int | None, **extra: Any) -> int:
    for t in lc.history:
        store.audit(c, user.tenant_id, user.id, "job.transition", f"job:{job['id']}",
                    src=t.src, dst=t.dst, reason=t.reason)
    return store.bump(c, user.tenant_id, job["id"], expected, state=lc.state,
                      pinned=lc.pinned_versions, **extra)


# ------------------------------------------------------------- intake + parse
@dataclass
class ParsedUpload:
    sha256: str
    page_count: int
    units: Unit
    requirements: list[Requirement]
    flags: dict[str, tuple[str, ...]]
    summary: dict[str, Any]


def parse_upload(data: bytes, units: Unit | None, revision: str | None = None) -> ParsedUpload:
    try:
        content = extract(data)
        result = parse_drawing(content, units=units)
    except (IntakeError, UnitsNotFound) as exc:
        raise WorkflowError(str(exc)) from exc
    gen = (f"ISO 2768-{result.context.general_class}" if result.context.general_class else
           (f"±{result.context.general_tol}" if result.context.general_tol is not None
            else None))
    findings = check_requirements(
        result.requirements, revision_label=revision, general_tolerance=gen,
        texts=[r.original_text for r in result.requirements]
        + [r.full_text for r in result.unparsed])
    summary = {
        "findings": [f.__dict__ for f in findings],
        "ocr_pages": list(content.ocr_pages),
        "coverage": result.coverage,
        "units": result.units.value,
        "units_source": result.context.units_source if units is None else "chosen by user",
        "general_tolerance": gen,
        "issues": [i.__dict__ for i in result.issues],
        "unparsed": [{"text": r.full_text, "page": r.page, "bbox": r.bbox}
                     for r in result.unparsed],
        "pages": [{"number": p.number, "width": p.width, "height": p.height}
                  for p in content.pages],
    }
    return ParsedUpload(content.sha256, len(content.pages), result.units, result.requirements,
                        result.flags, summary)


def create_job(store: Store, user: User, *, data: bytes, filename: str, part_id: str,
               revision: str, units: Unit | None, title: str | None = None,
               idempotency_key: str | None = None) -> dict[str, Any]:
    require(user, Role.ESTIMATOR)
    if (prior := store.idempotent(user.tenant_id, idempotency_key)) is not None:
        return {**store.job(user.tenant_id, prior["job_id"]), "replayed": True}
    parsed = parse_upload(data, units, revision)
    job_id, rev_id = _new_id("job"), _new_id("rev")
    with store.tx() as c:
        ts = datetime.now(UTC).isoformat(timespec="seconds")
        c.execute("INSERT INTO jobs VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                  (job_id, user.tenant_id, part_id, title or part_id, JobState.DRAFT.value, 1,
                   "{}", None, user.id, ts, ts))
        _insert_revision(store, c, user, job_id, rev_id, revision, filename, data, parsed, None)
        lc = Lifecycle()
        lc.transition(JobState.REVIEW_READY if parsed.requirements else JobState.NEEDS_INPUT,
                      actor=user.id, reason=f"parsed revision {revision}: "
                      f"{len(parsed.requirements)} requirements")
        job = store.job(user.tenant_id, job_id, c)
        _save_lifecycle(store, c, user, job, lc, None, current_revision=rev_id)
        store.audit(c, user.tenant_id, user.id, "job.create", f"job:{job_id}", part_id=part_id,
                    revision=revision, document=parsed.sha256)
        store.remember(c, user.tenant_id, idempotency_key, {"job_id": job_id})
    return store.job(user.tenant_id, job_id)


def _insert_revision(store: Store, c: Any, user: User, job_id: str, rev_id: str, label: str,
                     filename: str, data: bytes, parsed: ParsedUpload,
                     previous: dict[str, Any] | None) -> None:
    store.put_document(c, user.tenant_id, parsed.sha256, data, filename, parsed.page_count)
    try:
        c.execute("INSERT INTO revisions VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                  (rev_id, user.tenant_id, job_id, label, parsed.sha256, parsed.units.value,
                   PARSER_VERSION, json.dumps(parsed.summary),
                   previous["id"] if previous else None, user.id,
                   datetime.now(UTC).isoformat(timespec="seconds")))
    except Exception as exc:
        if "UNIQUE" in str(exc):
            raise ConflictError(f"revision {label!r} already exists for this job") from exc
        raise

    new_reqs = parsed.requirements
    balloons: dict[str, int] = {}
    carried: dict[str, Requirement] = {}
    if previous is None:
        balloons = {r.id: i for i, r in enumerate(new_reqs, start=1)}
    else:
        old_rows = [r for r in store.requirements(previous["id"], c)
                    if r["requirement"].reviewer_state is not ReviewerState.REJECTED]
        old = [r["requirement"] for r in old_rows]
        old_balloon = {r["requirement"].id: r["balloon"] for r in old_rows}
        changes = diff_requirements(old, new_reqs, match_ids=False)
        next_b = max([b for b in old_balloon.values() if b] + [0]) + 1
        for seq, ch in enumerate(changes, start=1):
            if ch.new is not None and ch.old is not None:
                balloons[ch.new.id] = old_balloon[ch.old.id]
                if ch.kind is ChangeKind.UNCHANGED and \
                        ch.old.reviewer_state is ReviewerState.APPROVED:
                    carried[ch.new.id] = ch.old
            elif ch.new is not None and ch.kind is ChangeKind.ADDED:
                balloons[ch.new.id] = next_b
                next_b += 1
            c.execute("INSERT INTO changes VALUES (?,?,?,?,?,?,?,?)",
                      (rev_id, seq, ch.kind.value, ch.old.id if ch.old else None,
                       ch.new.id if ch.new else None, json.dumps(list(ch.changed_fields)),
                       json.dumps(list(ch.candidates)), None))
    for r in new_reqs:
        flags = list(parsed.flags.get(r.id, ()))
        if r.id in carried:
            o = carried[r.id]
            r = r.model_copy(update={"provenance": Provenance.APPROVED,
                                     "reviewer_state": ReviewerState.APPROVED,
                                     "nominal": o.nominal, "lower": o.lower, "upper": o.upper,
                                     "unit": o.unit, "type": o.type, "quantity": o.quantity})
            flags.append(f"confirmation_carried_from:{previous['label']}")  # type: ignore[index]
        store.put_requirement(c, rev_id, r, balloons.get(r.id), flags, None)


def add_revision(store: Store, user: User, job_id: str, *, data: bytes, filename: str,
                 revision: str, units: Unit | None, expected_version: int | None) -> dict[str, Any]:
    require(user, Role.ESTIMATOR)
    parsed = parse_upload(data, units, revision)
    rev_id = _new_id("rev")
    with store.tx() as c:
        job = store.job(user.tenant_id, job_id, c)
        prev = (store.revision(user.tenant_id, job["current_revision"], c)
                if job["current_revision"] else None)
        if prev is not None and prev["document_sha256"] == parsed.sha256:
            raise WorkflowError("this file is identical to the current revision")
        _insert_revision(store, c, user, job_id, rev_id, revision, filename, data, parsed, prev)
        lc = _lifecycle(job)
        invalidated = lc.notify_source_change("revision", revision, actor=user.id)
        waiting = (JobState.NEEDS_INPUT, JobState.DRAFT, JobState.UNSUPPORTED)
        if not invalidated and lc.state in waiting and parsed.requirements:
            if lc.state is not JobState.DRAFT:
                lc.transition(JobState.DRAFT, actor=user.id, reason="new revision")
            lc.transition(JobState.REVIEW_READY, actor=user.id,
                          reason=f"parsed revision {revision}")
        _save_lifecycle(store, c, user, job, lc, expected_version, current_revision=rev_id)
        store.audit(c, user.tenant_id, user.id, "revision.add", f"job:{job_id}",
                    revision=revision, previous=prev["label"] if prev else None,
                    document=parsed.sha256)
        from manufac_ai.planning import _invalidate_stale_plans

        _invalidate_stale_plans(store, c, user, job_id)
    return store.job(user.tenant_id, job_id)


# --------------------------------------------------------- requirement edits
_EDITABLE = {"type", "nominal", "lower", "upper", "unit", "quantity"}


def _apply_values(req: Requirement, values: dict[str, Any]) -> dict[str, Any]:
    upd: dict[str, Any] = {}
    for k, v in values.items():
        if k not in _EDITABLE:
            raise WorkflowError(f"field {k!r} cannot be edited")
        if k in ("nominal", "lower", "upper"):
            try:
                upd[k] = None if v in (None, "") else Decimal(str(v).strip().replace(",", "."))
            except InvalidOperation as exc:
                raise WorkflowError(f"{k}: {v!r} is not a number") from exc
        elif k == "unit":
            try:
                upd[k] = None if v in (None, "") else parse_unit(str(v))
            except UnitError as exc:
                raise WorkflowError(str(exc)) from exc
        elif k == "type":
            upd[k] = RequirementType(v)
        elif k == "quantity":
            upd[k] = int(v)
    return upd


def _job_for_revision(store: Store, user: User, rev_id: str, c: Any) -> tuple[dict, dict]:
    rev = store.revision(user.tenant_id, rev_id, c)
    job = store.job(user.tenant_id, rev["job_id"], c)
    if job["current_revision"] != rev_id:
        raise WorkflowError("only the current revision can be edited")
    return job, rev


def update_requirement(store: Store, user: User, rev_id: str, req_id: str, *, action: str,
                       values: dict[str, Any] | None = None, balloon: int | None = None,
                       reason: str = "", expected_version: int | None = None) -> dict[str, Any]:
    """``action``: edit | confirm | reject | reset."""
    require(user, Role.REVIEWER if action in ("confirm", "reject") else Role.ESTIMATOR)
    with store.tx() as c:
        job, _ = _job_for_revision(store, user, rev_id, c)
        rows = {r["requirement"].id: r for r in store.requirements(rev_id, c)}
        if req_id not in rows:
            raise NotFound("requirement")
        row = rows[req_id]
        req: Requirement = row["requirement"]
        upd = _apply_values(req, values or {})
        if action == "edit":
            upd |= {"provenance": Provenance.EXTRACTED,
                    "reviewer_state": ReviewerState.NEEDS_REVIEW}
        elif action == "confirm":
            upd |= {"provenance": Provenance.APPROVED, "reviewer_state": ReviewerState.APPROVED,
                    "confidence": 1.0}
        elif action == "reject":
            upd |= {"reviewer_state": ReviewerState.REJECTED}
        elif action == "reset":
            req = Requirement.model_validate(row["original"])
            upd = {}
        else:
            raise WorkflowError(f"unknown action {action!r}")
        try:
            new = Requirement.model_validate({**req.model_dump(), **upd})
        except ValueError as exc:
            raise WorkflowError(_first_error(exc)) from exc
        if balloon is not None:
            taken = {r["balloon"] for k, r in rows.items() if k != req_id}
            if balloon in taken:
                raise WorkflowError(f"balloon {balloon} is already used")
        store.put_requirement(c, rev_id, new, balloon if balloon is not None else row["balloon"],
                              row["flags"], user.id)
        lc = _lifecycle(job)
        if lc.state in (JobState.APPROVED_ADVISORY, JobState.EXPORTED):
            lc.transition(JobState.REVIEW_READY, actor=user.id,
                          reason=f"approval invalidated: {req_id} {action}ed")
            lc.pinned_versions = {}
        _save_lifecycle(store, c, user, job, lc, expected_version)
        store.audit(c, user.tenant_id, user.id, f"requirement.{action}",
                    f"job:{job['id']}", revision=rev_id, requirement=req_id,
                    before=req.model_dump(mode="json"), after=new.model_dump(mode="json"),
                    reason=reason)
    return {"requirement": new, "balloon": balloon if balloon is not None else row["balloon"]}


def confirm_many(store: Store, user: User, rev_id: str, req_ids: list[str], *,
                 expected_version: int | None) -> int:
    """Confirm several requirements at once; only clean, explicit ones qualify."""
    require(user, Role.REVIEWER)
    with store.read() as c:
        rows = {r["requirement"].id: r for r in store.requirements(rev_id, c)}
    eligible = [i for i in req_ids if i in rows and _bulk_ok(rows[i])]
    if len(eligible) != len(req_ids):
        bad = sorted(set(req_ids) - set(eligible))
        raise WorkflowError(f"not eligible for bulk confirmation (review one by one): {bad}")
    version = expected_version
    for rid in eligible:
        update_requirement(store, user, rev_id, rid, action="confirm",
                           reason="bulk confirmation", expected_version=version)
        version = None if version is None else version + 1
    return len(eligible)


def _bulk_ok(row: dict[str, Any]) -> bool:
    r: Requirement = row["requirement"]
    return (r.reviewer_state is ReviewerState.UNREVIEWED and r.provenance is Provenance.EXTRACTED
            and r.confidence >= 0.95 and not row["flags"]
            and (r.type not in SIMPLE_DIMENSION_TYPES or r.is_fully_toleranced))


def add_requirement(store: Store, user: User, rev_id: str, *, type: str, original_text: str,
                    page: int, bbox: tuple[float, float, float, float] | None,
                    values: dict[str, Any], expected_version: int | None) -> Requirement:
    require(user, Role.ESTIMATOR)
    with store.tx() as c:
        job, rev = _job_for_revision(store, user, rev_id, c)
        rows = store.requirements(rev_id, c)
        n = 1 + max([int(r["requirement"].id[1:]) for r in rows
                     if r["requirement"].id[1:].isdigit()] + [0])
        base = Requirement(id=f"M{n}", type=RequirementType.NOTE, original_text=original_text,
                           source=SourceRef(document_hash=rev["document_sha256"], page=page,
                                            bbox=bbox),
                           confidence=1.0, provenance=Provenance.EXTRACTED,
                           reviewer_state=ReviewerState.NEEDS_REVIEW)
        try:
            req = Requirement.model_validate({**base.model_dump(), **_apply_values(
                base, {"type": type, **values})})
        except ValueError as exc:
            raise WorkflowError(_first_error(exc)) from exc
        balloon = 1 + max([r["balloon"] or 0 for r in rows] + [0])
        store.put_requirement(c, rev_id, req, balloon, ["added_manually"], user.id)
        lc = _lifecycle(job)
        if lc.state in (JobState.APPROVED_ADVISORY, JobState.EXPORTED):
            lc.transition(JobState.REVIEW_READY, actor=user.id, reason="requirement added")
            lc.pinned_versions = {}
        elif lc.state is JobState.NEEDS_INPUT:
            lc.transition(JobState.REVIEW_READY, actor=user.id, reason="requirement added")
        _save_lifecycle(store, c, user, job, lc, expected_version)
        store.audit(c, user.tenant_id, user.id, "requirement.add", f"job:{job['id']}",
                    revision=rev_id, requirement=req.model_dump(mode="json"))
    return req


def resolve_change(store: Store, user: User, rev_id: str, seq: int, *, old_id: str | None,
                   expected_version: int | None) -> None:
    """Resolve an ambiguous match: ``old_id`` is the matching old requirement, or None (new)."""
    require(user, Role.ESTIMATOR)
    with store.tx() as c:
        job, rev = _job_for_revision(store, user, rev_id, c)
        ch = next((x for x in store.changes(rev_id, c) if x["seq"] == seq), None)
        if ch is None or ch["kind"] != ChangeKind.AMBIGUOUS.value:
            raise WorkflowError("no ambiguous change with that number")
        if old_id is not None and old_id not in ch["candidates"]:
            raise WorkflowError(f"{old_id} is not one of the candidates {ch['candidates']}")
        rows = {r["requirement"].id: r for r in store.requirements(rev_id, c)}
        new_row = rows[ch["new_id"]]
        if old_id is None:
            kind, fields = ChangeKind.ADDED, []
            balloon = 1 + max([r["balloon"] or 0 for r in rows.values()] + [0])
        else:
            old_rows = {r["requirement"].id: r for r in store.requirements(rev["previous"], c)}
            o, n = old_rows[old_id]["requirement"], new_row["requirement"]
            from manufac_ai.revision import _diff_fields
            fields = list(_diff_fields(o, n))
            kind = ChangeKind.CHANGED if fields else ChangeKind.UNCHANGED
            balloon = old_rows[old_id]["balloon"]
        c.execute("UPDATE changes SET kind=?, old_id=?, fields=?, resolved_by=? "
                  "WHERE revision_id=? AND seq=?",
                  (kind.value, old_id, json.dumps(fields), user.id, rev_id, seq))
        store.put_requirement(c, rev_id, new_row["requirement"], balloon, new_row["flags"],
                              user.id)
        store.bump(c, user.tenant_id, job["id"], expected_version)
        store.audit(c, user.tenant_id, user.id, "change.resolve", f"job:{job['id']}",
                    revision=rev_id, seq=seq, old_id=old_id, kind=kind.value)


# ------------------------------------------------------------------ approval
def approval_blockers(store: Store, tenant: str, job: dict[str, Any]) -> list[str]:
    rev_id = job["current_revision"]
    blockers: list[str] = []
    for ch in store.changes(rev_id):
        if ch["kind"] == ChangeKind.AMBIGUOUS.value:
            blockers.append(f"revision match for {ch['new_id']} is ambiguous "
                            f"({', '.join(ch['candidates'])})")
    rows = store.requirements(rev_id)
    if not any(r["requirement"].reviewer_state is ReviewerState.APPROVED for r in rows):
        blockers.append("no confirmed requirements")
    for r in rows:
        q: Requirement = r["requirement"]
        if q.reviewer_state not in (ReviewerState.APPROVED, ReviewerState.REJECTED):
            blockers.append(f"{q.id} ({q.original_text!r}) is not confirmed or rejected")
        elif q.reviewer_state is ReviewerState.APPROVED and q.type in SIMPLE_DIMENSION_TYPES \
                and not q.is_fully_toleranced:
            blockers.append(f"{q.id} is confirmed but has no complete limits")
    return blockers


def approve(store: Store, user: User, job_id: str, *, reason: str,
            expected_version: int | None) -> dict[str, Any]:
    require(user, Role.REVIEWER)
    with store.tx() as c:
        job = store.job(user.tenant_id, job_id, c)
        blockers = approval_blockers(store, user.tenant_id, job)
        if blockers:
            raise WorkflowError("cannot approve: " + "; ".join(blockers[:10]))
        rev = store.revision(user.tenant_id, job["current_revision"], c)
        pins = {"revision": rev["label"], "document": rev["document_sha256"]}
        review = Review(reviewer_id=user.id, reviewer_role=user.role.value,
                        decision=ReviewDecision.APPROVE, reason=reason or "approved",
                        source_versions=pins, signed_at=datetime.now(UTC))
        lc = _lifecycle(job)
        try:
            if lc.state is not JobState.REVIEW_READY:
                raise TransitionError(f"cannot approve from {lc.state}")
            lc.approve(actor=user.id, source_versions=pins, reason=review.reason)
        except TransitionError as exc:
            raise WorkflowError(str(exc)) from exc
        c.execute("INSERT INTO reviews (tenant_id, job_id, revision_id, data, created_at) "
                  "VALUES (?,?,?,?,?)", (user.tenant_id, job_id, rev["id"],
                                         review.model_dump_json(), review.signed_at.isoformat()))
        _save_lifecycle(store, c, user, job, lc, expected_version)
        store.audit(c, user.tenant_id, user.id, "job.approve", f"job:{job_id}", **pins,
                    reviewer=user.name)
    return store.job(user.tenant_id, job_id)


def reopen(store: Store, user: User, job_id: str, *, reason: str,
           expected_version: int | None) -> dict[str, Any]:
    require(user, Role.REVIEWER)
    with store.tx() as c:
        job = store.job(user.tenant_id, job_id, c)
        lc = _lifecycle(job)
        if lc.state not in (JobState.APPROVED_ADVISORY, JobState.EXPORTED):
            raise WorkflowError("only an approved job can be reopened")
        lc.transition(JobState.REVIEW_READY, actor=user.id, reason=f"reopened: {reason}")
        lc.pinned_versions = {}
        _save_lifecycle(store, c, user, job, lc, expected_version)
    return store.job(user.tenant_id, job_id)


# -------------------------------------------------------------------- export
def export_bundle(store: Store, user: User, job_id: str) -> dict[str, Any]:
    """Everything an export needs; marks the job EXPORTED. Refuses stale approvals."""
    require(user, Role.REVIEWER)
    with store.tx() as c:
        job = store.job(user.tenant_id, job_id, c)
        rev = store.revision(user.tenant_id, job["current_revision"], c)
        lc = _lifecycle(job)
        current = {"revision": rev["label"], "document": rev["document_sha256"]}
        if not lc.can_export(current):
            raise WorkflowError("export requires a current approval of this revision")
        rows = [r for r in store.requirements(rev["id"], c)
                if r["requirement"].reviewer_state is ReviewerState.APPROVED]
        review = c.execute("SELECT data FROM reviews WHERE job_id=? AND revision_id=? "
                           "ORDER BY id DESC LIMIT 1", (job_id, rev["id"])).fetchone()
        review_data = json.loads(review["data"]) if review else None
        if review_data:
            who = c.execute("SELECT name FROM users WHERE id=?",
                            (review_data["reviewer_id"],)).fetchone()
            review_data["reviewer_name"] = who["name"] if who else review_data["reviewer_id"]
        if lc.state is JobState.APPROVED_ADVISORY:
            lc.transition(JobState.EXPORTED, actor=user.id, reason="exported")
            _save_lifecycle(store, c, user, job, lc, None)
        store.audit(c, user.tenant_id, user.id, "job.export", f"job:{job_id}", **current)
    changes = store.changes(rev["id"]) if rev["previous"] else []
    part = PartRevision(tenant_id=user.tenant_id, job_id=job_id, part_id=job["part_id"],
                        revision=rev["label"], source_hash=rev["document_sha256"],
                        units=Unit(rev["units"]), parser_version=rev["parser_version"])
    return {"job": store.job(user.tenant_id, job_id), "revision": rev, "part": part,
            "rows": rows, "review": review_data,
            "changes": changes}


# --------------------------------------------------------- measured results
def create_run(store: Store, user: User, job_id: str, run_id: str) -> dict[str, Any]:
    require(user, Role.ESTIMATOR)
    with store.tx() as c:
        job = store.job(user.tenant_id, job_id, c)
        if job["state"] not in (JobState.APPROVED_ADVISORY.value, JobState.EXPORTED.value):
            raise WorkflowError("measurements can only be recorded against an approved job")
        if c.execute("SELECT 1 FROM runs WHERE tenant_id=? AND id=?",
                     (user.tenant_id, run_id)).fetchone():
            raise ConflictError("run id already exists")
        c.execute("INSERT INTO runs VALUES (?,?,?,?,?,?,?)",
                  (run_id, user.tenant_id, job_id, job["current_revision"], "[]", user.id,
                   datetime.now(UTC).isoformat(timespec="seconds")))
        store.audit(c, user.tenant_id, user.id, "run.create", f"job:{job_id}", run=run_id)
    return {"id": run_id, "job_id": job_id, "revision_id": job["current_revision"]}


def parse_measurement_csv(text: str, rows: list[dict[str, Any]]) -> list[Measurement]:
    """Columns: ``balloon`` or ``requirement_id``, ``value``, ``unit``; optional
    ``uncertainty``, ``instrument``. Units are required on every row (FR05)."""
    by_balloon = {str(r["balloon"]): r["requirement"].id for r in rows if r["balloon"]}
    out: list[Measurement] = []
    reader = csv.DictReader(io.StringIO(text))
    for n, line in enumerate(reader, start=2):
        line = {(k or "").strip().lower(): (v or "").strip() for k, v in line.items()}
        rid = line.get("requirement_id") or by_balloon.get(line.get("balloon", ""))
        if not rid:
            raise WorkflowError(f"line {n}: unknown balloon/requirement")
        try:
            out.append(Measurement(
                characteristic_id=rid, value=Decimal(line["value"].replace(",", ".")),
                unit=parse_unit(line.get("unit") or None),
                uncertainty=Decimal(line["uncertainty"]) if line.get("uncertainty") else None,
                instrument_id=line.get("instrument") or None,
                reading_index=int(line.get("reading") or 1)))
        except (KeyError, InvalidOperation, UnitError, ValueError) as exc:
            raise WorkflowError(f"line {n}: {exc}") from exc
    return out


def record_measurements(store: Store, user: User, run_id: str,
                        measurements: list[Measurement]) -> list[dict[str, Any]]:
    require(user, Role.ESTIMATOR)
    with store.tx() as c:
        run = c.execute("SELECT * FROM runs WHERE tenant_id=? AND id=?",
                        (user.tenant_id, run_id)).fetchone()
        if run is None:
            raise NotFound("run")
        reqs = [r["requirement"] for r in store.requirements(run["revision_id"], c)]
        comps = [{"requirement_id": x.requirement_id, "verdict": x.verdict.value,
                  "measured": None if x.measured is None else str(x.measured),
                  "unit": None if x.unit is None else x.unit.value, "note": x.note}
                 for x in ADAPTER.compare(reqs, measurements)]
        c.execute("UPDATE runs SET comparisons=? WHERE tenant_id=? AND id=?",
                  (json.dumps(comps), user.tenant_id, run_id))
        store.audit(c, user.tenant_id, user.id, "run.measurements", f"job:{run['job_id']}",
                    run=run_id, count=len(comps))
    return comps


def _first_error(exc: Exception) -> str:
    errs = getattr(exc, "errors", None)
    if callable(errs):
        e = errs()[0]
        return str(e.get("msg", exc)).removeprefix("Value error, ")
    return str(exc)


# ------------------------------------------------- instruments and numbering
def _invalidate(lc: Lifecycle, user: User, reason: str) -> None:
    if lc.state in (JobState.APPROVED_ADVISORY, JobState.EXPORTED):
        lc.transition(JobState.REVIEW_READY, actor=user.id,
                      reason=f"approval invalidated: {reason}")
        lc.pinned_versions = {}


def set_instrument(store: Store, user: User, rev_id: str, req_id: str, instrument: str | None,
                   *, expected_version: int | None) -> None:
    """The reviewer's instrument choice for a characteristic (FR04). Part of the
    approved plan, so changing it removes an approval."""
    require(user, Role.ESTIMATOR)
    instrument = (instrument or "").strip()[:120] or None
    with store.tx() as c:
        job, _ = _job_for_revision(store, user, rev_id, c)
        if req_id not in {r["requirement"].id for r in store.requirements(rev_id, c)}:
            raise NotFound("requirement")
        store.set_instrument(c, rev_id, req_id, instrument)
        lc = _lifecycle(job)
        _invalidate(lc, user, f"instrument for {req_id} changed")
        _save_lifecycle(store, c, user, job, lc, expected_version)
        store.audit(c, user.tenant_id, user.id, "requirement.instrument", f"job:{job['id']}",
                    revision=rev_id, requirement=req_id, instrument=instrument)


def renumber_balloons(store: Store, user: User, rev_id: str, *, mode: str = "reading_order",
                      mapping: dict[str, int] | None = None, start: int = 1,
                      expected_version: int | None) -> dict[str, int]:
    """Customer-controlled numbering (FR06).

    ``reading_order``: number non-rejected requirements by page, then top-to-bottom
    and left-to-right. ``compact``: keep the current order, remove gaps.
    ``mapping``: explicit ``{requirement_id: balloon}`` for the listed ones; numbers
    must stay unique.
    """
    require(user, Role.ESTIMATOR)
    with store.tx() as c:
        job, _ = _job_for_revision(store, user, rev_id, c)
        rows = store.requirements(rev_id, c)
        live = [r for r in rows if r["requirement"].reviewer_state is not ReviewerState.REJECTED]
        if mode == "mapping":
            if not mapping:
                raise WorkflowError("mapping is empty")
            known = {r["requirement"].id for r in rows}
            if set(mapping) - known:
                raise WorkflowError(f"unknown requirements {sorted(set(mapping) - known)}")
            new = {r["requirement"].id: r["balloon"] for r in rows}
            new.update({k: int(v) for k, v in mapping.items()})
            used = [b for b in new.values() if b is not None]
            if any(b < 1 for b in used) or len(used) != len(set(used)):
                raise WorkflowError("balloon numbers must be unique positive integers")
        else:
            if mode == "reading_order":
                def key(r: dict[str, Any]) -> tuple[Any, ...]:
                    src = r["requirement"].source
                    bb = src.bbox or (0.0, 0.0, 0.0, 0.0)
                    return (src.page or 0, round(bb[1] / 12), bb[0])
                ordered = sorted(live, key=key)
            elif mode == "compact":
                ordered = sorted(live, key=lambda r: (r["balloon"] is None, r["balloon"] or 0))
            else:
                raise WorkflowError(f"unknown numbering mode {mode!r}")
            new = {r["requirement"].id: None for r in rows}
            new.update({r["requirement"].id: i for i, r in enumerate(ordered, start=start)})
        for r in rows:
            q = r["requirement"]
            if new[q.id] != r["balloon"]:
                store.put_requirement(c, rev_id, q, new[q.id], r["flags"], user.id)
        lc = _lifecycle(job)
        _invalidate(lc, user, "balloons renumbered")
        _save_lifecycle(store, c, user, job, lc, expected_version)
        store.audit(c, user.tenant_id, user.id, "balloons.renumber", f"job:{job['id']}",
                    revision=rev_id, mode=mode, balloons=new)
    return {k: v for k, v in new.items() if v is not None}


# --------------------------------------------------------------- templates
def create_template(store: Store, user: User, *, name: str, mapping: dict[str, Any],
                    data: bytes | None) -> dict[str, Any]:
    from manufac_ai.templates import TemplateError, check_xlsx, fill, validate_mapping

    require(user, Role.REVIEWER)
    try:
        m = validate_mapping(mapping)
        if data is not None:
            check_xlsx(data)
            fill(data, m, {}, [])  # proves the sheet and cells exist
    except TemplateError as exc:
        raise WorkflowError(str(exc)) from exc
    tid = _new_id("tpl")
    sha = None
    with store.tx() as c:
        if data is not None:
            from manufac_ai.ingest.pdf import sha256 as _sha

            sha = _sha(data)
            store.put_object(user.tenant_id, sha, data, ".xlsx")
        c.execute("INSERT INTO templates VALUES (?,?,?,?,?,?,?)",
                  (tid, user.tenant_id, name.strip()[:100] or "template", json.dumps(m), sha,
                   user.id, datetime.now(UTC).isoformat(timespec="seconds")))
        store.audit(c, user.tenant_id, user.id, "template.create", f"template:{tid}",
                    name=name, mapping=m, sha256=sha)
    return {"id": tid, "name": name, "mapping": m, "sha256": sha}


def list_templates(store: Store, user: User) -> list[dict[str, Any]]:
    with store.read() as c:
        rows = c.execute("SELECT * FROM templates WHERE tenant_id=? ORDER BY created_at",
                         (user.tenant_id,)).fetchall()
    builtin = {"id": "builtin-fai", "name": "Built-in first-article layout", "builtin": True}
    return [builtin] + [{"id": r["id"], "name": r["name"], "mapping": json.loads(r["mapping"]),
                         "sha256": r["sha256"], "created_at": r["created_at"]} for r in rows]


def load_template(store: Store, user: User, template_id: str) -> tuple[bytes, dict[str, Any]]:
    from manufac_ai.templates import default_template

    if template_id == "builtin-fai":
        return default_template()
    with store.read() as c:
        r = c.execute("SELECT * FROM templates WHERE tenant_id=? AND id=?",
                      (user.tenant_id, template_id)).fetchone()
    if r is None:
        raise NotFound("template")
    mapping = json.loads(r["mapping"])
    if r["sha256"] is None:
        data, _ = default_template()
    else:
        data = store.get_object(user.tenant_id, r["sha256"], ".xlsx")
    return data, mapping


def measurements_from_xlsx(store: Store, user: User, run_id: str, data: bytes,
                           template_id: str) -> list[Measurement]:
    """Read measured values from a filled-in template (FR05) into Measurements."""
    from manufac_ai.templates import TemplateError, read_measurements

    _, mapping = load_template(store, user, template_id)
    with store.read() as c:
        run = c.execute("SELECT * FROM runs WHERE tenant_id=? AND id=?",
                        (user.tenant_id, run_id)).fetchone()
    if run is None:
        raise NotFound("run")
    rows = store.requirements(run["revision_id"])
    try:
        lines = read_measurements(data, mapping)
    except TemplateError as exc:
        raise WorkflowError(str(exc)) from exc
    buf = io.StringIO()
    w = csv.writer(buf)
    key = "balloon" if "balloon" in mapping["columns"] else "requirement_id"
    w.writerow([key, "value", "unit"])
    for ln in lines:
        w.writerow([ln[key], ln["value"], ln["unit"]])
    return parse_measurement_csv(buf.getvalue(), rows)
