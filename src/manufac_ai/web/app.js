// TLA Core + Inspect web UI. No build step, no dependencies.
// All drawing text is untrusted: the DOM is built with textContent only, never innerHTML.
import * as P from "./plans.js";

const RANK = { viewer: 0, estimator: 1, reviewer: 2, admin: 3 };
const TYPES = ["linear", "diameter", "radius", "angle", "gdt", "note", "material", "finish"];
const S = {
  token: sessionStorage.getItem("mfa_token"), me: null,
  job: null, version: null, rev: null, rows: [], changes: [], tab: "reqs",
  selected: null, editing: null, page: 1, zoom: 1, showUnparsed: false,
  draw: null, draft: null, images: {},
};

// ------------------------------------------------------------------ helpers
function h(tag, props = {}, ...kids) {
  const ns = ["svg", "rect", "circle", "text", "g", "title"].includes(tag)
    ? "http://www.w3.org/2000/svg" : null;
  const el = ns ? document.createElementNS(ns, tag) : document.createElement(tag);
  for (const [k, v] of Object.entries(props || {})) {
    if (v === undefined || v === null || v === false) continue;
    if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (k === "class") el.setAttribute("class", v);
    else if (k === "value") el.value = v;
    else el.setAttribute(k, v === true ? "" : v);
  }
  for (const kid of kids.flat()) {
    if (kid === null || kid === undefined || kid === false) continue;
    el.append(kid instanceof Node ? kid : document.createTextNode(String(kid)));
  }
  return el;
}
const $ = (sel) => document.querySelector(sel);
const can = (role) => S.me && RANK[S.me.role] >= RANK[role];

function toast(msg, error = false) {
  const t = h("div", { class: "toast" + (error ? " error" : "") }, msg);
  $("#toasts").append(t);
  setTimeout(() => t.remove(), error ? 7000 : 3500);
}

async function api(path, { method = "GET", json, form, ifMatch, raw } = {}) {
  const headers = { Authorization: `Bearer ${S.token}` };
  if (ifMatch !== undefined) headers["If-Match"] = String(ifMatch);
  let body;
  if (json !== undefined) { headers["Content-Type"] = "application/json"; body = JSON.stringify(json); }
  if (form) body = form;
  const resp = await fetch(path, { method, headers, body });
  const tag = resp.headers.get("ETag");
  if (tag) S.version = Number(tag.replaceAll('"', ""));
  if (resp.status === 401) { logout(); throw new Error("Please sign in again."); }
  if (!resp.ok) {
    let detail = resp.statusText;
    try {
      const j = await resp.json();
      detail = typeof j.detail === "string" ? j.detail
        : (j.detail || []).map((d) => `${(d.loc || []).slice(1).join(".")}: ${d.msg}`).join("; ");
    } catch { /* not JSON */ }
    const err = new Error(detail || `HTTP ${resp.status}`);
    err.status = resp.status;
    throw err;
  }
  if (raw) return resp;
  return resp.status === 204 ? null : resp.json();
}

async function act(fn, okMsg) {
  try {
    const out = await fn();
    if (okMsg) toast(okMsg);
    return out;
  } catch (e) {
    toast(e.message, true);
    if (e.status === 412 && S.job) await loadJob(S.job.id);
    return undefined;
  }
}

// Checks already visible through the state badge or a flag are not repeated as chips.
const QUIET_CHECKS = new Set(["needs_review", "inferred_value", "low_confidence"]);

function flagLabel(f) {
  const [key, arg] = f.split(":");
  if (key === "general_tolerance") return `limits from ${arg.replace("general ", "")}`;
  if (key === "confirmation_carried_from") return `confirmed in rev ${arg}`;
  return f.replaceAll("_", " ");
}

function fmtLimits(q) {
  if (q.lower === null && q.upper === null) return "—";
  return `${q.lower ?? "?"} … ${q.upper ?? "?"}`;
}

// ------------------------------------------------------------------- router
window.addEventListener("hashchange", route);
document.addEventListener("DOMContentLoaded", boot);

async function boot() {
  P.init({ h, api, act, can, toast, S });
  document.documentElement.lang = P.getLang();
  if (S.token) {
    try { S.me = await api("/api/me"); } catch { S.me = null; }
  }
  renderTop();
  route();
}

function logout() {
  sessionStorage.removeItem("mfa_token");
  S.token = null; S.me = null;
  renderTop();
  location.hash = "#/login";
}

function renderTop() {
  $("#nav").replaceChildren(...(S.me ? [h("a", { href: "#/" }, P.t("Jobs")),
    h("a", { href: "#/capabilities" }, P.t("Capabilities")), h("a", { href: "#/lab" }, P.t("Lab"))] : []));
  const langSel = h("select", { class: "small", "aria-label": "Language", onchange: (e) => {
    P.setLang(e.target.value); document.documentElement.lang = e.target.value; renderTop(); route(); } },
  h("option", { value: "en" }, "EN"), h("option", { value: "vi" }, "VI"));
  langSel.value = P.getLang();
  $("#who").replaceChildren(langSel, ...(S.me ? [
    h("span", {}, `${S.me.name} · ${S.me.role} · ${S.me.tenant}`),
    h("button", { class: "small", onclick: logout }, P.t("Sign out")),
  ] : []));
}

function route() {
  const hash = location.hash || "#/";
  if (!S.me) return loginView();
  const m = hash.match(/^#\/jobs\/([\w-]+)/);
  if (m) return loadJob(m[1]);
  const pm = hash.match(/^#\/plans\/([\w-]+)/);
  if (pm) return P.planView(pm[1]);
  if (hash.startsWith("#/capabilities")) return P.capabilitiesView();
  if (hash.startsWith("#/lab")) return P.labView();
  return jobsView();
}

// -------------------------------------------------------------------- login
function loginView() {
  const input = h("input", { type: "password", autocomplete: "off", placeholder: "mfa_…", required: true });
  const form = h("form", {
    class: "panel narrow stack",
    onsubmit: async (e) => {
      e.preventDefault();
      S.token = input.value.trim();
      try {
        S.me = await api("/api/me");
        sessionStorage.setItem("mfa_token", S.token);
        renderTop();
        location.hash = "#/";
        route();
      } catch (err) { S.token = null; toast(err.message, true); }
    },
  },
  h("h1", {}, "Sign in"),
  h("p", { class: "muted" }, "Paste the access token your administrator created with ",
    h("span", { class: "mono" }, "manufac user add"), ". It is kept for this browser tab only."),
  h("label", {}, "Access token", input),
  h("button", { class: "primary", type: "submit" }, "Sign in"));
  $("#app").replaceChildren(form);
  input.focus();
}

// --------------------------------------------------------------------- jobs
async function jobsView() {
  S.job = null;
  const jobs = await act(() => api("/api/jobs")) || [];
  const table = jobs.length ? h("table", {},
    h("thead", {}, h("tr", {}, ["Part", "Title", "Revision", "State", "Updated"].map((c) => h("th", {}, c)))),
    h("tbody", {}, jobs.map((j) => h("tr", { class: "clickable", onclick: () => { location.hash = `#/jobs/${j.id}`; } },
      h("td", { class: "mono" }, j.part_id), h("td", {}, j.title), h("td", {}, j.revision_label || "—"),
      h("td", {}, h("span", { class: `badge ${j.state}` }, j.state)), h("td", { class: "muted" }, j.updated_at)))))
    : h("div", { class: "empty" }, "No jobs yet. Upload a vector PDF drawing to start.");

  const parts = [h("div", { class: "panel" }, h("h2", {}, "Jobs"), table)];
  if (can("estimator")) parts.push(newJobForm(), P.newGeometryForm());
  $("#app").replaceChildren(h("div", { class: "stack" }, ...parts));
}

function unitsSelect() {
  return h("select", { name: "units" },
    h("option", { value: "auto" }, "Detect from drawing"),
    h("option", { value: "mm" }, "mm"), h("option", { value: "in" }, "inch"));
}

function newJobForm() {
  const file = h("input", { type: "file", name: "file", accept: "application/pdf,.pdf", required: true });
  const form = h("form", {
    class: "panel stack",
    onsubmit: async (e) => {
      e.preventDefault();
      const fd = new FormData(form);
      const btn = form.querySelector("button");
      btn.disabled = true;
      const job = await act(() => api("/api/jobs", { method: "POST", form: fd }), "Drawing parsed");
      btn.disabled = false;
      if (job) location.hash = `#/jobs/${job.id}`;
    },
  },
  h("h2", {}, "New job from a drawing"),
  h("div", { class: "row" },
    h("label", {}, "Drawing (vector PDF)", file),
    h("label", {}, "Part number", h("input", { name: "part_id", required: true, pattern: "[A-Za-z0-9._\\-]+", placeholder: "P-1001" })),
    h("label", {}, "Revision", h("input", { name: "revision", required: true, size: 6, placeholder: "A" })),
    h("label", {}, "Units", unitsSelect()),
    h("label", {}, "Title (optional)", h("input", { name: "title" }))),
  h("div", {}, h("button", { class: "primary", type: "submit" }, "Upload and parse")),
  h("p", { class: "muted" }, "Text is read from the PDF itself. Scanned pages fall back to OCR, and every OCR value needs review."));
  return form;
}

// ---------------------------------------------------------------------- job
async function loadJob(id) {
  const job = await act(() => api(`/api/jobs/${id}`));
  if (!job) return;
  S.job = job;
  const revId = job.current_revision;
  if (!revId) return renderGeometryJob(job);
  const [rev, rows, changes] = await Promise.all([
    api(`/api/revisions/${revId}`), api(`/api/revisions/${revId}/requirements`),
    api(`/api/revisions/${revId}/changes`)]);
  S.version = job.version;
  if (!S.rev || S.rev.id !== rev.id) { S.page = 1; S.selected = null; S.editing = null; }
  S.rev = rev; S.rows = rows; S.changes = changes;
  renderJob();
}

async function refresh() { if (S.job) await loadJob(S.job.id); }

function renderJob() {
  const { job, rev } = S;
  const exportable = ["APPROVED_ADVISORY", "EXPORTED"].includes(job.state);
  const head = h("div", { class: "panel" },
    h("div", { class: "row" },
      h("div", {},
        h("h1", {}, `${job.part_id} · rev ${rev.label}`),
        h("div", { class: "muted" }, job.title, " · ", h("span", { class: "mono" }, rev.document_sha256.slice(0, 12)),
          " · units ", rev.units, rev.summary.general_tolerance ? ` · general tol ${rev.summary.general_tolerance}` : "",
          ` · ${job.revisions.length} revision(s)`)),
      h("span", { class: "spacer" }),
      h("span", { class: `badge ${job.state}` }, job.state),
      can("reviewer") && ["APPROVED_ADVISORY", "EXPORTED"].includes(job.state)
        ? h("button", { onclick: reopen }, "Reopen") : null,
      can("reviewer") && job.state === "REVIEW_READY"
        ? h("button", { class: "primary", disabled: job.blockers.length > 0, onclick: approve,
          title: job.blockers.length ? "Resolve the items listed below first" : "" }, "Approve inspection plan") : null),
    job.blockers.length && job.state === "REVIEW_READY"
      ? h("ul", { class: "blockers" }, job.blockers.slice(0, 6).map((b) => h("li", {}, b)),
        job.blockers.length > 6 ? h("li", {}, `… and ${job.blockers.length - 6} more`) : null) : null,
    h("div", { class: "row" },
      h("span", { class: "muted" }, "Export:"),
      ["csv", "xlsx", "json", "pdf"].map((f) => h("button", { class: "small", disabled: !exportable || !can("reviewer"),
        onclick: () => download(f) }, f === "pdf" ? "Ballooned PDF" : f.toUpperCase())),
      h("span", { class: "spacer" }),
      can("estimator") ? revisionForm() : null),
    (rev.summary.issues || []).map((i) => h("div", { class: "chip critical" }, i.message)));

  $("#app").replaceChildren(h("div", { class: "stack" }, head,
    h("div", { class: "workspace" }, viewer(), side()), P.planPanel(job, refresh)));
}

function renderGeometryJob(job) {
  S.rev = null;
  const head = h("div", { class: "panel" },
    h("div", { class: "row" },
      h("div", {}, h("h1", {}, job.part_id), h("div", { class: "muted" }, job.title)),
      h("span", { class: "spacer" }), h("span", { class: `badge ${job.state}` }, job.state)),
    can("estimator") ? h("div", { class: "row" }, h("span", { class: "muted" }, "Drawing:"), revisionForm()) : null);
  $("#app").replaceChildren(h("div", { class: "stack" }, head, P.planPanel(job, refresh)));
}

function revisionForm() {
  const form = h("form", {
    class: "row",
    onsubmit: async (e) => {
      e.preventDefault();
      const ok = await act(() => api(`/api/jobs/${S.job.id}/revisions`,
        { method: "POST", form: new FormData(form), ifMatch: S.version }), "New revision parsed");
      if (ok) { S.rev = null; S.tab = "changes"; await refresh(); }
    },
  },
  h("input", { type: "file", name: "file", accept: "application/pdf,.pdf", required: true }),
  h("input", { name: "revision", required: true, size: 4, placeholder: "Rev" }),
  unitsSelect(),
  h("button", { type: "submit" }, "Upload new revision"));
  return form;
}

async function approve() {
  const reason = prompt("Approval note (recorded in the audit log):", "Checked against drawing");
  if (reason === null) return;
  if (await act(() => api(`/api/jobs/${S.job.id}/approve`, { method: "POST", json: { reason }, ifMatch: S.version }),
    "Approved (advisory)")) await refresh();
}

async function reopen() {
  const reason = prompt("Why reopen?", "");
  if (reason === null) return;
  if (await act(() => api(`/api/jobs/${S.job.id}/reopen`, { method: "POST", json: { reason }, ifMatch: S.version })))
    await refresh();
}

async function download(fmt) {
  const resp = await act(() => api(`/api/jobs/${S.job.id}/export/${fmt}`, { raw: true }));
  if (!resp) return;
  const blob = await resp.blob();
  const cd = resp.headers.get("Content-Disposition") || "";
  const name = (cd.match(/filename="([^"]+)"/) || [])[1] || `export.${fmt}`;
  const a = h("a", { href: URL.createObjectURL(blob), download: name });
  document.body.append(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(a.href), 2000);
  if (S.job.state === "APPROVED_ADVISORY") await refresh();
}

// ------------------------------------------------------------------- viewer
async function pageImage(revId, page) {
  const key = `${revId}:${page}`;
  if (!S.images[key]) {
    const resp = await api(`/api/revisions/${revId}/pages/${page}.png`, { raw: true });
    S.images[key] = URL.createObjectURL(await resp.blob());
  }
  return S.images[key];
}

function viewer() {
  const pages = S.rev.summary.pages || [];
  const pg = pages[S.page - 1] || { width: 842, height: 595 };
  const img = h("img", { alt: `Drawing page ${S.page}` });
  pageImage(S.rev.id, S.page).then((url) => { img.src = url; }).catch((e) => toast(e.message, true));

  const svg = h("svg", { viewBox: `0 0 ${pg.width} ${pg.height}`, class: S.draw ? "drawing" : "" });
  for (const row of S.rows) {
    const q = row.requirement;
    if (q.source.page !== S.page || !q.source.bbox) continue;
    const [x0, y0, x1, y1] = q.source.bbox;
    const cls = ["box", q.reviewer_state === "rejected" ? "rejected"
      : q.reviewer_state === "approved" ? "" : "pending", S.selected === q.id ? "sel" : ""].join(" ");
    const g = h("g", { onclick: (e) => { e.stopPropagation(); select(q.id, true); } },
      h("rect", { class: cls, x: x0 - 1, y: y0 - 1, width: x1 - x0 + 2, height: y1 - y0 + 2, rx: 1 }));
    if (row.balloon) {
      g.append(h("g", { class: "svg-balloon" },
        h("circle", { cx: x0 - 8, cy: (y0 + y1) / 2, r: 5.5 }),
        h("text", { x: x0 - 8, y: (y0 + y1) / 2 }, String(row.balloon))));
    }
    g.append(h("title", {}, `${row.balloon ?? ""} ${q.original_text}`));
    svg.append(g);
  }
  if (S.showUnparsed) {
    for (const u of S.rev.summary.unparsed || []) {
      if (u.page !== S.page) continue;
      const [x0, y0, x1, y1] = u.bbox;
      svg.append(h("rect", { class: "box unparsed", x: x0, y: y0, width: x1 - x0, height: y1 - y0 }));
    }
  }
  if (S.draft && S.draft.page === S.page) {
    const [x0, y0, x1, y1] = S.draft.bbox;
    svg.append(h("rect", { class: "box draft", x: x0, y: y0, width: x1 - x0, height: y1 - y0 }));
  }
  if (S.draw) enableDrawing(svg);

  const page = h("div", { class: "page" }, img, svg);
  page.style.width = `${S.zoom * 100}%`;
  const controls = h("div", { class: "row" },
    pages.length > 1 ? h("select", { onchange: (e) => { S.page = Number(e.target.value); renderJob(); } },
      pages.map((p) => h("option", { value: p.number, selected: p.number === S.page }, `Page ${p.number}`))) : null,
    h("button", { class: "small", onclick: () => { S.zoom = Math.max(0.5, S.zoom / 1.25); renderJob(); } }, "−"),
    h("button", { class: "small", onclick: () => { S.zoom = 1; renderJob(); } }, "Fit"),
    h("button", { class: "small", onclick: () => { S.zoom = Math.min(6, S.zoom * 1.25); renderJob(); } }, "+"),
    h("label", { class: "row" }, h("input", { type: "checkbox", checked: S.showUnparsed,
      onchange: (e) => { S.showUnparsed = e.target.checked; renderJob(); } }), "Show unread text"),
    h("span", { class: "spacer" }),
    can("estimator") ? h("button", { class: "small", onclick: () => { S.draw = !S.draw; S.draft = null; renderJob(); } },
      S.draw ? "Cancel drawing" : "Add missed requirement…") : null);
  return h("div", { class: "stack" }, controls, h("div", { class: "viewer" }, page));
}

function enableDrawing(svg) {
  let start = null;
  const pt = (e) => {
    const p = svg.createSVGPoint();
    p.x = e.clientX; p.y = e.clientY;
    return p.matrixTransform(svg.getScreenCTM().inverse());
  };
  svg.addEventListener("mousedown", (e) => { start = pt(e); e.preventDefault(); });
  svg.addEventListener("mouseup", (e) => {
    if (!start) return;
    const end = pt(e);
    const bbox = [Math.min(start.x, end.x), Math.min(start.y, end.y), Math.max(start.x, end.x), Math.max(start.y, end.y)]
      .map((v) => Math.round(v * 100) / 100);
    start = null;
    if (bbox[2] - bbox[0] < 2 || bbox[3] - bbox[1] < 2) return;
    S.draft = { page: S.page, bbox, text: "" };
    S.draw = false; S.tab = "reqs";
    renderJob();
  });
}

function select(id, scroll) {
  S.selected = S.selected === id ? null : id;
  S.editing = null;
  renderJob();
  if (scroll && S.selected) document.getElementById(`row-${id}`)?.scrollIntoView({ block: "nearest" });
}

// --------------------------------------------------------------------- side
function side() {
  const counts = S.rows.reduce((a, r) => { a[r.requirement.reviewer_state] = (a[r.requirement.reviewer_state] || 0) + 1; return a; }, {});
  const pendingChanges = S.changes.filter((c) => c.kind === "ambiguous").length;
  const tab = (key, label) => h("button", { class: S.tab === key ? "active" : "", onclick: () => { S.tab = key; renderJob(); } }, label);
  const body = { reqs: requirementsTab, changes: changesTab, unread: unreadTab, history: historyTab }[S.tab]();
  return h("div", { class: "panel side" },
    h("div", { class: "tabs" },
      tab("reqs", `Requirements (${S.rows.length})`),
      S.rev.previous ? tab("changes", `Changes${pendingChanges ? ` (${pendingChanges} to resolve)` : ""}`) : null,
      tab("unread", `Unread text (${(S.rev.summary.unparsed || []).length})`),
      tab("history", "History")),
    h("div", { class: "muted" }, `${counts.approved || 0} confirmed · ${counts.rejected || 0} rejected · `
      + `${(counts.needs_review || 0) + (counts.unreviewed || 0)} to review`),
    body);
}

function requirementsTab() {
  const clean = S.rows.filter((r) => r.bulk_ok).map((r) => r.requirement.id);
  const parts = [];
  if (S.draft) parts.push(addForm());
  if (can("reviewer") && clean.length && S.job.state === "REVIEW_READY") {
    parts.push(h("div", { class: "row" },
      h("button", { onclick: async () => {
        if (await act(() => api(`/api/revisions/${S.rev.id}/confirm`, { method: "POST", json: { ids: clean }, ifMatch: S.version }),
          `${clean.length} confirmed`)) await refresh();
      } }, `Confirm ${clean.length} clean requirement(s)`),
      h("span", { class: "muted" }, "Only explicit, high-confidence callouts without flags. Check them on the drawing first.")));
  }
  const rows = [];
  for (const r of S.rows) {
    const q = r.requirement;
    rows.push(h("tr", { id: `row-${q.id}`, class: `clickable${S.selected === q.id ? " selected" : ""}`, onclick: () => select(q.id, false) },
      h("td", {}, r.balloon ? h("span", { class: "balloon" }, r.balloon) : "—"),
      h("td", {}, h("div", { class: "mono" }, q.original_text),
        h("div", {}, [...r.flags.map((f) => h("span", { class: "chip" }, flagLabel(f))),
          ...r.checks.filter((c) => !QUIET_CHECKS.has(c.code))
            .map((c) => h("span", { class: `chip${c.critical ? " critical" : ""}`, title: c.message }, c.code.replaceAll("_", " ")))])),
      h("td", {}, q.type, q.quantity > 1 ? ` ×${q.quantity}` : ""),
      h("td", { class: "num" }, q.nominal ?? "—"),
      h("td", { class: "num" }, fmtLimits(q)),
      h("td", {}, q.unit ?? ""),
      h("td", {}, h("span", { class: `badge ${q.reviewer_state}` }, q.reviewer_state.replace("_", " "))),
      h("td", {}, rowActions(r))));
    if (S.editing === q.id) rows.push(h("tr", {}, h("td", { colspan: 8 }, editor(r))));
  }
  parts.push(h("div", { class: "scroll" }, h("table", {},
    h("thead", {}, h("tr", {}, ["#", "Drawing text", "Type", "Nominal", "Limits", "Unit", "State", ""].map((c) => h("th", {}, c)))),
    h("tbody", {}, rows))));
  return h("div", { class: "stack" }, parts);
}

function rowActions(r) {
  const q = r.requirement;
  const stop = (fn) => (e) => { e.stopPropagation(); fn(); };
  const send = (action, extra = {}) => act(() => api(`/api/revisions/${S.rev.id}/requirements/${q.id}`,
    { method: "PATCH", json: { action, ...extra }, ifMatch: S.version })).then((ok) => ok && refresh());
  return h("div", { class: "row" },
    can("reviewer") && q.reviewer_state !== "approved"
      ? h("button", { class: "small", onclick: stop(() => send("confirm", { reason: "checked against drawing" })) }, "Confirm") : null,
    can("reviewer") && q.reviewer_state !== "rejected"
      ? h("button", { class: "small danger", onclick: stop(() => {
        const reason = prompt("Reject: why is this not a requirement?", "not a requirement");
        if (reason !== null) send("reject", { reason });
      }) }, "Reject") : null,
    can("estimator") ? h("button", { class: "small", onclick: stop(() => { S.selected = q.id; S.editing = S.editing === q.id ? null : q.id; renderJob(); }) }, "Edit") : null);
}

function field(name, value, attrs = {}) {
  return h("label", {}, name, h("input", { name, value: value ?? "", ...attrs }));
}

function typeSelect(current) {
  return h("label", {}, "type", h("select", { name: "type" }, TYPES.map((t) => h("option", { value: t, selected: t === current }, t))));
}

function unitSelect(current) {
  return h("label", {}, "unit", h("select", { name: "unit" },
    ["", "mm", "in", "um", "deg"].map((u) => h("option", { value: u, selected: (current ?? "") === u }, u || "—"))));
}

function editor(r) {
  const q = r.requirement;
  const form = h("form", { class: "editor", onsubmit: (e) => e.preventDefault() },
    typeSelect(q.type), field("nominal", q.nominal, { inputmode: "decimal" }),
    field("lower", q.lower, { inputmode: "decimal" }), field("upper", q.upper, { inputmode: "decimal" }),
    unitSelect(q.unit), field("quantity", q.quantity, { type: "number", min: 1 }),
    field("balloon", r.balloon, { type: "number", min: 1 }), field("reason", "", { placeholder: "why (audit log)" }),
    h("div", { class: "row wide" },
      h("span", { class: "muted" }, "Original text: ", h("span", { class: "mono" }, q.original_text)),
      h("span", { class: "spacer" }),
      h("button", { type: "button", onclick: () => save("edit") }, "Save edit"),
      can("reviewer") ? h("button", { type: "button", class: "primary", onclick: () => save("confirm") }, "Save and confirm") : null,
      h("button", { type: "button", onclick: () => save("reset") }, "Reset to parsed"),
      h("button", { type: "button", onclick: () => { S.editing = null; renderJob(); } }, "Close")));
  async function save(action) {
    const fd = new FormData(form);
    const values = {};
    for (const k of ["type", "nominal", "lower", "upper", "unit", "quantity"]) values[k] = fd.get(k);
    const balloon = fd.get("balloon") ? Number(fd.get("balloon")) : null;
    const body = action === "reset" ? { action } : { action, values, balloon, reason: fd.get("reason") || "" };
    if (await act(() => api(`/api/revisions/${S.rev.id}/requirements/${q.id}`, { method: "PATCH", json: body, ifMatch: S.version }), "Saved")) {
      S.editing = null; await refresh();
    }
  }
  return form;
}

function addForm() {
  const d = S.draft;
  const form = h("form", { class: "editor", onsubmit: (e) => e.preventDefault() },
    h("div", { class: "wide" }, h("h2", {}, `Add requirement (page ${d.page})`)),
    h("label", { class: "wide" }, "drawing text (as written)", h("input", { name: "original_text", value: d.text, required: true })),
    typeSelect("linear"), field("nominal", "", { inputmode: "decimal" }), field("lower", ""), field("upper", ""),
    unitSelect(S.rev.units), field("quantity", 1, { type: "number", min: 1 }),
    h("div", { class: "row wide" }, h("span", { class: "spacer" }),
      h("button", { type: "button", onclick: () => { S.draft = null; renderJob(); } }, "Cancel"),
      h("button", { type: "button", class: "primary", onclick: async () => {
        const fd = new FormData(form);
        const values = {};
        for (const k of ["nominal", "lower", "upper", "unit", "quantity"]) if (fd.get(k)) values[k] = fd.get(k);
        if (await act(() => api(`/api/revisions/${S.rev.id}/requirements`, { method: "POST", ifMatch: S.version,
          json: { type: fd.get("type"), original_text: fd.get("original_text"), page: d.page, bbox: d.bbox, values } }), "Added")) {
          S.draft = null; await refresh();
        }
      } }, "Add")));
  return form;
}

function changesTab() {
  if (!S.changes.length) return h("div", { class: "empty" }, "No previous revision to compare with.");
  const byId = Object.fromEntries(S.rows.map((r) => [r.requirement.id, r]));
  const order = { ambiguous: 0, added: 1, changed: 2, removed: 3, unchanged: 4 };
  const list = [...S.changes].sort((a, b) => order[a.kind] - order[b.kind]);
  return h("div", { class: "scroll" }, h("table", {},
    h("thead", {}, h("tr", {}, ["Change", "Now", "Was", "Fields", ""].map((c) => h("th", {}, c)))),
    h("tbody", {}, list.map((c) => {
      const now = c.new_id && byId[c.new_id];
      return h("tr", { class: now ? "clickable" : "", onclick: () => now && select(c.new_id, true) },
        h("td", {}, h("span", { class: `badge ${c.kind === "unchanged" ? "approved" : c.kind === "ambiguous" ? "rejected" : "needs_review"}` }, c.kind)),
        h("td", { class: "mono" }, now ? now.requirement.original_text : "—"),
        h("td", { class: "mono" }, c.old_id || (c.candidates.length ? `one of ${c.candidates.join(", ")}` : "—")),
        h("td", {}, c.fields.join(", ")),
        h("td", {}, c.kind === "ambiguous" && can("estimator") ? h("div", { class: "row" },
          c.candidates.map((cand) => h("button", { class: "small", onclick: (e) => { e.stopPropagation(); resolve(c.seq, cand); } }, `Same as old ${cand}`)),
          h("button", { class: "small", onclick: (e) => { e.stopPropagation(); resolve(c.seq, null); } }, "New requirement")) : null));
    }))));
}

async function resolve(seq, oldId) {
  if (await act(() => api(`/api/revisions/${S.rev.id}/changes/${seq}/resolve`, { method: "POST", json: { old_id: oldId }, ifMatch: S.version }), "Resolved"))
    await refresh();
}

function unreadTab() {
  const items = S.rev.summary.unparsed || [];
  if (!items.length) return h("div", { class: "empty" }, "All text on the drawing was read.");
  return h("div", { class: "stack" },
    h("p", { class: "muted" }, "Text that was not recognised as a requirement. Check that nothing important is here."),
    h("div", { class: "scroll" }, h("table", {}, h("tbody", {}, items.map((u) => h("tr", {},
      h("td", { class: "mono" }, u.text), h("td", { class: "muted" }, `p${u.page}`),
      h("td", {}, can("estimator") ? h("button", { class: "small", onclick: () => {
        S.draft = { page: u.page, bbox: u.bbox, text: u.text }; S.page = u.page; S.tab = "reqs"; renderJob();
      } }, "Add as requirement") : null)))))));
}

function historyTab() {
  const box = h("div", { class: "scroll" }, h("div", { class: "muted" }, "Loading…"));
  api(`/api/jobs/${S.job.id}/audit`).then((log) => {
    box.replaceChildren(h("table", {}, h("tbody", {}, [...log].reverse().map((e) => h("tr", {},
      h("td", { class: "muted mono" }, e.at.replace("T", " ").slice(0, 19)),
      h("td", {}, e.action), h("td", { class: "mono" }, e.user_id || "system"),
      h("td", { class: "muted" }, summarise(e)))))));
  }).catch((err) => toast(err.message, true));
  return box;
}

function summarise(e) {
  const d = e.detail || {};
  if (d.requirement && typeof d.requirement === "string") return `${d.requirement}${d.reason ? ` — ${d.reason}` : ""}`;
  if (d.dst) return `${d.src} → ${d.dst}: ${d.reason}`;
  if (d.revision && typeof d.revision === "string" && d.document) return `rev ${d.revision} ${String(d.document).slice(0, 12)}`;
  return "";
}
