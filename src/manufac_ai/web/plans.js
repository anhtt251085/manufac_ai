// Geometry, capability registry, manufacturing plans and the FFF lab protocol.
// Same rules as app.js: untrusted text goes through textContent only.

const VI = {
  "Jobs": "Công việc", "Capabilities": "Năng lực máy", "Lab": "Phòng thí nghiệm",
  "Sign out": "Đăng xuất", "Language": "Ngôn ngữ",
  "New job from a 3D model or DXF": "Công việc mới từ mô hình 3D hoặc DXF",
  "Geometry file (STEP, STL, 3MF, DXF)": "Tệp hình học (STEP, STL, 3MF, DXF)",
  "Part number": "Mã chi tiết", "Units": "Đơn vị", "Title (optional)": "Tiêu đề (tùy chọn)",
  "Detect from file": "Đọc từ tệp", "Upload and analyse": "Tải lên và phân tích",
  "STL has no units: choose mm or inch.": "STL không có đơn vị: hãy chọn mm hoặc inch.",
  "Geometry": "Hình học", "Add geometry": "Thêm hình học",
  "Manufacturing plans": "Phương án gia công", "Process": "Công nghệ",
  "Quantity": "Số lượng", "Sheet thickness (mm, laser)": "Độ dày tấm (mm, laser)",
  "Generate plans": "Tạo phương án", "No plans yet.": "Chưa có phương án.",
  "Approve": "Phê duyệt", "Reject": "Từ chối", "Request changes": "Yêu cầu sửa",
  "Export JSON": "Xuất JSON", "Export PDF": "Xuất PDF", "Run sheet CSV": "Phiếu chạy CSV",
  "Stale": "Lỗi thời", "Abstained": "Từ chối đề xuất",
  "Time": "Thời gian", "Cost": "Chi phí", "Checks": "Kiểm tra", "Assumptions": "Giả định",
  "Operations": "Nguyên công", "Details": "Chi tiết", "Reviews": "Duyệt",
  "Reason (recorded in the audit log):": "Lý do (ghi vào nhật ký kiểm toán):",
  "New capability version": "Phiên bản năng lực mới", "Save as draft": "Lưu bản nháp",
  "Approve version": "Duyệt phiên bản", "Retire": "Ngừng dùng", "Calibration": "Hiệu chuẩn",
  "Versions": "Phiên bản", "State": "Trạng thái", "Machine": "Máy",
  "Material": "Vật liệu", "Profile": "Hồ sơ", "Envelope (mm)": "Hành trình (mm)",
  "Parameters": "Thông số", "Approved bounds": "Giới hạn được duyệt", "Source": "Nguồn",
  "No capabilities yet.": "Chưa có năng lực máy nào.",
  "A version must be approved by someone other than its author.":
    "Phiên bản phải được người khác (không phải người tạo) phê duyệt.",
  "FFF lab protocol": "Quy trình thí nghiệm FFF", "Stage": "Giai đoạn",
  "Printers (comma separated)": "Máy in (cách nhau bởi dấu phẩy)",
  "Geometries (comma separated)": "Mẫu hình học (cách nhau bởi dấu phẩy)",
  "Seed": "Hạt ngẫu nhiên", "Factors (name low high, one per line)":
    "Yếu tố (tên thấp cao, mỗi dòng một yếu tố)",
  "Recommended settings (name=value, one per line)": "Thông số đề xuất (tên=giá trị, mỗi dòng)",
  "Recommended capability": "Năng lực đề xuất", "Create run plan": "Tạo kế hoạch chạy",
  "Record a run": "Ghi nhận lần chạy", "Run code": "Mã lần chạy", "Save run": "Lưu lần chạy",
  "Learning permitted (data owner opt-in)": "Cho phép học (chủ dữ liệu đồng ý)",
  "E4 confirmation report": "Báo cáo xác nhận E4", "Lab plans": "Kế hoạch thí nghiệm",
  "Advisory only. Not machine instructions.": "Chỉ mang tính tư vấn. Không phải lệnh máy.",
  "Failure mode": "Dạng lỗi", "Conforming": "Đạt", "runs": "lần chạy",
};

let lang = localStorage.getItem("mfa_lang") || "en";
export const t = (s) => (lang === "vi" && VI[s]) || s;
export const getLang = () => lang;
export function setLang(l) { lang = l; localStorage.setItem("mfa_lang", l); }

let C; // { h, api, act, can, toast, S }
export function init(ctx) { C = ctx; }

const STATE_CLASS = (s) => s;
const PROCESSES = [["fff", "FFF 3D printing"], ["laser2d", "2D laser cutting"], ["cnc3", "3-axis CNC"]];

function reasonPrompt(def = "") {
  const r = prompt(t("Reason (recorded in the audit log):"), def);
  return r === null || !r.trim() ? null : r.trim();
}

async function download(path, fallback) {
  const resp = await C.act(() => C.api(path, { raw: true }));
  if (!resp) return false;
  const blob = await resp.blob();
  const cd = resp.headers.get("Content-Disposition") || "";
  const name = (cd.match(/filename="([^"]+)"/) || [])[1] || fallback;
  const a = C.h("a", { href: URL.createObjectURL(blob), download: name });
  document.body.append(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(a.href), 2000);
  return true;
}

// ---------------------------------------------------------------- geometry
export function newGeometryForm() {
  const { h } = C;
  const form = h("form", {
    class: "panel stack",
    onsubmit: async (e) => {
      e.preventDefault();
      const btn = form.querySelector("button");
      btn.disabled = true;
      const out = await C.act(() => C.api("/api/geometry", { method: "POST", form: new FormData(form) }),
        t("Geometry"));
      btn.disabled = false;
      if (out) location.hash = `#/jobs/${out.job_id}`;
    },
  },
  h("h2", {}, t("New job from a 3D model or DXF")),
  h("div", { class: "row" },
    h("label", {}, t("Geometry file (STEP, STL, 3MF, DXF)"),
      h("input", { type: "file", name: "file", required: true, accept: ".step,.stp,.stl,.3mf,.dxf" })),
    h("label", {}, t("Part number"), h("input", { name: "part_id", required: true, pattern: "[A-Za-z0-9._\\-]+", placeholder: "P-2001" })),
    h("label", {}, t("Units"), geoUnits()),
    h("label", {}, t("Title (optional)"), h("input", { name: "title" }))),
  h("div", {}, h("button", { class: "primary", type: "submit" }, t("Upload and analyse"))),
  h("p", { class: "muted" }, t("STL has no units: choose mm or inch.")));
  return form;
}

function geoUnits() {
  const { h } = C;
  return h("select", { name: "unit" }, h("option", { value: "auto" }, t("Detect from file")),
    h("option", { value: "mm" }, "mm"), h("option", { value: "in" }, "inch"));
}

function geometrySummary(f) {
  const { h } = C;
  const a = f.analysis || {};
  const bits = [];
  if (a.bbox_mm || a.bbox) {
    const b = a.bbox_mm || a.bbox;
    const dims = Array.isArray(b) && b.length === 3 ? b
      : (b.size || (b.max && b.min ? b.max.map((v, i) => v - b.min[i]) : null));
    if (dims) bits.push(`${dims.map((v) => Number(v).toFixed(1)).join(" × ")} mm`);
  }
  if (a.volume_mm3 ?? a.volume) bits.push(`V ${Number(a.volume_mm3 ?? a.volume).toFixed(0)} mm³`);
  if (a.watertight !== undefined) bits.push(a.watertight ? "watertight" : "NOT watertight");
  if (a.parts) bits.push(`${a.parts.length} part contour(s)`);
  if (a.features) bits.push(`${(a.features.list || a.features).length ?? ""} feature(s)`);
  const problems = [...(a.problems || []), ...(a.issues || [])];
  return h("div", { class: "stack" },
    h("div", { class: "row" }, h("span", { class: "badge" }, f.kind.toUpperCase()),
      h("span", { class: "mono" }, f.filename), h("span", { class: "muted mono" }, f.sha256.slice(0, 12)),
      h("span", { class: "muted" }, bits.join(" · "))),
    problems.slice(0, 8).map((p) => h("div", { class: "chip critical" },
      typeof p === "string" ? p : (p.message || p.code || JSON.stringify(p)))));
}

function addGeometryForm(jobId, done) {
  const { h } = C;
  const form = h("form", {
    class: "row",
    onsubmit: async (e) => {
      e.preventDefault();
      const fd = new FormData(form);
      fd.append("job_id", jobId);
      if (await C.act(() => C.api("/api/geometry", { method: "POST", form: fd }), t("Geometry"))) done();
    },
  },
  h("input", { type: "file", name: "file", required: true, accept: ".step,.stp,.stl,.3mf,.dxf" }),
  geoUnits(), h("button", { type: "submit" }, t("Add geometry")));
  return form;
}

// -------------------------------------------------------------- plan panel
export function planPanel(job, rerender) {
  const { h } = C;
  const box = h("div", { class: "panel stack" }, h("h2", {}, t("Manufacturing plans")),
    h("div", { class: "muted" }, "…"));
  (async () => {
    const [files, plans] = await Promise.all([
      C.api(`/api/jobs/${job.id}/files`), C.api(`/api/jobs/${job.id}/plans`)]);
    const kids = [h("h2", {}, t("Manufacturing plans")),
      h("p", { class: "muted" }, t("Advisory only. Not machine instructions."))];
    kids.push(h("h3", {}, t("Geometry")), ...files.map(geometrySummary));
    if (C.can("estimator")) kids.push(addGeometryForm(job.id, rerender), generateForm(job.id, rerender));
    kids.push(plans.length ? planList(plans, rerender) : h("div", { class: "empty" }, t("No plans yet.")));
    box.replaceChildren(...kids);
  })().catch((e) => C.toast(e.message, true));
  return box;
}

function generateForm(jobId, done) {
  const { h } = C;
  const form = h("form", {
    class: "row",
    onsubmit: async (e) => {
      e.preventDefault();
      const fd = new FormData(form);
      const options = {};
      if (fd.get("thickness_mm")) options.thickness_mm = Number(fd.get("thickness_mm"));
      const out = await C.act(() => C.api(`/api/jobs/${jobId}/plans`, {
        method: "POST",
        json: { process: fd.get("process"), quantity: Number(fd.get("quantity")), options },
      }));
      if (out) {
        if (out.abstention) C.toast(`${t("Abstained")}: ${out.abstention.join("; ")}`, true);
        done();
      }
    },
  },
  h("label", {}, t("Process"), h("select", { name: "process" },
    PROCESSES.map(([k, v]) => h("option", { value: k }, v)))),
  h("label", {}, t("Quantity"), h("input", { name: "quantity", type: "number", min: 1, max: 100000, value: 1, required: true })),
  h("label", {}, t("Sheet thickness (mm, laser)"), h("input", { name: "thickness_mm", type: "number", step: "0.1", min: 0 })),
  h("button", { class: "primary", type: "submit" }, t("Generate plans")));
  return form;
}

function rangeText(r) {
  return r ? `${r.low} – ${r.high} ${r.unit}` : "—";
}

function planList(plans, rerender) {
  const { h } = C;
  return h("table", {},
    h("thead", {}, h("tr", {}, ["#", t("Process"), t("State"), t("Time"), t("Cost"), ""].map((c) => h("th", {}, c)))),
    h("tbody", {}, plans.map((p) => h("tr", { class: "clickable", onclick: () => { location.hash = `#/plans/${p.id}`; } },
      h("td", { class: "mono" }, `r${p.plan_revision} ${p.detail.pareto_rank !== undefined ? `· rank ${p.detail.pareto_rank}` : ""}`),
      h("td", {}, p.process),
      h("td", {}, h("span", { class: `badge ${STATE_CLASS(p.state)}` }, p.state),
        p.stale && p.stale.length ? h("span", { class: "chip critical" }, t("Stale")) : null),
      h("td", {}, rangeText(p.plan.predicted_time)),
      h("td", {}, rangeText(p.plan.predicted_cost)),
      h("td", { class: "muted" }, (p.detail.abstention || p.plan.assumptions || []).slice(0, 1).join(""))))));
}

// ------------------------------------------------------------- plan detail
export async function planView(id) {
  const { h } = C;
  const p = await C.act(() => C.api(`/api/plans/${id}`));
  if (!p) return;
  const version = p.version;
  const review = async (decision) => {
    const reason = reasonPrompt(decision === "approve" ? "Checked against the part and the machine" : "");
    if (!reason) return;
    if (await C.act(() => C.api(`/api/plans/${id}/review`, { method: "POST", json: { decision, reason }, ifMatch: version }),
      decision.replace("_", " "))) planView(id);
  };
  const exportable = ["APPROVED_ADVISORY", "EXPORTED"].includes(p.state) && !p.stale.length && C.can("reviewer");
  const checks = p.detail.validation?.checks || {};
  const back = p.process === "fff_doe" ? "#/lab" : `#/jobs/${p.job_id}`;
  const detail = { ...p.detail };
  delete detail.validation;
  const parts = [
    h("div", { class: "panel stack" },
      h("div", { class: "row" },
        h("a", { href: back }, "←"),
        h("h1", {}, `${p.process} · ${p.plan.id}`), h("span", { class: "spacer" }),
        h("span", { class: `badge ${p.state}` }, p.state),
        C.can("reviewer") && p.state === "REVIEW_READY" ? [
          h("button", { class: "primary", onclick: () => review("approve") }, t("Approve")),
          h("button", { onclick: () => review("request_changes") }, t("Request changes")),
          h("button", { class: "danger", onclick: () => review("reject") }, t("Reject"))] : null),
      h("p", { class: "muted" }, t("Advisory only. Not machine instructions.")),
      p.stale.map((s) => h("div", { class: "chip critical" }, `${t("Stale")}: ${s}`)),
      (p.detail.abstention || []).map((s) => h("div", { class: "chip critical" }, `${t("Abstained")}: ${s}`)),
      h("div", { class: "row" },
        h("span", {}, `${t("Time")}: ${rangeText(p.plan.predicted_time)}`),
        h("span", {}, `${t("Cost")}: ${rangeText(p.plan.predicted_cost)}`),
        p.pinned.capability ? h("span", { class: "mono" }, `${p.pinned.capability} v${p.pinned.capability_version}`) : null,
        p.pinned.geometry ? h("span", { class: "mono muted" }, `geo ${p.pinned.geometry.slice(0, 12)}`) : null,
        p.pinned.revision ? h("span", { class: "muted" }, `rev ${p.pinned.revision}`) : null),
      h("div", { class: "row" },
        h("button", { disabled: !exportable, onclick: async () => { if (await download(`/api/plans/${id}/export?fmt=json`, `${id}.json`)) planView(id); } }, t("Export JSON")),
        h("button", { disabled: !exportable, onclick: async () => { if (await download(`/api/plans/${id}/export?fmt=pdf`, `${id}.pdf`)) planView(id); } }, t("Export PDF")),
        p.process === "fff_doe" ? h("button", { disabled: !exportable, onclick: () => download(`/api/plans/${id}/export?fmt=csv`, `${id}_runs.csv`) }, t("Run sheet CSV")) : null,
        p.process === "fff_doe" && p.detail.stage === "D" && C.can("reviewer")
          ? h("button", { onclick: () => e4View(id) }, t("E4 confirmation report")) : null)),
    Object.keys(checks).length ? h("div", { class: "panel" }, h("h2", {}, t("Checks")),
      h("table", {}, h("tbody", {}, Object.entries(checks).map(([k, v]) => h("tr", {},
        h("td", {}, k.replaceAll("_", " ")), h("td", {}, h("span", { class: `badge ${v ? "APPROVED_ADVISORY" : "NEEDS_INPUT"}` }, v ? "pass" : "FAIL")))))),
      (p.detail.validation?.unknowns || []).map((u) => h("div", { class: "chip" }, `unknown: ${u}`))) : null,
    p.plan.operations.length ? h("div", { class: "panel" }, h("h2", {}, t("Operations")),
      h("ol", {}, p.plan.operations.map((o) => h("li", {}, o.name)))) : null,
    p.plan.assumptions.length ? h("div", { class: "panel" }, h("h2", {}, t("Assumptions")),
      h("ul", {}, p.plan.assumptions.map((a) => h("li", {}, a)))) : null,
    p.process === "fff_doe" ? runsTable(p) : null,
    h("div", { class: "panel" }, h("h2", {}, t("Details")),
      h("pre", { class: "scroll mono" }, JSON.stringify(detail.runs ? { ...detail, runs: `${detail.runs.length} ${t("runs")}` } : detail, null, 2))),
    p.reviews.length ? h("div", { class: "panel" }, h("h2", {}, t("Reviews")),
      h("ul", {}, p.reviews.map((r) => h("li", {}, `${r.signed_at} · ${r.reviewer_id} (${r.reviewer_role}) · ${r.decision} — ${r.reason}`)))) : null,
  ];
  document.querySelector("#app").replaceChildren(h("div", { class: "stack" }, ...parts));
}

function runsTable(p) {
  const { h } = C;
  const runs = p.detail.runs || [];
  return h("div", { class: "panel" }, h("h2", {}, `${runs.length} ${t("runs")}`),
    h("div", { class: "scroll" }, h("table", {},
      h("thead", {}, h("tr", {}, ["#", "code", "day", "slot", "printer", "geometry", "settings"].map((c) => h("th", {}, c)))),
      h("tbody", {}, runs.map((r) => h("tr", {},
        h("td", {}, r.run_no), h("td", { class: "mono" }, r.code), h("td", {}, r.day), h("td", {}, r.slot),
        h("td", {}, r.printer), h("td", {}, r.geometry),
        h("td", { class: "mono" }, typeof r.settings === "string" ? r.settings
          : Object.entries(r.settings).map(([k, v]) => `${k}=${v}`).join("; "))))))));
}

async function e4View(id) {
  const { h } = C;
  const rep = await C.act(() => C.api(`/api/plans/${id}/e4`));
  if (!rep) return;
  document.querySelector("#app").replaceChildren(h("div", { class: "panel stack" },
    h("div", { class: "row" }, h("a", { href: `#/plans/${id}` }, "←"), h("h1", {}, t("E4 confirmation report"))),
    h("h2", {}, rep.verdict),
    h("pre", { class: "mono" }, JSON.stringify(rep, null, 2))));
}

// ------------------------------------------------------------ capabilities
const CAP_EXAMPLE = {
  id: "pla-std-02", site_id: "lab", machine_id: "P1", process: "fff", material_grade: "PLA",
  profile_version: "v1", work_envelope_mm: ["250", "210", "200"],
  permitted_bounds: { layer_height_mm: ["0.1", "0.3"], infill_fraction: ["0.1", "0.5"] },
  parameters: {
    layer_height_mm: "0.2", line_width_mm: "0.45", wall_count: "3", infill_fraction: "0.2",
    min_wall_mm: "0.9", overhang_deg: "45", dimensional_tolerance_mm: "0.2",
    volumetric_flow_mm3_s: "8", travel_overhead_factor: "1.3", material_density_g_cm3: "1.24",
    material_price_per_kg: "450000", machine_rate_per_h: "60000", labor_rate_per_h: "120000",
    setup_min: "10", support_density_fraction: "0.15",
  },
  source: "measured on site",
};

export async function capabilitiesView(selected) {
  const { h } = C;
  const caps = await C.act(() => C.api("/api/capabilities")) || [];
  const list = caps.length ? h("table", {},
    h("thead", {}, h("tr", {}, ["id", t("Process"), t("Machine"), t("Material"), "v", t("State")].map((c) => h("th", {}, c)))),
    h("tbody", {}, caps.map((c) => h("tr", { class: "clickable", onclick: () => capabilitiesView(c.id) },
      h("td", { class: "mono" }, c.id), h("td", {}, c.capability.process), h("td", {}, c.capability.machine_id),
      h("td", {}, c.capability.material_grade ?? "unknown"), h("td", {}, c.version),
      h("td", {}, h("span", { class: `badge cap-${c.state}` }, c.state))))))
    : h("div", { class: "empty" }, t("No capabilities yet."));
  const parts = [h("div", { class: "panel" }, h("h1", {}, t("Capabilities")),
    h("p", { class: "muted" }, t("A version must be approved by someone other than its author.")), list)];
  if (selected) parts.push(await capabilityDetail(selected));
  if (C.can("reviewer")) parts.push(capabilityForm(selected ? caps.find((c) => c.id === selected)?.capability : null));
  document.querySelector("#app").replaceChildren(h("div", { class: "stack" }, ...parts));
}

async function capabilityDetail(id) {
  const { h } = C;
  const [cap, cal] = await Promise.all([C.api(`/api/capabilities/${id}`),
    C.api(`/api/capabilities/${id}/calibration`).catch(() => null)]);
  const cur = cap.current;
  const approve = async (v) => {
    const reason = prompt(t("Reason (recorded in the audit log):"), "Checked against the machine") ?? null;
    if (reason === null) return;
    if (await C.act(() => C.api(`/api/capabilities/${id}/versions/${v}/approve`, { method: "POST", json: { reason } }), "approved"))
      capabilitiesView(id);
  };
  const retire = async () => {
    const reason = reasonPrompt();
    if (reason && await C.act(() => C.api(`/api/capabilities/${id}/retire`, { method: "POST", json: { reason } }), "retired"))
      capabilitiesView(id);
  };
  const c = cur.capability;
  return h("div", { class: "panel stack" },
    h("div", { class: "row" }, h("h2", {}, `${id} v${cur.version}`), h("span", { class: "spacer" }),
      h("span", { class: `badge cap-${cur.state}` }, cur.state),
      C.can("reviewer") && cur.state === "draft" ? h("button", { class: "primary", onclick: () => approve(cur.version) }, t("Approve version")) : null,
      C.can("reviewer") && ["draft", "approved"].includes(cur.state) ? h("button", { class: "danger", onclick: retire }, t("Retire")) : null),
    h("table", {}, h("tbody", {},
      [[t("Process"), c.process], [t("Machine"), `${c.site_id} / ${c.machine_id}`], [t("Material"), c.material_grade ?? "unknown"],
        [t("Profile"), c.profile_version ?? "unknown"], [t("Envelope (mm)"), c.work_envelope_mm ? c.work_envelope_mm.join(" × ") : "unknown"],
        [t("Source"), c.source], ["approved", c.approved_by ? `${c.approved_by} · ${c.approved_at}` : "—"],
        ["expires", c.expires_at ?? "—"]].map(([k, v]) => h("tr", {}, h("th", {}, k), h("td", {}, v))))),
    h("h3", {}, t("Parameters")),
    h("div", { class: "row" }, Object.entries(c.parameters).map(([k, v]) => h("span", { class: "chip mono" }, `${k} = ${v}`))),
    h("h3", {}, t("Approved bounds")),
    h("div", { class: "row" }, Object.entries(c.permitted_bounds).map(([k, [lo, hi]]) => h("span", { class: "chip mono" }, `${lo} ≤ ${k} ≤ ${hi}`))),
    h("h3", {}, t("Versions")),
    h("ul", {}, cap.versions.map((v) => h("li", {}, `v${v.version} · ${v.state} · ${v.created_by} · ${v.created_at}`))),
    cal ? [h("h3", {}, t("Calibration")), h("pre", { class: "mono scroll" }, JSON.stringify(cal, null, 2))] : null);
}

function capabilityForm(base) {
  const { h } = C;
  const body = { ...(base || CAP_EXAMPLE) };
  for (const k of ["approved_by", "approved_at", "expires_at"]) delete body[k];
  const ta = h("textarea", { rows: 18, class: "mono", spellcheck: "false" });
  ta.value = JSON.stringify(body, null, 2);
  const form = h("form", {
    class: "panel stack",
    onsubmit: async (e) => {
      e.preventDefault();
      let json;
      try { json = JSON.parse(ta.value); } catch (err) { C.toast(err.message, true); return; }
      const out = await C.act(() => C.api("/api/capabilities", { method: "POST", json }), t("Save as draft"));
      if (out) capabilitiesView(out.id);
    },
  }, h("h2", {}, t("New capability version")), ta,
  h("div", {}, h("button", { class: "primary", type: "submit" }, t("Save as draft"))));
  return form;
}

// --------------------------------------------------------------------- lab
export async function labView() {
  const { h } = C;
  const caps = (await C.act(() => C.api("/api/capabilities?process=fff")) || []).filter((c) => c.state === "approved");
  const labJobs = (await C.act(() => C.api("/api/jobs")) || []).filter((j) => j.part_id === "LAB");
  let plans = [];
  if (labJobs.length) plans = await C.api(`/api/jobs/${labJobs[0].id}/plans`).catch(() => []);
  const parts = [h("div", { class: "panel" }, h("h1", {}, t("FFF lab protocol")),
    h("p", { class: "muted" }, "Stage B: baseline 12 runs · Stage C: 2^4 DOE, 80 runs · Stage D: blind confirmation, 24 runs."),
    plans.length ? h("table", {}, h("tbody", {}, plans.map((p) => h("tr", { class: "clickable", onclick: () => { location.hash = `#/plans/${p.id}`; } },
      h("td", {}, `${t("Stage")} ${p.detail.stage}`), h("td", {}, `${p.detail.total} ${t("runs")}`),
      h("td", {}, h("span", { class: `badge ${p.state}` }, p.state)), h("td", { class: "muted" }, p.created_at)))))
      : null)];
  if (C.can("estimator")) parts.push(doeForm(caps), outcomeForm());
  document.querySelector("#app").replaceChildren(h("div", { class: "stack" }, ...parts));
}

function lines(s) { return String(s || "").split("\n").map((x) => x.trim()).filter(Boolean); }

function doeForm(caps) {
  const { h } = C;
  const capSelect = (name) => h("select", { name }, caps.map((c) => h("option", { value: c.id }, `${c.id} v${c.version}`)));
  const form = h("form", {
    class: "panel stack",
    onsubmit: async (e) => {
      e.preventDefault();
      const fd = new FormData(form);
      const stage = fd.get("stage");
      const body = {
        stage, capability: fd.get("capability"), seed: Number(fd.get("seed")),
        printers: String(fd.get("printers")).split(",").map((s) => s.trim()).filter(Boolean),
        geometries: String(fd.get("geometries")).split(",").map((s) => s.trim()).filter(Boolean),
      };
      if (stage === "C") body.factors = lines(fd.get("factors")).map((l) => { const [name, low, high] = l.split(/\s+/); return { name, low, high }; });
      if (stage === "D") {
        body.recommended = Object.fromEntries(lines(fd.get("recommended")).map((l) => l.split("=").map((s) => s.trim())));
        body.recommended_capability = fd.get("recommended_capability");
      }
      const out = await C.act(() => C.api("/api/doe", { method: "POST", json: body }));
      if (out) location.hash = `#/plans/${out.id}`;
    },
  },
  h("h2", {}, t("Create run plan")),
  h("div", { class: "row" },
    h("label", {}, t("Stage"), h("select", { name: "stage" }, ["B", "C", "D"].map((s) => h("option", { value: s }, s)))),
    h("label", {}, t("Profile"), capSelect("capability")),
    h("label", {}, t("Printers (comma separated)"), h("input", { name: "printers", value: "P1, P2", required: true })),
    h("label", {}, t("Geometries (comma separated)"), h("input", { name: "geometries", value: "cube, bracket", required: true })),
    h("label", {}, t("Seed"), h("input", { name: "seed", type: "number", min: 0, value: 1, required: true }))),
  h("div", { class: "row" },
    h("label", {}, t("Factors (name low high, one per line)"), h("textarea", { name: "factors", rows: 4, class: "mono" },
      "layer_height_mm 0.12 0.28\ninfill_fraction 0.15 0.4\nwall_count 2 4\norientation flat upright")),
    h("label", {}, t("Recommended settings (name=value, one per line)"), h("textarea", { name: "recommended", rows: 4, class: "mono" })),
    h("label", {}, t("Recommended capability"), capSelect("recommended_capability"))),
  h("div", {}, h("button", { class: "primary", type: "submit", disabled: !caps.length }, t("Create run plan"))));
  return form;
}

function outcomeForm() {
  const { h } = C;
  const FAIL = ["none", "warping", "layer_shift", "under_extrusion", "stringing", "bed_adhesion",
    "nozzle_clog", "support_failure", "dimensional", "other"];
  const form = h("form", {
    class: "panel stack",
    onsubmit: async (e) => {
      e.preventDefault();
      const fd = new FormData(form);
      const code = String(fd.get("code")).trim();
      const values = {};
      for (const k of ["time_min", "cost", "mass_g", "predicted_time_min", "predicted_mass_g", "dim_error_mm"]) {
        if (fd.get(k)) values[k] = String(fd.get(k));
      }
      const fm = fd.get("failure_mode");
      const body = {
        kind: "fff_run", plan_id: fd.get("plan_id") || null,
        outcome: {
          plan_id: fd.get("plan_id") || "lab", plan_revision: 1, run_id: code, values,
          observations: { code, conforming: fd.get("conforming") ? "true" : "false",
            profile: String(fd.get("profile") || ""), filament_lot: String(fd.get("filament_lot") || "") },
          failure_mode: fm === "none" ? null : fm,
          learning_permitted: Boolean(fd.get("learning")),
        },
      };
      if (await C.act(() => C.api("/api/outcomes", { method: "POST", json: body }), t("Save run"))) form.reset();
    },
  },
  h("h2", {}, t("Record a run")),
  h("div", { class: "row" },
    h("label", {}, t("Run code"), h("input", { name: "code", required: true, pattern: "[A-Za-z0-9._\\-]+" })),
    h("label", {}, "plan id", h("input", { name: "plan_id" })),
    h("label", {}, t("Profile"), h("input", { name: "profile" })),
    h("label", {}, "time_min", h("input", { name: "time_min", inputmode: "decimal" })),
    h("label", {}, "cost", h("input", { name: "cost", inputmode: "decimal" })),
    h("label", {}, "mass_g", h("input", { name: "mass_g", inputmode: "decimal" })),
    h("label", {}, "predicted_time_min", h("input", { name: "predicted_time_min", inputmode: "decimal" })),
    h("label", {}, "dim_error_mm", h("input", { name: "dim_error_mm", inputmode: "decimal" })),
    h("label", {}, "filament lot", h("input", { name: "filament_lot" })),
    h("label", {}, t("Failure mode"), h("select", { name: "failure_mode" }, FAIL.map((f) => h("option", { value: f }, f))))),
  h("div", { class: "row" },
    h("label", { class: "inline" }, h("input", { type: "checkbox", name: "conforming", value: "1" }), t("Conforming")),
    h("label", { class: "inline" }, h("input", { type: "checkbox", name: "learning", value: "1" }), t("Learning permitted (data owner opt-in)"))),
  h("div", {}, h("button", { class: "primary", type: "submit" }, t("Save run"))));
  return form;
}
