import json

import pytest

from manufac_ai.mir.models import Requirement
from manufac_ai.revision import ChangeKind, diff_requirements
from manufac_ai.synthetic import apply_revision_edit, generate, labels, random_plate


def test_deterministic():
    assert random_plate(7) == random_plate(7)
    assert random_plate(7) != random_plate(8)


def test_labels_are_valid_mir():
    lab = labels(random_plate(3), "b" * 64)
    reqs = [Requirement.model_validate(r) for r in lab["requirements"]]
    assert {"D1", "D2", "N1"} <= {r.id for r in reqs}


@pytest.mark.parametrize("seed", range(20))
def test_revision_edit_is_detected(seed):
    a = random_plate(seed)
    b = apply_revision_edit(a, seed + 1)
    ra = [Requirement.model_validate(r) for r in labels(a, "c" * 64)["requirements"]]
    rb = [Requirement.model_validate(r) for r in labels(b, "d" * 64)["requirements"]]
    changes = [c for c in diff_requirements(ra, rb) if c.kind is not ChangeKind.UNCHANGED]
    assert changes, f"edit {b.edits} not detected"


def test_pdf_text_matches_labels(tmp_path):
    """Independent check with pdfplumber's own word grouping (horizontal text only)."""
    pdfplumber = pytest.importorskip("pdfplumber")
    from manufac_ai.synthetic import layout
    files = generate(tmp_path, 3, seed=11)
    checked = 0
    for lab_path in files:
        lab = json.loads(lab_path.read_text())
        part_seed = int(lab["part"]["part_id"].split("-")[1])
        spec = random_plate(part_seed)
        if lab["part"]["revision"] == "B":  # generate() uses seed + 10_000 for the edit
            spec = apply_revision_edit(spec, 10_000 + part_seed)
        simple = {c.req_id for c in layout(spec) if len(c.pieces) == 1 and c.pieces[0].angle == 0}
        pdf_path = lab_path.with_name(lab_path.name.replace(".labels.json", ".pdf"))
        with pdfplumber.open(pdf_path) as pdf:
            words = pdf.pages[0].extract_words(keep_blank_chars=True, x_tolerance=1.5)
        for r in lab["requirements"]:
            if r["id"] not in simple:
                continue
            x0, top, x1, bottom = r["source"]["bbox"]
            hit = [w for w in words if abs(w["x0"] - x0) < 1 and abs(w["top"] - top) < 1]
            assert hit and hit[0]["text"] == r["original_text"]
            assert abs(hit[0]["x1"] - x1) < 1 and abs(hit[0]["bottom"] - bottom) < 1
            checked += 1
    assert checked > 20


def test_parser_benchmark_on_all_styles():
    from manufac_ai import bench

    sc = bench.run_synthetic(12, seed=3000)
    s = sc.summary()
    assert s["field_precision"] == 1.0 and s["field_recall"] == 1.0, sc.errors[:5]
    assert s["unit_errors"] == 0 and s["unflagged_inferred"] == 0


@pytest.mark.parametrize("seed", range(200, 230))
def test_parsed_revisions_show_exactly_the_edit(tmp_path, seed):
    """E3 on synthetic data: one labelled edit -> exactly one change, nothing else."""
    from manufac_ai.ingest.pdf import extract
    from manufac_ai.parse.drawing import parse_drawing
    from manufac_ai.synthetic import render_pdf

    a = random_plate(seed)
    b = apply_revision_edit(a, seed + 1)
    reqs = []
    for spec, name in ((a, "a"), (b, "b")):
        render_pdf(spec, tmp_path / f"{name}.pdf")
        reqs.append(parse_drawing(extract((tmp_path / f"{name}.pdf").read_bytes())).requirements)
    changes = [c for c in diff_requirements(*reqs, match_ids=False)
               if c.kind is not ChangeKind.UNCHANGED]
    expected = {"tolerance": "changed", "nominal": "changed", "material": "changed",
                "add_hole": "added", "remove_hole": "removed"}[b.edits[-1]]
    assert [c.kind.value for c in changes] == [expected], (b.edits, changes)
