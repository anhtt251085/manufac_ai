import json
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from manufac_ai.api.app import create_app

T = {"X-Tenant-ID": "t1"}


@pytest.fixture
def client():
    return TestClient(create_app())


def job_body(part, reqs):
    return {"part": json.loads(part.model_dump_json()),
            "requirements": [json.loads(r.model_dump_json()) for r in reqs]}


def review(decision="approve", versions=None):
    return {"reviewer_id": "qa1", "reviewer_role": "QA engineer", "decision": decision,
            "reason": "checked against drawing",
            "source_versions": versions or {"part_revision": "A"},
            "signed_at": datetime.now(UTC).isoformat()}


def test_full_flow_and_invalidation(client, part, req):
    r = client.post("/jobs", json=job_body(part, [req("D1"), req("D2", "5.0", "4.9", "5.1")]),
                    headers={**T, "Idempotency-Key": "k1"})
    assert r.status_code == 201, r.text
    job = r.json()
    assert job["state"] == "REVIEW_READY"
    # idempotent replay
    r2 = client.post("/jobs", json=job_body(part, [req("D1")]),
                     headers={**T, "Idempotency-Key": "k1"})
    assert r2.status_code == 200 and r2.json()["job_id"] == job["job_id"]

    plans = client.post(f"/jobs/{job['job_id']}/plans", headers=T).json()
    pid = plans[0]["id"]
    ver = client.get(f"/jobs/{job['job_id']}/status", headers=T).headers["ETag"]

    # export before approval is refused
    assert client.get(f"/plans/{pid}/export", headers=T).status_code == 409
    # stale ETag is refused
    assert client.post(f"/plans/{pid}/review", json=review(),
                       headers={**T, "If-Match": "0"}).status_code == 412
    r = client.post(f"/plans/{pid}/review", json=review(), headers={**T, "If-Match": ver})
    assert r.status_code == 200 and r.json()["state"] == "APPROVED_ADVISORY"

    # revision change invalidates approval -> export refused
    r = client.post(f"/jobs/{job['job_id']}/sources", headers=T,
                    json={"key": "part_revision", "version": "B"})
    assert r.json()["approval_invalidated"] and r.json()["state"] == "REVIEW_READY"
    assert client.get(f"/plans/{pid}/export", headers=T).status_code == 409

    ver = client.get(f"/jobs/{job['job_id']}/status", headers=T).headers["ETag"]
    r = client.post(f"/plans/{pid}/review", json=review(versions={"part_revision": "B"}),
                    headers={**T, "If-Match": ver})
    assert r.status_code == 200
    art = client.get(f"/plans/{pid}/export", headers=T).json()
    assert art["executable"] is False and "D1" in art["csv"]
    assert client.get(f"/jobs/{job['job_id']}/status", headers=T).json()["state"] == "EXPORTED"

    run = client.post("/runs", json={"plan_id": pid, "run_id": "run-1"}, headers=T)
    assert run.status_code == 201
    m = client.post("/runs/run-1/measurements", headers=T, json={"measurements": [
        {"characteristic_id": "D1", "value": "10.01", "unit": "mm"}]}).json()
    assert m["comparisons"][0]["verdict"] == "within_range"
    assert "not a part acceptance" in m["disclaimer"]


def test_tenant_isolation(client, part, req):
    job = client.post("/jobs", json=job_body(part, [req("D1")]), headers=T).json()
    other = {"X-Tenant-ID": "t2"}
    assert client.get(f"/jobs/{job['job_id']}/status", headers=other).status_code == 404
    assert client.post("/jobs", json=job_body(part, [req("D1")]),
                       headers=other).status_code == 403


def test_missing_tolerance_needs_input(client, part, req):
    job = client.post("/jobs", json=job_body(part, [req("D1", "10", None, None)]),
                      headers=T).json()
    assert job["state"] == "NEEDS_INPUT"


def test_no_machine_write_endpoints(client):
    paths = client.get("/openapi.json").json()["paths"]
    for p in paths:
        assert not any(w in p for w in ("gcode", "machine", "printer", "execute"))
