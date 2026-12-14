# ADR-0001: PolyForm Noncommercial 1.0.0 as the repository license

- Status: accepted
- Date: 2026-12-14

## Context

The repository is public. The business plan (v0.2) makes TLA an engineering
software supplier that sells subscriptions, pilots and private deployments to
manufacturers. The code should be readable and usable by researchers, students
and partner universities (HaUI, HUST, IUH), but competitors and commercial users
must not be able to use it without paying.

Options considered:

| License | Fit for software | Blocks commercial use | Notes |
|---|---|---|---|
| MIT / Apache-2.0 | yes | no | Gives the product away. |
| AGPL-3.0 | yes | no (only forces source release) | Commercial SaaS still allowed; also clashes with the "no AGPL in product" rule. |
| CC BY-NC 4.0 | **no** — Creative Commons advises against it for software | yes | No patent grant, ambiguous for code. |
| Business Source License 1.1 | yes | yes, until change date | Converts to open source later; more terms to manage. |
| **PolyForm Noncommercial 1.0.0** | yes | yes | Written by lawyers for software; has a patent grant; allows personal, research, education, charity and government use. |

## Decision

License all original code, schemas, documentation and synthetic data in this
repository under **PolyForm Noncommercial 1.0.0** (`LICENSE.md`), with the
Required Notice in `NOTICE`. TLA offers separate commercial licenses (dual licensing).

## Consequences

- The project is **source-available, not "open source"** in the OSI sense. GitHub
  shows the license as "Other". Say "source-available" in public material.
- Dual licensing only works if TLA holds rights to every contribution. Outside
  contributions are accepted only under the inbound grant in `CONTRIBUTING.md`.
- Third-party components keep their own licenses. The register
  (`registry/assets.toml`) and `manufac license-gate` in CI enforce:
  - AGPL tools (OrcaSlicer, PrusaSlicer, Obico) are not bundled, linked, modified
    or served. Users run them as separate programs.
  - OCCT (LGPL-2.1 + exception) only as a dynamically linked library in the CAD
    worker, with notices shipped and relinking possible.
  - Non-commercial datasets (for example MVTec AD) never feed commercial training.
  - A license that has not been checked keeps the asset in quarantine.
- Customer drawings and internal plans are never committed (`data/private/` and
  `docs/private/` are gitignored).
- Have Vietnamese counsel review the license before the first sale. That review is
  already a required step in the business plan.
