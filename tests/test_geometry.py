"""Geometry intake: sandbox isolation, STEP, STL/3MF and DXF with known answers."""

from __future__ import annotations

import io
import math
import zipfile

import numpy as np
import pytest

from manufac_ai.geometry import analyze, detect_kind
from manufac_ai.geometry.dxf import analyze_dxf_file, plate_dxf
from manufac_ai.geometry.mesh import (
    analyze_mesh_file,
    analyze_triangles,
    box_triangles,
    read_3mf,
    triangles_to_stl,
)
from manufac_ai.geometry.sandbox import GeometryError, run_isolated, try_network
from manufac_ai.geometry.step import step_units

ocp = pytest.importorskip("OCP", reason="OCP (OCCT bindings) not installed")


# ------------------------------------------------------------------ sandbox
def test_worker_has_no_network():
    with pytest.raises(GeometryError, match="network access is disabled"):
        run_isolated(try_network)


def _spin() -> None:
    while True:
        pass


def test_worker_timeout_kills_runaway():
    with pytest.raises(GeometryError, match="timed out"):
        run_isolated(_spin, timeout=1.0)


def _hog() -> int:
    return len(bytearray(8 * 1024**3))


def test_worker_memory_limit():
    with pytest.raises(GeometryError):
        run_isolated(_hog, mem_mb=512, timeout=30)


# --------------------------------------------------------------------- mesh
def test_box_mesh_metrics():
    r = analyze_triangles(box_triangles(20, 10, 5))
    assert r["watertight"] and r["shells"] == 1 and not r["inverted_normals"]
    assert r["volume_mm3"] == pytest.approx(1000.0)
    assert r["surface_area_mm2"] == pytest.approx(700.0)
    assert r["size_mm"] == [20, 10, 5]
    assert r["wall_thickness_mm"]["min"] == pytest.approx(5.0)
    assert r["orientations"][0]["support_volume_est_mm3"] == 0


def test_overhang_ranks_orientations():
    # An L-bracket lying flat has no overhang; standing on its short leg it does.
    a = box_triangles(40, 10, 4)
    b = box_triangles(4, 10, 20, (0, 0, 4))
    r = analyze_triangles(np.concatenate([a, b]))
    best = r["orientations"][0]
    assert best["support_volume_est_mm3"] == 0
    worst = r["orientations"][-1]
    assert worst["support_volume_est_mm3"] > 0


def test_open_and_flipped_meshes_are_reported():
    t = box_triangles(10, 10, 10)
    r = analyze_triangles(t[:-1])
    assert not r["watertight"] and r["boundary_edges"] > 0 and r["volume_mm3"] is None
    flipped = t.copy()
    flipped[0] = flipped[0][[0, 2, 1]]
    assert analyze_triangles(flipped)["inconsistent_orientation_edges"] > 0
    inverted = t[:, [0, 2, 1]]
    assert analyze_triangles(inverted)["inverted_normals"]


def test_stl_requires_unit_and_scales_inches():
    stl = triangles_to_stl(box_triangles(1, 1, 1))
    with pytest.raises(GeometryError, match="no units"):
        analyze_mesh_file(stl, "stl", None)
    r = analyze_mesh_file(stl, "stl", "in")
    assert r["size_mm"] == [25.4, 25.4, 25.4]
    assert r["unit_source"] == "chosen by user"


def test_ascii_stl_and_garbage():
    t = box_triangles(2, 2, 2)
    lines = ["solid t"]
    for tri in t:
        lines += ["facet normal 0 0 0", "outer loop"] + [f"vertex {x} {y} {z}" for x, y, z in tri]
        lines += ["endloop", "endfacet"]
    lines.append("endsolid t")
    r = analyze_mesh_file("\n".join(lines).encode(), "stl", "mm")
    assert r["volume_mm3"] == pytest.approx(8.0)
    with pytest.raises(GeometryError):
        analyze_mesh_file(b"not a mesh at all", "stl", "mm")


def _3mf(tri: np.ndarray, unit: str | None, dtd: bool = False) -> bytes:
    verts, idx = [], []
    for t in tri:
        base = len(verts)
        verts += [tuple(v) for v in t]
        idx.append((base, base + 1, base + 2))
    u = f' unit="{unit}"' if unit else ""
    doc = ('<!DOCTYPE x [<!ENTITY e "x">]>' if dtd else "") + (
        f'<model xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02"{u}>'
        '<resources><object id="1" type="model"><mesh><vertices>'
        + "".join(f'<vertex x="{x}" y="{y}" z="{z}"/>' for x, y, z in verts)
        + "</vertices><triangles>"
        + "".join(f'<triangle v1="{a}" v2="{b}" v3="{c}"/>' for a, b, c in idx)
        + '</triangles></mesh></object></resources><build><item objectid="1" '
          'transform="1 0 0 0 1 0 0 0 1 5 0 0"/></build></model>')
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("3D/3dmodel.model", doc)
    return buf.getvalue()


def test_3mf_units_and_transform():
    tri, unit, src = read_3mf(_3mf(box_triangles(1, 1, 1), "inch"))
    assert unit == "inch" and src == "3mf model"
    assert tri.reshape(-1, 3).min(axis=0)[0] == pytest.approx(5 * 25.4)
    _, unit, src = read_3mf(_3mf(box_triangles(1, 1, 1), None))
    assert (unit, src) == ("millimeter", "3mf default")
    with pytest.raises(GeometryError, match="you chose"):
        analyze_mesh_file(_3mf(box_triangles(1, 1, 1), "inch"), "3mf", "mm")
    with pytest.raises(GeometryError, match="DTD"):
        read_3mf(_3mf(box_triangles(1, 1, 1), None, dtd=True))


# --------------------------------------------------------------------- STEP
def test_step_units_parse():
    assert step_units("#1=( LENGTH_UNIT() NAMED_UNIT(*) SI_UNIT(.MILLI.,.METRE.) );") == \
        ("mm", 1.0)
    assert step_units("#2=CONVERSION_BASED_UNIT('INCH',#3);") == ("inch", 25.4)
    assert step_units("nothing here") == (None, None)


@pytest.fixture(scope="module")
def plate():
    from manufac_ai.geometry.fixtures import plate_step

    return plate_step()


def test_step_plate_known_answers(plate):
    r = analyze(plate, "step")
    assert r["_sandbox"].endswith("python-guard")
    assert r["unit"] == "mm" and r["valid"] and r["solids"] == 1
    expected = 100 * 60 * 10 - math.pi * 5**2 * 10 - math.pi * 3**2 * 5
    assert r["volume_mm3"] == pytest.approx(expected, rel=1e-6)
    assert r["size_mm"] == [100.0, 60.0, 10.0]
    holes = {f["diameter_mm"]: f for f in r["features"] if f["type"] == "hole"}
    assert holes[10.0]["through"] is True
    assert holes[6.0]["through"] is False
    assert holes[6.0]["access_directions"] == [[0.0, 0.0, 1.0]]
    assert r["mesh"]["watertight"]
    assert r["mesh"]["volume_mm3"] == pytest.approx(expected, rel=2e-3)
    # adjacency: the through-hole wall touches top and bottom faces
    hole_face = holes[10.0]["faces"][0]
    nbrs = {b if a == hole_face else a for a, b in r["adjacency"] if hole_face in (a, b)}
    assert len(nbrs) == 2


def test_step_inch_file_is_converted(plate):
    from manufac_ai.geometry.fixtures import plate_step

    r = analyze(plate_step(unit="INCH"), "step")
    assert r["unit"] == "inch" and r["unit_to_mm"] == 25.4
    assert r["size_mm"] == pytest.approx([100.0, 60.0, 10.0])
    with pytest.raises(GeometryError, match="you chose"):
        analyze(plate_step(unit="INCH"), "step", "mm")


def test_step_rejects_non_step():
    with pytest.raises(GeometryError, match="not a STEP"):
        analyze(b"hello", "step")


# ---------------------------------------------------------------------- DXF
def test_dxf_plate_known_answers():
    r = analyze_dxf_file(plate_dxf())
    assert r["unit"] == "mm" and not r["problems"]
    (p,) = r["parts"]
    exp_area = 120 * 80 - 2 * math.pi * 25 - (30 * 8 + math.pi * 16)
    exp_cut = 400 + 2 * math.pi * 10 + (60 + 2 * math.pi * 4)
    assert p["net_area_mm2"] == pytest.approx(exp_area, rel=1e-4)
    assert p["cut_length_mm"] == pytest.approx(exp_cut, rel=1e-4)
    assert p["pierces"] == 4 and len(p["holes"]) == 3


def test_dxf_problems_reported():
    r = analyze_dxf_file(plate_dxf(extras=True))
    assert len(r["open_contours"]) == 1 and len(r["duplicates"]) == 1
    assert r["open_contours"][0]["gap_mm"] == pytest.approx(math.hypot(20, 20), abs=1e-4)
    assert len(r["problems"]) == 2


def test_dxf_units():
    with pytest.raises(GeometryError, match="does not state its units"):
        analyze_dxf_file(plate_dxf(unit_code=0))
    r = analyze_dxf_file(plate_dxf(unit_code=0), "in")
    assert r["parts"][0]["size_mm"] == pytest.approx([120 * 25.4, 80 * 25.4])
    with pytest.raises(GeometryError, match="you chose"):
        analyze_dxf_file(plate_dxf(unit_code=4), "in")


def test_detect_kind():
    assert detect_kind(b"ISO-10303-21;\nHEADER;") == "step"
    assert detect_kind(triangles_to_stl(box_triangles(1, 1, 1))) == "stl"
    assert detect_kind(plate_dxf(), "a.dxf") == "dxf"
    with pytest.raises(GeometryError):
        detect_kind(b"%PDF-1.4", "x.pdf")
