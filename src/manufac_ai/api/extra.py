"""Routes beyond Core + Inspect: geometry, capability registry, plans, outcomes, DOE.

Spec §04 API: POST /jobs/{id}/plans, POST /plans/{id}/review, GET /plans/{id}/export,
GET /jobs/{id}/status. Plans use their own version for If-Match.
"""

from datetime import datetime
from typing import Annotated, Any

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field

from manufac_ai import planning, service
from manufac_ai.store import Role, Store

MAX_GEOMETRY = planning.MAX_GEOMETRY_BYTES


class PlanRequest(BaseModel):
    process: str = Field(pattern="^(fff|laser2d|cnc3)$")
    quantity: int = Field(default=1, ge=1, le=100_000)
    options: dict[str, Any] = Field(default_factory=dict)


class PlanReview(BaseModel):
    decision: str = Field(pattern="^(approve|reject|request_changes)$")
    reason: str = Field(min_length=1, max_length=1000)


class CapabilityApprove(BaseModel):
    expires_at: datetime | None = None
    reason: str = Field(default="", max_length=500)


class Retire(BaseModel):
    reason: str = Field(min_length=1, max_length=500)


class OutcomeIn(BaseModel):
    kind: str = Field(pattern="^(fff_run|laser_run|cnc_run)$")
    job_id: str | None = None
    plan_id: str | None = None
    outcome: dict[str, Any]


class DoeIn(BaseModel):
    stage: str = Field(pattern="^[BCD]$")
    capability: str
    printers: list[str] = Field(min_length=1, max_length=10)
    geometries: list[str] = Field(min_length=1, max_length=20)
    seed: int = Field(ge=0)
    factors: list[dict[str, Any]] | None = None
    recommended: dict[str, Any] | None = None
    recommended_capability: str | None = None


def _plan_version(if_match: str | None) -> int:
    if if_match is None:
        raise HTTPException(428, "If-Match header with the plan version is required")
    try:
        return int(if_match.strip().strip('"').removeprefix("W/").strip('"'))
    except ValueError as exc:
        raise HTTPException(400, "If-Match must be the plan version number") from exc


def register(app: FastAPI, store: Store, U: Any, IfMatch: Any) -> None:  # noqa: N803
    async def read(file: UploadFile) -> bytes:
        chunks, total = [], 0
        while chunk := await file.read(1024 * 1024):
            total += len(chunk)
            if total > MAX_GEOMETRY:
                raise HTTPException(413, "file is larger than 100 MB")
            chunks.append(chunk)
        return b"".join(chunks)

    # ------------------------------------------------------------ geometry
    @app.post("/api/geometry", status_code=201)
    async def add_geometry(
        user: U, file: Annotated[UploadFile, File()],
        unit: Annotated[str, Form()] = "auto",
        part_id: Annotated[str | None, Form(max_length=64, pattern=r"^[A-Za-z0-9._\-]+$")] = None,
        title: Annotated[str | None, Form(max_length=200)] = None,
        job_id: Annotated[str | None, Form(max_length=64)] = None,
    ) -> dict[str, Any]:
        if unit not in ("auto", "mm", "in"):
            raise HTTPException(422, "unit must be auto, mm or in")
        data = await read(file)
        return planning.add_geometry(store, user, data=data, filename=file.filename or "part",
                                     unit=None if unit == "auto" else unit, job_id=job_id,
                                     part_id=part_id, title=title)

    @app.get("/api/jobs/{job_id}/files")
    def files(job_id: str, user: U) -> list[dict[str, Any]]:
        store.job(user.tenant_id, job_id)
        return planning.job_files(store, user.tenant_id, job_id)

    @app.get("/api/jobs/{job_id}/status")
    def status(job_id: str, user: U) -> dict[str, Any]:
        job = store.job(user.tenant_id, job_id)
        plans = planning.list_plans(store, user, job_id)
        return {"id": job_id, "state": job["state"], "version": job["version"],
                "blockers": service.approval_blockers(store, user.tenant_id, job)
                if job["current_revision"] else [],
                "files": [{k: f[k] for k in ("sha256", "kind", "filename")}
                          for f in planning.job_files(store, user.tenant_id, job_id)],
                "plans": [{"id": p["id"], "process": p["process"], "state": p["state"],
                           "stale": p["stale"]} for p in plans]}

    # -------------------------------------------------------- capabilities
    @app.get("/api/capabilities")
    def capabilities(user: U, process: str | None = None) -> list[dict[str, Any]]:
        return planning.list_capabilities(store, user, process)

    @app.post("/api/capabilities", status_code=201)
    def save_capability(body: dict[str, Any], user: U) -> dict[str, Any]:
        return planning.save_capability(store, user, body)

    @app.get("/api/capabilities/{cap_id}")
    def get_capability(cap_id: str, user: U) -> dict[str, Any]:
        return planning.get_capability(store, user, cap_id)

    @app.post("/api/capabilities/{cap_id}/versions/{version}/approve")
    def approve_capability(cap_id: str, version: int, body: CapabilityApprove,
                           user: U) -> dict[str, Any]:
        return planning.approve_capability(store, user, cap_id, version,
                                           expires_at=body.expires_at, reason=body.reason)

    @app.post("/api/capabilities/{cap_id}/retire")
    def retire_capability(cap_id: str, body: Retire, user: U) -> dict[str, Any]:
        return planning.retire_capability(store, user, cap_id, body.reason)

    @app.get("/api/capabilities/{cap_id}/calibration")
    def calibration(cap_id: str, user: U) -> dict[str, Any]:
        planning.get_capability(store, user, cap_id)
        return planning.calibration_report(store, user, cap_id)

    # --------------------------------------------------------------- plans
    @app.post("/api/jobs/{job_id}/plans", status_code=201)
    def create_plans(job_id: str, body: PlanRequest, user: U) -> dict[str, Any]:
        out = planning.generate_plans(store, user, job_id, body.process,
                                      quantity=body.quantity, options=body.options)
        return {**out, "items": [planning.get_plan(store, user, p) for p in out["plans"]]}

    @app.get("/api/jobs/{job_id}/plans")
    def list_plans(job_id: str, user: U) -> list[dict[str, Any]]:
        return planning.list_plans(store, user, job_id)

    @app.get("/api/plans/{plan_id}")
    def get_plan(plan_id: str, user: U) -> JSONResponse:
        from fastapi.encoders import jsonable_encoder

        pl = planning.get_plan(store, user, plan_id)
        return JSONResponse(jsonable_encoder(pl), headers={"ETag": f'"{pl["version"]}"'})

    @app.post("/api/plans/{plan_id}/review")
    def review(plan_id: str, body: PlanReview, user: U, if_match: IfMatch = None) -> JSONResponse:
        from fastapi.encoders import jsonable_encoder

        pl = planning.review_plan(store, user, plan_id, decision=body.decision,
                                  reason=body.reason, expected_version=_plan_version(if_match))
        return JSONResponse(jsonable_encoder(pl), headers={"ETag": f'"{pl["version"]}"'})

    @app.get("/api/plans/{plan_id}/export")
    def export(plan_id: str, user: U, fmt: str = "json") -> Response:
        import json

        from manufac_ai.exports import plan_pdf

        out = planning.export_plan(store, user, plan_id)
        if fmt == "json":
            return Response(json.dumps(out, indent=2, ensure_ascii=False, default=str),
                            media_type="application/json",
                            headers={"Content-Disposition":
                                     f'attachment; filename="{plan_id}.json"'})
        if fmt == "pdf":
            return Response(plan_pdf(out), media_type="application/pdf",
                            headers={"Content-Disposition":
                                     f'attachment; filename="{plan_id}.pdf"'})
        if fmt == "csv" and out.get("format") == "fff_doe.v1":
            from manufac_ai.fff.doe import run_sheet_csv

            return Response(run_sheet_csv(out["runs"]).encode("utf-8"),
                            media_type="text/csv; charset=utf-8",
                            headers={"Content-Disposition":
                                     f'attachment; filename="{plan_id}_runs.csv"'})
        raise HTTPException(404, "unknown export format for this plan")

    # ------------------------------------------------------------ outcomes
    @app.post("/api/outcomes", status_code=201)
    def record_outcome(body: OutcomeIn, user: U) -> dict[str, Any]:
        return planning.record_outcome(store, user, kind=body.kind, data=body.outcome,
                                       job_id=body.job_id, plan_id=body.plan_id)

    @app.get("/api/outcomes")
    def outcomes(user: U, kind: str | None = None) -> list[dict[str, Any]]:
        return planning.list_outcomes(store, user, kind)

    # ----------------------------------------------------------------- DOE
    @app.post("/api/doe", status_code=201)
    def create_doe(body: DoeIn, user: U) -> dict[str, Any]:
        return planning.create_doe(store, user, stage=body.stage, capability=body.capability,
                                   printers=body.printers, geometries=body.geometries,
                                   seed=body.seed, factors=body.factors,
                                   recommended=body.recommended,
                                   recommended_capability=body.recommended_capability)

    @app.get("/api/plans/{plan_id}/e4")
    def e4(plan_id: str, user: U) -> dict[str, Any]:
        return planning.e4_report(store, user, plan_id)

    # --------------------------------------------------------------- admin
    @app.delete("/api/jobs/{job_id}")
    def delete_job(job_id: str, user: U, reason: str) -> dict[str, Any]:
        from manufac_ai import ops

        service.require(user, Role.ADMIN)
        return ops.delete_job(store, user, job_id, reason=reason)
