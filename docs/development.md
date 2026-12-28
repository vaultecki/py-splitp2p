# Development

## Setup

```bash
pip install -e ".[dev]"
pre-commit install                       # runs ruff + mypy on every commit
pre-commit install --hook-type pre-push  # runs pytest before every push
```

Ruff and mypy are configured in `pyproject.toml` (`[tool.ruff]`, `[tool.mypy]`).
pytest runs on push rather than on every commit since the suite drives real
Tkinter widgets and is slow enough to be annoying mid-edit; ruff/mypy stay on
commit since they're fast. To run everything these hooks run, manually:

```bash
ruff check . && ruff format --check .
mypy .
pytest
```

`tests/test_smoke_app.py` lets the real app sync with a second device over
the real network. It also fetches exchange rates, so it is excluded from the
default `pytest` run and the pre-push hook; run it explicitly with
`pytest -m smoke` before relying on a release.

`tests/data/test-vectors.json` comes from the Rust version and must not be
edited: it pins down keys, encodings, signatures and splits byte by byte.

The same four checks run in CI on every push/PR to `main`
(`.github/workflows/ci.yml`).

## Testing with two devices

[manual-p2p-test-checklist.md](manual-p2p-test-checklist.md) lists what the
automated tests can't cover: real networks, firewalls and routers.
