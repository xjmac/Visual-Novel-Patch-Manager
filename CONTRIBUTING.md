# Contributing

## Setup

Python 3.10 through 3.14 can run the app and the tests.

```bash
git clone https://github.com/xjmac/Visual-Novel-Patch-Manager.git
cd Visual-Novel-Patch-Manager
python -m pip install -e ".[dev]"
```

`./start.sh` installs the runtime packages from `requirements.txt` into a repository-local `.venv`. That environment does not include pytest. `./install.sh` uses `~/.local/share/vnpm/venv` and also does not include pytest.

`uv.lock` pins the runtime dependencies and the dev extra. After a range change in `pyproject.toml`, refresh it with `uv lock`. CI runs `uv lock --check` with uv 0.13.1 and installs that locked set. `./start.sh` and `./install.sh` still install the runtime ranges and do not need uv.

## Checks

Ruff is limited to rules `E`, `F`, and `W`:

```bash
ruff check vnpatchmanager/ tests/
```

mypy checks `patch_execution`, `backup_manager`, `ipc_service`, and `patch_repository`. pyright checks the window and the cards:

```bash
mypy
pyright
```

LunaTranslator tests mock the GitHub releases API and never download the real zip.

CustomTkinter tests need a display. On a headless machine, `xvfb-run` provides one:

```bash
xvfb-run -a python -m pytest --cov=vnpatchmanager --cov-fail-under=80 tests/
```

CI runs those checks on Ubuntu 24.04 for Python 3.10 through 3.14.

## Commits

Use `type(scope): imperative` for the subject, for example `fix(patch): refuse a relative Proton library path`.

## Privacy

Read [PRIVACY.md](PRIVACY.md) before adding tests, fixtures, or docs. Use synthetic game titles and app ids, and placeholder paths such as `/home/deck/...`. Do not commit a Steam license dump, an owned-app list, a real home path, or a Steam account id.
