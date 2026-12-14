"""Geometry intake: STEP (B-Rep), STL/3MF (mesh) and DXF (2D contours).

All parsing of untrusted geometry runs in :func:`sandbox.run_isolated`: a separate
process with no network, CPU and memory limits and a wall-clock timeout.
"""

from __future__ import annotations

from typing import Any

from manufac_ai.geometry.sandbox import GeometryError, run_isolated

KINDS = ("step", "stl", "3mf", "dxf")


def detect_kind(data: bytes, filename: str = "") -> str:
    name = filename.lower()
    head = data[:512].lstrip()
    if head.startswith(b"ISO-10303-21"):
        return "step"
    if data.startswith(b"PK") and name.endswith(".3mf"):
        return "3mf"
    if name.endswith(".stl") or head.lower().startswith(b"solid") or (
            len(data) >= 84 and 84 + 50 * int.from_bytes(data[80:84], "little") == len(data)):
        return "stl"
    if name.endswith(".dxf") or head.startswith(b"0\r\nSECTION") or head.startswith(
            b"0\nSECTION") or head.startswith(b"AutoCAD Binary DXF"):
        return "dxf"
    raise GeometryError("unsupported geometry file (expected STEP, STL, 3MF or DXF)")


def analyze(data: bytes, kind: str, unit: str | None = None, *,
            timeout: float = 120.0) -> dict[str, Any]:
    """Analyse one file in the sandbox. ``unit`` is the user's explicit choice
    ('mm' or 'in'); it is required when the file does not state its units."""
    if kind not in KINDS:
        raise GeometryError(f"unsupported kind {kind!r}")
    if unit not in (None, "mm", "in"):
        raise GeometryError("unit must be mm or in")
    if kind == "step":
        from manufac_ai.geometry.step import analyze_step_file
        return run_isolated(analyze_step_file, data, unit, timeout=timeout)
    if kind == "dxf":
        from manufac_ai.geometry.dxf import analyze_dxf_file
        return run_isolated(analyze_dxf_file, data, unit, timeout=timeout)
    from manufac_ai.geometry.mesh import analyze_mesh_file
    return run_isolated(analyze_mesh_file, data, kind, unit, timeout=timeout)
