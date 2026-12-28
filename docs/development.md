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

## Flatpak

`flatpak/` contains everything for the Flatpak. Publishing a release on GitHub
starts `.github/workflows/flatpak.yml`, which builds it and adds it to the
release. Before that, `version` in `pyproject.toml` and the newest `<release>` in
the metainfo file must match the tag, otherwise the build stops.

To build it locally:

```bash
flatpak-builder --user --install --force-clean --install-deps-from=flathub \
    flatpak-build flatpak/io.github.vaultecki.SplitP2P.yml
```

The build has no network access. All Python packages with their checksums are in
`flatpak/python-packages.json`. After a change of the dependencies, or to get
security updates, write it anew:

```bash
flatpak run --share=network --filesystem="$PWD" --command=python3 \
    org.freedesktop.Sdk//26.08 flatpak/update_packages.py
```

**Licenses.** `collect_licenses.py` puts the license texts of all packages into the
Flatpak and stops the build if one is missing; then add it to `flatpak/licenses/`.
Look at the license of every new package. Under LGPL or MPL, compiled packages
need their source code in the Flatpak, see `WITH_SOURCE` in `update_packages.py`
and `zeroconf` in the manifest. Don't use wheels with other libraries inside
without checking these, too.

## Testing with two devices

[manual-p2p-test-checklist.md](manual-p2p-test-checklist.md) lists what the
automated tests can't cover: real networks, firewalls and routers.
