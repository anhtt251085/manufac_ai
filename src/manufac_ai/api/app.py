"""HTTP API (Technical Spec v0.2 §04) -- in-memory reference implementation.

* Tenant-scoped: every request carries ``X-Tenant-ID``; cross-tenant ids 404.
* Idempotent creates: ``Idempotency-Key`` on POST /jobs and POST /runs.
* Optimistic concurrency: review requires ``If-Match: <job version>``.
* No machine-write endpoints exist, by design (E7).

Persistence (PostgreSQL + object store) replaces ``Store`` behind the same API.
"""

from __future__ import annotations

import itertools
import threading
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import FastAPI, Header, HTTPException, Response
from pydantic import BaseModel, Field

from manufac_ai.adapters import Abstention, InspectAdapter
from manufac_ai.lifecycle import JobState, Lifecycle, TransitionError
from manufac_ai.mir.models import (
    CandidatePlan,
    Measurement,
    PartRevision,
    Requirement,
    Review,
    ReviewDecision,
)

Tenant = Annotated[str, Header(alias="X-Tenant-ID", min_length=1, max_length=128)]


class JobCreate(BaseModel):
    part: PartRevision
    requirements: list[Requirement] = Field(default_factory=list)


class SourceUpdate(BaseModel):
    key: str = Field(min_length=1)
    version: str = Field(min_length=1)


class RunCreate(BaseModel):
    plan_id: str
    run_id: str


class MeasurementBatch(BaseModel):
    measurements: list[Measurement]


@dataclass
class Job:
    id: str
    tenant: str
    part: PartRevision
    requirements: list[Requirement]
    lifecycle: Lifecycle = field(default_factory=Lifecycle)
    version: int = 1
    flags: list[dict[str, Any]] = field(default_factory=list)
    plan_ids: list[str] = field(default_factory=list)

    def current_versions(self) -> dict[str, str]:
        return {"part_revision": self.part.revision, "source_hash": self.part.source_hash}


@dataclass
class Store:
    jobs: dict[str, Job] = field(default_factory=dict)
    plans: dict[str, tuple[str, CandidatePlan]] = field(default_factory=dict)  # id -> (job, plan)
    runs: dict[str, dict[str, Any]] = field(default_factory=dict)
    idem: dict[tuple[str, str, str], str] = field(default_factory=dict)
    audit: list[dict[str, Any]] = field(default_factory=list)
    lock: threading.Lock = field(default_factory=threading.Lock)
    seq: itertools.count = field(default_factory=lambda: itertools.count(1))

    def log(self, tenant: str, action: str, **detail: Any) -> None:
        self.audit.append({"at": datetime.now(UTC).isoformat(), "tenant": tenant,
                           "action": action, **detail})


def create_app(store: Store | None = None) -> FastAPI:
    app = FastAPI(title="TLA Manufacturing Intelligence", version="0.1.0")
    st = store or Store()
    adapter = InspectAdapter()
    app.state.store = st

    def get_job(tenant: str, job_id: str) -> Job:
        job = st.jobs.get(job_id)
        if job is None or job.tenant != tenant:
            raise HTTPException(404, "job not found")
        return job

    def get_plan(tenant: str, plan_id: str) -> tuple[Job, CandidatePlan]:
        entry = st.plans.get(plan_id)
        if entry is None:
            raise HTTPException(404, "plan not found")
        job = get_job(tenant, entry[0])
        return job, entry[1]

    def status_body(job: Job) -> dict[str, Any]:
        return {"job_id": job.id, "state": job.lifecycle.state, "version": job.version,
                "part_revision": job.part.revision, "flags": job.flags,
                "plans": job.plan_ids}

    @app.post("/jobs", status_code=201)
    def create_job(body: JobCreate, response: Response, tenant: Tenant,
                   idempotency_key: Annotated[str | None, Header()] = None) -> dict[str, Any]:
        if body.part.tenant_id != tenant:
            raise HTTPException(403, "part.tenant_id does not match X-Tenant-ID")
        with st.lock:
            if idempotency_key and (k := (tenant, "jobs", idempotency_key)) in st.idem:
                response.status_code = 200
                return status_body(st.jobs[st.idem[k]])
            job_id = f"job_{next(st.seq)}"
            job = Job(job_id, tenant, body.part, list(body.requirements))
            flags = adapter.analyze(body.part, job.requirements)
            job.flags = [f.__dict__ for f in flags]
            scope = adapter.supports(body.part, job.requirements, None)
            if isinstance(scope, Abstention):
                target = (JobState.NEEDS_INPUT if not job.requirements
                          else JobState.UNSUPPORTED)
                job.lifecycle.transition(target, actor="system", reason="; ".join(scope.reasons))
            elif any(f.critical for f in flags):
                job.lifecycle.transition(JobState.NEEDS_INPUT, actor="system",
                                         reason="critical flags need input")
            else:
                job.lifecycle.transition(JobState.REVIEW_READY, actor="system",
                                         reason="analysis complete")
            st.jobs[job_id] = job
            if idempotency_key:
                st.idem[(tenant, "jobs", idempotency_key)] = job_id
            st.log(tenant, "job.create", job_id=job_id, state=job.lifecycle.state)
        response.headers["ETag"] = str(job.version)
        return status_body(job)

    @app.get("/jobs/{job_id}/status")
    def job_status(job_id: str, tenant: Tenant, response: Response) -> dict[str, Any]:
        job = get_job(tenant, job_id)
        response.headers["ETag"] = str(job.version)
        return status_body(job)

    @app.get("/jobs/{job_id}/requirements")
    def job_requirements(job_id: str, tenant: Tenant) -> list[Requirement]:
        return get_job(tenant, job_id).requirements

    @app.post("/jobs/{job_id}/sources")
    def update_source(job_id: str, body: SourceUpdate, tenant: Tenant) -> dict[str, Any]:
        """Report a changed revision/profile; invalidates approval if pinned."""
        with st.lock:
            job = get_job(tenant, job_id)
            invalidated = job.lifecycle.notify_source_change(body.key, body.version)
            if body.key == "part_revision":
                job.part = job.part.model_copy(update={"revision": body.version})
            job.version += 1
            st.log(tenant, "job.source_change", job_id=job_id, key=body.key,
                   invalidated=invalidated)
        return {**status_body(job), "approval_invalidated": invalidated}

    @app.post("/jobs/{job_id}/plans", status_code=201)
    def create_plans(job_id: str, tenant: Tenant) -> list[CandidatePlan]:
        with st.lock:
            job = get_job(tenant, job_id)
            result = adapter.propose(job.part, job.requirements, None)
            if isinstance(result, Abstention):
                raise HTTPException(422, {"abstention": list(result.reasons)})
            out = []
            for p in result:
                rev = sum(1 for pid in job.plan_ids if pid.startswith(p.id)) + 1
                plan = p.model_copy(update={"id": f"{p.id}.r{rev}", "plan_revision": rev})
                st.plans[plan.id] = (job.id, plan)
                job.plan_ids.append(plan.id)
                out.append(plan)
            job.version += 1
            st.log(tenant, "plan.create", job_id=job_id, plans=[p.id for p in out])
        return out

    @app.post("/plans/{plan_id}/review")
    def review_plan(plan_id: str, review: Review, tenant: Tenant,
                    if_match: Annotated[str, Header(alias="If-Match")]) -> dict[str, Any]:
        with st.lock:
            job, plan = get_plan(tenant, plan_id)
            if if_match.strip('"') != str(job.version):
                raise HTTPException(412, f"version mismatch: current is {job.version}")
            if review.source_versions and review.source_versions != {
                    k: v for k, v in job.current_versions().items()
                    if k in review.source_versions}:
                raise HTTPException(409, "review pins stale source versions")
            try:
                if review.decision is ReviewDecision.APPROVE:
                    if job.lifecycle.state is not JobState.REVIEW_READY:
                        raise TransitionError(f"cannot approve from {job.lifecycle.state}")
                    job.lifecycle.approve(actor=review.reviewer_id,
                                          source_versions=job.current_versions(),
                                          reason=review.reason)
                elif job.lifecycle.state is JobState.REVIEW_READY:
                    job.lifecycle.transition(JobState.NEEDS_INPUT, actor=review.reviewer_id,
                                             reason=review.reason)
            except TransitionError as exc:
                raise HTTPException(409, str(exc)) from exc
            job.version += 1
            st.log(tenant, "plan.review", plan_id=plan_id, decision=review.decision,
                   reviewer=review.reviewer_id, role=review.reviewer_role)
        return status_body(job)

    @app.get("/plans/{plan_id}/export")
    def export_plan(plan_id: str, tenant: Tenant) -> dict[str, Any]:
        with st.lock:
            job, plan = get_plan(tenant, plan_id)
            if not job.lifecycle.can_export(job.current_versions()):
                raise HTTPException(409, "export requires a current APPROVED_ADVISORY review")
            artifact = adapter.export(plan, approved=True)
            chars = adapter.draft_characteristics(job.requirements)
            artifact["csv"] = adapter.characteristics_csv(chars)
            artifact["approval"] = {"pinned_versions": job.lifecycle.pinned_versions,
                                    "history": [t.__dict__ for t in job.lifecycle.history]}
            job.lifecycle.transition(JobState.EXPORTED, actor="system", reason="export")
            job.version += 1
            st.log(tenant, "plan.export", plan_id=plan_id)
        return artifact

    @app.post("/runs", status_code=201)
    def create_run(body: RunCreate, tenant: Tenant, response: Response,
                   idempotency_key: Annotated[str | None, Header()] = None) -> dict[str, Any]:
        with st.lock:
            get_plan(tenant, body.plan_id)
            key = (tenant, "runs", idempotency_key or body.run_id)
            if key in st.idem:
                response.status_code = 200
                return st.runs[st.idem[key]]
            if body.run_id in st.runs:
                raise HTTPException(409, "run_id already exists")
            st.runs[body.run_id] = {"run_id": body.run_id, "plan_id": body.plan_id,
                                    "tenant": tenant, "comparisons": []}
            st.idem[key] = body.run_id
            st.log(tenant, "run.create", run_id=body.run_id)
        return st.runs[body.run_id]

    @app.post("/runs/{run_id}/measurements")
    def add_measurements(run_id: str, body: MeasurementBatch, tenant: Tenant) -> dict[str, Any]:
        with st.lock:
            run = st.runs.get(run_id)
            if run is None or run["tenant"] != tenant:
                raise HTTPException(404, "run not found")
            job, _ = get_plan(tenant, run["plan_id"])
            comps = adapter.compare(job.requirements, body.measurements)
            run["comparisons"] = [
                {"requirement_id": c.requirement_id, "verdict": c.verdict,
                 "measured": None if c.measured is None else str(c.measured),
                 "unit": c.unit, "note": c.note} for c in comps]
            st.log(tenant, "run.measurements", run_id=run_id, n=len(comps))
        return {**run, "disclaimer": "range comparison only; not a part acceptance decision"}

    return app


app = create_app()
