import os
import json
import re
import logging
from pathlib import Path
from typing import Dict, Optional, cast

from .types import PatchData
from .utils import extract_part_numbers, find_database_file as _find_db

logger = logging.getLogger(__name__)

try:
    import smbclient
except ImportError:
    smbclient = None


class PatchRepository:
    """Handles communicating with the NAS either via standard OS mounts or raw SMB."""

    BUNDLED_DB_PATH = Path(__file__).parent.parent / "vndb_steam_database.json"

    @classmethod
    def find_database_file(cls, explicit_path: Optional[Path] = None) -> Path:
        return _find_db(explicit_path)

    def __init__(self, config_manager, bundled_db_path: Optional[Path] = None):
        self.cm = config_manager
        self.bundled_db_path = bundled_db_path or self.find_database_file()
        self.available_patches: Dict[str, PatchData] = {}
        self._title_map: Optional[Dict[str, tuple[str, str]]] = None
        self._blank_local_logged = False

    ROMAN_NUMERAL_MAP = {
        "x": "10", "ix": "9", "viii": "8", "vii": "7", "vi": "6",
        "v": "5", "iv": "4", "iii": "3", "ii": "2", "i": "1"
    }
    _PAYLOAD_SUFFIXES = (
        ".pfs.010", ".pfs.040", ".pfs.011", ".pfs.041", ".pfs.020", ".pfs.050", ".xp3", ".arc",
    )
    _PARENT_NAME_PREFIXES = ("patch", "r18", "amanatsu_patch", "amanatsu_plus", "senrenbanka")
    _ARCHIVE_SUFFIXES = (".zip", ".7z", ".rar")

    def _get_number_variants(self, text: str) -> list[str]:
        """Generates variants swapping between Roman numerals and Arabic digits (e.g. 'part i' <-> 'part 1')."""
        variants = {text}
        for r, d in self.ROMAN_NUMERAL_MAP.items():
            pattern_r = rf"\b{r}\b"
            if re.search(pattern_r, text):
                variants.add(re.sub(pattern_r, d, text))
            pattern_d = rf"\b{d}\b"
            if re.search(pattern_d, text):
                variants.add(re.sub(pattern_d, r, text))
        return list(variants)

    def _normalize_title(self, text: str) -> str:
        t = text.lower()
        t = t.replace("+", " plus ")
        t = t.replace("&", " and ")
        t = re.sub(r"[\*\:\~\-\_\.\,\!\?\'\"\(/\)]", " ", t)
        t = re.sub(r"\s+", " ", t).strip()
        return t

    def _get_title_map(self) -> Dict[str, tuple[str, str]]:
        if self._title_map is not None:
            return self._title_map

        title_map: Dict[str, tuple[str, str]] = {}

        def _add_title(t_str: str, aid_val: str, v_name: str, overwrite: bool = False):
            if not t_str:
                return
            t_norm = self._normalize_title(t_str)
            for var in self._get_number_variants(t_norm):
                if overwrite or var not in title_map:
                    title_map[var] = (str(aid_val), v_name)
                # Also index clean version without edition/patch keywords
                c_var = re.sub(
                    r"(?i)\b(?:perfect edition|edition|r-?18|patch|steam|dlc|uncensored|restoration)\b|(?<!\w)18\+|\b18\s+plus\b",
                    "",
                    var,
                )
                c_var = re.sub(r"\s+", " ", c_var).strip()
                if c_var and (overwrite or c_var not in title_map):
                    title_map[c_var] = (str(aid_val), v_name)

        # 1. Index locally installed and owned Steam games (highest priority)
        try:
            from .steam_scanner import SteamScanner
            installed = SteamScanner.get_installed_games()
            for aid, ginfo in installed.items():
                gname = ginfo.get("name")
                if gname:
                    _add_title(gname, aid, gname, overwrite=True)

            owned = SteamScanner.get_owned_games()
            for aid, ginfo in owned.items():
                gname = ginfo.get("name")
                if gname and not gname.startswith("Steam App #"):
                    _add_title(gname, aid, gname, overwrite=False)
        except Exception as e:
            logger.debug(f"Could not index Steam games for patch title map: {e}")

        # 2. Index VNDB / offline database
        db_path = self.find_database_file(self.bundled_db_path)
        if db_path and db_path.exists():
            try:
                with open(db_path, "r", encoding="utf-8") as f:
                    db = json.load(f)
                for aid, data in db.items():
                    if str(aid).startswith("_") or not isinstance(data, dict):
                        continue

                    steam_title = data.get("steam_title") or data.get("title")
                    if steam_title:
                        _add_title(steam_title, aid, steam_title, overwrite=False)

                    vn_title = data.get("vn_title", "")
                    if vn_title:
                        _add_title(vn_title, aid, vn_title, overwrite=False)

                    display_title = steam_title or vn_title
                    title_parts = extract_part_numbers(display_title)
                    for p in data.get("patch_releases", []):
                        p_title = p.get("title", "")
                        if p_title:
                            patch_parts = extract_part_numbers(p_title)
                            if title_parts and patch_parts and not (title_parts & patch_parts):
                                continue
                            _add_title(p_title, aid, display_title, overwrite=False)
            except (OSError, json.JSONDecodeError) as e:
                logger.warning(f"Error loading title map for patch repository: {e}")

        self._title_map = title_map
        # Equal token sets after dropping the/a/an/edition. Partial titles are not matches.
        self._title_tokens = [
            (aid, v_title, set(re.sub(r"\b(edition|the|a|an)\b", "", t_norm).strip().split()))
            for t_norm, (aid, v_title) in title_map.items()
        ]
        return self._title_map

    def match_title_to_app_id(self, query: str) -> tuple[Optional[str], Optional[str]]:
        """Matches a folder or archive name to a Steam AppID and title."""
        title_map = self._get_title_map()
        if not title_map or not query:
            return None, None

        q_norm = self._normalize_title(query)
        q_clean = re.sub(
            r"(?i)\b(?:perfect edition|edition|r-?18|patch|steam|dlc|rar|zip|7z)\b|(?<!\w)18\+|\b18\s+plus\b",
            "",
            q_norm,
        ).strip()
        q_clean = re.sub(r"\s+", " ", q_clean).strip()

        # 1. Exact and normalized matching (checking number variants)
        for var in self._get_number_variants(q_norm):
            if var in title_map:
                return title_map[var]

        for var in self._get_number_variants(q_clean):
            if var in title_map:
                return title_map[var]

        # Equal token sets only. A partial title is not a match.
        for q_check in (q_clean, q_norm):
            for var in self._get_number_variants(q_check):
                q_words = set(var.split())
                if not q_words:
                    continue
                for aid, v_title, t_words in getattr(self, "_title_tokens", []):
                    if q_words == t_words:
                        return aid, v_title

        return None, None

    def refresh_patches(self):
        """Scans the repository (Local or SMB) recursively and builds a map of available patches."""
        self.available_patches = {}
        mode = self.cm.config.get("mode")

        if mode == "local":
            self._scan_local()
        elif mode == "smb":
            self._scan_smb()

    def _extract_readme_candidates(self, files: list[str], read_func) -> list[str]:
        """
        Inspects readme files in the patch directory to extract explicit game title candidates
        from official patch distributions (e.g. Shiravune, MangaGamer, JAST).
        """
        readme_files = [f for f in files if re.search(r"(?i)^readme.*\.txt$", f)]
        candidates = []
        for rf in readme_files:
            # 1. Check filename patterns like readme_CRBD2.txt -> Criminal Border 2 / Liminal Border Part 2
            m_code = re.search(r"(?i)readme_([a-z]+)(\d+)\.txt", rf)
            if m_code:
                code, num = m_code.group(1).lower(), m_code.group(2)
                if code == "crbd":
                    candidates.append(f"Liminal Border Part {num}")
                    candidates.append(f"Criminal Border {num}")

            # 2. Check content of readme
            try:
                raw_bytes = read_func(rf)
                if not raw_bytes:
                    continue
                content = None
                for enc in ["utf-16", "utf-8", "cp1252", "latin-1"]:
                    try:
                        content = raw_bytes.decode(enc)
                        break
                    except (UnicodeDecodeError, LookupError):
                        continue
                if content:
                    matches = re.findall(
                        r'(?i)(?:patch for(?: the [a-z0-9_-]+ version of)?|installation folder of)\s+["“]([^"”\r\n]+)["”]',
                        content,
                    )
                    for m in matches:
                        for part in m.split("/"):
                            cand = part.strip()
                            if cand and cand not in candidates:
                                candidates.append(cand)
            except Exception as e:
                logger.debug(f"Error reading readme {rf}: {e}")
        return candidates

    def _store_first(self, app_id, record: dict) -> None:
        """Keep the first record for an app id. A later folder does not replace it."""
        key = str(app_id)
        if key in self.available_patches:
            return
        self.available_patches[key] = cast(PatchData, record)

    def _match_readme_or_name(self, readme_candidates, fallback: str):
        for cand in readme_candidates:
            aid, title = self.match_title_to_app_id(cand)
            if aid:
                return aid, title
        return self.match_title_to_app_id(fallback)

    def _payload_folder_name(self, folder_name: str, parent_name: str) -> str:
        if folder_name.lower().startswith(self._PARENT_NAME_PREFIXES):
            return parent_name
        return folder_name

    def _auto_record(self, aid: str, title, fallback_name: str, actions: list, source_dir: str):
        return aid, {
            "steam_app_id": aid,
            "game_name": title or fallback_name,
            "actions": actions,
            "patch_source_dir": source_dir,
        }

    def _records_for_directory(
        self,
        *,
        folder_name: str,
        parent_name: str,
        files: list,
        subdir_names: list,
        readme_candidates: list,
        explicit: Optional[dict],
        source_dir: str,
    ) -> tuple[list, bool]:
        """Return patch records for one directory and whether descent should stop.

        An explicit patch.json, a matched RPA folder, and a matched engine payload
        stop descent even when that app id was already stored.
        """
        if explicit is not None and explicit.get("steam_app_id") is not None:
            data = dict(explicit)
            data["patch_source_dir"] = source_dir
            return [(str(explicit.get("steam_app_id")), data)], True

        rpa_files = [name for name in files if name.endswith(".rpa")]
        if rpa_files:
            aid, title = self._match_readme_or_name(readme_candidates, folder_name)
            if aid:
                actions = [
                    {"type": "copy_file", "source": rpa, "destination": "{game_dir}/game/"}
                    for rpa in rpa_files
                ]
                return [self._auto_record(aid, title, folder_name, actions, source_dir)], True

        payload_files = [
            name for name in files if any(name.endswith(ext) for ext in self._PAYLOAD_SUFFIXES)
        ]
        if payload_files or "movie" in subdir_names:
            name_candidate = self._payload_folder_name(folder_name, parent_name)
            aid, title = self._match_readme_or_name(readme_candidates, name_candidate)
            if aid:
                actions = [{"type": "copy_file", "source": ".", "destination": "{game_dir}/"}]
                return [self._auto_record(aid, title, name_candidate, actions, source_dir)], True

        records = []
        archives = [
            name for name in files if any(name.lower().endswith(ext) for ext in self._ARCHIVE_SUFFIXES)
        ]
        for arc in archives:
            aid, title = self.match_title_to_app_id(arc)
            if not aid:
                aid, title = self._match_readme_or_name(readme_candidates, folder_name)
            if not aid:
                continue
            actions = [{"type": "extract_archive", "source": arc, "destination": "{game_dir}/"}]
            records.append(self._auto_record(aid, title, folder_name, actions, source_dir))
        return records, False

    def _walk_patches(self, source, root) -> None:
        seen = set()

        def visit(path) -> None:
            label = source.label(path)
            if label in seen:
                return
            seen.add(label)
            folder_name, parent_name = source.names(path)
            try:
                files, subdirs = source.list_children(path)
            except OSError as exc:
                source.note_list_error(path, exc)
                return
            explicit = source.read_explicit(path)
            if explicit is None:
                readme_candidates = self._extract_readme_candidates(
                    files,
                    lambda fname, current=path: source.read_prefix(current, fname),
                )
            else:
                readme_candidates = []
            records, prune = self._records_for_directory(
                folder_name=folder_name,
                parent_name=parent_name,
                files=files,
                subdir_names=[name for name, _sub in subdirs],
                readme_candidates=readme_candidates,
                explicit=explicit,
                source_dir=label,
            )
            for app_id, record in records:
                self._store_first(app_id, record)
            if prune:
                return
            for _name, subpath in subdirs:
                if subpath is None:
                    continue
                visit(subpath)

        visit(root)

    def _scan_local(self):
        raw = self.cm.config.get("local_path")
        if raw is None or not str(raw).strip():
            if not self._blank_local_logged:
                logger.info("Local patch directory is not configured")
                self._blank_local_logged = True
            return
        base_path = Path(str(raw).strip())
        if not base_path.exists():
            logger.warning(f"Local patch directory not found: {base_path}")
            return

        self._walk_patches(_LocalPatchSource(), base_path)

    def _scan_smb(self):
        if smbclient is None:
            logger.error("SMB mode requires 'smbprotocol' package. Install with: pip install smbprotocol")
            return

        server = self.cm.config.get("smb_server")
        share = self.cm.config.get("smb_share")
        subpath = self.cm.config.get("smb_path")
        username = self.cm.config.get("smb_username")
        password = self.cm.config.get("smb_password")

        if not server or not share:
            return

        try:
            smbclient.register_session(server, username=username, password=password)
            base_unc = rf"\\{server}\{share}\{subpath.strip('/')}"
            self._walk_patches(_SmbPatchSource(), base_unc)
        except Exception as exc:
            logger.error(f"SMB Connection Error: {exc}")


class _LocalPatchSource:
    """Directory reads for a local patch folder. Symlink directories are not walked."""

    def names(self, path: Path) -> tuple[str, str]:
        return path.name, path.parent.name

    def label(self, path: Path) -> str:
        return str(path)

    def note_list_error(self, path: Path, exc: OSError) -> None:
        logger.debug(f"Error listing local directory {path}: {exc}")

    def list_children(self, path: Path):
        files: list[str] = []
        subdirs: list[tuple[str, Optional[Path]]] = []
        with os.scandir(path) as entries:
            for entry in entries:
                try:
                    if entry.is_dir(follow_symlinks=False):
                        subdirs.append((entry.name, Path(entry.path)))
                    elif entry.is_symlink() and entry.is_dir(follow_symlinks=True):
                        subdirs.append((entry.name, None))
                    else:
                        files.append(entry.name)
                except OSError:
                    continue
        return files, subdirs

    def read_explicit(self, path: Path) -> Optional[dict]:
        patch_json = path / "patch.json"
        if not patch_json.exists():
            return None
        try:
            with open(patch_json, "r", encoding="utf-8") as handle:
                data = json.load(handle)
            app_id = data.get("steam_app_id")
        except (OSError, json.JSONDecodeError) as exc:
            logger.warning(f"Error reading {patch_json}: {exc}")
            return None
        if app_id is None:
            return None
        return data

    def read_prefix(self, path: Path, fname: str) -> bytes:
        target = path / fname
        try:
            if target.is_file() and target.stat().st_size < 65536:
                return target.read_bytes()
        except OSError:
            pass
        return b""


class _SmbPatchSource:
    """Directory reads for an SMB share. Paths stay in UNC form."""

    def names(self, path: str) -> tuple[str, str]:
        parts = [part for part in str(path).split("\\") if part]
        folder = parts[-1] if parts else ""
        parent = parts[-2] if len(parts) >= 2 else folder
        return folder, parent

    def label(self, path: str) -> str:
        return str(path)

    def note_list_error(self, path: str, exc: OSError) -> None:
        logger.debug(f"Error listing SMB directory {path}: {exc}")

    def list_children(self, path: str):
        entries = smbclient.listdir(path)
        files = []
        subdirs = []
        for entry in entries:
            entry_unc = rf"{path}\{entry}"
            try:
                stat = smbclient.stat(entry_unc)
            except OSError as exc:
                logger.debug(f"Error statting SMB entry {entry_unc}: {exc}")
                continue
            if stat.st_mode & 0o040000:
                subdirs.append((entry, entry_unc))
            else:
                files.append(entry)
        return files, subdirs

    def read_explicit(self, path: str) -> Optional[dict]:
        patch_json_unc = rf"{path}\patch.json"
        try:
            with smbclient.open_file(patch_json_unc, mode="r") as handle:
                data = json.load(handle)
            app_id = data.get("steam_app_id")
        except (OSError, json.JSONDecodeError) as exc:
            logger.debug(f"Error reading patch.json at {patch_json_unc}: {exc}")
            return None
        if app_id is None:
            return None
        return data

    def read_prefix(self, path: str, fname: str) -> bytes:
        try:
            with smbclient.open_file(rf"{path}\{fname}", mode="rb") as handle:
                return handle.read(65536)
        except Exception:
            return b""
