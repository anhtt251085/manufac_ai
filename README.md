# manufac_ai — TLA Manufacturing Intelligence

An engineering-evidence engine for manufacturing. It ingests drawings and CAD,
structures their requirements into a vendor-neutral **Manufacturing
Intermediate Representation (MIR)**, detects revision changes and drafts
evidence-linked inspection records. It is **advisory only**: a qualified engineer
approves every decision, the software never accepts parts, and it never writes
to machines.

See [docs/PROJECT_UNDERSTANDING.md](docs/PROJECT_UNDERSTANDING.md) for scope,
rules and roadmap.

## What's here (v0.2: P0 Core + Inspect app)

A working, self-hosted inspection-planning app. You upload a vector PDF drawing
and the app extracts dimension callouts, with an evidence box for each one. A
reviewer then confirms, edits or rejects each callout on the drawing. When a new
revision is uploaded, the app shows what changed. After an engineer approves the
job, you can export a ballooned PDF, a CSV, an XLSX or a JSON inspection plan,
and you can enter measurement results to see a range comparison.

| Component | Path | Spec ref |
|---|---|---|
| MIR v0.1 models + JSON Schema | `src/manufac_ai/mir/`, `schemas/mir-v0.1.0.json` | §04 |
| Safe PDF ingestion (size/magic/page limits, sandboxed subprocess with timeout) | `src/manufac_ai/ingest/pdf.py` | E7 |
| Vector-PDF callout parser (rotation-aware text runs, stacked tolerances, ISO 2768 / JIS B 0405 general tolerances, GD&T, threads, fits, notes, VN/EN title blocks) | `src/manufac_ai/parse/` | FR01–FR02 |
| Revision diff (position + text matching, ambiguity detection, balloon carry-over) | `src/manufac_ai/revision.py`, `service.py` | FR03 |
| Review workflow: confirm / edit / reject / add, bulk confirm with strict gates, approval pinned to revision + document hash | `src/manufac_ai/service.py`, `lifecycle.py` | §04 |
| SQLite (WAL) store, content-addressed files, roles, hashed API tokens, hash-chained append-only audit log | `src/manufac_ai/store.py` | E7 |
| REST API (tenant-scoped, roles, If-Match concurrency, idempotent creates, strict CSP) | `src/manufac_ai/api/app.py` | §04, E7 |
| Review UI (no build step): drawing viewer with boxes and balloons, revision changes, unread text, history | `src/manufac_ai/web/` | FR04 |
| Exports: ballooned PDF, CSV, XLSX, JSON (non-executable) | `src/manufac_ai/exports.py` | FR05 |
| `inspect.v1` adapter + measurement range comparison (never acceptance) | `src/manufac_ai/adapters/` | FR04–FR05 |
| Synthetic labelled drawings + parser benchmark | `src/manufac_ai/synthetic/`, `src/manufac_ai/bench.py` | §05, E1–E3 |
| Data/license register + CI gate | `registry/assets.toml`, `src/manufac_ai/registry/` | §08–§09 |

## Quick start

```bash
pip install -e ".[app]"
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
| estimator | + upload jobs and revisions, edit and add requirements, record measurements |
| reviewer | + confirm or reject requirements, approve and reopen jobs |
| admin | + manage users in the tenant |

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

### Known limitations

- Vector PDFs only: scanned or raster drawings are rejected rather than read
  (OCR is not implemented yet).
- No STEP/CAD ingestion yet (OCCT worker is planned).
- ISO 286 fit codes such as `Ø20 H7` are recognised but their limits are not
  resolved; they are flagged for manual entry.
- Pages with a `/Rotate` attribute are flagged, not corrected.
- Exports use a generic layout; mapping to a customer's own FAI template is not done.
- Single-node SQLite deployment; PostgreSQL is the target for multi-node use.

## License

**Source-available, noncommercial.** Licensed under the
[PolyForm Noncommercial License 1.0.0](LICENSE.md). Personal, research,
educational, charitable and government use is permitted. **Commercial use
requires a separate license from TLA.** See [NOTICE](NOTICE) and
[ADR-0001](docs/adr/0001-noncommercial-license.md). Contributions are accepted
only under the terms in [CONTRIBUTING.md](CONTRIBUTING.md).

Third-party components keep their own licenses; see
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
