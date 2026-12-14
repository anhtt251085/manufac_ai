"""HTTP API and web UI for Core + Inspect (Technical Spec v0.2 §04–§05).

* Authentication: ``Authorization: Bearer <token>``; tokens are issued with
  ``manufac user add`` and stored hashed. The tenant comes from the token, never
  from a client-supplied header.
* Roles: viewer < estimator < reviewer < admin (see ``store.Role``).
* Every mutation of a job requires ``If-Match: <job version>`` (HTTP 428 if
  missing, 412 if stale). Creates accept ``Idempotency-Key``.
* No endpoint writes to a machine; exports are non-executable documents.
"""


import os
from pathlib import Path
from typing import Annotated, Any

from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from manufac_ai import __version__, exports, service
from manufac_ai.adapters.inspect_v1 import suggest_method
from manufac_ai.ingest.pdf import MAX_BYTES, IntakeError, render_page_png
from manufac_ai.mir.models import Measurement, PartRevision
from manufac_ai.service import Forbidden, WorkflowError
from manufac_ai.store import ConflictError, NotFound, Role, Store, User
from manufac_ai.units import Unit

WEB_DIR = Path(__file__).resolve().parent.parent / "web"


# ------------------------------------------------------------------ schemas
class RequirementUpdate(BaseModel):
    action: str = Field(pattern="^(edit|confirm|reject|reset)$")
    values: dict[str, Any] = Field(default_factory=dict)
    balloon: int | None = Field(default=None, ge=1, le=9999)
    reason: str = Field(default="", max_length=500)


class RequirementCreate(BaseModel):
    type: str
    original_text: str = Field(min_length=1, max_length=300)
    page: int = Field(ge=1)
    bbox: tuple[float, float, float, float] | None = None
    values: dict[str, Any] = Field(default_factory=dict)


class BulkConfirm(BaseModel):
    ids: list[str] = Field(min_length=1, max_length=500)


class Resolve(BaseModel):
    old_id: str | None = None


class Decision(BaseModel):
    reason: str = Field(default="", max_length=500)


class RunCreate(BaseModel):
    run_id: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9._\-]+$")


class MeasurementBatch(BaseModel):
    measurements: list[Measurement]


class InstrumentSet(BaseModel):
    instrument: str | None = Field(default=None, max_length=120)


class Renumber(BaseModel):
    mode: str = Field(default="reading_order", pattern="^(reading_order|compact|mapping)$")
    mapping: dict[str, int] | None = None
    start: int = Field(default=1, ge=1, le=9999)


class UserCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    role: Role


# ------------------------------------------------------------------ helpers
def _units(value: str | None) -> Unit | None:
    if value in (None, "", "auto"):
        return None
    try:
        return Unit(value)
    except ValueError as exc:
        raise HTTPException(422, "units must be auto, mm or in") from exc


def _version(if_match: str | None) -> int:
    if if_match is None:
        raise HTTPException(428, "If-Match header with the job version is required")
    try:
        return int(if_match.strip().strip('"').removeprefix("W/").strip('"'))
    except ValueError as exc:
        raise HTTPException(400, "If-Match must be the job version number") from exc


async def _read_upload(file: UploadFile) -> bytes:
    chunks, total = [], 0
    while chunk := await file.read(1024 * 1024):
        total += len(chunk)
        if total > MAX_BYTES:
            raise HTTPException(413, f"file is larger than {MAX_BYTES // (1024 * 1024)} MB")
        chunks.append(chunk)
    return b"".join(chunks)


def _job_view(store: Store, user: User, job: dict[str, Any]) -> dict[str, Any]:
    revs = store.revisions(user.tenant_id, job["id"])
    return {**job, "revisions": [{k: r[k] for k in ("id", "label", "document_sha256", "units",
                                                    "created_at", "previous")} for r in revs],
            "blockers": service.approval_blockers(store, user.tenant_id, job)
            if job["current_revision"] else []}


def _with_etag(body: Any, version: int, status: int = 200) -> JSONResponse:
    from fastapi.encoders import jsonable_encoder
    return JSONResponse(jsonable_encoder(body), status_code=status,
                        headers={"ETag": f'"{version}"'})


def create_app(data_dir: Path | str | None = None) -> FastAPI:
    store = Store(Path(data_dir or os.environ.get("MANUFAC_DATA", "data")))
    app = FastAPI(title="TLA Manufacturing Intelligence", version=__version__,
                  docs_url="/api/docs", openapi_url="/api/openapi.json", redoc_url=None)
    app.state.store = store

    @app.middleware("http")
    async def security_headers(request: Request, call_next):  # type: ignore[no-untyped-def]
        resp = await call_next(request)
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["Referrer-Policy"] = "no-referrer"
        if not request.url.path.startswith("/api/docs"):
            resp.headers["Content-Security-Policy"] = (
                "default-src 'self'; img-src 'self' blob: data:; style-src 'self'; "
                "script-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
        return resp

    @app.exception_handler(WorkflowError)
    async def _wf(_: Request, exc: WorkflowError) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=422)

    @app.exception_handler(Forbidden)
    async def _forbidden(_: Request, exc: Forbidden) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=403)

    @app.exception_handler(NotFound)
    async def _nf(_: Request, exc: NotFound) -> JSONResponse:
        return JSONResponse({"detail": f"{exc} not found"}, status_code=404)

    @app.exception_handler(ConflictError)
    async def _conflict(_: Request, exc: ConflictError) -> JSONResponse:
        status = 412 if "version" in str(exc) else 409
        return JSONResponse({"detail": str(exc)}, status_code=status)

    def current_user(authorization: Annotated[str | None, Header()] = None) -> User:
        if not authorization or not authorization.lower().startswith("bearer "):
            raise HTTPException(401, "missing bearer token",
                                headers={"WWW-Authenticate": "Bearer"})
        user = store.authenticate(authorization[7:].strip())
        if user is None:
            raise HTTPException(401, "invalid token", headers={"WWW-Authenticate": "Bearer"})
        return user

    U = Annotated[User, Depends(current_user)]
    IfMatch = Annotated[str | None, Header(alias="If-Match")]

    # ------------------------------------------------------------- general
    @app.get("/api/health")
    def health() -> dict[str, str]:
        return {"status": "ok", "version": __version__}

    @app.get("/api/me")
    def me(user: U) -> dict[str, Any]:
        return {"id": user.id, "name": user.name, "role": user.role, "tenant": user.tenant_id}

    @app.get("/api/users")
    def users(user: U) -> list[dict[str, Any]]:
        service.require(user, Role.ADMIN)
        return store.list_users(user.tenant_id)

    @app.post("/api/users", status_code=201)
    def add_user(body: UserCreate, user: U) -> dict[str, Any]:
        service.require(user, Role.ADMIN)
        new, token = store.add_user(user.tenant_id, body.name, body.role)
        return {"id": new.id, "name": new.name, "role": new.role, "token": token}

    # ---------------------------------------------------------------- jobs
    @app.get("/api/jobs")
    def list_jobs(user: U) -> list[dict[str, Any]]:
        return store.list_jobs(user.tenant_id)

    @app.post("/api/jobs", status_code=201)
    async def create_job(
        user: U, file: Annotated[UploadFile, File()],
        part_id: Annotated[str, Form(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9._\-]+$")],
        revision: Annotated[str, Form(min_length=1, max_length=32)],
        units: Annotated[str, Form()] = "auto",
        title: Annotated[str | None, Form(max_length=200)] = None,
        idempotency_key: Annotated[str | None, Header()] = None,
    ) -> JSONResponse:
        data = await _read_upload(file)
        job = service.create_job(store, user, data=data, filename=file.filename or "drawing.pdf",
                                 part_id=part_id, revision=revision, units=_units(units),
                                 title=title, idempotency_key=idempotency_key)
        return _with_etag(_job_view(store, user, job), job["version"],
                          200 if job.get("replayed") else 201)

    @app.get("/api/jobs/{job_id}")
    def get_job(job_id: str, user: U) -> JSONResponse:
        job = store.job(user.tenant_id, job_id)
        return _with_etag(_job_view(store, user, job), job["version"])

    @app.post("/api/jobs/{job_id}/revisions", status_code=201)
    async def add_revision(
        job_id: str, user: U, file: Annotated[UploadFile, File()],
        revision: Annotated[str, Form(min_length=1, max_length=32)],
        units: Annotated[str, Form()] = "auto", if_match: IfMatch = None,
    ) -> JSONResponse:
        expected = _version(if_match)
        data = await _read_upload(file)
        job = service.add_revision(store, user, job_id, data=data,
                                   filename=file.filename or "drawing.pdf", revision=revision,
                                   units=_units(units), expected_version=expected)
        return _with_etag(_job_view(store, user, job), job["version"], 201)

    @app.post("/api/jobs/{job_id}/approve")
    def approve(job_id: str, body: Decision, user: U, if_match: IfMatch = None) -> JSONResponse:
        job = service.approve(store, user, job_id, reason=body.reason,
                              expected_version=_version(if_match))
        return _with_etag(_job_view(store, user, job), job["version"])

    @app.post("/api/jobs/{job_id}/reopen")
    def reopen(job_id: str, body: Decision, user: U, if_match: IfMatch = None) -> JSONResponse:
        job = service.reopen(store, user, job_id, reason=body.reason or "reopened",
                             expected_version=_version(if_match))
        return _with_etag(_job_view(store, user, job), job["version"])

    @app.get("/api/jobs/{job_id}/audit")
    def audit(job_id: str, user: U) -> list[dict[str, Any]]:
        store.job(user.tenant_id, job_id)
        return store.audit_log(user.tenant_id, f"job:{job_id}")

    _MEDIA = {"csv": "text/csv; charset=utf-8", "json": "application/json",
              "pdf": "application/pdf",
              "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"}

    @app.get("/api/jobs/{job_id}/export/{fmt}")
    def export(job_id: str, fmt: str, user: U) -> Response:
        if fmt not in _MEDIA:
            raise HTTPException(404, "unknown export format")
        bundle = service.export_bundle(store, user, job_id)
        if fmt == "csv":
            body = exports.to_csv(bundle)
        elif fmt == "xlsx":
            body = exports.to_xlsx(bundle)
        elif fmt == "json":
            body = exports.to_json(bundle)
        else:
            _, original = store.get_document(user.tenant_id, bundle["revision"]["document_sha256"])
            body = exports.to_ballooned_pdf(bundle, original)
        name = f"{bundle['job']['part_id']}_rev{bundle['revision']['label']}_inspection.{fmt}"
        safe = "".join(ch if ch.isalnum() or ch in "._-" else "_" for ch in name)
        return Response(body, media_type=_MEDIA[fmt],
                        headers={"Content-Disposition": f'attachment; filename="{safe}"'})

    # ----------------------------------------------------------- revisions
    def _part(user: User, rev: dict[str, Any], job: dict[str, Any]) -> PartRevision:
        return PartRevision(tenant_id=user.tenant_id, job_id=job["id"], part_id=job["part_id"],
                            revision=rev["label"], source_hash=rev["document_sha256"],
                            units=Unit(rev["units"]), parser_version=rev["parser_version"])

    @app.get("/api/revisions/{rev_id}")
    def get_revision(rev_id: str, user: U) -> dict[str, Any]:
        return store.revision(user.tenant_id, rev_id)

    @app.get("/api/revisions/{rev_id}/requirements")
    def get_requirements(rev_id: str, user: U) -> list[dict[str, Any]]:
        rev = store.revision(user.tenant_id, rev_id)
        job = store.job(user.tenant_id, rev["job_id"])
        rows = store.requirements(rev_id)
        checks: dict[str, list[dict[str, Any]]] = {}
        for f in service.ADAPTER.analyze(_part(user, rev, job), [r["requirement"] for r in rows]):
            if f.requirement_id:
                checks.setdefault(f.requirement_id, []).append(
                    {"code": f.code, "message": f.message, "critical": f.critical})
        return [{"requirement": r["requirement"].model_dump(mode="json"), "balloon": r["balloon"],
                 "flags": r["flags"], "checks": checks.get(r["requirement"].id, []),
                 "bulk_ok": service._bulk_ok(r), "updated_by": r["updated_by"],
                 "instrument": r["instrument"],
                 "method": suggest_method(r["requirement"], r["flags"])} for r in rows]

    @app.put("/api/revisions/{rev_id}/requirements/{req_id}/instrument")
    def put_instrument(rev_id: str, req_id: str, body: InstrumentSet, user: U,
                       if_match: IfMatch = None) -> JSONResponse:
        service.set_instrument(store, user, rev_id, req_id, body.instrument,
                               expected_version=_version(if_match))
        job = store.job(user.tenant_id, store.revision(user.tenant_id, rev_id)["job_id"])
        return _with_etag({"instrument": body.instrument}, job["version"])

    @app.post("/api/revisions/{rev_id}/balloons")
    def renumber(rev_id: str, body: Renumber, user: U, if_match: IfMatch = None) -> JSONResponse:
        out = service.renumber_balloons(store, user, rev_id, mode=body.mode,
                                        mapping=body.mapping, start=body.start,
                                        expected_version=_version(if_match))
        job = store.job(user.tenant_id, store.revision(user.tenant_id, rev_id)["job_id"])
        return _with_etag({"balloons": out}, job["version"])

    @app.patch("/api/revisions/{rev_id}/requirements/{req_id}")
    def patch_requirement(rev_id: str, req_id: str, body: RequirementUpdate, user: U,
                          if_match: IfMatch = None) -> JSONResponse:
        out = service.update_requirement(store, user, rev_id, req_id, action=body.action,
                                         values=body.values, balloon=body.balloon,
                                         reason=body.reason, expected_version=_version(if_match))
        job = store.job(user.tenant_id, store.revision(user.tenant_id, rev_id)["job_id"])
        return _with_etag({"requirement": out["requirement"].model_dump(mode="json"),
                           "balloon": out["balloon"]}, job["version"])

    @app.post("/api/revisions/{rev_id}/requirements", status_code=201)
    def add_requirement(rev_id: str, body: RequirementCreate, user: U,
                        if_match: IfMatch = None) -> JSONResponse:
        req = service.add_requirement(store, user, rev_id, type=body.type,
                                      original_text=body.original_text, page=body.page,
                                      bbox=body.bbox, values=body.values,
                                      expected_version=_version(if_match))
        job = store.job(user.tenant_id, store.revision(user.tenant_id, rev_id)["job_id"])
        return _with_etag(req.model_dump(mode="json"), job["version"], 201)

    @app.post("/api/revisions/{rev_id}/confirm")
    def bulk_confirm(rev_id: str, body: BulkConfirm, user: U,
                     if_match: IfMatch = None) -> JSONResponse:
        n = service.confirm_many(store, user, rev_id, body.ids,
                                 expected_version=_version(if_match))
        job = store.job(user.tenant_id, store.revision(user.tenant_id, rev_id)["job_id"])
        return _with_etag({"confirmed": n}, job["version"])

    @app.get("/api/revisions/{rev_id}/changes")
    def get_changes(rev_id: str, user: U) -> list[dict[str, Any]]:
        store.revision(user.tenant_id, rev_id)
        return store.changes(rev_id)

    @app.post("/api/revisions/{rev_id}/changes/{seq}/resolve")
    def resolve(rev_id: str, seq: int, body: Resolve, user: U,
                if_match: IfMatch = None) -> JSONResponse:
        service.resolve_change(store, user, rev_id, seq, old_id=body.old_id,
                               expected_version=_version(if_match))
        job = store.job(user.tenant_id, store.revision(user.tenant_id, rev_id)["job_id"])
        return _with_etag({"resolved": seq}, job["version"])

    @app.get("/api/revisions/{rev_id}/pages/{page}.png")
    def page_image(rev_id: str, page: int, user: U) -> Response:
        rev = store.revision(user.tenant_id, rev_id)
        pages = rev["summary"].get("pages", [])
        if not 1 <= page <= len(pages):
            raise HTTPException(404, "page not found")
        cache = store.cached_object(user.tenant_id, rev["document_sha256"], f".p{page}.png")
        if not cache.exists():
            _, data = store.get_document(user.tenant_id, rev["document_sha256"])
            try:
                png = render_page_png(data, page)
            except IntakeError as exc:
                raise HTTPException(422, str(exc)) from exc
            cache.parent.mkdir(parents=True, exist_ok=True)
            cache.write_bytes(png)
        return FileResponse(cache, media_type="image/png",
                            headers={"Cache-Control": "private, max-age=86400"})

    @app.get("/api/revisions/{rev_id}/document.pdf")
    def document(rev_id: str, user: U) -> Response:
        rev = store.revision(user.tenant_id, rev_id)
        meta, data = store.get_document(user.tenant_id, rev["document_sha256"])
        return Response(data, media_type="application/pdf",
                        headers={"Content-Disposition": "inline; filename=drawing.pdf"})

    # ----------------------------------------------------------- templates
    @app.get("/api/templates")
    def templates(user: U) -> list[dict[str, Any]]:
        return service.list_templates(store, user)

    @app.post("/api/templates", status_code=201)
    async def create_template(user: U, name: Annotated[str, Form(min_length=1, max_length=100)],
                              mapping: Annotated[str, Form(max_length=20000)],
                              file: Annotated[UploadFile | None, File()] = None
                              ) -> dict[str, Any]:
        import json as _json

        try:
            m = _json.loads(mapping)
        except ValueError as exc:
            raise HTTPException(422, "mapping must be JSON") from exc
        data = await _read_upload(file) if file is not None else None
        return service.create_template(store, user, name=name, mapping=m, data=data)

    @app.get("/api/templates/{template_id}/blank.xlsx")
    def template_blank(template_id: str, user: U) -> Response:
        data, _ = service.load_template(store, user, template_id)
        return Response(data, media_type=_MEDIA["xlsx"],
                        headers={"Content-Disposition": 'attachment; filename="template.xlsx"'})

    @app.get("/api/jobs/{job_id}/export/template/{template_id}")
    def export_template(job_id: str, template_id: str, user: U) -> Response:
        data, mapping = service.load_template(store, user, template_id)
        bundle = service.export_bundle(store, user, job_id)
        try:
            body = exports.to_template_xlsx(bundle, data, mapping)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        name = f"{bundle['job']['part_id']}_rev{bundle['revision']['label']}_FAI.xlsx"
        safe = "".join(ch if ch.isalnum() or ch in "._-" else "_" for ch in name)
        return Response(body, media_type=_MEDIA["xlsx"],
                        headers={"Content-Disposition": f'attachment; filename="{safe}"'})

    # ---------------------------------------------------------------- runs
    @app.post("/api/jobs/{job_id}/runs", status_code=201)
    def create_run(job_id: str, body: RunCreate, user: U) -> dict[str, Any]:
        return service.create_run(store, user, job_id, body.run_id)

    @app.post("/api/runs/{run_id}/measurements")
    def measurements(run_id: str, body: MeasurementBatch, user: U) -> dict[str, Any]:
        comps = service.record_measurements(store, user, run_id, body.measurements)
        return {"run_id": run_id, "comparisons": comps,
                "disclaimer": "range comparison only; not a part acceptance decision"}

    @app.post("/api/runs/{run_id}/measurements.csv")
    async def measurements_csv(run_id: str, user: U,
                               file: Annotated[UploadFile, File()]) -> dict[str, Any]:
        text = (await _read_upload(file)).decode("utf-8-sig", errors="strict")
        with store.read() as c:
            run = c.execute("SELECT revision_id FROM runs WHERE tenant_id=? AND id=?",
                            (user.tenant_id, run_id)).fetchone()
        if run is None:
            raise HTTPException(404, "run not found")
        ms = service.parse_measurement_csv(text, store.requirements(run["revision_id"]))
        comps = service.record_measurements(store, user, run_id, ms)
        return {"run_id": run_id, "comparisons": comps,
                "disclaimer": "range comparison only; not a part acceptance decision"}

    @app.post("/api/runs/{run_id}/measurements.xlsx")
    async def measurements_xlsx(run_id: str, user: U, file: Annotated[UploadFile, File()],
                                template: Annotated[str, Form()] = "builtin-fai"
                                ) -> dict[str, Any]:
        data = await _read_upload(file)
        ms = service.measurements_from_xlsx(store, user, run_id, data, template)
        comps = service.record_measurements(store, user, run_id, ms)
        return {"run_id": run_id, "comparisons": comps,
                "disclaimer": "range comparison only; not a part acceptance decision"}

    from manufac_ai.api import extra
    extra.register(app, store, U, IfMatch)

    # ------------------------------------------------------------------ UI
    if WEB_DIR.exists():
        app.mount("/static", StaticFiles(directory=WEB_DIR), name="static")

        @app.get("/", include_in_schema=False)
        def index() -> FileResponse:
            return FileResponse(WEB_DIR / "index.html")

    return app


def app_factory() -> FastAPI:
    """Entry point for ``uvicorn --factory manufac_ai.api.app:app_factory``."""
    return create_app()
