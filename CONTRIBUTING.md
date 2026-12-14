# Contributing

Thank you for your interest. Please read this before you open a pull request.

## License of contributions (required)

This project is released under the PolyForm Noncommercial License 1.0.0, and
TLA also offers it under separate commercial licenses. For this dual licensing
to work, every contribution must come with the following grant. Opening a pull
request means you agree to it:

> I certify that I wrote this contribution or otherwise have the right to submit
> it, and I grant TLA a perpetual, worldwide, non-exclusive, royalty-free,
> irrevocable license to use, reproduce, modify, sublicense and distribute the
> contribution under any license terms, including commercial terms. I also
> license it to everyone else under the PolyForm Noncommercial License 1.0.0.

Sign off each commit (`git commit -s`) to confirm the grant.

## Data and dependency rules

- Never commit customer drawings, CAD, measurements or other confidential
  material, even if anonymized. Use `manufac synth` fixtures instead.
- Add every new dataset, model weight or third-party tool to
  `registry/assets.toml` before you use it. CI runs `manufac license-gate`.
- Do not add AGPL code or dependencies, and do not call AGPL tools as a service.
- Do not add any endpoint or code path that writes to a machine (G-code upload,
  printer or CNC control).

## Development

```bash
pip install -e ".[dev]"
```

```bash
ruff check . && manufac schema --check && manufac license-gate && pytest
```

If you change any MIR model, run `manufac schema` and commit the updated file in
`schemas/`.
