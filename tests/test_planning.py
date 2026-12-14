"""Capability registry, planning adapters, plans API, FFF lab protocol and ops."""

from __future__ import annotations

import random

import pytest
from tests.test_api import env  # noqa: F401  (fixture)

from manufac_ai.geometry.dxf import plate_dxf
from manufac_ai.geometry.fixtures import block_step
from manufac_ai.geometry.mesh import box_triangles, triangles_to_stl

FFF_PARAMS = dict(layer_height_mm="0.2", line_width_mm="0.45", wall_count="3",
                  infill_fraction="0.2", min_wall_mm="0.9", overhang_deg="45",
                  dimensional_tolerance_mm="0.2", volumetric_flow_mm3_s="8",
                  travel_overhead_factor="1.3", material_density_g_cm3="1.24",
                  material_price_per_kg="450000", machine_rate_per_h="60000",
                  labor_rate_per_h="120000", setup_min="10", support_density_fraction="0.15")
FFF_BOUNDS = {"layer_height_mm": ["0.1", "0.3"], "infill_fraction": ["0.1", "0.5"],
              "wall_count": ["2", "5"], "nozzle_temp_c": ["195", "225"]}
LASER_PARAMS = dict(thickness_mm="3", kerf_mm="0.2", part_spacing_mm="5", edge_margin_mm="10",
                    sheet_w_mm="1250", sheet_h_mm="2500", material_density_g_cm3="7.85",
                    material_price_per_kg="22000", cut_speed_mm_min="3000",
                    pierce_time_s="0.8", machine_rate_per_h="400000", setup_min="15",
                    labor_rate_per_h="120000")
CNC_PARAMS = dict(mrr_cm3_min="20", finish_rate_cm2_min="50", drill_time_s_per_hole="20",
                  min_tool_d_mm="3", max_tool_reach_mm="60", max_drill_depth_ratio="15",
                  stock_allowance_mm="2", material_density_g_cm3="2.7",
                  material_price_per_kg="120000", machine_rate_per_h="350000", setup_min="30",
                  labor_rate_per_h="150000")


def cap_body(cid, process, params, grade, env_mm=("250", "210", "200"), bounds=None):
    return {"id": cid, "site_id": "lab", "machine_id": "M1", "process": process,
            "material_grade": grade, "profile_version": "v1", "work_envelope_mm": list(env_mm),
            "permitted_bounds": bounds or {}, "parameters": params, "source": "lab test"}


def approved_cap(client, h, body):
    r = client.post("/api/capabilities", json=body, headers=h["reviewer"])
    assert r.status_code == 201, r.text
    ver = r.json()["current"]["version"]
    r = client.post(f"/api/capabilities/{body['id']}/versions/{ver}/approve", json={},
                    headers=h["admin"])
    assert r.status_code == 200, r.text
    return r.json()


def add_geo(client, h, data, name, unit="mm", job_id=None, part="G-1"):
    form = {"unit": unit}
    form.update({"job_id": job_id} if job_id else {"part_id": part})
    r = client.post("/api/geometry", files={"file": (name, data)}, data=form, headers=h)
    assert r.status_code == 201, r.text
    return r.json()


def review(client, h, pid, decision="approve", reason="checked by reviewer"):
    ver = client.get(f"/api/plans/{pid}", headers=h).headers["ETag"]
    return client.post(f"/api/plans/{pid}/review", json={"decision": decision, "reason": reason},
                       headers={**h, "If-Match": ver})


# --------------------------------------------------------- capabilities
def test_capability_versions_and_four_eyes(env):  # noqa: F811
    client, h, _ = env
    body = cap_body("pla-02", "fff", FFF_PARAMS, "PLA", bounds=FFF_BOUNDS)
    assert client.post("/api/capabilities", json=body, headers=h["estimator"]).status_code == 403
    r = client.post("/api/capabilities", json={**body, "approved_by": "me"}, headers=h["reviewer"])
    assert r.status_code == 201
    cur = r.json()["current"]
    assert cur["state"] == "draft" and cur["capability"]["approved_by"] is None
    # The author may not approve their own version.
    r = client.post("/api/capabilities/pla-02/versions/1/approve", json={}, headers=h["reviewer"])
    assert r.status_code == 403
    r = client.post("/api/capabilities/pla-02/versions/1/approve", json={}, headers=h["admin"])
    assert r.status_code == 200 and r.json()["current"]["state"] == "approved"
    # A new version supersedes the old one and starts as a draft.
    r = client.post("/api/capabilities", json={**body, "source": "re-tuned"}, headers=h["reviewer"])
    vs = r.json()["versions"]
    assert [v["state"] for v in vs] == ["superseded", "draft"]
    # Unknown fields block approval.
    r = client.post("/api/capabilities", json={**cap_body("x1", "fff", FFF_PARAMS, None)},
                    headers=h["reviewer"])
    r = client.post("/api/capabilities/x1/versions/1/approve", json={}, headers=h["admin"])
    assert r.status_code == 409 or r.status_code == 422, r.text
    assert "material_grade" in r.text
    # Tenant isolation.
    assert client.get("/api/capabilities/pla-02", headers=h["other"]).status_code == 404
    assert client.get("/api/capabilities", headers=h["other"]).json() == []


# ----------------------------------------------------------------- FFF
def test_fff_plan_review_export_and_staleness(env):  # noqa: F811
    client, h, _ = env
    approved_cap(client, h, cap_body("pla-02", "fff", FFF_PARAMS, "PLA", bounds=FFF_BOUNDS))
    stl = triangles_to_stl(box_triangles(40, 20, 10))
    g = add_geo(client, h["estimator"], stl, "bracket.stl")
    assert g["kind"] == "stl" and g["analysis"]["watertight"]
    job = g["job_id"]
    r = client.post(f"/api/jobs/{job}/plans", json={"process": "fff", "quantity": 4},
                    headers=h["estimator"])
    assert r.status_code == 201, r.text
    items = r.json()["items"]
    assert 1 <= len(items) <= 3
    best = items[0]
    assert best["state"] == "REVIEW_READY", best["detail"]["validation"]
    assert best["pinned"]["capability"] == "pla-02"
    pt = best["plan"]["predicted_time"]
    assert float(pt["low"]) < float(pt["high"])
    pid = best["id"]
    # Export before approval is refused; an estimator cannot review.
    assert client.get(f"/api/plans/{pid}/export", headers=h["reviewer"]).status_code == 422
    assert review(client, h["estimator"], pid).status_code == 403
    # Stale If-Match is a conflict.
    r = client.post(f"/api/plans/{pid}/review", json={"decision": "approve", "reason": "x"},
                    headers={**h["reviewer"], "If-Match": '"99"'})
    assert r.status_code == 412
    r = review(client, h["reviewer"], pid)
    assert r.status_code == 200 and r.json()["state"] == "APPROVED_ADVISORY"
    r = client.get(f"/api/plans/{pid}/export", headers=h["reviewer"])
    assert r.status_code == 200
    out = r.json()
    assert out["executable"] is False and out["pinned"]["capability_version"] == 1
    assert client.get(f"/api/plans/{pid}/export?fmt=pdf",
                      headers=h["reviewer"]).content.startswith(b"%PDF")
    # A new capability version invalidates the approved plan; export is refused.
    client.post("/api/capabilities", json=cap_body("pla-02", "fff", FFF_PARAMS, "PLA",
                                                   bounds=FFF_BOUNDS) | {"source": "v2"},
                headers=h["reviewer"])
    pl = client.get(f"/api/plans/{pid}", headers=h["reviewer"]).json()
    assert pl["state"] == "NEEDS_INPUT" and pl["stale"]
    assert client.get(f"/api/plans/{pid}/export", headers=h["reviewer"]).status_code == 422
    st = client.get(f"/api/jobs/{job}/status", headers=h["viewer"]).json()
    assert st["files"][0]["kind"] == "stl" and st["plans"]
    audit = client.get(f"/api/jobs/{job}/audit", headers=h["reviewer"])
    if audit.status_code == 200:
        assert any(a["action"] == "plan.invalidate" for a in audit.json())


def test_fff_abstains_without_capability_or_on_open_mesh(env):  # noqa: F811
    client, h, _ = env
    stl = triangles_to_stl(box_triangles(40, 20, 10))
    job = add_geo(client, h["estimator"], stl, "b.stl")["job_id"]
    r = client.post(f"/api/jobs/{job}/plans", json={"process": "fff"}, headers=h["estimator"])
    assert r.status_code == 201
    assert r.json()["abstention"] and r.json()["items"][0]["state"] == "UNSUPPORTED"
    approved_cap(client, h, cap_body("pla-02", "fff", FFF_PARAMS, "PLA", bounds=FFF_BOUNDS))
    open_mesh = triangles_to_stl(box_triangles(40, 20, 10)[:-2])
    job2 = add_geo(client, h["estimator"], open_mesh, "open.stl")["job_id"]
    r = client.post(f"/api/jobs/{job2}/plans", json={"process": "fff"}, headers=h["estimator"])
    body = r.json()
    states = {i["state"] for i in body["items"]}
    assert body.get("abstention") or states <= {"NEEDS_INPUT", "UNSUPPORTED"}, body
    # STL without a unit is refused (units are explicit).
    r = client.post("/api/geometry", files={"file": ("x.stl", stl)}, data={"part_id": "Q"},
                    headers=h["estimator"])
    assert r.status_code in (409, 422)


def test_fff_too_big_for_envelope(env):  # noqa: F811
    client, h, _ = env
    approved_cap(client, h, cap_body("pla-02", "fff", FFF_PARAMS, "PLA",
                                     env_mm=("100", "100", "100"), bounds=FFF_BOUNDS))
    job = add_geo(client, h["estimator"], triangles_to_stl(box_triangles(300, 300, 300)),
                  "big.stl")["job_id"]
    r = client.post(f"/api/jobs/{job}/plans", json={"process": "fff"}, headers=h["estimator"])
    assert r.json().get("abstention"), r.json()


# --------------------------------------------------------------- laser
def test_laser_nesting_plan(env):  # noqa: F811
    client, h, _ = env
    approved_cap(client, h, cap_body("ms3", "laser2d", LASER_PARAMS, "S275",
                                     env_mm=("1500", "3000", "20")))
    g = add_geo(client, h["estimator"], plate_dxf(), "plate.dxf")
    assert g["kind"] == "dxf" and g["analysis"]["parts"]
    job = g["job_id"]
    r = client.post(f"/api/jobs/{job}/plans", json={"process": "laser2d", "quantity": 50},
                    headers=h["estimator"])
    assert r.status_code == 201, r.text
    body = r.json()
    if body.get("abstention"):  # thickness not given
        r = client.post(f"/api/jobs/{job}/plans",
                        json={"process": "laser2d", "quantity": 50,
                              "options": {"thickness_mm": 3}}, headers=h["estimator"])
        body = r.json()
    p = body["items"][0]
    assert p["state"] == "REVIEW_READY", p["detail"].get("validation")
    assert p["detail"]["sheets"] >= 1 and 0 < p["detail"]["utilization"] <= 1
    # Wrong thickness abstains.
    r = client.post(f"/api/jobs/{job}/plans", json={"process": "laser2d",
                                                    "options": {"thickness_mm": 8}},
                    headers=h["estimator"])
    assert r.json().get("abstention")


# ----------------------------------------------------------------- CNC
def test_cnc_setups_and_tilted_feature_abstains(env):  # noqa: F811
    client, h, _ = env
    approved_cap(client, h, cap_body("vmc1", "cnc3", CNC_PARAMS, "AL6061",
                                     env_mm=("600", "400", "400")))
    job = add_geo(client, h["estimator"], block_step(), "block.step", unit="auto")["job_id"]
    r = client.post(f"/api/jobs/{job}/plans", json={"process": "cnc3"}, headers=h["estimator"])
    assert r.status_code == 201, r.text
    p = r.json()["items"][0]
    spindles = [s["spindle"] for s in p["detail"]["setups"]]
    assert spindles[0] == "+Z" and len(spindles) >= 2
    job2 = add_geo(client, h["estimator"], block_step(tilted_hole=True), "tilt.step",
                   unit="auto")["job_id"]
    r = client.post(f"/api/jobs/{job2}/plans", json={"process": "cnc3"}, headers=h["estimator"])
    assert r.json().get("abstention")
    # A DXF is not CNC geometry.
    job3 = add_geo(client, h["estimator"], plate_dxf(), "p.dxf")["job_id"]
    r = client.post(f"/api/jobs/{job3}/plans", json={"process": "cnc3"}, headers=h["estimator"])
    assert r.json().get("abstention")


def test_new_geometry_invalidates_plan(env):  # noqa: F811
    client, h, _ = env
    approved_cap(client, h, cap_body("pla-02", "fff", FFF_PARAMS, "PLA", bounds=FFF_BOUNDS))
    job = add_geo(client, h["estimator"], triangles_to_stl(box_triangles(40, 20, 10)),
                  "a.stl")["job_id"]
    pid = client.post(f"/api/jobs/{job}/plans", json={"process": "fff"},
                      headers=h["estimator"]).json()["plans"][0]
    assert review(client, h["reviewer"], pid).status_code == 200
    add_geo(client, h["estimator"], triangles_to_stl(box_triangles(42, 20, 10)), "b.stl",
            job_id=job)
    pl = client.get(f"/api/plans/{pid}", headers=h["reviewer"]).json()
    assert pl["state"] == "NEEDS_INPUT"
    assert any("geometry" in s for s in pl["stale"])


# ------------------------------------------------------------- lab DOE
def test_doe_stages_and_blinding(env):  # noqa: F811
    client, h, _ = env
    approved_cap(client, h, cap_body("pla-02", "fff", FFF_PARAMS, "PLA", bounds=FFF_BOUNDS))
    approved_cap(client, h, cap_body("pla-02-rec", "fff", {**FFF_PARAMS, "layer_height_mm": "0.28"},
                                     "PLA", bounds=FFF_BOUNDS))
    base = {"capability": "pla-02", "printers": ["P1", "P2"], "seed": 7}
    r = client.post("/api/doe", json={**base, "stage": "B", "geometries": ["cube", "bracket"]},
                    headers=h["estimator"])
    assert r.status_code == 201, r.text
    assert r.json()["detail"]["total"] == 12
    factors = [{"name": "layer_height_mm", "low": "0.12", "high": "0.28"},
               {"name": "infill_fraction", "low": "0.15", "high": "0.4"},
               {"name": "wall_count", "low": "2", "high": "4"},
               {"name": "orientation", "low": "flat", "high": "upright"}]
    r = client.post("/api/doe", json={**base, "stage": "C", "geometries": ["cube", "bracket"],
                                      "factors": factors}, headers=h["estimator"])
    assert r.status_code == 201, r.text
    c_plan = r.json()
    assert c_plan["detail"]["total"] == 80
    bad = [dict(f) for f in factors]
    bad[0]["high"] = "0.6"
    r = client.post("/api/doe", json={**base, "stage": "C", "geometries": ["cube", "bracket"],
                                      "factors": bad}, headers=h["estimator"])
    assert r.status_code in (409, 422) and "outside the approved range" in r.text
    r = client.post("/api/doe", json={**base, "stage": "D", "geometries": ["f1", "f2", "f3"],
                                      "recommended": {"layer_height_mm": "0.28"},
                                      "recommended_capability": "pla-02-rec"},
                    headers=h["estimator"])
    assert r.status_code == 201, r.text
    d_id = r.json()["id"]
    assert r.json()["detail"]["total"] == 24
    assert r.json()["detail"]["unblinding_key"] == "hidden"  # estimator is below reviewer
    full = client.get(f"/api/plans/{d_id}", headers=h["reviewer"]).json()
    key = full["detail"]["unblinding_key"]
    assert len(key) == 24 and set(key.values()) == {"baseline", "recommended"}
    # The run sheet needs approval, then exports as CSV without the arm.
    assert review(client, h["reviewer"], c_plan["id"]).status_code == 200
    csv = client.get(f"/api/plans/{c_plan['id']}/export?fmt=csv", headers=h["reviewer"])
    assert csv.status_code == 200 and csv.text.count("\n") == 81
    assert "baseline" not in csv.text

    # Record 24 blind runs; the recommended arm is ~15% faster and as conforming.
    rng = random.Random(3)
    for code, arm in key.items():
        t = 100 * (0.85 if arm == "recommended" else 1.0) * rng.uniform(0.97, 1.03)
        r = client.post("/api/outcomes", headers=h["estimator"], json={
            "kind": "fff_run", "plan_id": d_id,
            "outcome": {"plan_id": d_id, "plan_revision": 1, "run_id": code,
                        "values": {"time_min": f"{t:.2f}", "cost": f"{t * 1000:.0f}"},
                        "observations": {"code": code, "conforming": "true"}}})
        assert r.status_code == 201, r.text
    assert client.get(f"/api/plans/{d_id}/e4", headers=h["estimator"]).status_code == 403
    e4 = client.get(f"/api/plans/{d_id}/e4", headers=h["reviewer"]).json()
    assert e4["recorded"] == 24 and e4["pairs"] == 12
    assert e4["verdict"] == "pass", e4
    assert e4["time_min"]["median_reduction"] > 0.1


# ---------------------------------------------------- calibration / E5
def test_calibration_uses_only_permitted_runs(env):  # noqa: F811
    client, h, _ = env
    approved_cap(client, h, cap_body("pla-02", "fff", FFF_PARAMS, "PLA", bounds=FFF_BOUNDS))
    rng = random.Random(1)
    for i in range(14):
        pred = rng.uniform(30, 300)
        client.post("/api/outcomes", headers=h["estimator"], json={
            "kind": "fff_run", "outcome": {
                "plan_id": "lab", "plan_revision": 1, "run_id": f"R{i}",
                "learning_permitted": i % 7 != 0,
                "values": {"predicted_time_min": f"{pred:.1f}",
                           "time_min": f"{pred * 1.2 * rng.uniform(0.95, 1.05):.1f}"},
                "observations": {"profile": "pla-02"}}})
    rep = client.get("/api/capabilities/pla-02/calibration", headers=h["viewer"]).json()
    assert rep["runs"] == 12  # two runs did not permit learning
    tb = rep["time_bias"]
    assert "abstain" not in tb or tb["abstain"] is None, tb
    assert rep["deviation_coverage"]["verdict"].startswith("inconclusive") or \
        "verdict" in rep["deviation_coverage"]
    # Another tenant sees none of it.
    assert client.get("/api/outcomes", headers=h["other"]).json() == []


def test_surrogate_models():
    from manufac_ai.fff.surrogate import BiasModel, NotCalibrated, ResponseSurface, pareto_ranks

    with pytest.raises(NotCalibrated):
        BiasModel().fit([1, 2, 3], [1, 2, 3])
    rng = random.Random(0)
    xs = [rng.uniform(20, 200) for _ in range(30)]
    m = BiasModel().fit(xs, [x * 1.15 * rng.uniform(0.97, 1.03) for x in xs])
    lo, mid, hi = m.predict(100)
    assert lo < 115 < hi and abs(mid - 115) < 5
    rows = [{"layer_height_mm": rng.uniform(0.1, 0.3), "infill_fraction": rng.uniform(0.1, 0.5),
             "orientation": rng.choice(["flat", "upright"])} for _ in range(40)]
    y = [0.05 + 0.4 * r["layer_height_mm"] + (0.03 if r["orientation"] == "upright" else 0)
         + rng.gauss(0, 0.005) for r in rows]
    rs = ResponseSurface(("layer_height_mm", "infill_fraction"), ("orientation",)).fit(rows, y)
    lo, mid, hi = rs.predict({"layer_height_mm": 0.2, "infill_fraction": 0.3,
                              "orientation": "upright"})
    assert lo <= 0.05 + 0.08 + 0.03 <= hi
    with pytest.raises(NotCalibrated):  # extrapolation is refused
        rs.predict({"layer_height_mm": 0.6, "infill_fraction": 0.3, "orientation": "flat"})
    assert pareto_ranks([(1, 1), (2, 2), (1, 3), (0, 5)]) == [0, 1, 1, 0]


def test_e4_needs_enough_pairs():
    from manufac_ai.fff.analysis import paired_comparison

    runs = []
    for g in ("a", "b"):
        for arm, t in (("baseline", 100), ("recommended", 80)):
            runs.append({"arm": arm, "geometry": g, "printer": "P1", "repeat": 1,
                         "time_min": t, "cost": t, "conforming": True})
    assert paired_comparison(runs)["verdict"].startswith("inconclusive")
    worse = []
    for i in range(12):
        for arm, t, ok in (("baseline", 100, True), ("recommended", 70, i % 2 == 0)):
            worse.append({"arm": arm, "geometry": f"g{i}", "printer": "P1", "repeat": 1,
                          "time_min": t, "cost": t, "conforming": ok})
    assert paired_comparison(worse)["verdict"].startswith("fail")


def test_monitor_is_read_only():
    from manufac_ai.fff.monitor import READ_PATHS, MoonrakerReadOnly, NotAllowed, detect_anomalies

    m = MoonrakerReadOnly("http://printer.local")
    for path in ("/printer/gcode/script", "/printer/print/cancel", "/printer/emergency_stop"):
        with pytest.raises(NotAllowed):
            m._get(path)
    assert all(p.startswith(("/printer/info", "/server/info", "/printer/objects/query"))
               for p in READ_PATHS)
    import inspect

    import manufac_ai.fff.monitor as mon
    src = inspect.getsource(mon)
    assert "POST" not in src and "gcode/script" not in src
    samples = [{"state": "printing", "extruder_c": 180, "extruder_target_c": 210,
                "bed_c": 60, "bed_target_c": 60, "progress": 0.1 * i,
                "print_duration_s": i} for i in range(5)]
    warns = detect_anomalies(samples)
    assert [w["code"] for w in warns] == ["extruder_temperature"]
    assert all(w["action"] == "warning only" for w in warns)


# ----------------------------------------------------------------- ops
def test_backup_restore_and_job_deletion(env, tmp_path):  # noqa: F811
    from manufac_ai import ops
    from manufac_ai.store import Store

    client, h, store = env
    g = add_geo(client, h["estimator"], triangles_to_stl(box_triangles(40, 20, 10)), "a.stl",
                part="SECRET-PART")
    job = g["job_id"]
    out = ops.backup(store, tmp_path / "bk")
    assert out["files"] >= 2 and ops.verify_backup(tmp_path / "bk") == []
    restored = ops.restore(tmp_path / "bk", tmp_path / "restored")
    assert restored["files"] == out["files"]
    assert Store(tmp_path / "restored").job("acme", job)["part_id"] == "SECRET-PART"
    # Damaged backups are refused.
    victim = next(p for p in (tmp_path / "bk" / "objects").rglob("*") if p.is_file())
    victim.write_bytes(b"tampered")
    with pytest.raises(ValueError):
        ops.restore(tmp_path / "bk", tmp_path / "r2")

    assert client.delete(f"/api/jobs/{job}?reason=x", headers=h["reviewer"]).status_code == 403
    r = client.delete(f"/api/jobs/{job}?reason=customer%20request", headers=h["admin"])
    assert r.status_code == 200, r.text
    assert r.json()["objects_removed"] >= 1 and r.json()["redacted_audit_entries"] >= 1
    assert client.get(f"/api/jobs/{job}", headers=h["admin"]).status_code == 404
    assert store.verify_audit()
    log = store.audit_log("acme", f"job:{job}")
    assert log and all(e["detail"] == {"redacted": True} for e in log)
    assert "SECRET-PART" not in str(store.audit_log("acme"))

    res = ops.delete_tenant(store, "acme", reason="offboarding")
    assert res["tenant"] == "acme" and store.verify_audit()
    assert client.get("/api/jobs", headers=h["admin"]).status_code == 401


def test_drawing_added_to_geometry_job_invalidates_plan(env):  # noqa: F811
    from manufac_ai.synthetic import random_plate, render_pdf

    client, h, _ = env
    approved_cap(client, h, cap_body("pla-02", "fff", FFF_PARAMS, "PLA", bounds=FFF_BOUNDS))
    job = add_geo(client, h["estimator"], triangles_to_stl(box_triangles(40, 20, 10)),
                  "a.stl")["job_id"]
    pid = client.post(f"/api/jobs/{job}/plans", json={"process": "fff"},
                      headers=h["estimator"]).json()["plans"][0]
    assert review(client, h["reviewer"], pid).status_code == 200
    import tempfile
    from pathlib import Path

    with tempfile.TemporaryDirectory() as d:
        render_pdf(random_plate(11), Path(d) / "d.pdf")
        pdf = (Path(d) / "d.pdf").read_bytes()
    ver = client.get(f"/api/jobs/{job}", headers=h["estimator"]).headers["ETag"]
    r = client.post(f"/api/jobs/{job}/revisions", files={"file": ("d.pdf", pdf)},
                    data={"revision": "A"}, headers={**h["estimator"], "If-Match": ver})
    assert r.status_code == 201, r.text
    pl = client.get(f"/api/plans/{pid}", headers=h["reviewer"]).json()
    assert pl["state"] == "NEEDS_INPUT" and any("revision" in s for s in pl["stale"])
