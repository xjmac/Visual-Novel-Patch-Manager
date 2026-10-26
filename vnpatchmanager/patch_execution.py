import os
import json
import shutil
import stat
import tempfile
import time
import subprocess
from pathlib import Path
import logging
from typing import Any, Callable, Dict, Optional, Union

from .steam_scanner import SteamScanner
from .backup_manager import BackupManager
from .exceptions import BackupError, PatchSecurityError, PatchExtractionError, ProtonExecutionError
from .types import GameData, PatchData
from .utils import ensure_private_cache_dir

logger = logging.getLogger(__name__)

# Patch sources are copied here so Proton does not mmap a NAS mount and so
# extraction does not fill the small /tmp tmpfs used on SteamOS. The game
# clone stays a sibling of the install; this directory is not that clone.
PATCH_SOURCE_ROOT = Path.home() / ".cache" / "vnpatchmanager" / "patch-sources"

_SUPPORTED_ARCHIVE_SUFFIXES = ".zip, .tar, .tar.gz, .tgz, .tar.bz2, .tbz2, .tar.xz, .txz, .7z, .rar"


def tool_bin_dir() -> Path:
    """Directory that holds ``7z`` and ``innoextract`` beside the vnpm launcher.

    ``VNPM_TOOL_BIN`` overrides the install path for tests. The launcher does
    not change ``PATH``, so a daemon started from Decky only sees these tools
    when lookup checks this directory first.
    """
    override = os.environ.get("VNPM_TOOL_BIN")
    if override:
        return Path(override)
    return Path.home() / ".local" / "share" / "vnpm" / "bin"


def resolve_tool(name: str) -> Optional[str]:
    """Return the VNPM copy of ``name``, or the first executable on ``PATH``."""
    candidate = tool_bin_dir() / name
    if candidate.is_file() and os.access(candidate, os.X_OK):
        return str(candidate)
    return shutil.which(name)


def missing_tool_message(name: str) -> str:
    return (
        f"{name} was not found in {tool_bin_dir()}. "
        f"Run the VNPM installer again to fetch {name}."
    )


class PatchExecutionEngine:
    """Handles the actual copying of files and execution of Proton patches."""

    _SEVEN_ZIP_LIST_TIMEOUT = 300
    _SEVEN_ZIP_EXTRACT_TIMEOUT = 900

    @staticmethod
    def _reject_slip_name(name: str, extract_dir: Path, label: str) -> None:
        """Name check for zip and tar. Keeps the slip wording existing tests expect."""
        try:
            PatchExecutionEngine._reject_archive_member(name, extract_dir)
        except PatchSecurityError as exc:
            raise PatchSecurityError(
                f"{label} slip detected: {name} attempts to escape target directory"
            ) from exc

    @staticmethod
    def _member_destination(extract_dir: Path, name: str, is_dir: bool) -> Path:
        """Create real parent directories and return the member path.

        Each parent is ``lstat``-ed. A symlink anywhere on the way aborts before
        the member is opened, so a link created earlier in the archive cannot
        receive the next file.
        """
        parts = [part for part in name.replace("\\", "/").split("/") if part not in ("", ".")]
        if not parts or any(part == ".." for part in parts):
            raise PatchSecurityError(f"Archive member escapes the extract directory: {name}")
        current = Path(extract_dir)
        last = len(parts) if is_dir else len(parts) - 1
        for part in parts[:last]:
            current = current / part
            if current.is_symlink():
                raise PatchSecurityError(
                    f"Symlink traversal detected: {part} escapes {extract_dir}"
                )
            if current.exists():
                if not current.is_dir():
                    raise PatchSecurityError(
                        f"Archive member escapes the extract directory: {name}"
                    )
            else:
                current.mkdir()
        if is_dir:
            return current
        return current / parts[-1]

    @staticmethod
    def _write_new_file(dest: Path, data: bytes) -> None:
        """Write ``data`` to a new regular file. Do not follow a symlink at ``dest``."""
        if dest.is_symlink():
            raise PatchSecurityError(f"Symlink traversal detected: {dest.name}")
        if dest.exists():
            if not dest.is_file():
                raise PatchSecurityError(f"Archive member escapes the extract directory: {dest.name}")
            dest.unlink()
        fd = os.open(dest, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644)
        try:
            view = memoryview(data)
            while view:
                written = os.write(fd, view)
                if written <= 0:
                    raise PatchExtractionError(f"Failed to write archive member: {dest.name}")
                view = view[written:]
        finally:
            os.close(fd)

    @staticmethod
    def _safe_extract_zip(zf: Any, extract_tmp: Path) -> None:
        infos = zf.infolist()
        for info in infos:
            PatchExecutionEngine._reject_slip_name(info.filename, extract_tmp, "Zip")
            mode = info.external_attr >> 16
            if stat.S_ISLNK(mode):
                raise PatchSecurityError(f"Archive member is a link: {info.filename}")
        file_count = 0
        total_bytes = 0
        for info in infos:
            if info.is_dir() or info.filename.endswith("/"):
                continue
            file_count += 1
            total_bytes += info.file_size
        PatchExecutionEngine._reject_declared_bounds(file_count, total_bytes, "Archive")
        for info in infos:
            is_dir = info.is_dir() or info.filename.endswith("/")
            if is_dir:
                PatchExecutionEngine._member_destination(extract_tmp, info.filename, True)
                continue
            dest = PatchExecutionEngine._member_destination(extract_tmp, info.filename, False)
            PatchExecutionEngine._write_new_file(dest, zf.read(info))

    @staticmethod
    def _extract_tar_manually(tar: Any, extract_tmp: Path) -> None:
        """Write regular tar members without ``extractall``. Used when ``filter`` is absent."""
        for member in tar.getmembers():
            if member.isdir():
                PatchExecutionEngine._member_destination(extract_tmp, member.name, True)
                continue
            if not member.isfile():
                raise PatchSecurityError(f"Archive member is a special file: {member.name}")
            dest = PatchExecutionEngine._member_destination(extract_tmp, member.name, False)
            source = tar.extractfile(member)
            try:
                data = b"" if source is None else source.read()
            finally:
                if source is not None:
                    source.close()
            PatchExecutionEngine._write_new_file(dest, data)

    @staticmethod
    def _safe_extract_tar(tar: Any, extract_tmp: Path) -> None:
        for member in tar.getmembers():
            PatchExecutionEngine._reject_slip_name(member.name, extract_tmp, "Tar")
            if member.issym() or member.islnk():
                raise PatchSecurityError(f"Archive member is a link: {member.name}")
            if not member.isdir() and not member.isfile():
                raise PatchSecurityError(f"Archive member is a special file: {member.name}")
        file_count = 0
        total_bytes = 0
        for member in tar.getmembers():
            if not member.isfile():
                continue
            file_count += 1
            total_bytes += member.size
        PatchExecutionEngine._reject_declared_bounds(file_count, total_bytes, "Archive")
        try:
            tar.extractall(extract_tmp, filter="data")
        except TypeError as exc:
            if "filter" not in str(exc):
                raise
            PatchExecutionEngine._extract_tar_manually(tar, extract_tmp)

    @staticmethod
    def _validate_extracted_tree(extract_dir: Path) -> None:
        """Validates that all extracted files and symlinks stay strictly within extract_dir."""
        base_resolved = extract_dir.resolve()
        base_str = str(base_resolved)
        for root, dirs, files in os.walk(extract_dir, followlinks=False):
            root_path = Path(root)
            if os.path.commonpath([base_str, str(root_path.resolve())]) != base_str:
                raise PatchSecurityError(f"Directory traversal detected: {root_path} escapes {extract_dir}")
            for item in dirs + files:
                item_path = root_path / item
                if item_path.is_symlink():
                    target_resolved = item_path.resolve()
                    if os.path.commonpath([base_str, str(target_resolved)]) != base_str:
                        raise PatchSecurityError(
                            f"Symlink traversal detected: {item_path.name} -> {target_resolved} escapes {extract_dir}"
                        )
                else:
                    item_resolved = item_path.resolve()
                    if os.path.commonpath([base_str, str(item_resolved)]) != base_str:
                        raise PatchSecurityError(
                            f"Path traversal detected: {item_path.name} escapes {extract_dir}"
                        )

    @staticmethod
    def _resolve_action_destination(destination: Optional[str], root: Path) -> Path:
        """Resolve a patch destination and require it to stay inside ``root``.

        ``{game_dir}`` is replaced with ``root``. A relative path is anchored at
        ``root``. ``resolve()`` collapses ``..`` and follows existing symlinks.
        Nothing is created.
        """
        root_resolved = Path(root).resolve()
        raw = destination if destination else "{game_dir}"
        replaced = raw.replace("{game_dir}", str(root_resolved))
        candidate = Path(replaced)
        if not candidate.is_absolute():
            candidate = root_resolved / candidate
        resolved = candidate.resolve()
        if not resolved.is_relative_to(root_resolved):
            raise PatchSecurityError(
                f"Destination escapes the install directory: {destination}"
            )
        return resolved

    @staticmethod
    def _reject_archive_member(name: str, extract_dir: Path) -> None:
        """Reject a member name that would leave ``extract_dir``. Does not extract."""
        normalized = (name or "").replace("\\", "/").strip()
        if not normalized:
            raise PatchSecurityError("Archive member path is empty")
        drive_prefix = len(normalized) >= 2 and normalized[0].isalpha() and normalized[1] == ":"
        if normalized.startswith("/") or drive_prefix:
            raise PatchSecurityError(f"Archive member escapes the extract directory: {name}")
        if any(part == ".." for part in normalized.split("/")):
            raise PatchSecurityError(f"Archive member escapes the extract directory: {name}")
        extract_resolved = Path(extract_dir).resolve()
        candidate = (extract_resolved / normalized).resolve()
        if not candidate.is_relative_to(extract_resolved):
            raise PatchSecurityError(f"Archive member escapes the extract directory: {name}")

    @staticmethod
    def _run_archive_listing(cmd: list, archive_name: str) -> str:
        try:
            result = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=PatchExecutionEngine._SEVEN_ZIP_LIST_TIMEOUT,
            )
        except subprocess.TimeoutExpired as exc:
            raise PatchExtractionError("7z timed out after 5 minutes.") from exc
        except OSError as exc:
            raise PatchExtractionError(f"Failed to list archive {archive_name}: {exc}") from exc
        if result.returncode != 0:
            detail = (result.stderr or result.stdout or "").strip()
            raise PatchExtractionError(
                f"Failed to list archive {archive_name} (code {result.returncode}). {detail}"
            )
        return result.stdout or ""

    @staticmethod
    def _parse_7z_records(stdout: str) -> list:
        """Split ``7z l -ba -slt`` output into ``Key = value`` records."""
        records = []
        current: Dict[str, str] = {}
        for line in stdout.splitlines():
            if not line.strip():
                if current:
                    records.append(current)
                    current = {}
                continue
            if " = " not in line:
                continue
            key, value = line.split(" = ", 1)
            current[key.strip()] = value.strip()
        if current:
            records.append(current)
        return records

    @staticmethod
    def _record_is_link(record: Dict[str, str]) -> bool:
        """True when a 7z record is a symlink or a hard link.

        A Unix mode token such as ``lrwxrwxrwx`` counts. A Windows attribute
        such as ``A`` does not.
        """
        for key in record:
            lowered = key.lower()
            if lowered in {"symbolic link", "hard link"}:
                return True
        for token in record.get("Attributes", "").split():
            if len(token) == 10 and token[0] == "l" and set(token[1:]) <= set("rwxstST-"):
                return True
        return False

    @staticmethod
    def _list_7z_records(archive: Path, tool: str) -> list:
        stdout = PatchExecutionEngine._run_archive_listing(
            [tool, "l", "-ba", "-slt", str(archive)],
            archive.name,
        )
        return PatchExecutionEngine._parse_7z_records(stdout)

    @staticmethod
    def _ignored_7z_paths(archive: Path) -> set:
        return {archive.name, str(archive), str(archive.resolve())}

    @staticmethod
    def _record_is_directory(record: Dict[str, str]) -> bool:
        """True when a 7z record is a directory and should not count toward the file cap."""
        if record.get("Folder", "") == "+":
            return True
        path = record.get("Path", "")
        if path.endswith("/") or path.endswith("\\"):
            return True
        for token in record.get("Attributes", "").split():
            if len(token) == 10 and token[0] == "d" and set(token[1:]) <= set("rwxstST-"):
                return True
        return False

    @staticmethod
    def _reject_declared_bounds(file_count: int, total_bytes: int, label: str) -> None:
        """Refuse a listing or unpacked tree past the documented file or byte ceiling."""
        if file_count > BackupManager.MAX_BOUND_FILES:
            raise PatchExtractionError(
                f"{label} has {file_count} files, over the limit of {BackupManager.MAX_BOUND_FILES}."
            )
        if total_bytes > BackupManager.MAX_BOUND_BYTES:
            raise PatchExtractionError(
                f"{label} declares {total_bytes} bytes, over the limit of {BackupManager.MAX_BOUND_BYTES}."
            )

    @staticmethod
    def _reject_unpacked_tree(extract_dir: Path) -> None:
        """Refuse an unpacked archive or Inno tree before it is merged into the stage.

        Symlinks are not followed and are not counted. The caller deletes the
        temp tree when this raises.
        """
        file_count = 0
        total_bytes = 0
        for root, dirs, files in os.walk(extract_dir, followlinks=False):
            root_path = Path(root)
            dirs[:] = [directory for directory in dirs if not (root_path / directory).is_symlink()]
            for name in files:
                path = root_path / name
                if path.is_symlink():
                    continue
                file_count += 1
                try:
                    total_bytes += path.stat().st_size
                except OSError as exc:
                    raise PatchExtractionError(f"Cannot measure unpacked file {name}: {exc}") from exc
        PatchExecutionEngine._reject_declared_bounds(file_count, total_bytes, extract_dir.name)

    @staticmethod
    def _reject_7z_records(records: list, archive: Path, extract_dir: Path) -> None:
        """Reject link members, escaping names, and oversized listings before ``7z x``.

        A file record with a missing or negative ``Size`` is refused. Directory
        records are checked for path safety and are not counted.
        """
        ignored = PatchExecutionEngine._ignored_7z_paths(archive)
        names = []
        file_count = 0
        total_bytes = 0
        for record in records:
            value = record.get("Path", "")
            if not value or value in ignored:
                continue
            if PatchExecutionEngine._record_is_link(record):
                raise PatchSecurityError(f"Archive member is a link: {value}")
            PatchExecutionEngine._reject_archive_member(value, extract_dir)
            names.append(value)
            if PatchExecutionEngine._record_is_directory(record):
                continue
            try:
                size = int(record.get("Size", ""))
            except (TypeError, ValueError):
                size = -1
            if size < 0:
                raise PatchExtractionError(
                    f"Archive {archive.name} has no declared size for {value}."
                )
            file_count += 1
            total_bytes += size
        if not names:
            raise PatchExtractionError(f"7z listing produced no members: {archive.name}")
        PatchExecutionEngine._reject_declared_bounds(file_count, total_bytes, archive.name)

    @staticmethod
    def _snapshot_cache_files(cache_root: Path) -> set[str]:
        """Resolved paths of regular files already under the patch-source cache."""
        found: set[str] = set()
        if not cache_root.exists():
            return found
        for root, _dirs, files in os.walk(cache_root, followlinks=False):
            root_path = Path(root)
            for name in files:
                path = root_path / name
                if path.is_symlink():
                    continue
                try:
                    found.add(str(path.resolve()))
                except OSError:
                    continue
        return found

    @staticmethod
    def _path_is_within(root: Path, candidate: Path) -> bool:
        try:
            candidate.relative_to(root)
        except ValueError:
            return False
        return True

    @staticmethod
    def _reject_extract_escapes(extract_dir: Path, cache_root: Path, before: set) -> None:
        """Delete a new cache file written through an escaping symlink, then fail.

        Targets outside the patch-source cache are left in place. A pre-existing
        cache file is left in place. Directory targets are not removed.
        """
        cache_resolved = Path(cache_root).resolve()
        extract_resolved = Path(extract_dir).resolve()
        escaped = False
        for root, dirs, files in os.walk(extract_dir, followlinks=False):
            root_path = Path(root)
            for name in dirs + files:
                path = root_path / name
                if not path.is_symlink():
                    continue
                try:
                    target = path.resolve()
                except OSError:
                    escaped = True
                    continue
                if PatchExecutionEngine._path_is_within(extract_resolved, target):
                    continue
                escaped = True
                if (
                    not PatchExecutionEngine._path_is_within(cache_resolved, target)
                    or target == cache_resolved
                ):
                    continue
                if str(target) not in before and target.is_file() and not target.is_symlink():
                    target.unlink()
        if escaped:
            raise PatchSecurityError(
                f"Symlink traversal detected: extract link escapes {extract_dir}"
            )

    @staticmethod
    def _finish_extract(extract_dir: Path, before: set) -> None:
        PatchExecutionEngine._reject_extract_escapes(extract_dir, PATCH_SOURCE_ROOT, before)
        PatchExecutionEngine._validate_extracted_tree(extract_dir)

    @staticmethod
    def get_patch_status(
        game_install_path: Optional[Union[str, Path]],
        patch_data: Optional[PatchData] = None,
        vn_info: Optional[Dict[str, Any]] = None,
    ) -> bool:
        """
        Checks if a patch is applied to the game directory.
        1. Any ``.patch_applied.json`` counts, including an older file that has
           no source hash. The file is not parsed.
        2. A copy whose source file is missing counts when the installed file
           exists and the name is not a stock archive. A same-size file, a
           directory copy, and a zip member do not.
        3. Well-known engine signature files count. ``ReadMe-Install Instruction.txt``
           does not.
        """
        if not game_install_path:
            return False

        game_path = Path(game_install_path)
        if not game_path.exists():
            return False

        # 1. VNPM Tracking File
        tracking_file = game_path / ".patch_applied.json"
        if tracking_file.exists():
            return True

        # 2. Check via patch_data actions if available
        if patch_data and isinstance(patch_data, dict):
            patch_src_dir = Path(patch_data.get("patch_source_dir", ""))
            actions = patch_data.get("actions", [])
            for action in actions:
                atype = action.get("type")
                source = action.get("source", "")
                destination = action.get("destination", "{game_dir}/")
                try:
                    PatchExecutionEngine._resolve_action_destination(destination, game_path)
                except PatchSecurityError as exc:
                    logger.warning("Skipping patch status check outside the install: %s", exc)
                    continue

                dest_clean = destination.replace("{game_dir}", "").strip("/\\")
                target_dir = (game_path / dest_clean) if dest_clean else game_path

                if atype not in ("copy_file", "copy_directory"):
                    continue
                src_check = (patch_src_dir / source) if patch_src_dir.exists() else None
                if source in [".", "patch_data"] or (src_check and src_check.is_dir()):
                    continue
                src_file = patch_src_dir / source if patch_src_dir.exists() else None
                if src_file and src_file.exists() and src_file.is_file():
                    continue
                if source.lower() in ["assets.rpa", "archive.rpa", "data.xp3"]:
                    continue
                installed_file = target_dir / source if (source.endswith(".rpa") or dest_clean) else (game_path / source)
                if not installed_file.exists():
                    installed_file = (game_path / "game" / source) if source.endswith(".rpa") else (game_path / source)
                if installed_file.exists() and installed_file.is_file():
                    return True

        # 3. Known Engine Patch Signature files
        game_sub = game_path / "game"
        if game_sub.exists():
            # Distinct 18+ Ren'Py patch additions
            for rpa_name in ["patch0x.rpa", "r18.rpa", "patch.rpa", "adult.rpa"]:
                if (game_sub / rpa_name).exists():
                    return True

        # Kirikiri / XP3
        for xp3_name in ["adult.xp3", "adultsonly.xp3", "adult2.xp3", "adult_patch.xp3"]:
            if (game_path / xp3_name).exists():
                return True

        # Artemis / PFS DLC & patch increments (.040, .041, .050, root.pfs.010)
        pfs_patches = list(game_path.glob("*.pfs.04*")) + list(game_path.glob("*.pfs.05*")) + list(game_path.glob("root.pfs.01*"))
        if pfs_patches:
            return True

        # CatSystem2 / NOA patches
        if (game_path / "patch1.noa").exists() or (game_path / "patch.noa").exists():
            return True

        return False

    @staticmethod
    def _proton_library_root(raw: object) -> Path:
        """Absolute Steam library that contains ``steamapps/compatdata``.

        An empty string becomes ``Path(".")``, which is not absolute. Refuse
        that and any other relative value before Proton starts. Do not
        resolve a relative path against the current directory.
        """
        if isinstance(raw, Path):
            library = raw
        elif isinstance(raw, str) and raw.strip():
            library = Path(raw)
        else:
            library = None
        if library is None or not library.is_absolute():
            raise ProtonExecutionError(
                "Proton needs an absolute Steam library path. "
                "A missing or relative library_path is refused."
            )
        return library

    @staticmethod
    def _find_proton_executable(library_path: Optional[Union[str, Path]] = None) -> Optional[Path]:
        """
        Attempts to find a Proton installation across:
        1. The target game library path (if provided).
        2. The primary Steam root library (~/.local/share/Steam/steamapps/common).
        3. All library paths registered in libraryfolders.vdf (e.g. MicroSD cards on Steam Deck).
        4. Custom compatibility tools directories (compatibilitytools.d for GE-Proton).
        """
        candidates = []
        checked_common_dirs = set()
        checked_compat_dirs = set()

        # 1. Target game library
        if library_path:
            p = Path(library_path) / "steamapps" / "common"
            if p.exists():
                checked_common_dirs.add(p.resolve())

        # 2. Primary Steam root & registered libraries
        steam_root = SteamScanner.get_steam_root()
        if steam_root:
            p = steam_root / "steamapps" / "common"
            if p.exists():
                checked_common_dirs.add(p.resolve())

            # 3. Parse libraryfolders.vdf
            vdf_file = steam_root / "steamapps" / "libraryfolders.vdf"
            if vdf_file.exists():
                try:
                    import vdf
                    with open(vdf_file, "r") as f:
                        data = vdf.load(f)
                    for lib in data.get("libraryfolders", {}).values():
                        lpath = lib.get("path")
                        if lpath:
                            c_dir = Path(lpath) / "steamapps" / "common"
                            if c_dir.exists():
                                checked_common_dirs.add(c_dir.resolve())
                except Exception as e:
                    logger.warning(f"Failed to parse vdf: {e}")

            # 4. Compatibility tools (GE-Proton, custom Proton)
            for ct in [steam_root / "compatibilitytools.d", steam_root.parent / "compatibilitytools.d"]:
                if ct.exists():
                    checked_compat_dirs.add(ct.resolve())

        # Search common dirs
        for c_dir in checked_common_dirs:
            try:
                for item in c_dir.iterdir():
                    if ("Proton" in item.name or "GE-Proton" in item.name) and item.is_dir():
                        for bin_name in ["proton", "proton.sh", "files/bin/proton"]:
                            p_bin = item / bin_name
                            if p_bin.exists() and os.access(p_bin, os.X_OK):
                                candidates.append((item.name, p_bin))
                                break
            except OSError as e:
                logger.warning(f"Error accessing common dir: {e}")

        # Search compatibility tools dirs
        for ct_dir in checked_compat_dirs:
            try:
                for item in ct_dir.iterdir():
                    if item.is_dir():
                        for bin_name in ["proton", "proton.sh", "files/bin/proton"]:
                            p_bin = item / bin_name
                            if p_bin.exists() and os.access(p_bin, os.X_OK):
                                candidates.append((item.name, p_bin))
                                break
            except OSError as e:
                logger.warning(f"Error accessing compat dir: {e}")

        if not candidates:
            return None

        # Sort so highest official/experimental/GE version is selected first
        def _proton_sort_key(item):
            name = item[0]
            if "Experimental" in name:
                return (100, 0, name)
            import re
            m = re.search(r'(\d+)(?:\.(\d+))?', name)
            if m:
                major = int(m.group(1))
                minor = int(m.group(2)) if m.group(2) else 0
                return (major, minor, name)
            return (0, 0, name)

        candidates.sort(key=_proton_sort_key, reverse=True)
        return candidates[0][1]

    @staticmethod
    def rollback_patch(game_data: GameData, log_callback=None):
        """Rolls back applied patches and restores original game files."""
        install_dir = Path(game_data['path'])
        return BackupManager.restore_backup(install_dir, log_callback)

    @staticmethod
    def _spawn_steam_validate(app_id: str) -> bool:
        """Start ``steam://validate/<app_id>``. Try ``xdg-open`` when ``steam`` is missing."""
        try:
            subprocess.Popen(["steam", f"steam://validate/{app_id}"])
            return True
        except OSError as exc:
            logger.warning(f"Failed to launch steam command: {exc}")
        try:
            subprocess.Popen(["xdg-open", f"steam://validate/{app_id}"])
            return True
        except OSError as exc:
            logger.error(f"Error launching Steam URL: {exc}")
        return False

    @staticmethod
    def _purge_copied_game_files(dest_path: Path, source_root: Path) -> None:
        """Unlink files the patch source placed under ``dest_path``. Leave every other file."""
        source_root = Path(source_root)
        if source_root.is_symlink() or not source_root.is_dir():
            return
        dest_path = Path(dest_path)
        for root, dirs, files in os.walk(source_root, followlinks=False):
            root_path = Path(root)
            dirs[:] = [directory for directory in dirs if not (root_path / directory).is_symlink()]
            for name in files:
                rel = (root_path / name).relative_to(source_root)
                if BackupManager.is_protected_save_path(rel):
                    continue
                target = dest_path / rel
                try:
                    target.relative_to(dest_path)
                except ValueError:
                    continue
                if not (target.is_symlink() or (target.exists() and target.is_file())):
                    continue
                try:
                    target.unlink()
                except OSError as exc:
                    logger.warning(f"Failed to unlink {target}: {exc}")

    @staticmethod
    def _purge_steam_stage(stage_root: Path, patch_data: Optional[PatchData]) -> None:
        """Delete patch-added files on a staging clone. The live install is not modified."""
        stage_root = Path(stage_root)
        stage_resolved = stage_root.resolve()

        tracking_file = stage_root / ".patch_applied.json"
        if tracking_file.exists() or tracking_file.is_symlink():
            try:
                tracking_file.unlink()
            except OSError as exc:
                logger.warning(f"Failed to unlink tracking file: {exc}")

        if BackupManager.has_clean_backup(stage_root):
            _, manifest = BackupManager.get_latest_backup(stage_root)
            if manifest and "files" in manifest:
                orig_files = set(manifest["files"].keys())
                for root, dirs, files in os.walk(stage_root, topdown=False):
                    dirs[:] = [directory for directory in dirs if directory != BackupManager.BACKUP_DIR_NAME]
                    root_path = Path(root)
                    if BackupManager.BACKUP_DIR_NAME in root_path.parts:
                        continue
                    for file_name in files:
                        full_p = root_path / file_name
                        rel_p = str(full_p.relative_to(stage_root))
                        if rel_p in orig_files or file_name == ".patch_applied.json":
                            continue
                        if BackupManager.is_protected_save_path(rel_p):
                            continue
                        try:
                            full_p.unlink()
                            logger.info(f"Purged extraneous patch file: {rel_p}")
                        except OSError as exc:
                            logger.warning(f"Failed to unlink {full_p}: {exc}")
                    if root_path.resolve() != stage_resolved and not any(root_path.iterdir()):
                        try:
                            root_path.rmdir()
                        except OSError:
                            pass

        raw_source = (patch_data or {}).get("patch_source_dir") or ""
        patch_src_dir = Path(raw_source) if raw_source else None
        for action in (patch_data or {}).get("actions", []):
            atype = action.get("type")
            if atype not in ("copy_file", "copy_directory", "extract_archive"):
                continue
            try:
                dest_path = PatchExecutionEngine._resolve_action_destination(
                    action.get("destination", ""), stage_root
                )
            except PatchSecurityError as exc:
                logger.warning("Skipping patch cleanup outside the install: %s", exc)
                continue
            if atype == "copy_file":
                if dest_path.is_symlink() or (dest_path.exists() and not dest_path.is_dir()):
                    try:
                        dest_path.unlink()
                    except OSError as exc:
                        logger.warning(f"Failed to unlink {dest_path}: {exc}")
                continue
            if atype == "copy_directory":
                if dest_path == stage_resolved:
                    continue
                try:
                    relative_dest = dest_path.relative_to(stage_resolved).as_posix()
                except ValueError:
                    logger.warning("Skipping patch cleanup outside the install: %s", dest_path)
                    continue
                if relative_dest == "game":
                    source_name = action.get("source") or ""
                    source_root = None
                    if patch_src_dir is not None and patch_src_dir.exists() and not patch_src_dir.is_symlink():
                        source_root = patch_src_dir if source_name in ("", ".") else patch_src_dir / source_name
                    if source_root is not None:
                        PatchExecutionEngine._purge_copied_game_files(dest_path, source_root)
                    continue
                if dest_path.exists():
                    try:
                        shutil.rmtree(dest_path, ignore_errors=True)
                    except OSError as exc:
                        logger.warning(f"Failed to remove directory {dest_path}: {exc}")
                continue
            source_arc = action.get("source", "")
            arc_path = patch_src_dir / source_arc if patch_src_dir is not None and patch_src_dir.exists() else None
            if arc_path is None or not arc_path.exists():
                continue
            try:
                if not source_arc.lower().endswith((".zip", ".tar.gz", ".tgz")):
                    continue
                import tarfile
                import zipfile
                member_names = []
                if zipfile.is_zipfile(arc_path):
                    with zipfile.ZipFile(arc_path, "r") as zf:
                        member_names = [Path(member).name for member in zf.namelist() if not member.endswith("/")]
                elif tarfile.is_tarfile(arc_path):
                    with tarfile.open(arc_path, "r:*") as tf:
                        member_names = [Path(member.name).name for member in tf.getmembers() if member.isfile()]
                for member_name in member_names:
                    target_m = dest_path / member_name
                    if target_m.exists() and target_m.is_file():
                        try:
                            target_m.unlink()
                        except OSError as exc:
                            logger.warning(f"Failed to unlink {target_m}: {exc}")
            except Exception as exc:
                logger.warning(f"Error inspecting archive for cleanup: {exc}")

        # Steam depot validation never removes non-depot files dropped into the game folder.
        sig_files = [
            stage_root / "game" / "patch0x.rpa",
            stage_root / "game" / "r18.rpa",
            stage_root / "game" / "patch.rpa",
            stage_root / "game" / "adult.rpa",
            stage_root / "adult.xp3",
            stage_root / "adultsonly.xp3",
            stage_root / "adult2.xp3",
            stage_root / "adult_patch.xp3",
            stage_root / "patch.xp3",
            stage_root / "patch1.noa",
            stage_root / "patch.noa",
            stage_root / "ReadMe-Install Instruction.txt",
            stage_root / "HPatch.exe",
            stage_root / "patch.exe",
            stage_root / "r18_patch.exe",
            stage_root / "hpatchz.exe",
        ]
        for pfs_pattern in ["*.pfs.04*", "*.pfs.05*", "root.pfs.01*"]:
            for pfs_file in stage_root.glob(pfs_pattern):
                if pfs_file.is_file():
                    sig_files.append(pfs_file)
        for sfile in sig_files:
            if sfile.is_symlink() or (sfile.exists() and sfile.is_file()):
                try:
                    sfile.unlink()
                    logger.info(f"Purged patch signature file: {sfile.name}")
                except OSError as exc:
                    logger.warning(f"Failed to unlink signature file {sfile}: {exc}")

        backup_root = stage_root / BackupManager.BACKUP_DIR_NAME
        try:
            if backup_root.is_symlink():
                backup_root.unlink()
            elif backup_root.exists() and not BackupManager.has_clean_backup(stage_root):
                shutil.rmtree(backup_root, ignore_errors=True)
        except OSError as exc:
            logger.warning(f"Failed to remove backup root: {exc}")

    @staticmethod
    def restore_via_steam(
        game_data: GameData,
        patch_data: Optional[PatchData] = None,
        log_callback: Optional[Callable[[str], None]] = None,
    ) -> bool:
        """
        Purge patch files on a sibling of the install, spawn Steam file validation,
        and swap that sibling into place only after the Steam process has started.
        """
        install_dir = Path(game_data["path"])
        app_id = str(game_data.get("steam_app_id") or "")
        if not app_id and patch_data:
            app_id = str(patch_data.get("steam_app_id", ""))

        def emit(message: str) -> None:
            if log_callback is not None:
                log_callback(message)

        if not app_id:
            logger.warning(
                "Cannot initiate Steam restore: Steam AppID could not be determined for %s.",
                game_data.get("name"),
            )
            emit(f"Failed to initiate Steam verification: AppID not found for {game_data.get('name')}.")
            return False

        BackupManager.recover_interrupted_swap(install_dir)
        if not install_dir.exists():
            emit(f"Launching Steam verification (AppID {app_id})...")
            if not PatchExecutionEngine._spawn_steam_validate(app_id):
                emit(f"Please verify {game_data['name']} files in the Steam client properties.")
                return False
            emit("Steam verification initiated! Steam will validate & restore original files.")
            return True

        stage = None
        swapped = False
        try:
            emit(f"Purging patch artifacts for {game_data['name']}...")
            live_baseline = PatchExecutionEngine._fingerprint_install(install_dir)
            stage = BackupManager.make_staging_dir(install_dir)
            BackupManager._clone_tree(install_dir, stage)
            PatchExecutionEngine._purge_steam_stage(stage, patch_data)
            if PatchExecutionEngine._fingerprint_install(install_dir) != live_baseline:
                emit("Live install was modified during staging; aborting Steam restore.")
                return False

            emit(f"Launching Steam verification (AppID {app_id})...")
            if not PatchExecutionEngine._spawn_steam_validate(app_id):
                emit(f"Please verify {game_data['name']} files in the Steam client properties.")
                return False
            if PatchExecutionEngine._fingerprint_install(install_dir) != live_baseline:
                logger.warning(
                    "Steam validate started for %s but the install changed before commit.", app_id
                )
                emit(
                    "Steam was started, but the install changed during staging. "
                    "The local purge was not committed."
                )
                return False

            BackupManager.commit_directory_swap(stage, install_dir)
            swapped = True
            emit("Steam verification initiated! Steam will validate & restore original files.")
            return True
        finally:
            if stage is not None and not swapped and Path(stage).exists():
                shutil.rmtree(stage, ignore_errors=True)

    @staticmethod
    def _fingerprint_install(install_dir: Path) -> Dict[str, tuple]:
        """Stat fingerprint of the live install, excluding the backup store."""
        fingerprint: Dict[str, tuple] = {}
        install_dir = Path(install_dir)
        if not install_dir.exists():
            return fingerprint
        for root, dirs, files in os.walk(install_dir, followlinks=False):
            dirs[:] = [d for d in dirs if d != BackupManager.BACKUP_DIR_NAME]
            root_path = Path(root)
            if BackupManager.BACKUP_DIR_NAME in root_path.parts:
                continue
            for name in files:
                path = root_path / name
                try:
                    st = path.lstat() if path.is_symlink() else path.stat()
                except OSError:
                    continue
                rel = str(path.relative_to(install_dir))
                fingerprint[rel] = (st.st_dev, st.st_ino, st.st_size, getattr(st, "st_mtime_ns", st.st_mtime))
        return fingerprint

    @staticmethod
    def _require_live_unchanged(install_dir: Path, baseline: Dict[str, tuple]) -> None:
        current = PatchExecutionEngine._fingerprint_install(install_dir)
        if current != baseline:
            raise PatchExtractionError("Live install was modified during staging; aborting commit.")

    @staticmethod
    def _merge_tree(src_dir: Path, dest_dir: Path) -> None:
        """Copy ``src_dir`` into ``dest_dir`` without writing through hardlinked files."""
        src_dir = Path(src_dir)
        dest_dir = Path(dest_dir)
        if dest_dir.is_symlink() or (dest_dir.exists() and not dest_dir.is_dir()):
            dest_dir.unlink()
        dest_dir.mkdir(parents=True, exist_ok=True)
        for root, dirs, files in os.walk(src_dir, followlinks=False):
            root_path = Path(root)
            target_root = dest_dir / root_path.relative_to(src_dir)
            target_root.mkdir(parents=True, exist_ok=True)
            kept_dirs = []
            for directory in dirs:
                dir_path = root_path / directory
                if dir_path.is_symlink():
                    link_dest = target_root / directory
                    if link_dest.is_dir() and not link_dest.is_symlink():
                        shutil.rmtree(link_dest)
                    elif link_dest.exists() or link_dest.is_symlink():
                        link_dest.unlink()
                    link_dest.symlink_to(os.readlink(dir_path))
                    continue
                kept_dirs.append(directory)
            dirs[:] = kept_dirs
            for name in files:
                src_file = root_path / name
                dest_file = target_root / name
                if src_file.is_symlink():
                    if dest_file.is_dir() and not dest_file.is_symlink():
                        shutil.rmtree(dest_file)
                    elif dest_file.exists() or dest_file.is_symlink():
                        dest_file.unlink()
                    dest_file.symlink_to(os.readlink(src_file))
                    continue
                BackupManager._place_file(src_file, dest_file)

    @staticmethod
    def _hash_source_files(root: Path) -> Dict[str, str]:
        """Sha256 of each regular file under ``root``. Symlinks are skipped."""
        hashes: Dict[str, str] = {}
        root = Path(root)
        for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
            current = Path(dirpath)
            dirnames[:] = [
                directory for directory in dirnames if not (current / directory).is_symlink()
            ]
            for name in filenames:
                path = current / name
                if path.is_symlink():
                    continue
                hashes[path.relative_to(root).as_posix()] = BackupManager.compute_sha256(path)
        return hashes

    @staticmethod
    def apply_patch(
        game_data: GameData,
        patch_data: PatchData,
        config_manager: Any,
        log_callback: Callable[[str], None],
    ) -> bool:
        """Applies the patch logic based on the 'actions' from patch.json"""
        raw_app_id = patch_data.get('steam_app_id')
        if isinstance(raw_app_id, (str, int)):
            app_id: Union[str, int] = raw_app_id
        else:
            app_id = str(game_data.get('steam_app_id') or "")
        install_dir = Path(game_data['path'])
        source_dir = patch_data.get('patch_source_dir')
        if not isinstance(source_dir, str) or not source_dir:
            raise BackupError("Patch source directory is missing")
        mode = config_manager.config.get('mode')
        actions = patch_data.get('actions', [])

        temp_dir = None
        game_staging = None
        swapped = False
        working_source = Path(source_dir)

        try:
            log_callback(f"Starting patch for {game_data['name']}...")
            BackupManager.recover_interrupted_swap(install_dir)
            if not install_dir.exists():
                raise BackupError(f"Game directory does not exist: {install_dir}")
            BackupManager.sweep_abandoned_stages(install_dir)

            # Fingerprint the live tree before any staging so a leaked write aborts the commit.
            live_baseline = PatchExecutionEngine._fingerprint_install(install_dir)
            game_staging = BackupManager.make_staging_dir(install_dir)
            BackupManager._clone_tree(
                install_dir,
                game_staging,
                skip_dir_names={BackupManager.BACKUP_DIR_NAME},
            )
            stage_root = game_staging
            PatchExecutionEngine._require_live_unchanged(install_dir, live_baseline)

            # Stage patch sources on the home cache disk. Proton must not mmap a NAS
            # mount, and the default temp directory is a small tmpfs on SteamOS.
            # The game shadow above stays a sibling of the install so the final
            # rename stays on one filesystem.
            log_callback("Staging patch files to a local temporary folder...")
            ensure_private_cache_dir(PATCH_SOURCE_ROOT.parent)
            PATCH_SOURCE_ROOT.mkdir(parents=True, exist_ok=True)
            os.chmod(PATCH_SOURCE_ROOT, 0o700)
            temp_dir = tempfile.mkdtemp(prefix=f"vnpatch_{app_id}_", dir=PATCH_SOURCE_ROOT)
            working_source = Path(temp_dir)

            if mode == 'smb':
                import smbclient.shutil
                # Copy contents from the SMB share to our local temp directory
                for item in smbclient.listdir(source_dir):
                    src_item = rf"{source_dir}\{item}"
                    dst_item = working_source / item
                    if smbclient.stat(src_item).st_mode & 0o040000: # is directory
                        smbclient.shutil.copytree(src_item, str(dst_item))
                    else:
                        smbclient.shutil.copyfile(src_item, str(dst_item))
            else:
                # Local mode (which is often an fstab NAS mount).
                # We copy to local disk to avoid Wine mmap/locking crashes.
                shutil.copytree(source_dir, working_source, dirs_exist_ok=True)

            source_files = PatchExecutionEngine._hash_source_files(working_source)

            # 2. Execute Actions
            for i, action in enumerate(actions):
                action_type = action.get('type')
                log_callback(f"Executing step {i+1}/{len(actions)}: {action_type}...")

                if action_type == 'copy_file':
                    src_file = working_source / action.get('source', '')
                    raw_dest = action.get('destination', '')
                    dest_path = PatchExecutionEngine._resolve_action_destination(raw_dest, stage_root)

                    logger.debug(f"Attempting to copy from '{src_file}' to '{dest_path}'")

                    if not src_file.exists():
                        raise PatchExtractionError(f"Source file/folder does not exist: {src_file}")

                    if src_file.is_dir():
                        PatchExecutionEngine._merge_tree(src_file, dest_path)
                    else:
                        # If destination ends in a slash, treat it as a directory to copy into
                        if raw_dest.endswith('/') or dest_path.is_dir():
                            dest_path.mkdir(parents=True, exist_ok=True)
                            BackupManager._place_file(src_file, dest_path / src_file.name)
                        else:
                            BackupManager._place_file(src_file, dest_path)

                elif action_type == 'extract_inno_setup':
                    exe_file = working_source / action.get('source', '')
                    raw_dest = action.get('destination', '{game_dir}')
                    dest_path = PatchExecutionEngine._resolve_action_destination(raw_dest, stage_root)

                    innoextract = resolve_tool("innoextract")
                    if not innoextract:
                        raise PatchExtractionError(missing_tool_message("innoextract"))

                    logger.debug(f"Checking for executable at: {exe_file}")

                    # 1. Check if the file actually exists
                    if not exe_file.exists():
                        files_present = [f.name for f in working_source.iterdir()]
                        raise PatchExtractionError(f"File not found: '{exe_file.name}'\nCheck patch.json for typos (Linux is case-sensitive!)\nFiles actually in folder: {files_present}")

                    # 2. Check if we have read permissions (NAS copies can sometimes be strict)
                    if not os.access(exe_file, os.R_OK):
                        logger.debug(f"Missing read permissions on {exe_file}. Attempting to fix...")
                        exe_file.chmod(0o644)

                    log_callback("Extracting natively using innoextract...")

                    # Extract to a temporary sub-folder first because Inno Setup packages
                    # usually hide the actual game files inside an internal 'app/' folder.
                    extract_tmp = working_source / "inno_extracted"
                    extract_tmp.mkdir(exist_ok=True)

                    cmd = [innoextract, "-s", "-d", str(extract_tmp), str(exe_file)]
                    logger.debug(f"Running innoextract command: {cmd}")

                    before_extract = PatchExecutionEngine._snapshot_cache_files(PATCH_SOURCE_ROOT)
                    try:
                        process = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
                    except subprocess.TimeoutExpired:
                        raise PatchExtractionError("innoextract timed out after 5 minutes.")
                    if process.returncode != 0:
                        logger.error(f"innoextract Error Output:\n{process.stderr}\n{process.stdout}")
                        raise PatchExtractionError(f"innoextract failed with code {process.returncode}")

                    # A link in the tool output must fail before app/ is followed or merged.
                    PatchExecutionEngine._finish_extract(extract_tmp, before_extract)

                    # Check if the "app" folder exists. If so, that's what we want to copy.
                    app_dir = extract_tmp / "app"
                    source_copy_dir = app_dir if app_dir.exists() else extract_tmp

                    log_callback("Copying extracted files to game directory...")
                    PatchExecutionEngine._reject_unpacked_tree(source_copy_dir)
                    PatchExecutionEngine._merge_tree(source_copy_dir, dest_path)

                elif action_type == 'extract_archive':
                    arc_file = working_source / action.get('source', '')
                    raw_dest = action.get('destination', '{game_dir}')
                    dest_path = PatchExecutionEngine._resolve_action_destination(raw_dest, stage_root)

                    if not arc_file.exists():
                        raise PatchExtractionError(f"Archive file not found: {arc_file}")

                    log_callback(f"Extracting {arc_file.name} to game directory...")
                    extract_tmp = working_source / f"extracted_{arc_file.stem}"
                    arc_name = arc_file.name.lower()
                    before_extract = PatchExecutionEngine._snapshot_cache_files(PATCH_SOURCE_ROOT)

                    if arc_name.endswith('.zip'):
                        import zipfile
                        dest_path.mkdir(parents=True, exist_ok=True)
                        extract_tmp.mkdir(exist_ok=True)
                        with zipfile.ZipFile(arc_file, 'r') as zf:
                            PatchExecutionEngine._safe_extract_zip(zf, extract_tmp)
                    elif arc_name.endswith(('.tar.gz', '.tar.bz2', '.tar.xz', '.tar', '.tgz', '.tbz2', '.txz')):
                        import tarfile
                        dest_path.mkdir(parents=True, exist_ok=True)
                        extract_tmp.mkdir(exist_ok=True)
                        with tarfile.open(arc_file, 'r') as tar:
                            PatchExecutionEngine._safe_extract_tar(tar, extract_tmp)
                    elif arc_file.suffix.lower() in {".7z", ".rar"}:
                        seven_zip = resolve_tool("7z")
                        if not seven_zip:
                            raise PatchExtractionError(missing_tool_message("7z"))
                        PatchExecutionEngine._reject_7z_records(
                            PatchExecutionEngine._list_7z_records(arc_file, seven_zip),
                            arc_file,
                            extract_tmp,
                        )
                        dest_path.mkdir(parents=True, exist_ok=True)
                        extract_tmp.mkdir(exist_ok=True)
                        try:
                            subprocess.run(
                                [seven_zip, "x", "-y", f"-o{extract_tmp}", str(arc_file)],
                                check=True,
                                timeout=PatchExecutionEngine._SEVEN_ZIP_EXTRACT_TIMEOUT,
                            )
                        except subprocess.TimeoutExpired as exc:
                            raise PatchExtractionError("7z timed out after 15 minutes.") from exc
                    else:
                        raise PatchExtractionError(
                            f"Unsupported archive type '{arc_file.name}'. "
                            f"Supported suffixes: {_SUPPORTED_ARCHIVE_SUFFIXES}."
                        )

                    PatchExecutionEngine._finish_extract(extract_tmp, before_extract)
                    PatchExecutionEngine._reject_unpacked_tree(extract_tmp)

                    PatchExecutionEngine._merge_tree(extract_tmp, dest_path)

                elif action_type == 'run_proton_executable':
                    library_path = PatchExecutionEngine._proton_library_root(
                        game_data.get("library_path")
                    )
                    exe_file = working_source / action.get('source', '')

                    # 1. Safety Check: Verify the file actually exists before letting Wine crash
                    if not exe_file.exists():
                        files_present = [f.name for f in exe_file.parent.iterdir()] if exe_file.parent.exists() else []
                        raise ProtonExecutionError(f"Proton Error: File not found at '{exe_file}'.\nFiles in that folder: {files_present}")

                    # Proton/Wine maps the Linux root (/) to the Windows Z: drive.
                    # We must convert the path for Windows installers to understand it.
                    raw_win_dir = "Z:" + str(stage_root).replace('/', '\\')
                    # Wrap in literal quotes to protect spaces in Windows command line parsing
                    win_install_dir = f'"{raw_win_dir}"'

                    args = []
                    for arg in action.get('args', []):
                        arg_str = arg.replace("{game_dir}", str(stage_root))
                        arg_str = arg_str.replace("{game_dir_win}", win_install_dir)
                        args.append(arg_str)

                    proton_bin = PatchExecutionEngine._find_proton_executable(library_path)
                    if not proton_bin:
                        raise ProtonExecutionError("Could not find a Proton installation in your Steam library.")

                    compatdata_path = library_path / "steamapps" / "compatdata" / str(app_id)

                    log_callback(f"Running installer via {proton_bin.parent.name}...")

                    # Set up environment variables required by Proton
                    env = os.environ.copy()
                    env["STEAM_COMPAT_DATA_PATH"] = str(compatdata_path)
                    env["STEAM_COMPAT_CLIENT_INSTALL_PATH"] = str(SteamScanner.get_steam_root())
                    env["STEAM_COMPAT_APP_ID"] = str(app_id)
                    # Explicitly set WINEPREFIX for better stability
                    env["WINEPREFIX"] = str(compatdata_path / "pfx")

                    cmd = [str(proton_bin), "run", str(exe_file)] + args
                    logger.debug(f"Running command: {cmd}")

                    exe_cwd = exe_file.parent
                    try:
                        process = subprocess.run(cmd, env=env, cwd=exe_cwd, capture_output=True, text=True, timeout=900)
                    except subprocess.TimeoutExpired:
                        raise ProtonExecutionError("Proton executable timed out after 15 minutes.")
                    if process.returncode != 0:
                        logger.error(f"Proton Error Output:\n{process.stderr}")
                        raise ProtonExecutionError(f"Proton executable failed with code {process.returncode}")
                else:
                    raise PatchExtractionError(f"Unknown patch action type: '{action_type}'. Check patch.json for errors.")

            PatchExecutionEngine._require_live_unchanged(install_dir, live_baseline)

            # A patch action may have written .backup into the stage. Replace that
            # tree from the live backup, or create the backup only after it is gone.
            BackupManager.replace_stage_backup(
                stage_root,
                install_dir,
                app_id,
                game_data['name'],
                patch_source_dir=source_dir,
                log_callback=log_callback,
            )
            PatchExecutionEngine._require_live_unchanged(install_dir, live_baseline)

            tracking_file = stage_root / ".patch_applied.json"
            metadata = {
                "steam_app_id": app_id,
                "game_name": game_data['name'],
                "applied_timestamp": time.time(),
                "status": "success",
                "actions_applied": len(actions),
                "proton_action_ran": any(
                    action.get("type") == "run_proton_executable" for action in actions
                ),
                "source_path": str(source_dir) if source_dir else "",
                "actions": actions,
                "source_files": source_files,
            }
            with open(tracking_file, 'w') as f:
                json.dump(metadata, f)

            BackupManager.commit_directory_swap(stage_root, install_dir)
            swapped = True
            log_callback(f"Patch successfully applied to {game_data['name']}!")
            return True

        except Exception as e:
            logger.error(f"CRITICAL ERROR: {str(e)}")
            log_callback(f"Error applying patch: {str(e)}")
            raise e
        finally:
            if temp_dir and Path(temp_dir).exists():
                shutil.rmtree(temp_dir, ignore_errors=True)
            if game_staging is not None and Path(game_staging).exists() and not swapped:
                shutil.rmtree(game_staging, ignore_errors=True)
            if install_dir.exists():
                BackupManager.recover_interrupted_swap(install_dir)
