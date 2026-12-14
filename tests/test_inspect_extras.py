"""ISO 286 fits, OCR, rotated pages, completeness checks, instruments, numbering,
customer Excel templates and the redactable audit chain."""

from __future__ import annotations

import io
import sqlite3
import zipfile
from decimal import Decimal

import pytest

from manufac_ai.adapters.inspect_v1 import suggest_method
from manufac_ai.ingest.pdf import extract, ocr_available
from manufac_ai.mir.models import Provenance, Requirement, RequirementType, ReviewerState, SourceRef
from manufac_ai.parse.checks import check_requirements
from manufac_ai.parse.iso286 import deviations_um, fit_limits
from manufac_ai.templates import (
    TemplateError,
    check_xlsx,
    default_template,
    fill,
    read_measurements,
    validate_mapping,
)
from manufac_ai.units import Unit
from test_api import confirm_all, drawings, env, etag, upload  # noqa: F401

D = Decimal


# ------------------------------------------------------------------ ISO 286
@pytest.mark.parametrize(("nominal", "code", "dev"), [
    ("20", "H7", (0, 21)), ("20", "g6", (-20, -7)), ("25", "h6", (-13, 0)),
    ("10", "H7", (0, 15)), ("50", "k6", (2, 18)), ("30", "p6", (22, 35)),
    ("20", "K7", (-15, 6)), ("20", "N7", (-28, -7)), ("20", "P7", (-35, -14)),
    ("20", "M7", (-21, 0)), ("40", "f7", (-50, -25)), ("60", "H8", (0, 46)),
    ("100", "js6", (-11, 11)), ("12", "E9", (32, 75)), ("80", "d9", (-174, -100)),
    ("20", "js7", (-10, 10)), ("3", "H7", (0, 10)), ("3.01", "H7", (0, 12)),
])
def test_iso286_known_values(nominal, code, dev):
    assert deviations_um(D(nominal), code) == dev


@pytest.mark.parametrize(("nominal", "code"), [
    ("20", "H7/g6"), ("600", "H7"), ("0", "H7"), ("20", "Z7"), ("20", "K9"), ("20", "Js7"),
    ("20", "P8"),
])
def test_iso286_out_of_scope_is_none(nominal, code):
    assert fit_limits(D(nominal), code) is None


def test_parser_resolves_fit_as_inferred(tmp_path):
    from reportlab.pdfgen import canvas

    p = tmp_path / "fit.pdf"
    cv = canvas.Canvas(str(p), pagesize=(400, 300))
    cv.setFont("Helvetica", 10)
    cv.drawString(50, 250, "Ø20 H7")
    cv.drawString(50, 200, "Ø20 H7/g6")
    cv.drawString(50, 40, "DIMENSIONS IN MM")
    cv.save()
    from manufac_ai.parse.drawing import parse_drawing

    res = parse_drawing(extract(p.read_bytes()))
    by_text = {r.original_text: r for r in res.requirements}
    single = by_text["Ø20 H7"]
    assert (single.lower, single.upper) == (D("20.000"), D("20.021"))
    assert single.provenance is Provenance.INFERRED
    assert single.reviewer_state is ReviewerState.NEEDS_REVIEW
    assert "fit_limits_iso286:H7" in res.flags[single.id]
    pair = by_text["Ø20 H7/g6"]
    assert pair.lower is None and "fit_not_resolved" in res.flags[pair.id]


def test_inch_drawing_fit_not_resolved(tmp_path):
    from reportlab.pdfgen import canvas

    from manufac_ai.parse.drawing import parse_drawing

    p = tmp_path / "fit_in.pdf"
    cv = canvas.Canvas(str(p), pagesize=(400, 300))
    cv.setFont("Helvetica", 10)
    cv.drawString(50, 250, "Ø0.750 H7")
    cv.drawString(50, 40, "DIMENSIONS IN INCHES")
    cv.save()
    r = parse_drawing(extract(p.read_bytes())).requirements[0]
    assert r.lower is None and r.upper is None


# ---------------------------------------------------------------------- OCR
@pytest.mark.skipif(not ocr_available(), reason="tesseract not installed")
def test_scanned_drawing_is_read_and_every_value_flagged(tmp_path):
    from manufac_ai.parse.drawing import parse_drawing
    from manufac_ai.synthetic import random_plate, render_pdf, scan_pdf

    spec = random_plate(1000)
    render_pdf(spec, tmp_path / "v.pdf")
    scan = scan_pdf((tmp_path / "v.pdf").read_bytes(), 1, dpi=200)
    content = extract(scan)
    assert content.ocr_pages == (1,)
    assert not extract(scan, ocr=False).has_text
    res = parse_drawing(content, units=Unit.MM)
    assert len(res.requirements) >= 5
    assert any(i.code == "ocr" for i in res.issues)
    for r in res.requirements:
        assert r.reviewer_state is ReviewerState.NEEDS_REVIEW
        assert r.confidence <= 0.6
        assert "ocr" in res.flags[r.id]


# ------------------------------------------------------------ rotated pages
@pytest.mark.parametrize("rot", [0, 90, 180, 270])
def test_balloons_land_on_text_for_rotated_pages(rot):
    import numpy as np
    import pypdfium2 as pdfium
    from pypdf import PdfReader, PdfWriter
    from reportlab.pdfgen import canvas

    from manufac_ai.exports import to_ballooned_pdf
    from manufac_ai.parse.text import runs_for_page

    b = io.BytesIO()
    cv = canvas.Canvas(b, pagesize=(400, 200))
    cv.setFont("Helvetica", 20)
    cv.drawString(100, 100, "25.0")
    cv.save()
    w = PdfWriter()
    page = PdfReader(io.BytesIO(b.getvalue())).pages[0]
    page.rotate(rot)
    w.add_page(page)
    o = io.BytesIO()
    w.write(o)
    data = o.getvalue()
    run = runs_for_page(extract(data, ocr=False).pages[0])[0]
    req = Requirement(id="C1", type=RequirementType.LINEAR, original_text="25.0",
                      nominal=D("25.0"), unit=Unit.MM, confidence=0.9,
                      provenance=Provenance.EXTRACTED,
                      source=SourceRef(document_hash="0" * 64, page=1, bbox=run.bbox))
    bundle = {"rows": [{"requirement": req, "balloon": 1}],
              "revision": {"label": "A", "document_sha256": "0" * 64}}
    img = np.asarray(pdfium.PdfDocument(to_ballooned_pdf(bundle, data))[0]
                     .render(scale=1).to_pil().convert("RGB")).astype(int)
    ys, xs = np.nonzero((img[:, :, 2] > 120) & (img[:, :, 0] < 80))
    x0, top, x1, bottom = run.bbox
    # The evidence box surrounds the text (the balloon sits to its left).
    assert abs(xs.max() - x1) <= 3 and abs(ys.min() - top) <= 3 and abs(ys.max() - bottom) <= 3


# ------------------------------------------------------------------ checks
def _req(rid, rtype, text, nominal=None, lo=None, hi=None):
    return Requirement(id=rid, type=rtype, original_text=text,
                       nominal=None if nominal is None else D(nominal),
                       lower=None if lo is None else D(lo), upper=None if hi is None else D(hi),
                       unit=Unit.MM if rtype is not RequirementType.NOTE else None,
                       confidence=0.9, provenance=Provenance.EXTRACTED,
                       source=SourceRef(document_hash="0" * 64, page=1))


def test_findings_missing_and_conflicting():
    reqs = [_req("C1", RequirementType.DIAMETER, "Ø6 ±0.1", "6", "5.9", "6.1"),
            _req("C2", RequirementType.DIAMETER, "Ø6 ±0.2", "6", "5.8", "6.2"),
            _req("C3", RequirementType.LINEAR, "40", "40")]
    codes = {f.code: f for f in check_requirements(reqs, texts=["PART X REV B"],
                                                   revision_label="A")}
    assert {"missing_material", "missing_finish", "untoleranced_dimensions",
            "conflicting_tolerances", "revision_mismatch"} <= set(codes)
    assert codes["conflicting_tolerances"].requirement_ids == ("C1", "C2")
    assert codes["untoleranced_dimensions"].requirement_ids == ("C3",)
    assert not any(f.code == "revision_mismatch" for f in
                   check_requirements(reqs, texts=["PART X REV A"], revision_label="a"))


def test_method_suggestion_follows_tolerance_band():
    tight = _req("C1", RequirementType.LINEAR, "10 ±0.005", "10", "9.995", "10.005")
    mid = _req("C2", RequirementType.LINEAR, "10 ±0.02", "10", "9.98", "10.02")
    loose = _req("C3", RequirementType.LINEAR, "10 ±0.5", "10", "9.5", "10.5")
    assert suggest_method(tight).startswith("CMM")
    assert suggest_method(mid).startswith("micrometer")
    assert suggest_method(loose).startswith("caliper")
    for r in (tight, mid, loose):
        assert suggest_method(r).endswith("(reviewer to confirm)")
    thread = _req("C4", RequirementType.NOTE, "M6x1.0 THRU")
    assert "thread" in suggest_method(thread, ("thread",))


# -------------------------------------------------------------- templates
def test_default_template_round_trip():
    data, mapping = default_template()
    rows = [{"balloon": 1, "drawing_text": "Ø6 ±0.1", "nominal": "6", "lower": "5.9",
             "upper": "6.1", "unit": "mm"},
            {"balloon": 2, "drawing_text": "40 ±0.2", "nominal": "40", "lower": "39.8",
             "upper": "40.2", "unit": "mm"}]
    filled = fill(data, mapping, {"part_id": "P-1", "revision": "A"}, rows)
    from openpyxl import load_workbook

    wb = load_workbook(io.BytesIO(filled))
    ws = wb["FAI"]
    assert ws["C3"].value == "P-1" and ws["B13"].value == "Ø6 ±0.1"
    assert ws["E13"].value == "5.9" and ws["E13"].number_format == "@"
    ws["L13"] = "6.02"
    ws["L14"] = 40.1  # typed as a number in Excel
    buf = io.BytesIO()
    wb.save(buf)
    got = read_measurements(buf.getvalue(), mapping)
    assert [(g["balloon"], g["value"], g["unit"]) for g in got] == [
        ("1", "6.02", "mm"), ("2", "40.1", "mm")]
    assert got[1]["numeric_cell"] == "True"


def test_template_requires_units_for_measurements():
    data, mapping = default_template()
    mapping = {**mapping, "columns": {k: v for k, v in mapping["columns"].items()
                                      if k != "unit"}}
    filled = fill(data, mapping, {}, [{"balloon": 1, "actual": "6.0"}])
    with pytest.raises(TemplateError, match="no unit"):
        read_measurements(filled, mapping)
    ok = read_measurements(filled, {**mapping, "measurement_unit": "mm"})
    assert ok[0]["unit"] == "mm"


@pytest.mark.parametrize(("mapping", "msg"), [
    ({"first_row": 5, "columns": {"nominal": "B"}}, "balloon or requirement_id"),
    ({"first_row": 0, "columns": {"balloon": "A"}}, "first_row"),
    ({"first_row": 5, "columns": {"balloon": "A1"}}, "column letter"),
    ({"first_row": 5, "columns": {"balloon": "A"}, "header": {"part_id": "ZZ"}}, "cell"),
    ({"first_row": 5, "columns": {"bogus": "A"}}, "unknown column"),
    ({"first_row": 5, "columns": {"balloon": "A"}, "measurement_unit": "furlong"}, "unit"),
])
def test_mapping_validation(mapping, msg):
    with pytest.raises(TemplateError, match=msg):
        validate_mapping(mapping)


def test_hostile_workbooks_rejected():
    with pytest.raises(TemplateError, match="not an .xlsx"):
        check_xlsx(b"%PDF-1.4")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("xl/workbook.xml", "<workbook/>")
        z.writestr("xl/vbaProject.bin", b"\0")
    with pytest.raises(TemplateError, match="macro"):
        check_xlsx(buf.getvalue())
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as z:
        z.writestr("xl/workbook.xml", "<workbook/>")
        z.writestr("xl/big.xml", b"\0" * (61 * 1024 * 1024))
    with pytest.raises(TemplateError, match="expands"):
        check_xlsx(buf.getvalue())


# ------------------------------------------------- API: numbering, templates
def _approved_job(client, h, data):
    job = upload(client, h["estimator"], data).json()
    rev = job["current_revision"]
    ver = confirm_all(client, h["reviewer"], rev, job["id"])
    r = client.post(f"/api/jobs/{job['id']}/approve", json={"reason": "ok"},
                    headers={**h["reviewer"], "If-Match": ver})
    assert r.status_code == 200, r.text
    return job["id"], rev, etag(r)


def test_instrument_and_renumber_invalidate_approval(env, drawings):  # noqa: F811
    client, h, _ = env
    job_id, rev, ver = _approved_job(client, h, drawings["A"])
    rows = client.get(f"/api/revisions/{rev}/requirements", headers=h["viewer"]).json()
    assert all(r["method"] for r in rows)
    rid = rows[0]["requirement"]["id"]
    r = client.put(f"/api/revisions/{rev}/requirements/{rid}/instrument",
                   json={"instrument": "Mitutoyo 500-196 #CAL-17"},
                   headers={**h["estimator"], "If-Match": ver})
    assert r.status_code == 200, r.text
    job = client.get(f"/api/jobs/{job_id}", headers=h["viewer"]).json()
    assert job["state"] == "REVIEW_READY"
    rows = client.get(f"/api/revisions/{rev}/requirements", headers=h["viewer"]).json()
    assert rows[0]["instrument"] == "Mitutoyo 500-196 #CAL-17"

    r = client.post(f"/api/revisions/{rev}/balloons", json={"mode": "reading_order",
                                                            "start": 10},
                    headers={**h["estimator"], "If-Match": etag(r)})
    assert r.status_code == 200, r.text
    nums = sorted(r.json()["balloons"].values())
    assert nums == list(range(10, 10 + len(nums)))
    ids = list(r.json()["balloons"])
    r2 = client.post(f"/api/revisions/{rev}/balloons",
                     json={"mode": "mapping", "mapping": {ids[0]: 10, ids[1]: 10}},
                     headers={**h["estimator"], "If-Match": etag(r)})
    assert r2.status_code == 422


def test_export_and_import_with_templates(env, drawings):  # noqa: F811
    client, h, _ = env
    job_id, rev, _ = _approved_job(client, h, drawings["A"])
    lst = client.get("/api/templates", headers=h["viewer"]).json()
    assert lst[0]["id"] == "builtin-fai"
    r = client.get(f"/api/jobs/{job_id}/export/template/builtin-fai", headers=h["reviewer"])
    assert r.status_code == 200, r.text
    from openpyxl import load_workbook

    wb = load_workbook(io.BytesIO(r.content))
    ws = wb["FAI"]
    rows = client.get(f"/api/revisions/{rev}/requirements", headers=h["viewer"]).json()
    first = next(x for x in rows if x["requirement"]["type"] in ("linear", "diameter")
                 and x["requirement"]["lower"] is not None)
    target = None
    for row in range(13, 13 + len(rows)):
        if ws[f"A{row}"].value == first["balloon"]:
            target = row
    assert target is not None
    ws[f"L{target}"] = first["requirement"]["lower"]
    buf = io.BytesIO()
    wb.save(buf)
    run = client.post(f"/api/jobs/{job_id}/runs", json={"run_id": "R-1"},
                      headers=h["estimator"]).json()
    r = client.post(f"/api/runs/{run['id']}/measurements.xlsx",
                    files={"file": ("m.xlsx", buf.getvalue())},
                    data={"template": "builtin-fai"}, headers=h["estimator"])
    assert r.status_code == 200, r.text
    comps = r.json()["comparisons"]
    assert comps[0]["requirement_id"] == first["requirement"]["id"]
    assert comps[0]["verdict"] == "within_range"

    # A customer template registered with its own layout.
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.title = "Kiểm tra"
    ws["A1"] = "Mã chi tiết"
    tpl = io.BytesIO()
    wb.save(tpl)
    mapping = {"sheet": "Kiểm tra", "first_row": 4, "header": {"part_id": "B1"},
               "columns": {"balloon": "A", "drawing_text": "B", "lower": "C", "upper": "D",
                           "actual": "E"}, "measurement_unit": "mm"}
    import json

    r = client.post("/api/templates", data={"name": "Customer X", "mapping": json.dumps(mapping)},
                    files={"file": ("t.xlsx", tpl.getvalue())}, headers=h["estimator"])
    assert r.status_code == 403
    r = client.post("/api/templates", data={"name": "Customer X", "mapping": json.dumps(mapping)},
                    files={"file": ("t.xlsx", tpl.getvalue())}, headers=h["reviewer"])
    assert r.status_code == 201, r.text
    tid = r.json()["id"]
    r = client.get(f"/api/jobs/{job_id}/export/template/{tid}", headers=h["reviewer"])
    assert r.status_code == 200
    ws = load_workbook(io.BytesIO(r.content))["Kiểm tra"]
    assert ws["B1"].value == "P-1" and ws["A4"].value is not None
    # Other tenants cannot use it.
    assert client.get(f"/api/templates/{tid}/blank.xlsx", headers=h["other"]).status_code == 404


def test_parse_summary_has_findings(env, drawings):  # noqa: F811
    client, h, _ = env
    job = upload(client, h["estimator"], drawings["A"], revision="Z").json()
    rev = client.get(f"/api/revisions/{job['current_revision']}", headers=h["viewer"]).json()
    codes = {f["code"] for f in rev["summary"]["findings"]}
    assert "revision_mismatch" in codes  # the synthetic title block says REV A


# ------------------------------------------------------------------- audit
def test_audit_detail_can_be_redacted_without_breaking_chain(env, drawings):  # noqa: F811
    client, h, store = env
    upload(client, h["estimator"], drawings["A"])
    assert store.verify_audit()
    c = sqlite3.connect(store.db_path)
    seq = c.execute("SELECT seq FROM audit_detail ORDER BY seq DESC LIMIT 1").fetchone()[0]
    c.execute("DELETE FROM audit_detail WHERE seq=?", (seq,))
    c.commit()
    assert store.verify_audit()
    log = store.audit_log("acme")
    assert any(e["detail"] == {"redacted": True} for e in log)
    c.execute("UPDATE audit_detail SET detail='{\"x\":1}' WHERE seq=?", (seq - 1,))
    c.commit()
    assert not store.verify_audit()
    with pytest.raises(sqlite3.IntegrityError):
        c.execute("UPDATE audit SET action='x' WHERE seq=?", (seq,))
