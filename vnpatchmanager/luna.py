"""Optional LunaTranslator download, wrapper, and launch helpers.

LunaTranslator is not a VNPM dependency and is not bundled. Nothing here
touches the network until the user asks to install or update it.
"""

from __future__ import annotations

import hashlib
import logging
import os
import shutil
import stat
import subprocess
import zipfile
from pathlib import Path
from typing import Any, Callable, Dict, Mapping, Optional

import requests

from .codec_fixer import CodecFixer
from .exceptions import LunaError, PatchSecurityError
from .patch_execution import PatchExecutionEngine
from .utils import is_mocked
from .version import APP_VERSION

logger = logging.getLogger(__name__)

GITHUB_RELEASES_URL = "https://api.github.com/repos/HIllya51/LunaTranslator/releases/latest"
LUNA_PROJECT_URL = "https://github.com/HIllya51/LunaTranslator"
LUNA_ASSET_NAME = "LunaTranslator_x64.zip"
LUNA_EXE_RELATIVE = Path("LunaTranslator_x64") / "LunaTranslator.exe"
LUNA_USERCONFIG_RELATIVE = Path("LunaTranslator_x64") / "userconfig"
LUNA_HTTP_TIMEOUT = 30
LUNA_DOWNLOAD_TIMEOUT = 120

WRAPPER_NAME = "luna-launch"

# Steam launch-option wrapper. Default LUNA_EXE is the VNPM-managed install.
WRAPPER_SCRIPT = r"""#!/usr/bin/env bash
# luna-launch: Steam launch-option wrapper that starts LunaTranslator in the
# game's own Proton prefix. Written by VNPM; LunaTranslator is optional (GPLv3).
#
# Steam launch options:   "/path/to/luna-launch" %command%
#
# Optional environment:
#   LUNA_DELAY=8      seconds to wait after the game starts (default 8)
#   LUNA_EXE=/path    LunaTranslator.exe to use
#   LUNA_OFF=1        just run the game, no LunaTranslator
#   LUNA_DRY_RUN=1    print what would run, start nothing
#   VNPM_SHARE_DIR    VNPM data dir (default: ${XDG_DATA_HOME:-$HOME/.local/share}/vnpm)
set -u

_VNPM_SHARE="${VNPM_SHARE_DIR:-${XDG_DATA_HOME:-$HOME/.local/share}/vnpm}"
LUNA_EXE="${LUNA_EXE:-$_VNPM_SHARE/lunatranslator/LunaTranslator_x64/LunaTranslator.exe}"
LUNA_DELAY="${LUNA_DELAY:-8}"
LOG="${XDG_CACHE_HOME:-$HOME/.cache}/luna-launch.log"
mkdir -p "$(dirname "$LOG")"
log() { printf '%s %s\n' "$(date '+%F %T')" "$*" >>"$LOG"; }

usage() {
    echo "Usage: luna-launch %command%  (as a Steam launch option)" >&2
    echo "       luna-launch --steam-appid <id>  (start a Steam game, then LunaTranslator)" >&2
    exit 2
}

print_plan() {
    echo "game:  $1"
    echo "appid: ${2:-<none>}"
    echo "luna:  protontricks-launch --appid ${2:-?} $LUNA_EXE (after ${LUNA_DELAY}s)"
}

appid_from_prefix() {
    if [[ -n "${STEAM_COMPAT_DATA_PATH:-}" ]]; then
        basename "$STEAM_COMPAT_DATA_PATH"
    fi
}

start_luna_later() {
    local game_pid="$1"
    local appid="$2"
    (
        sleep "$LUNA_DELAY"
        kill -0 "$game_pid" 2>/dev/null || exit 0
        exec env -u LD_PRELOAD protontricks-launch --appid "$appid" "$LUNA_EXE"
    ) >>"$LOG" 2>&1 &
    echo $!
}

close_luna() {
    local luna_pid="$1"
    if [[ -n "$luna_pid" ]]; then
        kill "$luna_pid" 2>/dev/null || true
        pkill -f "LunaTranslator.*\.exe" 2>/dev/null || true
        log "LunaTranslator closed"
    fi
}

if [[ $# -eq 0 ]]; then
    usage
fi

if [[ "${1:-}" == "--steam-appid" ]]; then
    if [[ $# -lt 2 ]]; then
        usage
    fi
    appid="$2"
    steam_uri="steam steam://rungameid/${appid}"
    if [[ "${LUNA_DRY_RUN:-0}" == 1 ]]; then
        print_plan "$steam_uri" "$appid"
        exit 0
    fi
    if [[ "${LUNA_OFF:-0}" == 1 ]]; then
        if command -v steam >/dev/null; then
            exec steam "steam://rungameid/${appid}"
        fi
        exec xdg-open "steam://rungameid/${appid}"
    fi
    if command -v steam >/dev/null; then
        steam "steam://rungameid/${appid}" &
    else
        xdg-open "steam://rungameid/${appid}" &
    fi
    helper_pid=$!
    log "steam uri started (pid $helper_pid, appid $appid)"
    prefix="${STEAM_COMPAT_DATA_PATH:-}"
    game_pid=""
    if [[ -n "$prefix" ]] && command -v pgrep >/dev/null; then
        n=0
        while [[ $n -lt 90 ]]; do
            if pgrep -af wineserver 2>/dev/null | grep -F "$prefix" >/dev/null; then
                game_pid=$(pgrep -n wineserver 2>/dev/null || true)
                break
            fi
            sleep 1
            n=$((n + 1))
        done
    fi
    luna_pid=""
    if [[ ! "$appid" =~ ^[0-9]+$ ]]; then
        log "no Proton prefix (app id not numeric), skipping LunaTranslator"
    elif [[ ! -f "$LUNA_EXE" ]]; then
        log "LunaTranslator not found at $LUNA_EXE"
    elif ! command -v protontricks-launch >/dev/null; then
        log "protontricks-launch not installed"
    elif [[ -z "$game_pid" ]]; then
        log "game process not found, skipping LunaTranslator"
    else
        luna_pid="$(start_luna_later "$game_pid" "$appid")"
        log "LunaTranslator scheduled (pid $luna_pid)"
        if [[ -n "$prefix" ]] && command -v pgrep >/dev/null; then
            while pgrep -af wineserver 2>/dev/null | grep -F "$prefix" >/dev/null; do
                sleep 2
            done
        else
            wait "$helper_pid" || true
        fi
        log "game exited"
        close_luna "$luna_pid"
        exit 0
    fi
    wait "$helper_pid" || true
    close_luna "$luna_pid"
    exit 0
fi

if [[ "${LUNA_OFF:-0}" == 1 ]]; then
    exec "$@"
fi

appid="$(appid_from_prefix)"

if [[ "${LUNA_DRY_RUN:-0}" == 1 ]]; then
    print_plan "$*" "$appid"
    exit 0
fi

"$@" &
game_pid=$!
log "game started (pid $game_pid, appid ${appid:-none})"

luna_pid=""
if [[ ! "$appid" =~ ^[0-9]+$ ]]; then
    log "no Proton prefix (STEAM_COMPAT_DATA_PATH unset), skipping LunaTranslator"
elif [[ ! -f "$LUNA_EXE" ]]; then
    log "LunaTranslator not found at $LUNA_EXE"
elif ! command -v protontricks-launch >/dev/null; then
    log "protontricks-launch not installed"
else
    luna_pid="$(start_luna_later "$game_pid" "$appid")"
    log "LunaTranslator scheduled (pid $luna_pid)"
fi

wait "$game_pid"
status=$?
log "game exited ($status)"
close_luna "$luna_pid"
exit "$status"
"""


def vnpm_share_dir(share_dir: Optional[Path] = None) -> Path:
    """VNPM data directory. ``VNPM_SHARE_DIR`` overrides the default for tests."""
    if share_dir is not None:
        return Path(share_dir)
    override = os.environ.get("VNPM_SHARE_DIR")
    if override:
        return Path(override)
    return Path.home() / ".local" / "share" / "vnpm"


def luna_install_dir(share_dir: Optional[Path] = None) -> Path:
    return vnpm_share_dir(share_dir) / "lunatranslator"


def luna_exe_path(share_dir: Optional[Path] = None) -> Path:
    return luna_install_dir(share_dir) / LUNA_EXE_RELATIVE


def luna_userconfig_path(share_dir: Optional[Path] = None) -> Path:
    return luna_install_dir(share_dir) / LUNA_USERCONFIG_RELATIVE


def luna_wrapper_path(share_dir: Optional[Path] = None) -> Path:
    return vnpm_share_dir(share_dir) / "bin" / WRAPPER_NAME


def luna_is_installed(share_dir: Optional[Path] = None) -> bool:
    return luna_exe_path(share_dir).is_file()


def protontricks_launch_path() -> Optional[str]:
    return shutil.which("protontricks-launch")


def protontricks_available() -> bool:
    return protontricks_launch_path() is not None


def find_compatdata_path(
    app_id: str,
    game_data: Optional[Mapping[str, Any]] = None,
) -> Optional[Path]:
    """Return the Proton prefix directory (``compatdata/<appid>``) when it exists."""
    if not str(app_id).isdigit():
        return None
    candidates = []
    if game_data:
        library = game_data.get("library_path")
        if library:
            candidates.append(Path(library) / "steamapps" / "compatdata" / str(app_id))
    try:
        pfx = CodecFixer.find_game_prefix(str(app_id))
    except Exception as exc:
        logger.debug("Proton prefix lookup failed for %s: %s", app_id, exc)
        pfx = None
    if pfx is not None:
        candidates.append(Path(pfx).parent)
    seen = set()
    for path in candidates:
        resolved = path
        if resolved in seen:
            continue
        seen.add(resolved)
        if resolved.is_dir():
            return resolved
    return None


def can_launch_with_luna(
    app_id: str,
    game_data: Optional[Mapping[str, Any]] = None,
    *,
    share_dir: Optional[Path] = None,
) -> bool:
    """True when the game-detail Luna launch button should be enabled."""
    if not luna_is_installed(share_dir):
        return False
    if not protontricks_available():
        return False
    if not str(app_id).isdigit():
        return False
    if find_compatdata_path(str(app_id), game_data) is None:
        return False
    return True


def launch_disabled_reason(
    app_id: str,
    game_data: Optional[Mapping[str, Any]] = None,
    *,
    share_dir: Optional[Path] = None,
) -> str:
    if not luna_is_installed(share_dir):
        return "Install LunaTranslator in Settings first."
    if not protontricks_available():
        return "protontricks-launch was not found. Install protontricks to launch LunaTranslator."
    if not str(app_id).isdigit():
        return "This game has no Proton app id."
    if find_compatdata_path(str(app_id), game_data) is None:
        return "No Proton prefix yet. Launch the game once through Steam first."
    return ""


def installed_record(config: Optional[Mapping[str, Any]] = None, share_dir: Optional[Path] = None) -> Dict[str, Any]:
    """Return the optional ``luna`` config dict, or a status derived from disk."""
    record: Dict[str, Any] = {}
    if config:
        stored = config.get("luna")
        if isinstance(stored, dict):
            record = dict(stored)
    record["installed"] = luna_is_installed(share_dir)
    record.setdefault("path", str(luna_install_dir(share_dir)))
    record.setdefault("exe", str(luna_exe_path(share_dir)))
    record.setdefault("wrapper", str(luna_wrapper_path(share_dir)))
    return record


def write_wrapper(share_dir: Optional[Path] = None) -> Path:
    """Install the bash wrapper under the VNPM bin directory."""
    dest = luna_wrapper_path(share_dir)
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(WRAPPER_SCRIPT, encoding="utf-8")
    dest.chmod(dest.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return dest


def _github_headers() -> Dict[str, str]:
    return {
        "Accept": "application/vnd.github+json",
        "User-Agent": f"VNPM/{APP_VERSION} (+https://github.com/xjmac/Visual-Novel-Patch-Manager)",
        "X-GitHub-Api-Version": "2022-11-28",
    }


def _http_get(url: str, *, stream: bool = False, timeout: int = LUNA_HTTP_TIMEOUT) -> Any:
    client = requests if is_mocked(requests.get) else requests
    return client.get(url, headers=_github_headers(), timeout=timeout, stream=stream)


def parse_asset_digest(digest: Any) -> str:
    """Return a lowercase sha256 hex digest from a GitHub asset ``digest`` field."""
    if not isinstance(digest, str) or not digest.strip():
        raise LunaError("Release asset is missing a checksum digest")
    algo, sep, hexdigest = digest.strip().partition(":")
    if sep != ":" or algo.lower() != "sha256":
        raise LunaError("Release asset digest is not a sha256 checksum")
    hexdigest = hexdigest.lower()
    if len(hexdigest) != 64:
        raise LunaError("Release asset digest is not a sha256 checksum")
    try:
        int(hexdigest, 16)
    except ValueError as exc:
        raise LunaError("Release asset digest is not a sha256 checksum") from exc
    return hexdigest


def fetch_release_asset() -> Dict[str, Any]:
    """Read the official x64 zip from the GitHub releases API. Does not download the zip."""
    try:
        response = _http_get(GITHUB_RELEASES_URL, timeout=LUNA_HTTP_TIMEOUT)
        response.raise_for_status()
        payload = response.json()
    except LunaError:
        raise
    except Exception as exc:
        raise LunaError(f"Failed to read LunaTranslator releases: {exc}") from exc
    if not isinstance(payload, dict):
        raise LunaError("LunaTranslator release metadata was not an object")
    assets = payload.get("assets") or []
    asset = None
    for item in assets:
        if isinstance(item, dict) and item.get("name") == LUNA_ASSET_NAME:
            asset = item
            break
    if asset is None:
        raise LunaError(f"Release has no {LUNA_ASSET_NAME} asset")
    size = asset.get("size")
    if not isinstance(size, int) or size <= 0:
        raise LunaError("Release asset size is missing")
    digest = parse_asset_digest(asset.get("digest"))
    url = asset.get("browser_download_url")
    if not isinstance(url, str) or not url.startswith("https://"):
        raise LunaError("Release asset download URL is missing")
    tag = str(payload.get("tag_name") or payload.get("name") or "").strip()
    return {
        "name": LUNA_ASSET_NAME,
        "size": size,
        "sha256": digest,
        "url": url,
        "tag": tag,
        "version": tag,
    }


def _download_verified_zip(url: str, dest: Path, *, size: int, sha256: str) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    hasher = hashlib.sha256()
    total = 0
    try:
        response = _http_get(url, stream=True, timeout=LUNA_DOWNLOAD_TIMEOUT)
        response.raise_for_status()
        with open(dest, "wb") as handle:
            for chunk in response.iter_content(chunk_size=1024 * 1024):
                if not chunk:
                    continue
                handle.write(chunk)
                hasher.update(chunk)
                total += len(chunk)
            handle.flush()
            os.fsync(handle.fileno())
    except LunaError:
        if dest.exists():
            dest.unlink()
        raise
    except Exception as exc:
        if dest.exists():
            dest.unlink()
        raise LunaError(f"Failed to download LunaTranslator: {exc}") from exc
    if total != size:
        dest.unlink(missing_ok=True)
        raise LunaError("Downloaded LunaTranslator zip size does not match the release asset")
    if hasher.hexdigest() != sha256:
        dest.unlink(missing_ok=True)
        raise LunaError("Downloaded LunaTranslator zip checksum does not match the release asset")


def _extract_luna_zip(archive: Path, dest: Path) -> None:
    dest.mkdir(parents=True, exist_ok=True)
    try:
        with zipfile.ZipFile(archive, "r") as zf:
            PatchExecutionEngine._safe_extract_zip(zf, dest)
    except PatchSecurityError as exc:
        raise LunaError(f"LunaTranslator zip was refused: {exc}") from exc
    except LunaError:
        raise
    except Exception as exc:
        raise LunaError(f"Failed to extract LunaTranslator: {exc}") from exc
    exe = dest / LUNA_EXE_RELATIVE
    if not exe.is_file():
        raise LunaError("LunaTranslator zip did not contain LunaTranslator_x64/LunaTranslator.exe")


def _preserve_userconfig(install_dir: Path, staging: Path) -> None:
    src = install_dir / LUNA_USERCONFIG_RELATIVE
    dest = staging / LUNA_USERCONFIG_RELATIVE
    if not src.exists():
        return
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists():
        shutil.rmtree(dest)
    shutil.copytree(src, dest, symlinks=True)


def _replace_install_dir(install_dir: Path, staging: Path) -> None:
    install_dir.parent.mkdir(parents=True, exist_ok=True)
    old = install_dir.with_name(install_dir.name + ".vnpm-old")
    if old.exists():
        shutil.rmtree(old)
    replaced = False
    try:
        if install_dir.exists():
            install_dir.rename(old)
            replaced = True
        staging.rename(install_dir)
    except Exception:
        if replaced and old.exists() and not install_dir.exists():
            old.rename(install_dir)
        raise
    if old.exists():
        shutil.rmtree(old, ignore_errors=True)


def install_luna(
    *,
    share_dir: Optional[Path] = None,
    config: Optional[Dict[str, Any]] = None,
    preserve_userconfig: bool = False,
    log_callback: Optional[Callable[[str], None]] = None,
) -> Dict[str, Any]:
    """Download, verify, and extract the official x64 zip into the VNPM data dir."""
    def log(message: str) -> None:
        logger.info(message)
        if log_callback:
            log_callback(message)

    share = vnpm_share_dir(share_dir)
    install_dir = luna_install_dir(share)
    staging = share / "lunatranslator.vnpm-partial"
    archive = share / "lunatranslator.vnpm-download.zip"
    log("Looking up the official LunaTranslator release")
    asset = fetch_release_asset()
    try:
        log(f"Downloading {asset['name']} ({asset['tag'] or 'latest'})")
        _download_verified_zip(asset["url"], archive, size=asset["size"], sha256=asset["sha256"])
        if staging.exists():
            shutil.rmtree(staging)
        staging.mkdir(parents=True, exist_ok=True)
        log("Verifying and extracting LunaTranslator")
        _extract_luna_zip(archive, staging)
        if preserve_userconfig:
            _preserve_userconfig(install_dir, staging)
        _replace_install_dir(install_dir, staging)
        write_wrapper(share)
    finally:
        if archive.exists():
            archive.unlink()
        if staging.exists():
            shutil.rmtree(staging, ignore_errors=True)

    info = {
        "installed": True,
        "version": asset.get("tag") or "",
        "tag": asset.get("tag") or "",
        "path": str(install_dir),
        "exe": str(luna_exe_path(share)),
        "wrapper": str(luna_wrapper_path(share)),
        "asset": LUNA_ASSET_NAME,
        "sha256": asset["sha256"],
        "size": asset["size"],
        "project_url": LUNA_PROJECT_URL,
        "license": "GPL-3.0",
    }
    if config is not None:
        config["luna"] = info
    log(f"LunaTranslator {info['version'] or 'release'} installed")
    return info


def update_luna(
    *,
    share_dir: Optional[Path] = None,
    config: Optional[Dict[str, Any]] = None,
    log_callback: Optional[Callable[[str], None]] = None,
) -> Dict[str, Any]:
    """Re-download the official zip and keep an existing ``userconfig`` directory."""
    return install_luna(
        share_dir=share_dir,
        config=config,
        preserve_userconfig=True,
        log_callback=log_callback,
    )


def remove_luna(
    *,
    share_dir: Optional[Path] = None,
    config: Optional[Dict[str, Any]] = None,
    wipe_userconfig: bool = False,
) -> Dict[str, Any]:
    """Delete the managed install. ``userconfig`` is kept unless ``wipe_userconfig`` is true."""
    share = vnpm_share_dir(share_dir)
    install_dir = luna_install_dir(share)
    wrapper = luna_wrapper_path(share)
    kept_userconfig = False
    if install_dir.exists():
        userconfig = install_dir / LUNA_USERCONFIG_RELATIVE
        saved = share / "lunatranslator-userconfig.vnpm-keep"
        if not wipe_userconfig and userconfig.exists():
            if saved.exists():
                shutil.rmtree(saved)
            saved.parent.mkdir(parents=True, exist_ok=True)
            shutil.copytree(userconfig, saved, symlinks=True)
            kept_userconfig = True
        shutil.rmtree(install_dir)
        if kept_userconfig and saved.exists():
            restore = luna_userconfig_path(share)
            restore.parent.mkdir(parents=True, exist_ok=True)
            shutil.copytree(saved, restore, symlinks=True)
            shutil.rmtree(saved, ignore_errors=True)
        elif saved.exists():
            shutil.rmtree(saved, ignore_errors=True)
    if wrapper.exists() or wrapper.is_symlink():
        wrapper.unlink()
    if config is not None:
        if wipe_userconfig or not kept_userconfig:
            config.pop("luna", None)
        else:
            config["luna"] = {
                "installed": False,
                "path": str(install_dir),
                "userconfig": str(luna_userconfig_path(share)),
            }
    return {"removed": True, "kept_userconfig": kept_userconfig}


def launch_game_with_luna(
    app_id: str,
    game_data: Optional[Mapping[str, Any]] = None,
    *,
    share_dir: Optional[Path] = None,
    dry_run: bool = False,
) -> Any:
    """Start the game through the VNPM wrapper and schedule LunaTranslator."""
    if not can_launch_with_luna(app_id, game_data, share_dir=share_dir) and not dry_run:
        raise LunaError(launch_disabled_reason(app_id, game_data, share_dir=share_dir) or "Cannot launch with LunaTranslator")
    if not luna_is_installed(share_dir):
        raise LunaError("LunaTranslator is not installed")
    prefix = find_compatdata_path(str(app_id), game_data)
    wrapper = luna_wrapper_path(share_dir)
    if not wrapper.is_file():
        write_wrapper(share_dir)
    env = os.environ.copy()
    env["LUNA_EXE"] = str(luna_exe_path(share_dir))
    env["VNPM_SHARE_DIR"] = str(vnpm_share_dir(share_dir))
    if prefix is not None:
        env["STEAM_COMPAT_DATA_PATH"] = str(prefix)
    if dry_run:
        env["LUNA_DRY_RUN"] = "1"
    command = [str(wrapper), "--steam-appid", str(app_id)]
    if dry_run:
        return subprocess.run(command, env=env, capture_output=True, text=True, check=False)
    if not protontricks_available():
        raise LunaError("protontricks-launch was not found")
    if prefix is None or not str(app_id).isdigit():
        raise LunaError("No Proton prefix / app id")
    return subprocess.Popen(command, env=env, start_new_session=True)


def wrapper_launch_option(wrapper_path: Optional[Path] = None, share_dir: Optional[Path] = None) -> str:
    """Steam launch-option text that invokes the VNPM wrapper around ``%command%``."""
    path = wrapper_path or luna_wrapper_path(share_dir)
    return f'"{path}" %command%'
