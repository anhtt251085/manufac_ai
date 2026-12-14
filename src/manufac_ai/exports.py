"""Reviewed, non-executable exports (FR06): CSV, XLSX, JSON and a ballooned PDF.

Exports are built from an approved revision only (see ``service.export_bundle``).
Each export carries the document hash, revision and approval metadata so that a
printed sheet can be traced back to the exact drawing it came from.
"""

from __future__ import annotations

import csv
import io
import json
from decimal import Decimal
from typing import Any

from manufac_ai.adapters.inspect_v1 import suggest_method
from manufac_ai.mir.models import MIRDocument, Requirement

COLUMNS = ["balloon", "requirement_id", "type", "drawing_text", "nominal", "lower", "upper",
           "unit", "qty", "page", "method_suggestion", "instrument", "actual", "result"]


def _s(v: Decimal | None) -> str:
    return "" if v is None else str(v)


def rows(bundle: dict[str, Any]) -> list[list[Any]]:
    out = []
    for r in bundle["rows"]:
        q: Requirement = r["requirement"]
        out.append([r["balloon"], q.id, q.type.value, q.original_text, _s(q.nominal),
                    _s(q.lower), _s(q.upper), "" if q.unit is None else q.unit.value,
                    q.quantity, q.source.page or "", suggest_method(q, r.get("flags", ())),
                    r.get("instrument") or "", "", ""])
    return out


def header(bundle: dict[str, Any]) -> list[tuple[str, str]]:
    rev, job, review = bundle["revision"], bundle["job"], bundle["review"] or {}
    approver = (f"{review.get('reviewer_name', '')} ({review.get('reviewer_role', '')}, "
                f"{review.get('reviewer_id', '')})") if review else ""
    return [("Part", job["part_id"]), ("Title", job["title"]), ("Revision", rev["label"]),
            ("Drawing SHA-256", rev["document_sha256"]), ("Units", rev["units"]),
            ("Approved by", approver),
            ("Approved at", review.get("signed_at", "")),
            ("Parser", rev["parser_version"]),
            ("Notice", "Advisory inspection plan. Not a part acceptance or certification.")]


def template_rows(bundle: dict[str, Any]) -> list[dict[str, Any]]:
    out = []
    for r in bundle["rows"]:
        q: Requirement = r["requirement"]
        out.append({"balloon": r["balloon"], "requirement_id": q.id, "type": q.type.value,
                    "drawing_text": q.original_text, "nominal": _s(q.nominal),
                    "lower": _s(q.lower), "upper": _s(q.upper),
                    "unit": "" if q.unit is None else q.unit.value, "quantity": q.quantity,
                    "page": q.source.page or "", "method": suggest_method(q, r.get("flags", ())),
                    "instrument": r.get("instrument") or "", "actual": "", "result": ""})
    return out


def template_header(bundle: dict[str, Any]) -> dict[str, str]:
    from datetime import UTC, datetime

    h = dict(header(bundle))
    return {"part_id": h["Part"], "title": h["Title"], "revision": h["Revision"],
            "document_sha256": h["Drawing SHA-256"], "units": h["Units"],
            "approved_by": h["Approved by"], "approved_at": h["Approved at"],
            "parser": h["Parser"], "notice": h["Notice"],
            "report_date": datetime.now(UTC).date().isoformat()}


def to_template_xlsx(bundle: dict[str, Any], template: bytes, mapping: dict[str, Any]) -> bytes:
    from manufac_ai.templates import fill

    return fill(template, mapping, template_header(bundle), template_rows(bundle))


def to_csv(bundle: dict[str, Any]) -> bytes:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\r\n")
    for k, v in header(bundle):
        w.writerow([f"# {k}", v])
    w.writerow(COLUMNS)
    w.writerows(rows(bundle))
    return ("﻿" + buf.getvalue()).encode("utf-8")  # BOM: Excel opens UTF-8 correctly


def to_xlsx(bundle: dict[str, Any]) -> bytes:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    wb = Workbook()
    ws = wb.active
    ws.title = "Inspection"
    bold = Font(bold=True)
    for i, (k, v) in enumerate(header(bundle), start=1):
        ws.cell(i, 1, k).font = bold
        ws.cell(i, 2, v)
    top = len(header(bundle)) + 2
    fill = PatternFill("solid", fgColor="DDE5F0")
    for j, name in enumerate(COLUMNS, start=1):
        c = ws.cell(top, j, name)
        c.font, c.fill = bold, fill
    for i, row in enumerate(rows(bundle), start=top + 1):
        for j, v in enumerate(row, start=1):
            cell = ws.cell(i, j, v)
            if COLUMNS[j - 1] in ("nominal", "lower", "upper"):
                cell.number_format = "@"  # keep written precision: stored as text
                cell.alignment = Alignment(horizontal="right")
    widths = [8, 14, 10, 28, 10, 10, 10, 6, 5, 5, 36, 14, 10, 10]
    for j, w in enumerate(widths, start=1):
        ws.column_dimensions[get_column_letter(j)].width = w
    ws.freeze_panes = ws.cell(top + 1, 1)

    if bundle["changes"]:
        ch = wb.create_sheet("Changes")
        ch.append(["kind", "old_id", "new_id", "changed_fields", "candidates"])
        for c in bundle["changes"]:
            ch.append([c["kind"], c["old_id"] or "", c["new_id"] or "",
                       ", ".join(c["fields"]), ", ".join(c["candidates"])])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def to_json(bundle: dict[str, Any]) -> bytes:
    doc = MIRDocument(part=bundle["part"],
                      requirements=tuple(r["requirement"] for r in bundle["rows"]))
    payload = {
        "mir": json.loads(doc.model_dump_json()),
        "balloons": {r["requirement"].id: r["balloon"] for r in bundle["rows"]},
        "review": bundle["review"],
        "changes": bundle["changes"],
        "executable": False,
    }
    return json.dumps(payload, indent=2, ensure_ascii=False).encode("utf-8")


def to_ballooned_pdf(bundle: dict[str, Any], original: bytes) -> bytes:
    """Overlay numbered balloons and evidence boxes on the original drawing."""
    from pypdf import PdfReader, PdfWriter
    from reportlab.lib.colors import Color
    from reportlab.pdfgen import canvas

    reader = PdfReader(io.BytesIO(original))
    writer = PdfWriter()
    by_page: dict[int, list[tuple[int, tuple[float, float, float, float]]]] = {}
    for r in bundle["rows"]:
        q: Requirement = r["requirement"]
        if q.source.page and q.source.bbox and r["balloon"]:
            by_page.setdefault(q.source.page, []).append((r["balloon"], q.source.bbox))
    blue = Color(0.05, 0.35, 0.75)
    for n, page in enumerate(reader.pages, start=1):
        box = page.cropbox
        x0, y0 = float(box.left), float(box.bottom)
        uw, uh = float(box.width), float(box.height)  # unrotated page space
        rot = int(page.get("/Rotate", 0) or 0) % 360
        # Boxes are in the page as displayed (pdfplumber applies /Rotate), so draw the
        # overlay in displayed orientation and rotate it back into page space.
        w, h = (uh, uw) if rot in (90, 270) else (uw, uh)
        if n in by_page:
            buf = io.BytesIO()
            cv = canvas.Canvas(buf, pagesize=(w, h))
            cv.setStrokeColor(blue)
            cv.setFillColor(blue)
            cv.setLineWidth(0.6)
            for balloon, (bx0, top, bx1, bottom) in by_page[n]:
                py0, py1 = h - bottom, h - top  # top-left page coords -> PDF
                cv.rect(bx0 - 1, py0 - 1, bx1 - bx0 + 2, py1 - py0 + 2, stroke=1, fill=0)
                rad = 5.5
                cx, cy = bx0 - rad - 3, (py0 + py1) / 2
                cv.circle(cx, cy, rad, stroke=1, fill=0)
                cv.setFont("Helvetica-Bold", 6.5 if balloon < 100 else 5)
                cv.drawCentredString(cx, cy - 2.2, str(balloon))
            cv.setFont("Helvetica", 6)
            cv.drawString(8, 8, f"Ballooned for inspection planning - rev "
                                f"{bundle['revision']['label']} - "
                                f"{bundle['revision']['document_sha256'][:12]} - advisory only")
            cv.save()
            overlay = PdfReader(io.BytesIO(buf.getvalue())).pages[0]
            from pypdf import Transformation
            t = {0: Transformation(), 90: Transformation().rotate(90).translate(uw, 0),
                 180: Transformation().rotate(180).translate(uw, uh),
                 270: Transformation().rotate(270).translate(0, uh)}[rot]
            if x0 or y0:
                t = t.translate(x0, y0)
            if rot or x0 or y0:
                overlay.add_transformation(t)
            page.merge_page(overlay)
        writer.add_page(page)
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def plan_pdf(export: dict[str, Any]) -> bytes:
    """A printable, clearly advisory summary of an approved plan export."""
    from xml.sax.saxutils import escape

    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    st = getSampleStyleSheet()
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, title=f"Plan {export.get('plan_id', '')}")
    story: list[Any] = [
        Paragraph(escape(f"Advisory plan {export.get('plan_id', '')}"), st["Title"]),
        Paragraph("ADVISORY ONLY. Not machine instructions. A qualified person must verify "
                  "before production.", st["Heading4"]),
    ]

    def flat(prefix: str, v: Any, out: list[list[str]]) -> None:
        if isinstance(v, dict):
            for k, x in v.items():
                flat(f"{prefix}.{k}" if prefix else str(k), x, out)
        elif isinstance(v, list) and v and isinstance(v[0], dict):
            for i, x in enumerate(v[:200]):
                flat(f"{prefix}[{i}]", x, out)
        else:
            s = ", ".join(map(str, v)) if isinstance(v, list) else str(v)
            out.append([prefix, s[:300]])

    body: list[list[str]] = []
    for k, v in export.items():
        if k not in ("reviews",):
            flat(k, v, body)
    cell = st["BodyText"]
    data = [[Paragraph(escape(a), cell), Paragraph(escape(b), cell)] for a, b in body[:1500]]
    t = Table([["field", "value"], *data], colWidths=[180, 330], repeatRows=1)
    t.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.25, colors.grey),
                           ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#DDE5F0")),
                           ("VALIGN", (0, 0), (-1, -1), "TOP")]))
    story += [Spacer(1, 8), t, Spacer(1, 12), Paragraph("Reviews", st["Heading3"])]
    for r in export.get("reviews", []):
        story.append(Paragraph(escape(f"{r.get('signed_at', '')} {r.get('reviewer_id', '')} "
                                      f"({r.get('reviewer_role', '')}): {r.get('decision', '')}"
                                      f" — {r.get('reason', '')}"), cell))
    doc.build(story)
    return buf.getvalue()
