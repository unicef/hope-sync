# Contributing

```bash
git clone https://github.com/unicef/hope-sync.git
cd hope-sync
uv sync
uv run pre-commit install
```

| Task | Command |
|---|---|
| Tests | `uv run pytest` |
| Lint (pre-commit hooks) | `uv run tox -e lint` |
| Types | `uv run tox -e mypy` |
| Docs | `uv run tox -e docs`, or `uv run mkdocs serve` |

Tests run on SQLite against the models in `tests/_demoapp/demo`. Sample mappings are in
`tests/_demoapp/demo/mappings.py` and a fake client in `tests/_demoapp/demo/clients.py`.

Rules:

- The library must not name any concrete model or field of an application. Names come from mappings.
- Keep the layering enforced by import-linter (`.importlinter`): `engine` → `registry` → `resolver` → `mapping`
  → `protocols` → `logs` → `types` → `exceptions`.
- Branches: `feature/<ticket>-short-description` or `bugfix/<ticket>-short-description`, PR against `develop`.
  Commits start with `feat:` / `fix:` / `chore:`.
- Releases are tagged `X.Y.Z`; the version comes from the tag (hatch-vcs).
