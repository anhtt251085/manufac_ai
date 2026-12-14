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

    args = p.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
