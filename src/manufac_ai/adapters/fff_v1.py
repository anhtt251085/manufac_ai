"""``fff.v1`` — FFF (filament 3D printing) advisor, P0 research module (spec §06).

Chooses among *vendor-approved profiles* only (each profile is an approved
``Capability`` with ``process="fff"``) and candidate build orientations, estimates
time, mass and cost as ranges, and ranks candidates on a Pareto front. The operator
transfers the chosen settings to their own slicer and approves the print there.

Out of scope by design: custom slicing, firmware, autonomous parameter changes,
strength or safety claims, safety-critical parts.
"""

from __future__ import annotations

import math
from typing import Any

from manufac_ai.adapters.base import Abstention, AdapterManifest, Flag, ValidationReport
from manufac_ai.adapters.planning_base import (
    Candidate,
    PlanContext,
    PlanningAdapter,
    cost_places,
    currency,
    p,
    rng,
    usable_capabilities,
)
from manufac_ai.fff.surrogate import NotCalibrated, pareto_ranks
from manufac_ai.mir.models import (
    SIMPLE_DIMENSION_TYPES,
    CandidatePlan,
    Capability,
    Operation,
    RequirementType,
)
from manufac_ai.units import Unit, convert

UNCALIBRATED_SPREAD = 0.35  # ± fraction on physics estimates without site data


class FFFAdapter(PlanningAdapter):
    process = "fff"
    manifest = AdapterManifest(
        key="fff.v1", units=(Unit.MM, Unit.INCH),
        materials=("PLA", "PETG"),
        operations=("profile_selection", "orientation", "estimate"),
        evidence_requirements=("watertight mesh (STL/3MF or tessellated STEP)",
                               "approved vendor profile with bounds and rates"),
        notes=("No slicing, G-code or machine control.", "No strength or safety claims.",
               "Estimates are uncalibrated until this site's runs are recorded."))
    required_parameters = (
        "layer_height_mm", "line_width_mm", "wall_count", "infill_fraction", "min_wall_mm",
        "overhang_deg", "dimensional_tolerance_mm", "volumetric_flow_mm3_s",
        "travel_overhead_factor", "material_density_g_cm3", "material_price_per_kg",
        "machine_rate_per_h", "labor_rate_per_h", "setup_min", "support_density_fraction")

    # ---------------------------------------------------------------- helpers
    @staticmethod
    def _mesh(ctx: PlanContext) -> dict[str, Any] | None:
        g = ctx.geometry or {}
        return g.get("mesh") if g.get("kind") == "step" else (g if "triangles" in g else None)

    @staticmethod
    def _fits(cap: Capability, mesh: dict[str, Any], up: str) -> bool:
        if cap.work_envelope_mm is None:
            return False
        sx, sy, sz = mesh["size_mm"]
        dims = {"Z": (sx, sy, sz), "X": (sy, sz, sx), "Y": (sx, sz, sy)}[up[1]]
        env = [float(v) for v in cap.work_envelope_mm]
        return (dims[0] <= env[0] and dims[1] <= env[1] or
                dims[1] <= env[0] and dims[0] <= env[1]) and dims[2] <= env[2]

    def _caps(self, ctx: PlanContext) -> tuple[list[Capability], dict[str, str]]:
        caps, why = usable_capabilities(ctx, self.process, self.required_parameters)
        mats = [r.original_text.split(":", 1)[-1].strip().upper() for r in ctx.requirements
                if r.type is RequirementType.MATERIAL]
        out = []
        for c in caps:
            grade = (c.material_grade or "").upper()
            if mats and not any(grade and (grade in m or m in grade) for m in mats):
                why[c.id] = f"material {c.material_grade} does not match drawing ({mats[0]})"
                continue
            out.append(c)
        return out, why

    # ---------------------------------------------------------------- contract
    def supports(self, ctx: PlanContext) -> Abstention | dict[str, Any]:
        reasons = []
        if ctx.options.get("safety_critical"):
            reasons.append("safety-critical parts are out of scope for fff.v1")
        mesh = self._mesh(ctx)
        if mesh is None:
            reasons.append("no mesh geometry (upload STL, 3MF or STEP)")
        elif not mesh["watertight"]:
            reasons.append("mesh is not watertight; repair it in CAD before planning")
        caps, why = self._caps(ctx)
        if not caps:
            reasons.append("no approved FFF profile is usable: "
                           + ("; ".join(f"{k}: {v}" for k, v in why.items()) or "none registered"))
        if reasons:
            return Abstention(tuple(reasons))
        return {"capabilities": [c.id for c in caps], "excluded": why}

    def analyze(self, ctx: PlanContext) -> list[Flag]:
        mesh = self._mesh(ctx)
        flags: list[Flag] = []
        if mesh is None:
            return [Flag("no_geometry", "no mesh geometry", critical=True)]
        if not mesh["watertight"]:
            flags.append(Flag("not_watertight", f"{mesh['boundary_edges']} open edges, "
                              f"{mesh['non_manifold_edges']} non-manifold", critical=True))
        if mesh.get("shells", 1) > 1:
            flags.append(Flag("multiple_shells", f"{mesh['shells']} separate bodies"))
        caps, _ = self._caps(ctx)
        wall = mesh.get("wall_thickness_mm")
        for c in caps:
            if wall and wall["min"] < p(c, "min_wall_mm"):
                flags.append(Flag("thin_wall", f"sampled wall {wall['min']} mm is below "
                                  f"{c.id} minimum {p(c, 'min_wall_mm')} mm", critical=True))
            tol = p(c, "dimensional_tolerance_mm")
            for r in ctx.requirements:
                if r.type in SIMPLE_DIMENSION_TYPES and r.is_fully_toleranced and \
                        r.type is not RequirementType.ANGLE:
                    half = float(convert(r.upper - r.lower, r.unit, Unit.MM)) / 2
                    if half < tol:
                        flags.append(Flag("tolerance_not_achievable",
                                          f"{r.original_text!r} (±{half:g} mm) is tighter than "
                                          f"{c.id} demonstrated ±{tol:g} mm", r.id,
                                          critical=True))
        if wall is None and mesh["watertight"]:
            flags.append(Flag("wall_not_measured", "wall thickness not sampled (large mesh)"))
        return flags

    def _estimate(self, c: Capability, mesh: dict[str, Any], o: dict[str, Any],
                  cal: dict[str, Any]) -> dict[str, Any]:
        vol = mesh["volume_mm3"] or 0.0
        shell = min(vol, mesh["surface_area_mm2"] * p(c, "wall_count") * p(c, "line_width_mm"))
        infill = max(0.0, vol - shell) * p(c, "infill_fraction")
        support = o["support_volume_est_mm3"] * p(c, "support_density_fraction")
        extruded = shell + infill + support
        mass_g = extruded * p(c, "material_density_g_cm3") / 1000.0
        layers = math.ceil(o["height_mm"] / p(c, "layer_height_mm"))
        layer_s = float(c.parameters.get("layer_change_s", 0))
        time_min = (extruded / p(c, "volumetric_flow_mm3_s") * p(c, "travel_overhead_factor")
                    + layers * layer_s) / 60.0
        assumptions = ["physics estimate from volume, area and approved flow rate; "
                       "the slicer's own estimate is authoritative"]
        calibrated = False
        t_lo, t_hi = time_min * (1 - UNCALIBRATED_SPREAD), time_min * (1 + UNCALIBRATED_SPREAD)
        m_lo, m_hi = mass_g * (1 - UNCALIBRATED_SPREAD), mass_g * (1 + UNCALIBRATED_SPREAD)
        if (bt := cal.get("time_bias")) is not None and (bm := cal.get("mass_bias")) is not None:
            try:
                t_lo, time_min, t_hi = bt.predict(time_min)
                m_lo, mass_g, m_hi = bm.predict(mass_g)
                calibrated = True
                assumptions.append(f"corrected with {bt.n} measured runs on this profile "
                                   "(90% conformal interval)")
            except NotCalibrated as exc:
                assumptions.append(f"not calibrated: {exc}")
        else:
            assumptions.append(f"uncalibrated: ±{UNCALIBRATED_SPREAD:.0%} until at least 9 "
                               "measured runs are recorded for this profile")
        if layer_s == 0:
            assumptions.append("layer change time not in profile; not included")
        rate_h = p(c, "machine_rate_per_h")
        labor = p(c, "labor_rate_per_h") * p(c, "setup_min") / 60.0
        price_g = p(c, "material_price_per_kg") / 1000.0

        def cost(t: float, m: float) -> float:
            return m * price_g + t / 60.0 * rate_h + labor

        dev = None
        if (rs := cal.get("deviation_model")) is not None:
            try:
                lo, mid, hi = rs.predict({"layer_height_mm": p(c, "layer_height_mm"),
                                          "infill_fraction": p(c, "infill_fraction"),
                                          "orientation": o["up"]})
                dev = {"low": round(lo, 4), "mid": round(mid, 4), "high": round(hi, 4),
                       "unit": "mm", "n": rs.n}
            except NotCalibrated as exc:
                dev = {"abstain": str(exc)}
        return {"extruded_mm3": round(extruded, 1), "support_mm3": round(support, 1),
                "mass_g": [round(m_lo, 2), round(mass_g, 2), round(m_hi, 2)],
                "time_min": [round(t_lo, 1), round(time_min, 1), round(t_hi, 1)],
                "cost": [round(cost(t_lo, m_lo), 2), round(cost(time_min, mass_g), 2),
                         round(cost(t_hi, m_hi), 2)],
                "layers": layers, "calibrated": calibrated, "deviation": dev,
                "assumptions": assumptions}

    def propose(self, ctx: PlanContext) -> list[Candidate] | Abstention:
        s = self.supports(ctx)
        if isinstance(s, Abstention):
            return s
        mesh = self._mesh(ctx)
        assert mesh is not None
        caps, _ = self._caps(ctx)
        flags = self.analyze(ctx)
        blocked = tuple(sorted({f.requirement_id for f in flags
                                if f.critical and f.requirement_id}))
        raw: list[tuple[Capability, dict[str, Any], dict[str, Any]]] = []
        for c in caps:
            fits = [o for o in mesh["orientations"] if self._fits(c, mesh, o["up"])]
            seen: set[tuple[float, ...]] = set()
            for o in fits:
                sig = (o["height_mm"], o["support_volume_est_mm3"], o["bed_contact_mm2"])
                if sig in seen:  # symmetric orientations give the same plan
                    continue
                seen.add(sig)
                raw.append((c, o, self._estimate(c, mesh, o, ctx.calibration.get(c.id, {}))))
                if len(seen) >= int(ctx.options.get("orientations", 3)):
                    break
        if not raw:
            return Abstention(("the part does not fit any approved printer envelope",))
        ranks = pareto_ranks([(e["time_min"][1], e["cost"][1], o["support_volume_est_mm3"])
                              for _, o, e in raw])
        out = []
        for n, ((c, o, e), rank) in enumerate(sorted(zip(raw, ranks, strict=True),
                                                     key=lambda t: (t[1], t[0][2]["cost"][1])),
                                              start=1):
            q = ctx.quantity
            plan = CandidatePlan(
                id=f"{ctx.job_id}.fff.{n}", job_id=ctx.job_id, process="fff", plan_revision=1,
                operations=(
                    Operation(id="orient", name=f"orient part with {o['up']} up"),
                    Operation(id="profile", name=f"use approved profile {c.id} "
                                                 f"({c.profile_version})",
                              resource_ids=(c.machine_id,), depends_on=("orient",)),
                    Operation(id="slice", name="slice in the approved slicer and check its "
                                               "estimate (operator)", depends_on=("profile",)),
                    Operation(id="print", name=f"print ×{q} under operator supervision",
                              resource_ids=(c.machine_id,), depends_on=("slice",)),
                    Operation(id="post", name="remove supports, measure fixed points",
                              depends_on=("print",))),
                predicted_time=rng(e["time_min"][0] * q, e["time_min"][2] * q, "min", 1),
                predicted_cost=rng(e["cost"][0] * q, e["cost"][2] * q, currency(ctx),
                                   cost_places(ctx)),
                objective="Pareto: time, cost, support volume",
                assumptions=tuple(e["assumptions"]) + (
                    f"quantity {q} printed one at a time (no plate packing)",),
                blocked_requirements=blocked,
                evidence_refs=tuple(x for x in (ctx.geometry_sha,) if x))
            out.append(Candidate(plan, {
                "profile": c.id, "machine": c.machine_id, "material": c.material_grade,
                "orientation": o, "estimate": e, "pareto_rank": rank,
                "settings_to_transfer": {k: str(v) for k, v in c.parameters.items()
                                         if k in ("layer_height_mm", "line_width_mm",
                                                  "wall_count", "infill_fraction")},
                "flags": [f.__dict__ for f in flags]}, c.id, 0))
        return out

    def validate(self, ctx: PlanContext, cand: Candidate) -> ValidationReport:
        mesh = self._mesh(ctx)
        cap = next((c for c in ctx.capabilities if c.id == cand.capability_id), None)
        unknowns = []
        if cap is None or not cap.is_valid_at(ctx.now):
            unknowns.append("profile is no longer approved")
        flags = self.analyze(ctx)
        checks = {
            "geometry_watertight": bool(mesh and mesh["watertight"]),
            "fits_envelope": bool(cap and mesh and self._fits(
                cap, mesh, cand.detail["orientation"]["up"])),
            "walls_at_or_above_minimum": not any(
                f.code == "thin_wall" and cand.capability_id in f.message for f in flags),
            "tolerances_achievable": not any(
                f.code == "tolerance_not_achievable" and cand.capability_id in f.message
                for f in flags),
            "settings_within_approved_bounds": all(
                cap is not None and (k not in cap.permitted_bounds or
                                     cap.permitted_bounds[k][0] <= cap.parameters[k] <=
                                     cap.permitted_bounds[k][1])
                for k in cand.detail["settings_to_transfer"]),
        }
        return ValidationReport(checks, tuple(unknowns))
