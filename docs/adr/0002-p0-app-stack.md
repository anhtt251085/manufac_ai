# ADR-0002: P0 app stack — SQLite, no-build UI, deterministic vector parser

- Status: accepted
- Date: 2026-12-14

## Context

The spec targets a modular monolith (FastAPI, React/TypeScript, PostgreSQL,
object store) deployed locally for confidential data. P0 shops in Vietnam are
small and often run a single office PC or small server, and the first pilots need
an app one person can install and back up.

## Decision

1. **Storage: SQLite in WAL mode + content-addressed files on disk.** One data
   directory holds everything, and backing it up means copying that directory.
   The audit table is append-only, enforced by triggers, and every row stores a
   hash of the previous row (`manufac audit-verify`). Access goes through
   `store.py`, so moving to PostgreSQL later changes only that module.
2. **UI: plain HTML/CSS/JS served by the API, with no build step.** There are
   no npm dependencies to audit or license-check, and the page loads no
   third-party assets. A strict Content-Security-Policy is in place, and the DOM
   is built with `textContent` only. React stays the target once the UI outgrows
   one file.
3. **Parser: deterministic, reading the vector PDF's text layer.** Vector PDFs
   already carry exact characters and coordinates (eDOCr and similar work only
   needs OCR for raster drawings). Grammar rules give reproducible results with
   an exact evidence box for every value, and what the parser cannot read is
   listed as "unread text" instead of being guessed. ML/OCR is added later as a
   fallback whose output is always reviewed.
4. **Untrusted files are parsed in a separate process with a timeout,** with
   size, page and pixel limits enforced before parsing.

## Consequences

- One writer at a time. This is enough for a shop or a pilot, but not for a
  multi-tenant SaaS. PostgreSQL is needed before hosting several customers.
- No OCR means scanned drawings are rejected, not read.
- The UI has no component framework or type checking. It is covered by API
  tests and a manual Playwright pass.
