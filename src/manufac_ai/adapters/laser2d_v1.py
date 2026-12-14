"""``laser2d.v1`` — laser/sheet quoting from DXF (spec §09 Laser2D, P1).

Quote-ready geometry and material estimates from closed contours: net area, cut
length, pierces, a rectangular nesting baseline (bounding boxes with kerf and part
spacing from the approved shop profile), sheets and material mass. Cut time uses
the profile's approved speed and pierce time and stays *uncalibrated* until partner
data exists (spec: "actual cut time and nesting quality require partner data").
No machine program is generated.
"""

from __future__ import annotations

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
from manufac_ai.mir.models import CandidatePlan, Capability, Operation
from manufac_ai.units import Unit

UNCALIBRATED_SPREAD = 0.30


def shelf_nest(parts: list[tuple[str, float, float]], sheet_w: float, sheet_h: float,
               spacing: float, margin: float) -> dict[str, Any]:
    """First-fit decreasing-height shelf packing of rectangles (w, h), rotation 0/90.

    A baseline only: real nesting software packs true shapes and does better.
    """
    W, H = sheet_w - 2 * margin, sheet_h - 2 * margin
    items = []
    for pid, w, h in parts:
        w2, h2 = w + spacing, h + spacing
        fits = [(a, b) for a, b in ((w2, h2), (h2, w2)) if a <= W + spacing and b <= H + spacing]
        if not fits:
            return {"error": f"part {pid} ({w:g} x {h:g} mm) does not fit the usable sheet "
                             f"({W:g} x {H:g} mm)"}
        a, b = min(fits, key=lambda t: t[1])  # lay it flat: lowest shelf height
        items.append((pid, a, b, (a, b) != (w2, h2)))
    items.sort(key=lambda t: -t[2])
    sheets: list[list[dict[str, Any]]] = []  # shelves per sheet: {y, h, x}
    placements = []
    for pid, a, b, rot in items:
        placed = False
        for si, shelves in enumerate(sheets):
            for sh in shelves:
                if b <= sh["h"] and sh["x"] + a <= W + spacing:
                    placements.append({"part": pid, "sheet": si + 1, "x": round(sh["x"] + margin,
                                       3), "y": round(sh["y"] + margin, 3), "rotated": rot})
                    sh["x"] += a
                    placed = True
                    break
            if placed:
                break
            top = sum(sh["h"] for sh in shelves)
            if top + b <= H + spacing:
                shelves.append({"y": top, "h": b, "x": a})
                placements.append({"part": pid, "sheet": si + 1, "x": margin,
                                   "y": round(top + margin, 3), "rotated": rot})
                placed = True
                break
        if not placed:
            sheets.append([{"y": 0.0, "h": b, "x": a}])
            placements.append({"part": pid, "sheet": len(sheets), "x": margin, "y": margin,
                               "rotated": rot})
    return {"sheets": len(sheets), "placements": placements}


class Laser2DAdapter(PlanningAdapter):
    process = "laser2d"
    manifest = AdapterManifest(
        key="laser2d.v1", units=(Unit.MM, Unit.INCH),
        operations=("contour_check", "nesting_baseline", "quote_estimate"),
        evidence_requirements=("DXF with closed contours and stated units",
                               "approved shop profile: thickness, kerf, spacing, speeds, rates"),
        notes=("No machine program is generated.",
               "Cut time and nesting quality need partner data to be calibrated."))
    required_parameters = (
        "thickness_mm", "kerf_mm", "part_spacing_mm", "edge_margin_mm", "sheet_w_mm",
        "sheet_h_mm", "material_density_g_cm3", "material_price_per_kg",
        "cut_speed_mm_min", "pierce_time_s", "machine_rate_per_h", "setup_min",
        "labor_rate_per_h")

    def _caps(self, ctx: PlanContext) -> tuple[list[Capability], dict[str, str]]:
        caps, why = usable_capabilities(ctx, self.process, self.required_parameters)
        t = ctx.options.get("thickness_mm")
        mat = (ctx.options.get("material") or "").upper()
        out = []
        for c in caps:
            if t is not None and abs(p(c, "thickness_mm") - float(t)) > 1e-6:
                why[c.id] = f"profile thickness {p(c, 'thickness_mm')} mm ≠ requested {t} mm"
            elif mat and mat not in (c.material_grade or "").upper():
                why[c.id] = f"profile material {c.material_grade} ≠ requested {mat}"
            else:
                out.append(c)
        return out, why

    def supports(self, ctx: PlanContext) -> Abstention | dict[str, Any]:
        g = ctx.geometry or {}
        reasons = []
        if g.get("kind") != "dxf":
            reasons.append("laser2d.v1 needs a DXF")
        elif not g["parts"]:
            reasons.append("no closed contours in the DXF")
        if ctx.options.get("thickness_mm") is None:
            reasons.append("state the sheet thickness (thickness_mm); it is never assumed")
        caps, why = self._caps(ctx)
        if not caps:
            reasons.append("no approved laser profile is usable: "
                           + ("; ".join(f"{k}: {v}" for k, v in why.items()) or "none registered"))
        if reasons:
            return Abstention(tuple(reasons))
        return {"capabilities": [c.id for c in caps], "excluded": why}

    def analyze(self, ctx: PlanContext) -> list[Flag]:
        g = ctx.geometry or {}
        if g.get("kind") != "dxf":
            return [Flag("no_geometry", "no DXF geometry", critical=True)]
        flags = [Flag("open_contour", f"open contour {o['handles']} (gap {o['gap_mm']} mm)",
                      critical=True) for o in g["open_contours"]]
        flags += [Flag("duplicate", f"segment {d['handle']} duplicates {d['duplicate_of']}",
                       critical=True) for d in g["duplicates"]]
        for part in g["parts"]:
            if part["self_intersecting"]:
                flags.append(Flag("self_intersection", f"{part['id']} contour crosses itself",
                                  critical=True))
            t = ctx.options.get("thickness_mm")
            if t is not None:
                for h in part["holes"]:
                    w = min(h["bbox_mm"][2] - h["bbox_mm"][0], h["bbox_mm"][3] - h["bbox_mm"][1])
                    if w < float(t):
                        flags.append(Flag("small_hole", f"{part['id']}: hole {w:.2f} mm is "
                                          f"narrower than the sheet thickness {t} mm; check "
                                          "with the shop"))
        return flags

    def propose(self, ctx: PlanContext) -> list[Candidate] | Abstention:
        s = self.supports(ctx)
        if isinstance(s, Abstention):
            return s
        g = ctx.geometry
        assert g is not None
        flags = self.analyze(ctx)
        if any(f.critical for f in flags):
            return Abstention(tuple(f.message for f in flags if f.critical))
        caps, _ = self._caps(ctx)
        q = ctx.quantity
        out = []
        for n, c in enumerate(caps, start=1):
            kerf, spacing = p(c, "kerf_mm"), p(c, "part_spacing_mm")
            rects = [(f"{part['id']}#{k}", part["size_mm"][0] + kerf, part["size_mm"][1] + kerf)
                     for part in g["parts"] for k in range(1, q + 1)]
            nest = shelf_nest(rects, p(c, "sheet_w_mm"), p(c, "sheet_h_mm"), spacing,
                              p(c, "edge_margin_mm"))
            if "error" in nest:
                continue
            cut = sum(pt["cut_length_mm"] for pt in g["parts"]) * q
            pierces = sum(pt["pierces"] for pt in g["parts"]) * q
            net_area = sum(pt["net_area_mm2"] for pt in g["parts"]) * q
            sheet_area = p(c, "sheet_w_mm") * p(c, "sheet_h_mm")
            used = nest["sheets"] * sheet_area
            thick = p(c, "thickness_mm")
            mass_parts = net_area * thick * p(c, "material_density_g_cm3") / 1e6  # kg
            mass_sheets = used * thick * p(c, "material_density_g_cm3") / 1e6
            t_min = cut / p(c, "cut_speed_mm_min") + pierces * p(c, "pierce_time_s") / 60
            rate = p(c, "machine_rate_per_h")
            labor = p(c, "labor_rate_per_h") * p(c, "setup_min") / 60
            mat_cost = mass_sheets * p(c, "material_price_per_kg")

            def cost(t: float, mat_cost: float = mat_cost, rate: float = rate,
                     labor: float = labor) -> float:
                return mat_cost + t / 60 * rate + labor

            lo, hi = t_min * (1 - UNCALIBRATED_SPREAD), t_min * (1 + UNCALIBRATED_SPREAD)
            plan = CandidatePlan(
                id=f"{ctx.job_id}.laser2d.{n}", job_id=ctx.job_id, process="laser2d",
                plan_revision=1,
                operations=(
                    Operation(id="nest", name=f"nest {q}× on {nest['sheets']} sheet(s) in the "
                                              "shop's nesting software"),
                    Operation(id="cut", name=f"cut {cut / 1000:.2f} m, {pierces} pierces with "
                                             f"profile {c.id}", resource_ids=(c.machine_id,),
                              depends_on=("nest",)),
                    Operation(id="deburr", name="deburr and inspect", depends_on=("cut",))),
                predicted_time=rng(lo, hi, "min", 1),
                predicted_cost=rng(cost(lo), cost(hi), currency(ctx), cost_places(ctx)),
                objective="material and cut time for a quote",
                assumptions=(
                    f"cut time from approved speed {p(c, 'cut_speed_mm_min'):g} mm/min and "
                    f"pierce {p(c, 'pierce_time_s'):g} s; uncalibrated ±{UNCALIBRATED_SPREAD:.0%}"
                    " until partner data exists",
                    "rectangular nesting baseline; the shop's nesting software will do better",
                    "material cost charges whole sheets"),
                evidence_refs=tuple(x for x in (ctx.geometry_sha,) if x))
            out.append(Candidate(plan, {
                "profile": c.id, "machine": c.machine_id, "material": c.material_grade,
                "thickness_mm": thick, "quantity": q, "cut_length_mm": round(cut, 2),
                "pierces": pierces, "net_area_mm2": round(net_area, 2),
                "sheets": nest["sheets"], "utilization": round(net_area / used, 4),
                "part_mass_kg": round(mass_parts, 4), "sheet_mass_kg": round(mass_sheets, 4),
                "material_cost": round(mat_cost, cost_places(ctx)),
                "nest": nest["placements"][:500], "flags": [f.__dict__ for f in flags]},
                c.id, 0))
        if not out:
            return Abstention(("no approved sheet size fits the parts",))
        out.sort(key=lambda cd: cd.plan.predicted_cost.high if cd.plan.predicted_cost else 0)
        return out

    def validate(self, ctx: PlanContext, cand: Candidate) -> ValidationReport:
        cap = next((c for c in ctx.capabilities if c.id == cand.capability_id), None)
        flags = self.analyze(ctx)
        return ValidationReport(
            {"closed_contours_only": not any(f.code == "open_contour" for f in flags),
             "no_duplicates": not any(f.code == "duplicate" for f in flags),
             "no_self_intersections": not any(f.code == "self_intersection" for f in flags),
             "nests_on_approved_sheet": cand.detail.get("sheets", 0) > 0},
            () if cap is not None and cap.is_valid_at(ctx.now) else ("profile not approved",))
