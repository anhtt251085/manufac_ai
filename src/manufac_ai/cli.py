"""``manufac`` command line: schema export/check, license gate, synthetic data."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from manufac_ai import registry
from manufac_ai.mir.schema import render_schema, schema_path


def _root() -> Path:
    return Path.cwd()


def cmd_schema(args: argparse.Namespace) -> int:
    path = schema_path(_root())
    rendered = render_schema()
    if args.check:
        if not path.exists() or path.read_text(encoding="utf-8") != rendered:
            print(f"{path} is out of date; run `manufac schema`", file=sys.stderr)
            return 1
        print(f"{path} is up to date")
        return 0
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(rendered, encoding="utf-8")
    print(f"wrote {path}")
    return 0


def cmd_license_gate(args: argparse.Namespace) -> int:
    assets = registry.load(Path(args.register))
    errors = registry.check(assets)
    for e in errors:
        print(f"LICENSE GATE: {e}", file=sys.stderr)
    if not errors:
        print(f"license gate passed ({len(assets)} assets)")
    return 1 if errors else 0


def cmd_synth(args: argparse.Namespace) -> int:
    from manufac_ai.synthetic import generate

    files = generate(Path(args.out), args.count, seed=args.seed, pdf=not args.no_pdf)
    print(f"wrote {len(files)} labelled drawings to {args.out}")
    return 0


def cmd_bench(args: argparse.Namespace) -> int:
    import json

    from manufac_ai import bench

    sc = (bench.run_directory(Path(args.dir)) if args.dir
          else bench.run_synthetic(args.count, args.seed, scan=args.scan))
    summary = sc.summary()
    print(json.dumps(summary, indent=2))
    for e in sc.errors[: args.show_errors]:
        print("  " + e, file=sys.stderr)
    ok = (summary["field_precision"] >= args.min_precision
          and summary["field_recall"] >= args.min_recall
          and summary["unit_errors"] == 0 and summary["unflagged_inferred"] == 0)
    return 0 if ok else 1


def cmd_user_add(args: argparse.Namespace) -> int:
    from manufac_ai.store import Role, Store

    user, token = Store(Path(args.data)).add_user(args.tenant, args.name, Role(args.role))
    print(f"created {user.role.value} {user.name!r} ({user.id}) in tenant {user.tenant_id!r}")
    print(f"token (shown once, store it safely): {token}")
    return 0


def cmd_audit_verify(args: argparse.Namespace) -> int:
    from manufac_ai.store import Store

    ok = Store(Path(args.data)).verify_audit()
    if ok:
        print("audit chain intact")
    else:
        print("AUDIT CHAIN BROKEN", file=sys.stderr)
    return 0 if ok else 1


def cmd_backup(args: argparse.Namespace) -> int:
    from manufac_ai import ops
    from manufac_ai.store import Store

    out = ops.backup(Store(Path(args.data)), Path(args.dest))
    print(f"backed up {out['files']} files to {out['dest']}")
    return 0


def cmd_restore(args: argparse.Namespace) -> int:
    from manufac_ai import ops

    out = ops.restore(Path(args.src), Path(args.data))
    print(f"restored {out['files']} files into {out['root']}; audit chain verified")
    return 0


def cmd_tenant_delete(args: argparse.Namespace) -> int:
    from manufac_ai import ops
    from manufac_ai.store import Store

    if args.confirm != args.tenant:
        print("refusing: pass --confirm with the tenant name to delete its data", file=sys.stderr)
        return 2
    out = ops.delete_tenant(Store(Path(args.data)), args.tenant, reason=args.reason)
    print(f"deleted {out['jobs']} job(s), {out['objects_removed']} object(s); "
          f"redacted {out['redacted_audit_entries']} audit detail(s); users disabled")
    return 0


def cmd_monitor(args: argparse.Namespace) -> int:
    import json
    import time

    from manufac_ai.fff.monitor import MoonrakerReadOnly, detect_anomalies

    m = MoonrakerReadOnly(args.url)
    samples: list[dict] = []
    seen = 0
    for _ in range(args.samples):
        s = m.sample()
        s["t"] = time.time()
        samples.append(s)
        print(json.dumps(s), flush=True)
        warns = detect_anomalies(samples)
        for w in warns[seen:]:
            print(f"WARNING (no action taken): {w['message']}", file=sys.stderr, flush=True)
        seen = len(warns)
        time.sleep(args.interval)
    return 0


def cmd_serve(args: argparse.Namespace) -> int:
    import uvicorn

    from manufac_ai.api.app import create_app

    if args.host not in ("127.0.0.1", "localhost", "::1"):
        print("warning: serving beyond this computer; put it behind HTTPS", file=sys.stderr)
    uvicorn.run(create_app(Path(args.data)), host=args.host, port=args.port,
                proxy_headers=False, server_header=False)
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="manufac")
    sub = p.add_subparsers(required=True)

    s = sub.add_parser("schema", help="export MIR JSON Schema")
    s.add_argument("--check", action="store_true", help="fail if committed schema is stale")
    s.set_defaults(func=cmd_schema)

    g = sub.add_parser("license-gate", help="validate the asset/license register")
    g.add_argument("--register", default="registry/assets.toml")
    g.set_defaults(func=cmd_license_gate)

    y = sub.add_parser("synth", help="generate synthetic labelled drawings")
    y.add_argument("--out", default="out/synthetic")
    y.add_argument("--count", type=int, default=100)
    y.add_argument("--seed", type=int, default=0)
    y.add_argument("--no-pdf", action="store_true")
    y.set_defaults(func=cmd_synth)

    b = sub.add_parser("bench", help="score the drawing parser against labelled drawings")
    b.add_argument("--dir", help="directory of *.pdf + *.labels.json (default: generate)")
    b.add_argument("--count", type=int, default=50)
    b.add_argument("--seed", type=int, default=1000)
    b.add_argument("--min-precision", type=float, default=0.95)
    b.add_argument("--min-recall", type=float, default=0.90)
    b.add_argument("--show-errors", type=int, default=20)
    b.add_argument("--scan", action="store_true",
                   help="score simulated scans (OCR path); report only, OCR is a fallback")
    b.set_defaults(func=cmd_bench)

    u = sub.add_parser("user", help="manage users")
    usub = u.add_subparsers(required=True)
    ua = usub.add_parser("add", help="create a user and print their API token")
    ua.add_argument("--data", default="data")
    ua.add_argument("--tenant", required=True)
    ua.add_argument("--name", required=True)
    ua.add_argument("--role", choices=["viewer", "estimator", "reviewer", "admin"],
                    required=True)
    ua.set_defaults(func=cmd_user_add)

    av = sub.add_parser("audit-verify", help="check the audit log hash chain")
    av.add_argument("--data", default="data")
    av.set_defaults(func=cmd_audit_verify)

    bk = sub.add_parser("backup", help="consistent backup of the database and objects")
    bk.add_argument("--data", default="data")
    bk.add_argument("--dest", required=True)
    bk.set_defaults(func=cmd_backup)

    rs = sub.add_parser("restore", help="verify a backup and restore it into an empty directory")
    rs.add_argument("--src", required=True)
    rs.add_argument("--data", required=True)
    rs.set_defaults(func=cmd_restore)

    td = sub.add_parser("tenant-delete", help="delete all of a tenant's data (offboarding)")
    td.add_argument("--data", default="data")
    td.add_argument("--tenant", required=True)
    td.add_argument("--confirm", required=True, help="repeat the tenant name")
    td.add_argument("--reason", required=True)
    td.set_defaults(func=cmd_tenant_delete)

    mo = sub.add_parser("monitor", help="read-only Moonraker printer monitor (warnings only)")
    mo.add_argument("--url", required=True)
    mo.add_argument("--interval", type=float, default=10.0)
    mo.add_argument("--samples", type=int, default=360)
    mo.set_defaults(func=cmd_monitor)

    sv = sub.add_parser("serve", help="run the web app")
    sv.add_argument("--data", default="data")
    sv.add_argument("--host", default="127.0.0.1")
    sv.add_argument("--port", type=int, default=8000)
    sv.set_defaults(func=cmd_serve)

    args = p.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
