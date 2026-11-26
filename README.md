# 🌸 Visual Novel Patch Manager (VNPM)

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/python-3.10+-blue.svg)](https://www.python.org/downloads/)
[![Platform](https://img.shields.io/badge/platform-Linux%20%7C%20Steam%20Deck-informational.svg)]()

A lightweight, automated Visual Novel patch manager designed to streamline patch installation, backups, and VNDB metadata syncing on **Linux** and **Steam Deck**.

---

## ✨ Features

- **🎮 Automatic Steam Library Detection**
  - Scans Steam libraries across default paths, secondary storage, and microSD cards.
  - Full support for both native Linux Steam and Flatpak Steam installations.
  - Automatically identifies installed Visual Novels using `appmanifest` files and internal database matching.
  - The desktop window and Quick Access use one list. A Steam app appears when its VNDB record has `is_vn` and `has_18plus_en_patch`. A non-Steam shortcut appears when its normalized name is one of those titles. A patch file alone does not add a Steam game.

- **📖 VNDB Integration & Cover Art**
  - Matches Steam App IDs against VNDB (Visual Novel Database) metadata.
  - Automatically downloads and caches high-quality cover art and game information locally.

- **📁 Flexible Patch Sources (Local & SMB / Network Shares)**
  - Scan local directories or SMB network storage for patches.
  - Recursive search automatically pairs patch files/archives with your installed games.
  - The first `patch.json` for a Steam app id is kept. A later `patch.json`, RPA folder, engine payload, or archive does not replace it. Auto-detected names must match the normalized title, including part numbers. A partial title does not match.
  - Supports standard archive formats (`.zip`, `.rar`, `.7z`, `.tar`, `.tar.gz`, etc.). `7z` listings stop after 5 minutes and extracts after 15. An archive, or the tree it unpacks, is refused when it has more than 100,000 files or more than 32 GiB.

- **⚙️ Multi-Mode Patch Installer**
  - Direct file extraction & replacement for data/archive patches.
  - Wine/Proton execution support for Windows `.exe` patch installers. Proton runs only when the game record has an absolute Steam library path, and the prefix is `<library>/steamapps/compatdata/<app id>`.

- **🛡️ Built-in Backup & Rollback System**
  - Applies a patch to a full clone of the install, writes the backup only after every action succeeds, then swaps that checked tree into place.
  - The first successful patch stores a full copy of the game in `.backup` inside the install, on the same disk. Rollback uses that copy and does not re-download the game. Uninstalling the game in Steam deletes the copy. A later Steam install is a clean game and can be patched again.
  - Restore builds a checked tree beside the install and swaps it in only after the staged hashes match.
  - Keeps live saves: any path under `save`, `saves`, or `savedata`, and any `*.save` file, is copied from the running install and is left in place across rollback. A content directory whose name is `save` or `saves` is kept as well.
  - A failed copy, archive, or Inno action leaves the live install unchanged. A Proton or Wine installer is not confined and can write anywhere the user can write. Those outside writes stay if the swap is aborted.
  - Stopping the app while it is still staging can leave a `.vnpm-stage-*` directory beside the install. The next apply removes a leftover stage for that install. A stage left by a stopped restore remains until then.
  - A successful apply records the patch source path, the action list, and a sha256 of each source file in `.patch_applied.json`. An older tracking file, with none of those fields, still marks the install patched. A matching file size does not, and neither does `ReadMe-Install Instruction.txt`. Engine signature files such as `patch.rpa`, `adult.xp3`, and `patch.noa` still do.
  - Can ask Steam to validate the game's files when a local restore is not enough.

- **🎯 Non-Steam Shortcuts**
  - The installer adds VN Patch Manager itself as a non-Steam game, with portrait, wide capsule, hero, and icon art.
  - The app can also register a visual novel in Steam's `shortcuts.vdf`. The update is written to a temporary file and moved into place with `os.replace`. Steam rewrites `shortcuts.vdf` when it exits.

- **📱 Steam Deck & Touch-Friendly UI**
  - Modern, responsive dark UI built with CustomTkinter, including gamepad navigation in the desktop window.
  - Seamless operation in Steam Deck Desktop Mode, or launched via Game Mode as a non-Steam shortcut.

- **🔌 Game Mode Daemon**
  - `vnpm --daemon` (also `--service`) serves JSON-RPC on `~/.cache/vnpatchmanager/vnpm.sock`. That directory is mode `0700`. Long calls return a job id, and the client polls for the result. The daemon keeps at most 64 waiting jobs.
  - The Quick Access plugin lives in the standalone local project `decky-vnpm` (it is not published as a GitHub repository). The socket contract is in [docs/IPC.md](docs/IPC.md).

- **🎬 Codec Fixes**
  - Applies Proton video codec fixes for a Steam app from the desktop window or from the daemon.

- **🌙 Optional LunaTranslator launch**
  - Settings can download the official x64 [LunaTranslator](https://github.com/HIllya51/LunaTranslator) release (GPLv3) on request, verify its size and sha256 digest, and store it under `~/.local/share/vnpm/lunatranslator/`. It is not bundled, not a VNPM dependency, and is not downloaded until you ask.
  - A game page button starts the game and schedules LunaTranslator in that Proton prefix through `~/.local/share/vnpm/bin/luna-launch`. The button stays disabled until LunaTranslator is installed, `protontricks-launch` is on `PATH`, and a Proton prefix exists. VNPM does not install protontricks.
  - A separate per-game toggle can write a Steam launch option after a confirm dialog. VNPM copies the Steam config it is about to edit, keeps other launch-option text, and never adds a game to the library. Update keeps `userconfig`; remove asks before deleting it or clearing launch options.

---

## 🚀 Quick Start & Installation

### 1. One-Line Installer for Steam Deck & Linux Desktop (Recommended)

In Desktop Mode on your Steam Deck or Linux PC, open a terminal (Konsole) and run:

```bash
curl -sSL https://raw.githubusercontent.com/xjmac/Visual-Novel-Patch-Manager/main/install.sh | bash
```

**What this does automatically:**
- ✅ Sets up an isolated environment in `~/.local/share/vnpm/` (**100% persistent across SteamOS system updates**).
- ✅ Adds **VN Patch Manager** as a **Non-Steam Game in Steam Game Mode** with custom portrait capsule, wide capsule, hero banner, and app icon.
- ✅ Creates desktop and application menu launchers.
- ✅ Requires **zero sudo / root permissions**.

---

### 2. Manual / Development Installation

If you prefer to clone and develop locally:

```bash
# Clone repository
git clone https://github.com/xjmac/Visual-Novel-Patch-Manager.git
cd Visual-Novel-Patch-Manager

# Run local installer or start script
./install.sh
# or
./start.sh
```

`./start.sh` creates a repository-local `.venv`, installs `requirements.txt`, and forwards any extra arguments to the app (for example `./start.sh --list`). It does not install pytest. `uv.lock` pins the runtime packages and the dev extra. `./start.sh` and `./install.sh` still install the runtime ranges and do not use uv.

The installer puts `7z` and `innoextract` in `~/.local/share/vnpm/bin`. Settings, including an SMB password, are stored in `~/.config/vnpatchmanager/config.json` with mode `0600`. A save writes a temporary file in that directory, fsyncs it, and replaces `config.json`, so a crash mid-save leaves the previous settings. When the installed launcher has no terminal, it appends to `~/.local/share/vnpm/vnpm.log` and moves that file to `vnpm.log.1` once it is larger than 1 MiB. The desktop window names that log in the footer when its own output is not a terminal.

---

## 🗑️ Uninstallation

To cleanly remove VN Patch Manager and its shortcuts:

```bash
curl -sSL https://raw.githubusercontent.com/xjmac/Visual-Novel-Patch-Manager/main/uninstall.sh | bash
```

---

## ⌨️ Command Line

With the package installed, `vnpm` opens the CustomTkinter window. `python vnpatchmanager.py` does the same. `pyproject.toml` registers the `vnpm` console script as `vnpatchmanager:main`.

| Flag | Behavior |
|---|---|
| `--version`, `-V` | Print the version and exit |
| `--debug`, `-d` | Enable verbose debug logging |
| `--list`, `-l` | List detected visual novels and patch statuses without opening the window |
| `--daemon`, `--service` | Run the headless JSON-RPC daemon for the Quick Access plugin |
| `--sync-vndb` | Force-refresh the local VNDB database snapshot |
| `--export-licenses [FILE]` | Read Steam AppIDs from `FILE` (default `raw_licenses.txt`) and export names |
| `--output-file`, `-o FILE` | Output path for `--export-licenses` (default `my_steam_games.txt`) |

---

## IPC

`vnpm --daemon` (also `--service`) serves JSON-RPC 2.0 on
`~/.cache/vnpatchmanager/vnpm.sock`. The directory is mode `0700`. The socket is
mode `0600`; if chmod fails, the server logs the failure and keeps listening.
One request line, one response line.

- Immediate: `get_status` returns `{status, app_name, version, mode, local_path, steam_root}`.
- Job methods return `{job_id, method, status: "queued"}` and do not wait: `scan_games` (no params); `apply_patch`, `restore_backup`, `restore_via_steam`, and `fix_codecs` with `{app_id}` as a string. Socket callers pass only `app_id`.
- `get_job` with `{job_id}` returns `{job_id, method, status, result, error, logs}`. `list_jobs` returns those records. Status values include `queued`, `succeeded`, `failed`, and `missing`.
- Waiting jobs are capped at 64. A running job does not take a slot. The next long call raises `job queue is full` and stores nothing. Finished jobs are capped at 64.
- `stop` shuts the server down.

The full contract is in [docs/IPC.md](docs/IPC.md). The Quick Access plugin that uses it lives in the standalone local project `decky-vnpm`.

---

## 🛠️ Project Structure

```text
Visual-Novel-Patch-Manager/
├── vnpatchmanager/           # Core application package
│   ├── gui/                  # CustomTkinter window, gamepad navigation, modals
│   ├── cli.py                # vnpm entry: GUI, --list, --daemon, VNDB, licenses
│   ├── ipc_service.py        # JSON-RPC daemon and job queue
│   ├── patch_execution.py    # Staging apply, confinement, Proton, Steam verify
│   ├── backup_manager.py     # Save-safe restore and interrupted-swap recovery
│   ├── non_steam_manager.py  # shortcuts.vdf registration
│   ├── codec_fixer.py        # Proton video codec fixes
│   ├── luna.py               # Optional LunaTranslator download, wrapper, and launch
│   ├── steam_launch_options.py  # Confirm-gated Steam LaunchOptions edits
│   ├── steam_scanner.py      # Steam library and game manifest detection
│   ├── vndb_scanner.py       # VNDB database matching and metadata lookup
│   ├── patch_repository.py   # Local and SMB patch discovery
│   └── cover_art_manager.py  # Local caching and fetching of game cover art
├── scripts/                  # add_to_steam.py and VNDB/license helpers
├── tests/                    # Automated unit and integration tests
├── docs/IPC.md               # JSON-RPC socket contract for vnpm --daemon
├── install.sh                # User install into ~/.local/share/vnpm/venv
├── uninstall.sh              # Remove the app, venv, and Steam shortcuts
├── start.sh                  # Dev launcher; creates .venv from requirements.txt
├── pyproject.toml            # Package metadata, vnpm script, dev extra
├── uv.lock                   # Pinned runtime and dev dependencies
├── requirements.txt          # Runtime dependencies only
├── vnpatchmanager.py         # Main entry point script
├── LICENSE                   # MIT License
└── README.md                 # Project documentation
```

---

## 🧪 Running Tests

`./start.sh` creates `.venv` and installs runtime packages from `requirements.txt`. That environment does not include pytest. `./install.sh` uses `~/.local/share/vnpm/venv` and also does not include pytest.

Install the `dev` extra (pytest, pytest-cov, ruff, mypy, and pyright), then run the suite with the same interpreter. Python 3.10 through 3.14 are supported. CustomTkinter tests need a display; on a headless machine, `xvfb-run` provides one. CI on Ubuntu 24.04 installs the locked dev set from `uv.lock`, runs this suite for Python 3.10 through 3.14, checks `vnpatchmanager/` and `tests/` with Ruff rules `E`, `F`, and `W`, runs mypy on `patch_execution`, `backup_manager`, `ipc_service`, and `patch_repository`, and runs pyright on the window and the cards:

```bash
python -m pip install -e ".[dev]"
xvfb-run -a python -m pytest --cov=vnpatchmanager --cov-fail-under=80 tests/
```

---

## 📄 License

This project is licensed under the [MIT License](LICENSE) — see the LICENSE file for details.

Optional LunaTranslator support downloads the official binaries from
[HIllya51/LunaTranslator](https://github.com/HIllya51/LunaTranslator), which is GPLv3.
VNPM does not vendor that project. The copy under `~/.local/share/vnpm/lunatranslator/`
is separate from this MIT-licensed tree.
