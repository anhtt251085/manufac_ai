"""Geometry jobs, capability registry, plans, outcomes and calibration (spec §03–§08).

Rules implemented here:

* Capabilities are versioned. A new version starts unapproved; approval is by a
  reviewer who did not author that version (admins excepted, for one-person labs).
  Expired, retired or unapproved capabilities are unknown and block plans.
* A plan pins the capability version, geometry hash and drawing revision it was
  made from. If any of them changes, the plan is stale: an approval is withdrawn
  and it cannot be exported.
* Calibration uses only this tenant's own measured runs whose data owner allowed
  learning (``learning_permitted``); there is no cross-customer training.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

from manufac_ai.adapters.base import Abstention
from manufac_ai.adapters.cnc3_v1 import CNC3Adapter
from manufac_ai.adapters.fff_v1 import FFFAdapter
from manufac_ai.adapters.laser2d_v1 import Laser2DAdapter
from manufac_ai.adapters.planning_base import Candidate, PlanContext, PlanningAdapter
from manufac_ai.geometry import GeometryError, analyze, detect_kind
from manufac_ai.lifecycle import JobState
from manufac_ai.mir.models import (
    CandidatePlan,
    Capability,
    Outcome,
    Review,
    ReviewDecision,
    ReviewerState,
)
from manufac_ai.service import Forbidden, WorkflowError, _new_id, require
from manufac_ai.store import ConflictError, NotFound, Role, Store, User, now

ADAPTERS: dict[str, PlanningAdapter] = {
    "fff": FFFAdapter(), "laser2d": Laser2DAdapter(), "cnc3": CNC3Adapter()}
GEOMETRY_FOR = {"fff": ("stl", "3mf", "step"), "laser2d": ("dxf",), "cnc3": ("step",)}
MAX_GEOMETRY_BYTES = 100 * 1024 * 1024


# ---------------------------------------------------------------- geometry
def add_geometry(store: Store, user: User, *, data: bytes, filename: str, unit: str | None,
                 job_id: str | None = None, part_id: str | None = None,
                 title: str | None = None) -> dict[str, Any]:
    """Analyse a geometry file in the sandbox and attach it to a job (new or existing)."""
    require(user, Role.ESTIMATOR)
    if not data or len(data) > MAX_GEOMETRY_BYTES:
        raise WorkflowError("geometry file must be between 1 byte and 100 MB")
    try:
        kind = detect_kind(data, filename)
        result = analyze(data, kind, unit)
    except GeometryError as exc:
        raise WorkflowError(str(exc)) from exc
    from manufac_ai.ingest.pdf import sha256

    sha = sha256(data)
    ts = now()
    with store.tx() as c:
        if job_id is None:
            if not part_id:
                raise WorkflowError("part_id is required for a new job")
            job_id = _new_id("job")
            c.execute("INSERT INTO jobs VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                      (job_id, user.tenant_id, part_id, title or part_id, JobState.DRAFT.value,
                       1, "{}", None, user.id, ts, ts))
            store.audit(c, user.tenant_id, user.id, "job.create", f"job:{job_id}",
                        part_id=part_id, geometry=sha)
        else:
            store.job(user.tenant_id, job_id, c)
            store.bump(c, user.tenant_id, job_id, None)
        store.put_object(user.tenant_id, sha, data, f".{kind}")
        c.execute("INSERT OR IGNORE INTO files VALUES (?,?,?,?,?,?,?)",
                  (user.tenant_id, sha, kind, filename[:200], len(data), json.dumps(result), ts))
        c.execute("INSERT OR REPLACE INTO job_files VALUES (?,?,?,?,?,?)",
                  (job_id, user.tenant_id, sha, kind, user.id, ts))
        store.audit(c, user.tenant_id, user.id, "geometry.add", f"job:{job_id}", sha256=sha,
                    kind=kind, unit=result.get("unit"), sandbox=result.get("_sandbox"))
        _invalidate_stale_plans(store, c, user, job_id)
    return {"job_id": job_id, "sha256": sha, "kind": kind, "analysis": result}


def job_files(store: Store, tenant: str, job_id: str, c: Any = None) -> list[dict[str, Any]]:
    if c is None:
        with store.read() as rc:
            return job_files(store, tenant, job_id, rc)
    rows = c.execute("SELECT jf.*, f.filename, f.size, f.analysis FROM job_files jf JOIN files f "
                     "ON f.tenant_id = jf.tenant_id AND f.sha256 = jf.sha256 "
                     "WHERE jf.job_id=? AND jf.tenant_id=? ORDER BY jf.added_at, jf.rowid",
                     (job_id, tenant)).fetchall()
    return [{"sha256": r["sha256"], "kind": r["kind"], "filename": r["filename"],
             "size": r["size"], "added_at": r["added_at"],
             "analysis": json.loads(r["analysis"])} for r in rows]


# ------------------------------------------------------------ capabilities
_CLIENT_FORBIDDEN = {"approved_by", "approved_at"}


def _cap_row(r: Any) -> dict[str, Any]:
    return {"id": r["id"], "version": r["version"], "state": r["state"],
            "capability": json.loads(r["data"]), "created_by": r["created_by"],
            "created_at": r["created_at"]}


def save_capability(store: Store, user: User, data: dict[str, Any]) -> dict[str, Any]:
    """Create a capability, or a new version of an existing one (unapproved)."""
    require(user, Role.REVIEWER)
    data = {k: v for k, v in data.items() if k not in _CLIENT_FORBIDDEN}
    try:
        cap = Capability.model_validate(data)
    except ValueError as exc:
        from manufac_ai.service import _first_error
        raise WorkflowError(_first_error(exc)) from exc
    with store.tx() as c:
        prev = c.execute("SELECT * FROM capabilities WHERE tenant_id=? AND id=? "
                         "ORDER BY version DESC LIMIT 1", (user.tenant_id, cap.id)).fetchone()
        version = 1 if prev is None else prev["version"] + 1
        if prev is not None:
            c.execute("UPDATE capabilities SET state='superseded' WHERE tenant_id=? AND id=? "
                      "AND state IN ('draft','approved')", (user.tenant_id, cap.id))
        c.execute("INSERT INTO capabilities VALUES (?,?,?,?,?,?,?)",
                  (user.tenant_id, cap.id, version, cap.model_dump_json(), "draft", user.id,
                   now()))
        store.audit(c, user.tenant_id, user.id, "capability.save", f"capability:{cap.id}",
                    version=version, data=cap.model_dump(mode="json"))
        _invalidate_plans_for_capability(store, c, user, cap.id)
    return get_capability(store, user, cap.id)


def approve_capability(store: Store, user: User, cap_id: str, version: int, *,
                       expires_at: datetime | None = None, reason: str = "") -> dict[str, Any]:
    require(user, Role.REVIEWER)
    with store.tx() as c:
        r = c.execute("SELECT * FROM capabilities WHERE tenant_id=? AND id=? AND version=?",
                      (user.tenant_id, cap_id, version)).fetchone()
        if r is None:
            raise NotFound("capability version")
        if r["state"] != "draft":
            raise WorkflowError(f"version {version} is {r['state']}, not a draft")
        if r["created_by"] == user.id and user.role is not Role.ADMIN:
            raise Forbidden("a capability version must be approved by someone other than "
                            "its author (four-eyes rule)")
        cap = Capability.model_validate_json(r["data"])
        unknown = [u for u in cap.unknown_fields if u not in ("approved_by", "approved_at")]
        if unknown:
            raise WorkflowError("cannot approve with unknown fields: " + ", ".join(unknown))
        cap = cap.model_copy(update={"approved_by": user.id, "approved_at": datetime.now(UTC),
                                     "expires_at": expires_at})
        Capability.model_validate(cap.model_dump())
        c.execute("UPDATE capabilities SET data=?, state='approved' WHERE tenant_id=? AND id=? "
                  "AND version=?", (cap.model_dump_json(), user.tenant_id, cap_id, version))
        store.audit(c, user.tenant_id, user.id, "capability.approve", f"capability:{cap_id}",
                    version=version, expires_at=None if expires_at is None
                    else expires_at.isoformat(), reason=reason)
    return get_capability(store, user, cap_id)


def retire_capability(store: Store, user: User, cap_id: str, reason: str) -> dict[str, Any]:
    require(user, Role.REVIEWER)
    with store.tx() as c:
        n = c.execute("UPDATE capabilities SET state='retired' WHERE tenant_id=? AND id=? AND "
                      "state IN ('draft','approved')", (user.tenant_id, cap_id)).rowcount
        if not n:
            raise NotFound("active capability")
        store.audit(c, user.tenant_id, user.id, "capability.retire", f"capability:{cap_id}",
                    reason=reason)
        _invalidate_plans_for_capability(store, c, user, cap_id)
    return get_capability(store, user, cap_id)


def get_capability(store: Store, user: User, cap_id: str) -> dict[str, Any]:
    with store.read() as c:
        rows = c.execute("SELECT * FROM capabilities WHERE tenant_id=? AND id=? ORDER BY version",
                         (user.tenant_id, cap_id)).fetchall()
    if not rows:
        raise NotFound("capability")
    return {"id": cap_id, "versions": [_cap_row(r) for r in rows],
            "current": _cap_row(rows[-1])}


def list_capabilities(store: Store, user: User, process: str | None = None
                      ) -> list[dict[str, Any]]:
    with store.read() as c:
        rows = c.execute("SELECT * FROM capabilities c1 WHERE tenant_id=? AND version = ("
                         "SELECT MAX(version) FROM capabilities c2 WHERE c2.tenant_id=c1.tenant_id"
                         " AND c2.id=c1.id) ORDER BY id", (user.tenant_id,)).fetchall()
    out = [_cap_row(r) for r in rows]
    return [x for x in out if process is None or x["capability"]["process"] == process]


def _active_caps(store: Store, tenant: str, c: Any) -> dict[str, tuple[Capability, int]]:
    rows = c.execute("SELECT * FROM capabilities WHERE tenant_id=? AND state='approved'",
                     (tenant,)).fetchall()
    return {r["id"]: (Capability.model_validate_json(r["data"]), r["version"]) for r in rows}


# ------------------------------------------------------------- calibration
def calibration_for(store: Store, tenant: str, cap_id: str, c: Any = None) -> dict[str, Any]:
    """Fit bias and deviation models from this tenant's permitted FFF runs."""
    from manufac_ai.fff.surrogate import BiasModel, NotCalibrated, ResponseSurface

    if c is None:
        with store.read() as rc:
            return calibration_for(store, tenant, cap_id, rc)
    rows = c.execute("SELECT data FROM outcomes WHERE tenant_id=? AND kind='fff_run'",
                     (tenant,)).fetchall()
    runs = [json.loads(r["data"]) for r in rows]
    runs = [r for r in runs if r.get("learning_permitted")
            and r.get("observations", {}).get("profile") == cap_id]
    out: dict[str, Any] = {"runs": len(runs)}

    def vals(r: dict[str, Any], k: str) -> float | None:
        v = r.get("values", {}).get(k)
        return None if v is None else float(v)

    for key, pred, act in (("time_bias", "predicted_time_min", "time_min"),
                           ("mass_bias", "predicted_mass_g", "mass_g")):
        pairs = [(vals(r, pred), vals(r, act)) for r in runs]
        pairs = [(a, b) for a, b in pairs if a is not None and b is not None]
        try:
            out[key] = BiasModel().fit([a for a, _ in pairs], [b for _, b in pairs])
        except NotCalibrated as exc:
            out[f"{key}_abstain"] = str(exc)
    pts = [r for r in runs if vals(r, "dim_error_mm") is not None
           and vals(r, "layer_height_mm") is not None and vals(r, "infill_fraction") is not None
           and r.get("observations", {}).get("orientation")]
    try:
        out["deviation_model"] = ResponseSurface(
            ("layer_height_mm", "infill_fraction"), ("orientation",)).fit(
            [{"layer_height_mm": vals(r, "layer_height_mm"),
              "infill_fraction": vals(r, "infill_fraction"),
              "orientation": r["observations"]["orientation"]} for r in pts],
            [vals(r, "dim_error_mm") for r in pts])
    except NotCalibrated as exc:
        out["deviation_model_abstain"] = str(exc)
    return out


def calibration_report(store: Store, user: User, cap_id: str) -> dict[str, Any]:
    """Human-readable calibration state plus grouped interval coverage (spec E5)."""
    from manufac_ai.fff.surrogate import grouped_coverage

    cal = calibration_for(store, user.tenant_id, cap_id)
    rep: dict[str, Any] = {"capability": cap_id, "runs": cal["runs"]}
    for k in ("time_bias", "mass_bias"):
        rep[k] = cal[k].to_dict() if k in cal else {"abstain": cal.get(f"{k}_abstain")}
    with store.read() as c:
        rows = [json.loads(r["data"]) for r in c.execute(
            "SELECT data FROM outcomes WHERE tenant_id=? AND kind='fff_run'", (user.tenant_id,))]
    pts = [r for r in rows if r.get("learning_permitted")
           and r.get("observations", {}).get("profile") == cap_id
           and all(r.get("values", {}).get(k) is not None
                   for k in ("dim_error_mm", "layer_height_mm", "infill_fraction"))
           and r.get("observations", {}).get("orientation")]
    rep["deviation_coverage"] = grouped_coverage(
        [{"layer_height_mm": float(r["values"]["layer_height_mm"]),
          "infill_fraction": float(r["values"]["infill_fraction"]),
          "orientation": r["observations"]["orientation"]} for r in pts],
        [float(r["values"]["dim_error_mm"]) for r in pts],
        [r.get("observations", {}).get("group") or r.get("run_id") for r in pts],
        numeric=("layer_height_mm", "infill_fraction"), categorical=("orientation",))
    return rep


# ------------------------------------------------------------------- plans
def _plan_row(r: Any) -> dict[str, Any]:
    return {"id": r["id"], "job_id": r["job_id"], "process": r["process"],
            "plan_revision": r["plan_revision"], "state": r["state"],
            "plan": json.loads(r["data"]), "detail": json.loads(r["detail"]),
            "pinned": json.loads(r["pinned"]), "version": r["version"],
            "created_by": r["created_by"], "created_at": r["created_at"],
            "updated_at": r["updated_at"]}


def _current_pins(store: Store, tenant: str, job: dict[str, Any], process: str,
                  c: Any) -> dict[str, Any]:
    files = [f for f in job_files(store, tenant, job["id"], c) if f["kind"] in
             GEOMETRY_FOR.get(process, ())]
    rev = store.revision(tenant, job["current_revision"], c) if job["current_revision"] else None
    return {"geometry": files[-1]["sha256"] if files else None,
            "revision": rev["label"] if rev else None}


def stale_reasons(store: Store, tenant: str, plan: dict[str, Any], c: Any) -> list[str]:
    if plan["process"] == "fff_doe":
        pins = plan["pinned"]
        reasons = []
        caps = _active_caps(store, tenant, c)
        for cid, ver in pins.get("capabilities", {}).items():
            if cid not in caps or caps[cid][1] != ver:
                reasons.append(f"capability {cid} v{ver} is no longer the approved version")
        return reasons
    job = store.job(tenant, plan["job_id"], c)
    cur = _current_pins(store, tenant, job, plan["process"], c)
    pins = plan["pinned"]
    reasons = []
    if pins.get("geometry") != cur["geometry"]:
        reasons.append("geometry changed since the plan was made")
    if pins.get("revision") != cur["revision"]:
        reasons.append("drawing revision changed since the plan was made")
    cid, ver = pins.get("capability"), pins.get("capability_version")
    if cid:
        caps = _active_caps(store, tenant, c)
        if cid not in caps or caps[cid][1] != ver or not caps[cid][0].is_valid_at(
                datetime.now(UTC)):
            reasons.append(f"capability {cid} v{ver} is no longer approved and current")
    return reasons


def _invalidate(store: Store, c: Any, user: User, plan: dict[str, Any], reason: str) -> None:
    if plan["state"] in (JobState.APPROVED_ADVISORY.value, JobState.EXPORTED.value,
                         JobState.REVIEW_READY.value):
        c.execute("UPDATE plans SET state=?, version=version+1, updated_at=? WHERE id=?",
                  (JobState.NEEDS_INPUT.value, now(), plan["id"]))
        store.audit(c, user.tenant_id, user.id, "plan.invalidate", f"job:{plan['job_id']}",
                    plan=plan["id"], reason=reason)


def _invalidate_stale_plans(store: Store, c: Any, user: User, job_id: str) -> None:
    for r in c.execute("SELECT * FROM plans WHERE tenant_id=? AND job_id=?",
                       (user.tenant_id, job_id)).fetchall():
        plan = _plan_row(r)
        if reasons := stale_reasons(store, user.tenant_id, plan, c):
            _invalidate(store, c, user, plan, "; ".join(reasons))


def _invalidate_plans_for_capability(store: Store, c: Any, user: User, cap_id: str) -> None:
    for r in c.execute("SELECT * FROM plans WHERE tenant_id=?", (user.tenant_id,)).fetchall():
        plan = _plan_row(r)
        pinned = plan["pinned"]
        mine = pinned.get("capability") == cap_id or cap_id in pinned.get("capabilities", {})
        if mine and (reasons := stale_reasons(store, user.tenant_id, plan, c)):
            _invalidate(store, c, user, plan, "; ".join(reasons))


def generate_plans(store: Store, user: User, job_id: str, process: str, *, quantity: int = 1,
                   options: dict[str, Any] | None = None) -> dict[str, Any]:
    """Run the adapter and store its candidates (or its abstention) as plans."""
    require(user, Role.ESTIMATOR)
    if process not in ADAPTERS:
        raise WorkflowError(f"unknown process {process!r}; use one of {sorted(ADAPTERS)}")
    if not 1 <= quantity <= 100_000:
        raise WorkflowError("quantity must be between 1 and 100000")
    adapter = ADAPTERS[process]
    options = dict(options or {})
    with store.tx() as c:
        job = store.job(user.tenant_id, job_id, c)
        files = [f for f in job_files(store, user.tenant_id, job_id, c)
                 if f["kind"] in GEOMETRY_FOR[process]]
        geo = files[-1] if files else None
        reqs = []
        if job["current_revision"]:
            reqs = [r["requirement"] for r in store.requirements(job["current_revision"], c)
                    if r["requirement"].reviewer_state is ReviewerState.APPROVED]
        caps = _active_caps(store, user.tenant_id, c)
        cal = {cid: calibration_for(store, user.tenant_id, cid, c)
               for cid, (cap, _) in caps.items() if cap.process == "fff"} \
            if process == "fff" else {}
        ctx = PlanContext(job_id=job_id, part_id=job["part_id"],
                          geometry=geo["analysis"] if geo else None,
                          geometry_sha=geo["sha256"] if geo else None,
                          requirements=tuple(reqs),
                          capabilities=tuple(cap for cap, _ in caps.values()),
                          quantity=quantity, options=options, calibration=cal)
        result = adapter.propose(ctx)
        pins_base = _current_pins(store, user.tenant_id, job, process, c)
        c.execute("UPDATE plans SET state='SUPERSEDED', version=version+1, updated_at=? "
                  "WHERE tenant_id=? AND job_id=? AND process=? AND state NOT IN "
                  "('APPROVED_ADVISORY','EXPORTED','SUPERSEDED')",
                  (now(), user.tenant_id, job_id, process))
        rev_n = 1 + (c.execute("SELECT MAX(plan_revision) FROM plans WHERE tenant_id=? AND "
                               "job_id=? AND process=?", (user.tenant_id, job_id, process))
                     .fetchone()[0] or 0)
        stored = []
        if isinstance(result, Abstention):
            pid = _new_id("plan")
            empty = CandidatePlan(id=f"{job_id}.{process}.none", job_id=job_id, process=process,
                                  plan_revision=rev_n, assumptions=result.reasons)
            c.execute("INSERT INTO plans VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                      (pid, user.tenant_id, job_id, process, rev_n, empty.model_dump_json(),
                       json.dumps({"abstention": list(result.reasons)}),
                       JobState.UNSUPPORTED.value, json.dumps({**pins_base,
                                                               "adapter": adapter.manifest.key}),
                       1, user.id, now(), now()))
            store.audit(c, user.tenant_id, user.id, "plan.abstain", f"job:{job_id}",
                        process=process, reasons=list(result.reasons))
            return {"abstention": list(result.reasons), "plans": [pid]}
        for cand in result:
            ver = caps[cand.capability_id][1]
            report = adapter.validate(ctx, cand)
            state = JobState.REVIEW_READY if report.passed else JobState.NEEDS_INPUT
            plan = cand.plan.model_copy(update={"plan_revision": rev_n})
            pid = _new_id("plan")
            detail = {**cand.detail, "validation": {"checks": report.checks,
                                                    "unknowns": list(report.unknowns)},
                      "quantity": quantity, "options": options}
            pins = {**pins_base, "capability": cand.capability_id, "capability_version": ver,
                    "adapter": adapter.manifest.key}
            c.execute("INSERT INTO plans VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                      (pid, user.tenant_id, job_id, process, rev_n, plan.model_dump_json(),
                       json.dumps(detail, default=str), state.value, json.dumps(pins), 1,
                       user.id, now(), now()))
            stored.append(pid)
        store.audit(c, user.tenant_id, user.id, "plan.generate", f"job:{job_id}",
                    process=process, plans=stored, quantity=quantity)
    return {"plans": stored}


def list_plans(store: Store, user: User, job_id: str) -> list[dict[str, Any]]:
    with store.read() as c:
        store.job(user.tenant_id, job_id, c)
        rows = c.execute("SELECT * FROM plans WHERE tenant_id=? AND job_id=? ORDER BY "
                         "plan_revision DESC, created_at, rowid", (user.tenant_id, job_id))
        out = []
        for r in rows.fetchall():
            pl = _plan_row(r)
            pl["stale"] = stale_reasons(store, user.tenant_id, pl, c)
            out.append(_redact(pl, user))
        return out


def get_plan(store: Store, user: User, plan_id: str, c: Any = None) -> dict[str, Any]:
    if c is None:
        with store.read() as rc:
            return get_plan(store, user, plan_id, rc)
    r = c.execute("SELECT * FROM plans WHERE tenant_id=? AND id=?",
                  (user.tenant_id, plan_id)).fetchone()
    if r is None:
        raise NotFound("plan")
    pl = _plan_row(r)
    pl["stale"] = stale_reasons(store, user.tenant_id, pl, c)
    pl["reviews"] = [json.loads(x["data"]) for x in c.execute(
        "SELECT data FROM plan_reviews WHERE tenant_id=? AND plan_id=? ORDER BY id",
        (user.tenant_id, plan_id))]
    return _redact(pl, user)


def _redact(plan: dict[str, Any], user: User) -> dict[str, Any]:
    """Operators (below reviewer) never see a blind study's arm key."""
    if "unblinding_key" in plan["detail"] and not user.role.allows(Role.REVIEWER):
        plan = {**plan, "detail": {**plan["detail"], "unblinding_key": "hidden"}}
    return plan


def review_plan(store: Store, user: User, plan_id: str, *, decision: str, reason: str,
                expected_version: int | None) -> dict[str, Any]:
    require(user, Role.REVIEWER)
    try:
        dec = ReviewDecision(decision)
    except ValueError as exc:
        raise WorkflowError("decision must be approve, reject or request_changes") from exc
    if not reason.strip():
        raise WorkflowError("a reason is required")
    with store.tx() as c:
        pl = get_plan(store, user, plan_id, c)
        if expected_version is not None and pl["version"] != expected_version:
            raise ConflictError(f"plan changed (version {pl['version']}, you had "
                                f"{expected_version})")
        blockers = list(pl["stale"])
        if dec is ReviewDecision.APPROVE:
            if pl["state"] != JobState.REVIEW_READY.value:
                raise WorkflowError(f"only a REVIEW_READY plan can be approved (is {pl['state']})")
            failed = [k for k, v in pl["detail"].get("validation", {}).get("checks", {}).items()
                      if not v]
            blockers += [f"check failed: {k}" for k in failed]
            if blockers:
                raise WorkflowError("cannot approve: " + "; ".join(blockers))
        pins = {k: str(v) for k, v in pl["pinned"].items() if v is not None}
        review = Review(reviewer_id=user.id, reviewer_role=user.role.value, decision=dec,
                        reason=reason, source_versions=pins or {"plan": plan_id},
                        signed_at=datetime.now(UTC))
        state = {ReviewDecision.APPROVE: JobState.APPROVED_ADVISORY,
                 ReviewDecision.REJECT: JobState.UNSUPPORTED,
                 ReviewDecision.REQUEST_CHANGES: JobState.NEEDS_INPUT}[dec]
        state_value = "REJECTED" if dec is ReviewDecision.REJECT else state.value
        c.execute("INSERT INTO plan_reviews (tenant_id, plan_id, data, created_at) "
                  "VALUES (?,?,?,?)", (user.tenant_id, plan_id, review.model_dump_json(), now()))
        c.execute("UPDATE plans SET state=?, version=version+1, updated_at=? WHERE id=?",
                  (state_value, now(), plan_id))
        store.audit(c, user.tenant_id, user.id, f"plan.{dec.value}", f"job:{pl['job_id']}",
                    plan=plan_id, reason=reason, pins=pins)
    return get_plan(store, user, plan_id)


def export_plan(store: Store, user: User, plan_id: str) -> dict[str, Any]:
    require(user, Role.REVIEWER)
    with store.tx() as c:
        pl = get_plan(store, user, plan_id, c)
        if pl["state"] not in (JobState.APPROVED_ADVISORY.value, JobState.EXPORTED.value):
            raise WorkflowError("export requires an approved plan")
        if pl["stale"]:
            raise WorkflowError("plan is stale: " + "; ".join(pl["stale"]))
        if pl["state"] == JobState.APPROVED_ADVISORY.value:
            c.execute("UPDATE plans SET state=?, version=version+1, updated_at=? WHERE id=?",
                      (JobState.EXPORTED.value, now(), plan_id))
        store.audit(c, user.tenant_id, user.id, "plan.export", f"job:{pl['job_id']}",
                    plan=plan_id)
    if pl["process"] == "fff_doe":
        return {"format": "fff_doe.v1", "executable": False, "plan_id": plan_id,
                "stage": pl["detail"]["stage"], "runs": pl["detail"]["runs"],
                "reviews": pl["reviews"]}
    adapter = ADAPTERS[pl["process"]]
    cand = Candidate(CandidatePlan.model_validate(pl["plan"]), pl["detail"],
                     pl["pinned"].get("capability", ""), pl["pinned"].get("capability_version", 0))
    out = adapter.export(cand, approved=True)
    out.update(plan_id=plan_id, pinned=pl["pinned"], reviews=pl["reviews"])
    return out


# ---------------------------------------------------------------- outcomes
def record_outcome(store: Store, user: User, *, kind: str, data: dict[str, Any],
                   job_id: str | None = None, plan_id: str | None = None) -> dict[str, Any]:
    """Store a measured run (e.g. an FFF lab print). Failed runs are kept."""
    require(user, Role.ESTIMATOR)
    if kind not in ("fff_run", "laser_run", "cnc_run"):
        raise WorkflowError("kind must be fff_run, laser_run or cnc_run")
    try:
        oc = Outcome.model_validate(data)
    except ValueError as exc:
        from manufac_ai.service import _first_error
        raise WorkflowError(_first_error(exc)) from exc
    with store.tx() as c:
        if job_id:
            store.job(user.tenant_id, job_id, c)
        if c.execute("SELECT 1 FROM outcomes WHERE tenant_id=? AND id=?",
                     (user.tenant_id, oc.run_id)).fetchone():
            raise ConflictError("run id already exists")
        c.execute("INSERT INTO outcomes VALUES (?,?,?,?,?,?,?,?)",
                  (user.tenant_id, oc.run_id, job_id, plan_id, kind, oc.model_dump_json(),
                   user.id, now()))
        store.audit(c, user.tenant_id, user.id, "outcome.record",
                    f"job:{job_id}" if job_id else f"outcome:{oc.run_id}", run=oc.run_id,
                    kind=kind, learning_permitted=oc.learning_permitted)
    return {"run_id": oc.run_id, "kind": kind}


def list_outcomes(store: Store, user: User, kind: str | None = None) -> list[dict[str, Any]]:
    with store.read() as c:
        rows = c.execute("SELECT * FROM outcomes WHERE tenant_id=? ORDER BY created_at, rowid",
                         (user.tenant_id,)).fetchall()
    return [{"id": r["id"], "kind": r["kind"], "job_id": r["job_id"], "plan_id": r["plan_id"],
             "outcome": json.loads(r["data"]), "created_at": r["created_at"]}
            for r in rows if kind is None or r["kind"] == kind]


# --------------------------------------------------------------------- DOE
def create_doe(store: Store, user: User, *, stage: str, capability: str, printers: list[str],
               geometries: list[str], seed: int, factors: list[dict[str, Any]] | None = None,
               recommended: dict[str, Any] | None = None,
               recommended_capability: str | None = None) -> dict[str, Any]:
    """A lab run plan (stage B, C or D) stored as a plan that needs approval."""
    from manufac_ai.fff import doe

    require(user, Role.ESTIMATOR)
    with store.tx() as c:
        caps = _active_caps(store, user.tenant_id, c)
        if capability not in caps:
            raise WorkflowError(f"capability {capability} is not approved")
        cap, ver = caps[capability]
        pinned: dict[str, Any] = {"capabilities": {capability: ver}}
        detail: dict[str, Any] = {"stage": stage, "seed": seed}
        try:
            if stage == "B":
                runs = doe.stage_b(cap, printers, geometries, seed=seed)
            elif stage == "C":
                runs = doe.stage_c(cap, [doe.Factor(f["name"], f["low"], f["high"])
                                         for f in factors or []], printers, geometries, seed=seed)
            elif stage == "D":
                rc = recommended_capability or capability
                if rc not in caps:
                    raise WorkflowError(f"capability {rc} is not approved")
                pinned["capabilities"][rc] = caps[rc][1]
                runs, key = doe.stage_d(cap, recommended or {}, caps[rc][0], printers,
                                        geometries, seed=seed)
                detail["unblinding_key"] = key
            else:
                raise WorkflowError("stage must be B, C or D")
        except doe.DoeError as exc:
            raise WorkflowError(str(exc)) from exc
        detail.update(runs=runs, total=len(runs))
        pid = _new_id("plan")
        body = CandidatePlan(id=f"doe.{stage}.{pid}", job_id="lab", process="fff_doe",
                             plan_revision=1, objective=f"FFF lab protocol stage {stage}",
                             assumptions=("trained operator supervises every print",
                                          "failed runs are logged, not discarded"))
        c.execute("INSERT INTO plans VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                  (pid, user.tenant_id, _lab_job(store, c, user), "fff_doe", 1,
                   body.model_dump_json(), json.dumps(detail, default=str),
                   JobState.REVIEW_READY.value, json.dumps(pinned), 1, user.id, now(), now()))
        store.audit(c, user.tenant_id, user.id, "doe.create", f"plan:{pid}", stage=stage,
                    runs=len(runs), capability=capability)
    return get_plan(store, user, pid)


def _lab_job(store: Store, c: Any, user: User) -> str:
    """A per-tenant job that holds lab DOE plans."""
    jid = "lab_" + user.tenant_id[:40]
    if c.execute("SELECT 1 FROM jobs WHERE id=?", (jid,)).fetchone() is None:
        ts = now()
        c.execute("INSERT INTO jobs VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                  (jid, user.tenant_id, "LAB", "FFF lab protocol", JobState.DRAFT.value, 1,
                   "{}", None, user.id, ts, ts))
    return jid


def e4_report(store: Store, user: User, plan_id: str) -> dict[str, Any]:
    """Unblind a stage-D plan with its recorded runs and compute the E4 verdict."""
    from manufac_ai.fff.analysis import paired_comparison

    require(user, Role.REVIEWER)
    pl = get_plan(store, user, plan_id)
    key = pl["detail"].get("unblinding_key")
    if pl["process"] != "fff_doe" or not isinstance(key, dict):
        raise WorkflowError("not a stage-D confirmation plan")
    runs = {r["code"]: r for r in pl["detail"]["runs"]}
    rows = []
    for o in list_outcomes(store, user, "fff_run"):
        code = o["outcome"]["observations"].get("code")
        if code in key:
            v = o["outcome"]["values"]
            if "time_min" in v and "cost" in v and "conforming" in o["outcome"]["observations"]:
                rows.append({"arm": key[code], "geometry": runs[code]["geometry"],
                             "printer": runs[code]["printer"], "repeat": runs[code]["repeat"],
                             "time_min": float(v["time_min"]), "cost": float(v["cost"]),
                             "conforming": o["outcome"]["observations"]["conforming"] == "true"})
    return {"plan": plan_id, "recorded": len(rows), "expected": len(key),
            **paired_comparison(rows)}
