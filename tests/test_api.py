"""End-to-end tests of the Core + Inspect app over HTTP."""

from __future__ import annotations

import io
import json
import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from manufac_ai.api.app import create_app
from manufac_ai.store import Role
from manufac_ai.synthetic import apply_revision_edit, random_plate, render_pdf


@pytest.fixture(scope="module")
def drawings(tmp_path_factory) -> dict[str, bytes]:
    d = tmp_path_factory.mktemp("drawings")
    a = random_plate(4242)
    b = apply_revision_edit(a, 7)
    render_pdf(a, d / "a.pdf")
    render_pdf(b, d / "b.pdf")
    return {"A": (d / "a.pdf").read_bytes(), "B": (d / "b.pdf").read_bytes(),
            "edit": b.edits[-1]}


@pytest.fixture
def env(tmp_path: Path):
    app = create_app(tmp_path / "data")
    store = app.state.store
    tokens = {}
    for role in Role:
        _, tokens[role.value] = store.add_user("acme", role.value, role)
    _, tokens["other"] = store.add_user("globex", "other", Role.ADMIN)
    client = TestClient(app)
    h = {k: {"Authorization": f"Bearer {v}"} for k, v in tokens.items()}
    return client, h, store


def upload(client, headers, data, revision="A", part="P-1", **extra):
    return client.post("/api/jobs", headers={**headers, **extra.pop("hdr", {})},
                       files={"file": ("d.pdf", data, "application/pdf")},
                       data={"part_id": part, "revision": revision, **extra})


def etag(resp) -> str:
    return resp.headers["ETag"]


def confirm_all(client, h, rev_id, job_id):
    ver = etag(client.get(f"/api/jobs/{job_id}", headers=h))
    rows = client.get(f"/api/revisions/{rev_id}/requirements", headers=h).json()
    bulk = [r["requirement"]["id"] for r in rows if r["bulk_ok"]]
    if bulk:
        r = client.post(f"/api/revisions/{rev_id}/confirm", json={"ids": bulk},
                        headers={**h, "If-Match": ver})
        assert r.status_code == 200, r.text
        ver = etag(r)
    for r in rows:
        if r["requirement"]["reviewer_state"] != "approved" and not r["bulk_ok"]:
            resp = client.patch(f"/api/revisions/{rev_id}/requirements/{r['requirement']['id']}",
                                json={"action": "confirm", "reason": "checked"},
                                headers={**h, "If-Match": ver})
            assert resp.status_code == 200, resp.text
            ver = etag(resp)
    return ver


def test_auth_and_roles(env, drawings):
    client, h, _ = env
    assert client.get("/api/jobs").status_code == 401
    assert client.get("/api/jobs", headers={"Authorization": "Bearer nope"}).status_code == 401
    assert upload(client, h["viewer"], drawings["A"]).status_code == 403
    r = upload(client, h["estimator"], drawings["A"])
    assert r.status_code == 201, r.text
    job = r.json()
    # Tenant isolation: another tenant cannot see the job.
    assert client.get(f"/api/jobs/{job['id']}", headers=h["other"]).status_code == 404
    assert client.get("/api/jobs", headers=h["other"]).json() == []
    # Estimators cannot approve or confirm.
    rev = job["current_revision"]
    rid = client.get(f"/api/revisions/{rev}/requirements", headers=h["estimator"]
                     ).json()[0]["requirement"]["id"]
    r = client.patch(f"/api/revisions/{rev}/requirements/{rid}", json={"action": "confirm"},
                     headers={**h["estimator"], "If-Match": etag(r)})
    assert r.status_code == 403
    assert client.get("/api/users", headers=h["reviewer"]).status_code == 403
    assert client.post("/api/users", json={"name": "n", "role": "viewer"},
                       headers=h["admin"]).json()["token"].startswith("mfa_")


def test_rejects_bad_uploads(env, drawings):
    client, h, _ = env
    r = upload(client, h["estimator"], b"hello world")
    assert r.status_code == 422 and "not a PDF" in r.json()["detail"]
    r = upload(client, h["estimator"], drawings["A"], units="in")
    assert r.status_code == 422 and "drawing says mm" in r.json()["detail"]


def test_full_workflow(env, drawings):
    client, h, store = env
    est, rev_h = h["estimator"], h["reviewer"]
    r = upload(client, est, drawings["A"], hdr={"Idempotency-Key": "k1"})
    assert r.status_code == 201
    job = r.json()
    assert job["state"] == "REVIEW_READY" and job["blockers"]
    replay = upload(client, est, drawings["A"], hdr={"Idempotency-Key": "k1"})
    assert replay.status_code == 200 and replay.json()["id"] == job["id"]
    rev_a = job["current_revision"]

    rows = client.get(f"/api/revisions/{rev_a}/requirements", headers=est).json()
    assert rows and all(r["requirement"]["reviewer_state"] != "approved" for r in rows)
    assert sorted(r["balloon"] for r in rows) == list(range(1, len(rows) + 1))

    png = client.get(f"/api/revisions/{rev_a}/pages/1.png", headers=est)
    assert png.status_code == 200 and png.content[:8] == b"\x89PNG\r\n\x1a\n"

    # Approval is blocked until everything is reviewed; version checks apply.
    ver = etag(client.get(f"/api/jobs/{job['id']}", headers=rev_h))
    r = client.post(f"/api/jobs/{job['id']}/approve", json={}, headers={**rev_h, "If-Match": ver})
    assert r.status_code == 422 and "not confirmed" in r.json()["detail"]
    assert client.post(f"/api/jobs/{job['id']}/approve", json={},
                       headers=rev_h).status_code == 428

    # Estimator corrects one value: it goes back to needs_review.
    target = next(r for r in rows if r["requirement"]["type"] == "linear")
    tid = target["requirement"]["id"]
    r = client.patch(f"/api/revisions/{rev_a}/requirements/{tid}",
                     json={"action": "edit", "values": {"upper": "999"}},
                     headers={**est, "If-Match": ver})
    assert r.status_code == 200 and r.json()["requirement"]["reviewer_state"] == "needs_review"
    r = client.patch(f"/api/revisions/{rev_a}/requirements/{tid}", json={"action": "reset"},
                     headers={**est, "If-Match": etag(r)})
    assert r.json()["requirement"]["upper"] == target["requirement"]["upper"]
    stale = ver
    r = client.patch(f"/api/revisions/{rev_a}/requirements/{tid}", json={"action": "reset"},
                     headers={**est, "If-Match": stale})
    assert r.status_code == 412

    ver = confirm_all(client, rev_h, rev_a, job["id"])
    assert client.get(f"/api/jobs/{job['id']}/export/csv", headers=rev_h).status_code == 422
    r = client.post(f"/api/jobs/{job['id']}/approve", json={"reason": "ok"},
                    headers={**rev_h, "If-Match": ver})
    assert r.status_code == 200, r.text
    assert r.json()["state"] == "APPROVED_ADVISORY"

    # Exports.
    csv_text = client.get(f"/api/jobs/{job['id']}/export/csv", headers=rev_h).content.decode(
        "utf-8-sig")
    assert "# Drawing SHA-256" in csv_text and "balloon,requirement_id" in csv_text
    from openpyxl import load_workbook
    wb = load_workbook(io.BytesIO(client.get(f"/api/jobs/{job['id']}/export/xlsx",
                                             headers=rev_h).content))
    assert wb["Inspection"]["A1"].value == "Part"
    js = client.get(f"/api/jobs/{job['id']}/export/json", headers=rev_h).json()
    assert js["executable"] is False and js["mir"]["requirements"]
    import pdfplumber
    pdf = client.get(f"/api/jobs/{job['id']}/export/pdf", headers=rev_h).content
    with pdfplumber.open(io.BytesIO(pdf)) as doc:
        text = doc.pages[0].extract_text()
    assert "advisory only" in text
    assert client.get(f"/api/jobs/{job['id']}", headers=rev_h).json()["state"] == "EXPORTED"
    assert client.get(f"/api/jobs/{job['id']}/export/csv", headers=rev_h).status_code == 200

    # New revision invalidates approval; unchanged requirements keep balloon + confirmation.
    ver = etag(client.get(f"/api/jobs/{job['id']}", headers=est))
    r = client.post(f"/api/jobs/{job['id']}/revisions", headers={**est, "If-Match": ver},
                    files={"file": ("b.pdf", drawings["B"], "application/pdf")},
                    data={"revision": "B"})
    assert r.status_code == 201, r.text
    job = r.json()
    after_b = etag(r)
    assert job["state"] == "REVIEW_READY"
    assert client.get(f"/api/jobs/{job['id']}/export/csv", headers=rev_h).status_code == 422
    rev_b = job["current_revision"]
    changes = client.get(f"/api/revisions/{rev_b}/changes", headers=est).json()
    kinds = {c["kind"] for c in changes}
    assert kinds - {"unchanged"}, f"edit {drawings['edit']} not detected: {changes}"
    rows_b = client.get(f"/api/revisions/{rev_b}/requirements", headers=est).json()
    carried = [r for r in rows_b if any(f.startswith("confirmation_carried") for f in r["flags"])]
    assert carried and all(r["requirement"]["reviewer_state"] == "approved" for r in carried)
    old_balloons = {r["requirement"]["original_text"]: r["balloon"] for r in rows}
    for row in carried:
        assert row["balloon"] == old_balloons[row["requirement"]["original_text"]]
    # Uploading the same revision label twice is refused.
    r = client.post(f"/api/jobs/{job['id']}/revisions", headers={**est, "If-Match": after_b},
                    files={"file": ("b.pdf", drawings["A"], "application/pdf")},
                    data={"revision": "B"})
    assert r.status_code in (409, 422)

    ver = confirm_all(client, rev_h, rev_b, job["id"])
    r = client.post(f"/api/jobs/{job['id']}/approve", json={}, headers={**rev_h, "If-Match": ver})
    assert r.status_code == 200, r.text

    # Measured results: explicit units, range comparison only.
    run = client.post(f"/api/jobs/{job['id']}/runs", json={"run_id": "R-1"}, headers=est)
    assert run.status_code == 201, run.text
    dims = [r for r in client.get(f"/api/revisions/{rev_b}/requirements", headers=est).json()
            if r["requirement"]["type"] == "linear" and r["requirement"]["upper"]]
    b0 = dims[0]
    csv_in = (f"balloon,value,unit\n{b0['balloon']},{b0['requirement']['upper']},mm\n"
              f"{dims[1]['balloon']},99999,mm\n")
    m = client.post("/api/runs/R-1/measurements.csv", headers=est,
                    files={"file": ("m.csv", csv_in.encode(), "text/csv")}).json()
    verdicts = [c["verdict"] for c in m["comparisons"]]
    assert verdicts == ["within_range", "outside_range"]
    assert "not a part acceptance" in m["disclaimer"]
    bad = client.post("/api/runs/R-1/measurements.csv", headers=est,
                      files={"file": ("m.csv", b"balloon,value\n1,5\n", "text/csv")})
    assert bad.status_code == 422 and "unit" in bad.json()["detail"]

    # Audit trail: present, chained and append-only.
    log = client.get(f"/api/jobs/{job['id']}/audit", headers=est).json()
    actions = {e["action"] for e in log}
    assert {"job.create", "job.approve", "job.export", "revision.add",
            "requirement.confirm"} <= actions
    assert store.verify_audit()
    con = sqlite3.connect(store.db_path)
    with pytest.raises(sqlite3.DatabaseError, match="append-only"):
        con.execute("UPDATE audit SET action='x'")
    with pytest.raises(sqlite3.DatabaseError, match="append-only"):
        con.execute("DELETE FROM audit")


def test_add_and_reject_requirement(env, drawings):
    client, h, _ = env
    r = upload(client, h["estimator"], drawings["A"])
    job = r.json()
    rev = job["current_revision"]
    r = client.post(f"/api/revisions/{rev}/requirements", headers={**h["estimator"],
                    "If-Match": etag(r)}, json={
        "type": "linear", "original_text": "12 ±0.1 (added)", "page": 1,
        "bbox": [10, 10, 40, 20], "values": {"nominal": "12", "lower": "11.9",
                                             "upper": "12.1", "unit": "mm"}})
    assert r.status_code == 201, r.text
    added = r.json()
    assert added["reviewer_state"] == "needs_review" and added["quantity"] == 1
    r = client.patch(f"/api/revisions/{rev}/requirements/{added['id']}",
                     json={"action": "reject", "reason": "duplicate"},
                     headers={**h["reviewer"], "If-Match": etag(r)})
    assert r.json()["requirement"]["reviewer_state"] == "rejected"
    r = client.patch(f"/api/revisions/{rev}/requirements/{added['id']}",
                     json={"action": "edit", "values": {"lower": "13"}},
                     headers={**h["estimator"], "If-Match": etag(r)})
    assert r.status_code == 422 and "exceeds upper" in r.json()["detail"]


def test_no_machine_write_endpoints(env):
    client, _, _ = env
    paths = client.get("/api/openapi.json").json()["paths"]
    for p in paths:
        assert not any(w in p.lower() for w in ("gcode", "machine", "printer", "execute", "cnc"))


def test_ui_served_with_csp(env):
    client, _, _ = env
    r = client.get("/")
    assert r.status_code == 200 and "<title>" in r.text
    assert "script-src 'self'" in r.headers["Content-Security-Policy"]
    assert client.get("/static/app.js").status_code == 200


def test_json_bundle_is_valid_mir(env, drawings):
    client, h, _ = env
    job = upload(client, h["estimator"], drawings["A"]).json()
    ver = confirm_all(client, h["reviewer"], job["current_revision"], job["id"])
    client.post(f"/api/jobs/{job['id']}/approve", json={}, headers={**h["reviewer"],
                "If-Match": ver})
    import jsonschema

    from manufac_ai.mir import mir_json_schema
    js = client.get(f"/api/jobs/{job['id']}/export/json", headers=h["reviewer"]).json()
    jsonschema.validate(js["mir"], mir_json_schema())
    assert json.dumps(js)
