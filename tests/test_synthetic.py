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
    pdfplumber = pytest.importorskip("pdfplumber")
    pytest.importorskip("reportlab")
    files = generate(tmp_path, 2, seed=11)
    for lab_path in files:
        lab = json.loads(lab_path.read_text())
        pdf_path = lab_path.with_name(lab_path.name.replace(".labels.json", ".pdf"))
        with pdfplumber.open(pdf_path) as pdf:
            words = pdf.pages[0].extract_words(keep_blank_chars=True, x_tolerance=1.5)
        for r in lab["requirements"]:
            x0, top, x1, bottom = r["source"]["bbox"]
            hit = [w for w in words if abs(w["x0"] - x0) < 1 and abs(w["top"] - top) < 1]
            assert hit and hit[0]["text"] == r["original_text"]
            assert abs(hit[0]["x1"] - x1) < 1 and abs(hit[0]["bottom"] - bottom) < 1
