# manufac_ai — TLA Manufacturing Intelligence

An engineering-evidence engine for manufacturing. It ingests drawings and CAD,
structures their requirements into a vendor-neutral **Manufacturing
Intermediate Representation (MIR)**, detects revision changes and drafts
evidence-linked inspection records. It is **advisory only**: a qualified engineer
approves every decision, the software never accepts parts, and it never writes
to machines.

See [docs/PROJECT_UNDERSTANDING.md](docs/PROJECT_UNDERSTANDING.md) for scope,
rules and roadmap.

## What's here (v0.2.0)

A working, self-hosted app with two halves.

**Inspect.** You upload a drawing PDF. The app extracts dimension callouts, each
with an evidence box. Scanned pages fall back to OCR, and every OCR value needs
review. A reviewer confirms, edits or rejects each callout on the drawing. When a
new revision is uploaded, the app shows what changed. After an engineer approves
the job, you can export a ballooned PDF, CSV, XLSX, JSON or the customer's own
FAI workbook, and you can enter measurement results to see a range comparison.

**Plan.** You upload a STEP, STL, 3MF or DXF file. A sandboxed worker with no
network access analyses it. Against an approved machine capability, the app
proposes advisory plans for FFF printing, 2D laser cutting or 3-axis CNC, each
with stated ranges, checks and assumptions, or it abstains and says why. A
reviewer approves a plan before it can be exported. A lab module plans and
analyses the FFF research protocol (stages B–D).

| Component | Path | Spec ref |
|---|---|---|
| MIR v0.2 models + JSON Schema (v0.1 kept) | `src/manufac_ai/mir/`, `schemas/` | §04 |
| Safe PDF ingestion (limits, sandboxed subprocess, OCR fallback) | `src/manufac_ai/ingest/pdf.py` | E7 |
| Callout parser (rotation-aware runs, stacked tolerances, ISO 2768 / JIS B 0405, ISO 286 fit limits, GD&T, threads, VN/EN title blocks) and drawing checks | `src/manufac_ai/parse/` | FR01–FR02 |
| Revision diff, review workflow, approval pinned to revision + hash | `revision.py`, `service.py`, `lifecycle.py` | FR03, §04 |
| Customer XLSX templates (hostile-workbook checks), balloon renumbering, instruments | `templates.py`, `service.py` | FR05 |
| Geometry worker: STEP (OCCT B-rep, faces, adjacency, holes/bosses/fillets), STL/3MF (watertightness, orientation, overhang, wall thickness), DXF (contours, nesting parts) | `src/manufac_ai/geometry/` | §03, E2 |
| Capability registry (versions, four-eyes approval, expiry) | `planning.py` | §03 |
| Adapters `inspect.v1`, `fff.v1`, `laser2d.v1`, `cnc3.v1` | `src/manufac_ai/adapters/` | §06 |
| FFF lab protocol: DOE stages B/C/D, blinded confirmation, E4/E5 analysis, calibration, read-only Moonraker monitor | `src/manufac_ai/fff/` | §07, E4–E5 |
| SQLite store, roles, hashed tokens, hash-chained audit with redactable details | `store.py` | E7 |
| Backup/restore with manifest, job and tenant deletion | `ops.py`, `manufac backup/restore/tenant-delete` | E7 |
| REST API and no-build web UI (EN/VI switch) | `api/`, `web/` | §04 |
| Synthetic labelled drawings + parser benchmark | `synthetic/`, `bench.py` | §05, E1–E3 |
| Data/license register + CI gate | `registry/assets.toml` | §08–§09 |

## Quick start

```bash
pip install -e ".[all]"
```

For OCR, also install the Tesseract binary (`apt install tesseract-ocr
tesseract-ocr-vie`). `.[app]` alone gives Inspect without CAD or OCR. Or use
Docker:

```bash
docker build -t manufac .
```

```bash
docker run -p 8000:8000 -v manufac-data:/data manufac
```

```bash
manufac user add --data ./appdata --tenant acme --name "Lan Nguyen" --role reviewer
```

The command prints an API token (`mfa_…`) once. Only its hash is stored.

```bash
manufac serve --data ./appdata
```

Open http://127.0.0.1:8000, paste the token, and upload a PDF. To try the app
without a customer drawing, generate synthetic ones:

```bash
manufac synth --count 5 --out out/synthetic
```

### Roles

| Role | Can |
|---|---|
| viewer | read jobs, drawings, exports and the audit log |
| estimator | + upload drawings and geometry, edit requirements, generate plans, create lab run plans, record measurements and runs |
| reviewer | + confirm or reject requirements, approve jobs and plans, write capability versions, export, unblind stage D |
| admin | + approve capability versions they wrote (one-person labs), delete jobs |

A capability version must be approved by someone other than its author
(admins excepted).

### Workflow rules the app enforces

- Units must be stated on the drawing or chosen at upload; they are never assumed.
- A value read from a general-tolerance block or a bare number is marked
  *inferred* and must be confirmed one by one. GD&T, fits, comma decimals,
  reference dimensions and split text are always reviewed by a person.
- A job can be approved only when every requirement is confirmed or rejected and
  every ambiguous revision match is resolved. Any edit, new revision or reopen
  removes the approval. Exports require an approval for the current revision.
- Measurements are compared only against confirmed, fully toleranced dimensions.
  The result is "inside/outside the stated range", never a part acceptance.
- A plan is made only from approved, unexpired capabilities, and states its
  assumptions. Missing parameters, open meshes, parts outside the envelope or
  tilted CNC features cause an abstention, not a guess.
- A plan is pinned to its geometry, drawing revision and capability version. A
  change to any of them withdraws approval and blocks export.
- Plan exports are advisory and non-executable: no G-code or CAM program.
- FFF calibration uses only your own runs marked "learning permitted".

### Developer commands

```bash
pip install -e ".[dev]"
```

```bash
pytest
```

```bash
manufac bench --count 50 --seed 1000
```

```bash
manufac audit-verify --data ./appdata
```

```bash
manufac license-gate
```

`manufac bench` scores the parser against synthetic labels (field precision and
recall, unit errors, unflagged inferred values). Synthetic scores measure parser
regressions only. They are **not** factory accuracy (spec §05).

### Operations

```bash
manufac backup --data ./appdata --dest ./backups/2026-12-14
```

```bash
manufac restore --src ./backups/2026-12-14 --data ./restored
```

A restore checks every file against the backup manifest and verifies the audit
chain. A job can be deleted from the API (`DELETE /api/jobs/{id}`, admin). This
removes its files and redacts its audit details, and the chain still verifies.
`manufac tenant-delete` does the same for a whole tenant.

### Known limitations

- Nothing has been measured on real drawings, real parts or real prints yet.
  All benchmark numbers come from synthetic drawings and show parser
  regressions only.
- OCR is a fallback. On simulated scans, field recall is about 0.70 and every
  value needs review.
- FFF, laser and CNC estimates are uncalibrated (±35%, ±30%, ±40%) until
  measured runs are recorded.
- CNC planning is 3-axis and axis-aligned only. Nesting is a shelf heuristic.
- The inspection review screens are English only; the navigation and planning
  screens switch to Vietnamese.
- Single-node SQLite deployment. PostgreSQL is the target for multi-node use.

## License

**Source-available, noncommercial.** Licensed under the
[PolyForm Noncommercial License 1.0.0](LICENSE.md). Personal, research,
educational, charitable and government use is permitted. **Commercial use
requires a separate license from TLA.** See [NOTICE](NOTICE) and
[ADR-0001](docs/adr/0001-noncommercial-license.md). Contributions are accepted
only under the terms in [CONTRIBUTING.md](CONTRIBUTING.md).

Third-party components keep their own licenses; see
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
