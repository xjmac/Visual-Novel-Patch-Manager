"""Edit Steam LaunchOptions on games and shortcuts that already exist.

This module never registers a Steam game or creates a shortcut. Writes are
atomic. A timestamped backup is taken of any file that is about to be replaced,
and a file that will not parse is left unchanged.
"""

from __future__ import annotations

import logging
import os
import re
import shutil
import time
from io import StringIO
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

try:
    import vdf
except ImportError:
    vdf = None

from .exceptions import LunaError, ShortcutsVdfError
from .shortcuts_vdf import load_shortcuts_vdf, write_shortcuts_vdf

logger = logging.getLogger(__name__)

_WRAPPER_COMMAND = "%command%"


def find_steam_userdata_dirs(steam_root: Optional[Path] = None) -> List[Path]:
    """Discover Steam profile directories (native and Flatpak), matching add_to_steam."""
    home = Path.home()
    roots: List[Path] = []
    if steam_root is not None:
        roots.append(Path(steam_root) / "userdata")
    roots.extend(
        [
            home / ".steam" / "steam" / "userdata",
            home / ".steam" / "root" / "userdata",
            home / ".local" / "share" / "Steam" / "userdata",
            home / ".var" / "app" / "com.valvesoftware.Steam" / ".steam" / "steam" / "userdata",
            home / ".var" / "app" / "com.valvesoftware.Steam" / ".local" / "share" / "Steam" / "userdata",
        ]
    )
    found: List[Path] = []
    for userdata in roots:
        if not userdata.is_dir():
            continue
        for user_dir in userdata.iterdir():
            if not user_dir.is_dir() or not user_dir.name.isdigit() or user_dir.name == "0":
                continue
            if user_dir not in found:
                found.append(user_dir)
    return found


def resolve_userdata_dirs(
    steam_root: Optional[Path] = None,
    userdata_dirs: Optional[Sequence[Path]] = None,
) -> List[Path]:
    if userdata_dirs is not None:
        return [Path(path) for path in userdata_dirs]
    return find_steam_userdata_dirs(steam_root)


def wrapper_token(wrapper_path: Path) -> str:
    return f'"{wrapper_path}"'


def launch_options_have_wrapper(text: str, wrapper_path: Path) -> bool:
    return str(wrapper_path) in (text or "")


def insert_wrapper(text: str, wrapper_path: Path) -> str:
    """Put the VNPM wrapper immediately before ``%command%``, keeping other tokens."""
    token = wrapper_token(wrapper_path)
    raw = (text or "").strip()
    if str(wrapper_path) in raw:
        return raw
    if _WRAPPER_COMMAND in raw:
        return raw.replace(_WRAPPER_COMMAND, f"{token} {_WRAPPER_COMMAND}", 1)
    if not raw:
        return f"{token} {_WRAPPER_COMMAND}"
    return f"{token} {raw}"


def strip_wrapper(text: str, wrapper_path: Path) -> str:
    """Remove only the VNPM wrapper path. Other launch-option text stays."""
    raw = text or ""
    token = str(wrapper_path)
    patterns = [
        rf'"{re.escape(token)}"',
        rf"'{re.escape(token)}'",
        re.escape(token),
    ]
    result = raw
    for pattern in patterns:
        result = re.sub(rf"\s*{pattern}\s*", " ", result)
    result = re.sub(r"\s+", " ", result).strip()
    if result in ("", _WRAPPER_COMMAND):
        return ""
    return result


def backup_steam_file(path: Path) -> Path:
    """Copy ``path`` to a timestamped sibling ``*.vnpm-<stamp>.bak``."""
    path = Path(path)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    backup = path.with_name(f"{path.name}.vnpm-{stamp}.bak")
    extra = 1
    while backup.exists():
        backup = path.with_name(f"{path.name}.vnpm-{stamp}-{extra}.bak")
        extra += 1
    shutil.copy2(path, backup)
    return backup


def _atomic_write_text(path: Path, text: str) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_name(path.name + ".vnpm-partial")
    try:
        handle_fd = os.open(partial, os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o644)
        with os.fdopen(handle_fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(partial, path)
    finally:
        if partial.exists():
            try:
                partial.unlink()
            except OSError:
                pass


def _parse_localconfig(raw: bytes) -> Dict[str, Any]:
    if vdf is None:
        raise LunaError("vdf module not available")
    try:
        parsed = vdf.loads(raw.decode("utf-8-sig"))
    except Exception as exc:
        raise LunaError(f"Failed to parse localconfig.vdf: {exc}") from exc
    if not isinstance(parsed, dict):
        raise LunaError("localconfig.vdf is not a dictionary")
    store = parsed.get("UserLocalConfigStore")
    if not isinstance(store, dict):
        raise LunaError("localconfig.vdf is missing UserLocalConfigStore")
    return parsed


def _dump_localconfig(data: Dict[str, Any]) -> str:
    if vdf is None:
        raise LunaError("vdf module not available")
    buffer = StringIO()
    vdf.dump(data, buffer, pretty=True)
    return buffer.getvalue()


def _steam_apps(data: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    store = data.get("UserLocalConfigStore")
    if not isinstance(store, dict):
        return None
    software = store.get("Software")
    if not isinstance(software, dict):
        return None
    valve = software.get("Valve")
    if not isinstance(valve, dict):
        return None
    steam = valve.get("Steam")
    if not isinstance(steam, dict):
        return None
    apps = steam.get("apps")
    if apps is None:
        apps = steam.get("Apps")
    if not isinstance(apps, dict):
        return None
    return apps


def _app_entry(apps: Dict[str, Any], app_id: str) -> Optional[Dict[str, Any]]:
    if app_id in apps and isinstance(apps[app_id], dict):
        return apps[app_id]
    if app_id.isdigit():
        as_int = int(app_id)
        if as_int in apps and isinstance(apps[as_int], dict):
            return apps[as_int]
    return None


def _shortcut_id_strings(entry: Dict[str, Any]) -> List[str]:
    raw = entry.get("appid", entry.get("AppID"))
    ids: List[str] = []
    if raw is None:
        return ids
    ids.append(str(raw))
    try:
        number = int(raw)
    except (TypeError, ValueError):
        return ids
    ids.append(str(number))
    if number < 0:
        ids.append(str(number + 0x100000000))
    elif number > 0x7FFFFFFF:
        ids.append(str(number - 0x100000000))
    return ids


def _find_shortcut(shortcuts: Dict[str, Any], app_id: str) -> Optional[Dict[str, Any]]:
    wanted = {str(app_id)}
    if str(app_id).isdigit():
        number = int(app_id)
        wanted.add(str(number))
        if number > 0x7FFFFFFF:
            wanted.add(str(number - 0x100000000))
        if number < 0:
            wanted.add(str(number + 0x100000000))
    for entry in shortcuts.values():
        if not isinstance(entry, dict):
            continue
        if wanted.intersection(_shortcut_id_strings(entry)):
            return entry
    return None


def _rewrite_options(current: str, enabled: bool, wrapper_path: Path) -> str:
    if enabled:
        return insert_wrapper(current, wrapper_path)
    return strip_wrapper(current, wrapper_path)


def _apply_localconfig(
    path: Path,
    app_id: str,
    enabled: bool,
    wrapper_path: Path,
) -> Tuple[bool, Optional[Path], Optional[str]]:
    """Return (changed, backup_path, error). A parse error leaves original bytes."""
    original = path.read_bytes()
    try:
        data = _parse_localconfig(original)
    except LunaError as exc:
        backup = backup_steam_file(path)
        return False, backup, str(exc)
    apps = _steam_apps(data)
    entry = _app_entry(apps, app_id) if apps is not None else None
    if entry is None:
        return False, None, None
    current = str(entry.get("LaunchOptions") or "")
    updated = _rewrite_options(current, enabled, wrapper_path)
    if updated == current:
        return False, None, None
    backup = backup_steam_file(path)
    entry["LaunchOptions"] = updated
    try:
        _atomic_write_text(path, _dump_localconfig(data))
    except Exception as exc:
        logger.error("Failed to write %s: %s", path, exc)
        return False, backup, f"Failed to write localconfig.vdf: {exc}"
    return True, backup, None


def _apply_shortcuts(
    path: Path,
    app_id: str,
    enabled: bool,
    wrapper_path: Path,
) -> Tuple[bool, Optional[Path], Optional[str]]:
    original = path.read_bytes() if path.exists() else b""
    try:
        data = load_shortcuts_vdf(path)
    except ShortcutsVdfError as exc:
        if path.exists() and original:
            backup = backup_steam_file(path)
        else:
            backup = None
        return False, backup, str(exc)
    shortcuts = data.get("shortcuts")
    if not isinstance(shortcuts, dict):
        return False, None, None
    entry = _find_shortcut(shortcuts, app_id)
    if entry is None:
        return False, None, None
    current = str(entry.get("LaunchOptions") or "")
    updated = _rewrite_options(current, enabled, wrapper_path)
    if updated == current:
        return False, None, None
    backup = backup_steam_file(path) if path.exists() else None
    entry["LaunchOptions"] = updated
    try:
        write_shortcuts_vdf(path, data)
    except Exception as exc:
        logger.error("Failed to write %s: %s", path, exc)
        return False, backup, f"Failed to write shortcuts.vdf: {exc}"
    return True, backup, None


def apply_luna_launch_option(
    app_id: str,
    enabled: bool,
    *,
    wrapper_path: Path,
    is_non_steam: bool = False,
    steam_root: Optional[Path] = None,
    userdata_dirs: Optional[Sequence[Path]] = None,
) -> Dict[str, Any]:
    """Write or strip the VNPM Luna wrapper on an existing Steam app or shortcut.

    Call this only after the user confirms. It never adds a library entry.
    """
    if not str(app_id).isdigit():
        return {"success": False, "message": "App id is missing.", "backups": []}
    profiles = resolve_userdata_dirs(steam_root, userdata_dirs)
    if not profiles:
        return {"success": False, "message": "No Steam profile was found.", "backups": []}

    backups: List[str] = []
    changed = 0
    parse_errors: List[str] = []
    found = False

    for user_dir in profiles:
        if is_non_steam:
            path = Path(user_dir) / "config" / "shortcuts.vdf"
            if not path.exists():
                continue
            did_change, backup, error = _apply_shortcuts(path, str(app_id), enabled, wrapper_path)
        else:
            path = Path(user_dir) / "config" / "localconfig.vdf"
            if not path.is_file():
                continue
            did_change, backup, error = _apply_localconfig(path, str(app_id), enabled, wrapper_path)
        if backup is not None:
            backups.append(str(backup))
        if error:
            parse_errors.append(error)
            continue
        if did_change:
            found = True
            changed += 1
            continue
        if is_non_steam:
            try:
                data = load_shortcuts_vdf(path)
                if _find_shortcut(data.get("shortcuts") or {}, str(app_id)) is not None:
                    found = True
            except ShortcutsVdfError:
                pass
        else:
            try:
                data = _parse_localconfig(path.read_bytes())
                apps = _steam_apps(data)
                if apps is not None and _app_entry(apps, str(app_id)) is not None:
                    found = True
            except LunaError:
                pass

    if parse_errors and changed == 0 and not found:
        return {
            "success": False,
            "message": parse_errors[0],
            "backups": backups,
        }
    if not found:
        target = "shortcut" if is_non_steam else "Steam app"
        return {
            "success": False,
            "message": f"No existing {target} with this id was found. VNPM did not add a library entry.",
            "backups": backups,
        }
    action = "wrote" if enabled else "removed"
    return {
        "success": True,
        "message": f"LunaTranslator launch option {action}.",
        "backups": backups,
        "changed": changed,
    }


def read_luna_launch_option(
    app_id: str,
    *,
    wrapper_path: Path,
    is_non_steam: bool = False,
    steam_root: Optional[Path] = None,
    userdata_dirs: Optional[Sequence[Path]] = None,
) -> bool:
    """True when an existing app or shortcut already has the VNPM wrapper."""
    if not str(app_id).isdigit():
        return False
    for user_dir in resolve_userdata_dirs(steam_root, userdata_dirs):
        try:
            if is_non_steam:
                path = Path(user_dir) / "config" / "shortcuts.vdf"
                if not path.exists():
                    continue
                data = load_shortcuts_vdf(path)
                entry = _find_shortcut(data.get("shortcuts") or {}, str(app_id))
                if entry is None:
                    continue
                if launch_options_have_wrapper(str(entry.get("LaunchOptions") or ""), wrapper_path):
                    return True
            else:
                path = Path(user_dir) / "config" / "localconfig.vdf"
                if not path.is_file():
                    continue
                data = _parse_localconfig(path.read_bytes())
                apps = _steam_apps(data)
                entry = _app_entry(apps, str(app_id)) if apps is not None else None
                if entry is None:
                    continue
                if launch_options_have_wrapper(str(entry.get("LaunchOptions") or ""), wrapper_path):
                    return True
        except (LunaError, ShortcutsVdfError, OSError):
            continue
    return False


def clear_luna_launch_options(
    *,
    wrapper_path: Path,
    steam_root: Optional[Path] = None,
    userdata_dirs: Optional[Sequence[Path]] = None,
) -> Dict[str, Any]:
    """Strip the VNPM wrapper from every existing app and shortcut that has it."""
    profiles = resolve_userdata_dirs(steam_root, userdata_dirs)
    backups: List[str] = []
    changed = 0
    for user_dir in profiles:
        localconfig = Path(user_dir) / "config" / "localconfig.vdf"
        if localconfig.is_file():
            original = localconfig.read_bytes()
            try:
                data = _parse_localconfig(original)
            except LunaError:
                backups.append(str(backup_steam_file(localconfig)))
                continue
            apps = _steam_apps(data)
            file_changed = False
            if isinstance(apps, dict):
                for entry in apps.values():
                    if not isinstance(entry, dict):
                        continue
                    current = str(entry.get("LaunchOptions") or "")
                    updated = strip_wrapper(current, wrapper_path)
                    if updated != current:
                        entry["LaunchOptions"] = updated
                        file_changed = True
            if file_changed:
                backups.append(str(backup_steam_file(localconfig)))
                try:
                    _atomic_write_text(localconfig, _dump_localconfig(data))
                    changed += 1
                except Exception as exc:
                    logger.error("Failed to write %s: %s", localconfig, exc)

        shortcuts_path = Path(user_dir) / "config" / "shortcuts.vdf"
        if shortcuts_path.exists():
            try:
                data = load_shortcuts_vdf(shortcuts_path)
            except ShortcutsVdfError:
                if shortcuts_path.stat().st_size:
                    backups.append(str(backup_steam_file(shortcuts_path)))
                continue
            shortcuts = data.get("shortcuts")
            file_changed = False
            if isinstance(shortcuts, dict):
                for entry in shortcuts.values():
                    if not isinstance(entry, dict):
                        continue
                    current = str(entry.get("LaunchOptions") or "")
                    updated = strip_wrapper(current, wrapper_path)
                    if updated != current:
                        entry["LaunchOptions"] = updated
                        file_changed = True
            if file_changed:
                backups.append(str(backup_steam_file(shortcuts_path)))
                try:
                    write_shortcuts_vdf(shortcuts_path, data)
                    changed += 1
                except Exception as exc:
                    logger.error("Failed to write %s: %s", shortcuts_path, exc)
    return {"success": True, "changed": changed, "backups": backups}
