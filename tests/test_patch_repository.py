import io
import json
import logging
from unittest.mock import patch, MagicMock
from vnpatchmanager import PatchRepository, ConfigManager


def test_refresh_patches_dispatches(temp_config_dir):
    cm = ConfigManager()
    repo = PatchRepository(cm)

    with patch.object(repo, "_scan_local") as mock_local, \
         patch.object(repo, "_scan_smb") as mock_smb:
        cm.config["mode"] = "local"
        repo.refresh_patches()
        mock_local.assert_called_once()
        mock_smb.assert_not_called()

        mock_local.reset_mock()
        cm.config["mode"] = "smb"
        repo.refresh_patches()
        mock_smb.assert_called_once()
        mock_local.assert_not_called()


def test_scan_local_success(temp_config_dir, mock_patch_repo):
    cm = ConfigManager()
    cm.config["mode"] = "local"
    cm.config["local_path"] = str(mock_patch_repo["repo_dir"])

    repo = PatchRepository(cm)
    repo.refresh_patches()

    assert "900001" in repo.available_patches
    assert "900002" in repo.available_patches
    assert "900003" in repo.available_patches

    patch1 = repo.available_patches["900001"]
    assert patch1["title"] == "Synthetic VN Alpha English Patch"
    assert patch1["patch_source_dir"] == str(mock_patch_repo["patch1_dir"])


def test_blank_local_path_does_not_walk_cwd(temp_config_dir, tmp_path, monkeypatch, caplog):
    """A blank folder is not configured. It must not scan the daemon's working directory."""
    work = tmp_path / "cwd"
    work.mkdir()
    (work / "patch.json").write_text(json.dumps({"steam_app_id": 7, "title": "Cwd"}))
    monkeypatch.chdir(work)
    cm = ConfigManager()
    cm.config["mode"] = "local"
    cm.config["local_path"] = "  "
    repo = PatchRepository(cm)
    with caplog.at_level(logging.INFO, logger="vnpatchmanager.patch_repository"):
        repo.refresh_patches()
        repo.refresh_patches()
    assert repo.available_patches == {}
    assert caplog.text.count("Local patch directory is not configured") == 1


def test_scan_local_nonexistent_directory(temp_config_dir, tmp_path, caplog):
    cm = ConfigManager()
    cm.config["mode"] = "local"
    cm.config["local_path"] = str(tmp_path / "nonexistent_patches_folder")

    repo = PatchRepository(cm)
    repo.refresh_patches()

    assert repo.available_patches == {}
    assert "Local patch directory not found" in caplog.text


def test_scan_local_corrupt_and_missing_appid_json(temp_config_dir, tmp_path, caplog):
    repo_dir = tmp_path / "patch_tests"
    repo_dir.mkdir()

    # Corrupt JSON
    bad_dir = repo_dir / "corrupted_patch"
    bad_dir.mkdir()
    (bad_dir / "patch.json").write_text("{ corrupt json")

    # Missing steam_app_id
    no_appid_dir = repo_dir / "no_appid_patch"
    no_appid_dir.mkdir()
    (no_appid_dir / "patch.json").write_text(json.dumps({"title": "No ID"}))

    # Valid patch
    good_dir = repo_dir / "good_patch"
    good_dir.mkdir()
    (good_dir / "patch.json").write_text(json.dumps({"steam_app_id": 555, "title": "Good"}))

    cm = ConfigManager()
    cm.config["mode"] = "local"
    cm.config["local_path"] = str(repo_dir)

    repo = PatchRepository(cm)
    repo.refresh_patches()

    assert "555" in repo.available_patches
    assert "None" not in repo.available_patches
    assert "Error reading" in caplog.text


def test_scan_smb_missing_server_or_share(temp_config_dir):
    cm = ConfigManager()
    cm.config["mode"] = "smb"
    cm.config["smb_server"] = ""
    cm.config["smb_share"] = ""

    repo = PatchRepository(cm)
    with patch("smbclient.register_session") as mock_reg:
        repo.refresh_patches()
        mock_reg.assert_not_called()
        assert repo.available_patches == {}


def test_scan_smb_success(temp_config_dir):
    cm = ConfigManager()
    cm.config["mode"] = "smb"
    cm.config["smb_server"] = "192.168.1.100"
    cm.config["smb_share"] = "VNShare"
    cm.config["smb_path"] = "Patches/"
    cm.config["smb_username"] = "vnuser"
    cm.config["smb_password"] = "pass123"

    repo = PatchRepository(cm)

    # Mock directory items
    mock_items = ["SyntheticAlphaPatch", "File.txt", "SyntheticBetaPatch"]

    # Mock stat returning directory mode (0o040000) for dirs, regular file for File.txt
    def mock_stat(path):
        stat_res = MagicMock()
        if "SyntheticAlphaPatch" in path or "SyntheticBetaPatch" in path:
            stat_res.st_mode = 0o040755
        else:
            stat_res.st_mode = 0o100644
        return stat_res

    # Mock file contents for patch.json
    def mock_open_file(path, mode='r'):
        if r"SyntheticAlphaPatch\patch.json" in path:
            content = json.dumps({"steam_app_id": 900001, "title": "Synthetic VN Alpha SMB Patch"})
            return io.StringIO(content)
        elif r"SyntheticBetaPatch\patch.json" in path:
            content = json.dumps({"steam_app_id": 900002, "title": "Synthetic VN Beta SMB Patch"})
            return io.StringIO(content)
        else:
            raise OSError(2, "File not found")

    with patch("smbclient.register_session") as mock_reg, \
         patch("smbclient.listdir", return_value=mock_items) as mock_list, \
         patch("smbclient.stat", side_effect=mock_stat), \
         patch("smbclient.open_file", side_effect=mock_open_file):

        repo.refresh_patches()

        mock_reg.assert_called_once_with("192.168.1.100", username="vnuser", password="pass123")
        assert mock_list.called
        assert "900001" in repo.available_patches
        assert "900002" in repo.available_patches
        assert repo.available_patches["900001"]["title"] == "Synthetic VN Alpha SMB Patch"
        assert repo.available_patches["900001"]["patch_source_dir"] == r"\\192.168.1.100\VNShare\Patches\SyntheticAlphaPatch"


def test_scan_smb_connection_error(temp_config_dir, caplog):
    cm = ConfigManager()
    cm.config["mode"] = "smb"
    cm.config["smb_server"] = "192.168.1.100"
    cm.config["smb_share"] = "VNShare"

    repo = PatchRepository(cm)
    with patch("smbclient.register_session", side_effect=Exception("SMB Timeout")):
        repo.refresh_patches()
        assert repo.available_patches == {}
        assert "SMB Timeout" in caplog.text


def test_scan_local_recursive_and_auto_detection(temp_config_dir, tmp_path):
    repo_dir = tmp_path / "patches"
    repo_dir.mkdir()

    # 1. Ren'Py nested folder without patch.json
    renpy_dir = repo_dir / "Mock Series" / "Synthetic Renpy Adventure"
    renpy_dir.mkdir(parents=True)
    (renpy_dir / "assets.rpa").write_bytes(b"rpa data")

    # 2. Extracted engine payload nested folder without patch.json
    engine_dir = repo_dir / "Synthetic PFS Game" / "PFS_Patch_2026"
    engine_dir.mkdir(parents=True)
    (engine_dir / "game_data.pfs.040").write_bytes(b"pfs data")
    (engine_dir / "game_data.pfs.041").write_bytes(b"pfs data")

    # 3. Archive file without patch.json
    archive_dir = repo_dir / "Synthetic Zip Mystery"
    archive_dir.mkdir(parents=True)
    (archive_dir / "SyntheticMystery_R18patch.zip").write_bytes(b"zip data")

    # 4. Explicit patch.json taking priority
    explicit_dir = repo_dir / "Synthetic Explicit VN"
    explicit_dir.mkdir(parents=True)
    (explicit_dir / "patch.json").write_text(json.dumps({
        "steam_app_id": "900040",
        "game_name": "Synthetic Explicit VN",
        "actions": [{"type": "copy_file", "source": "patch_data", "destination": "{game_dir}/"}]
    }))

    cm = ConfigManager()
    cm.config["mode"] = "local"
    cm.config["local_path"] = str(repo_dir)

    repo = PatchRepository(cm)

    def mock_match(query):
        if "Synthetic Renpy Adventure" in query:
            return "900010", "Synthetic Renpy Adventure"
        if "Synthetic PFS Game" in query or "PFS_Patch" in query:
            return "900020", "Synthetic PFS Game"
        if "Synthetic Zip Mystery" in query or "SyntheticMystery" in query:
            return "900030", "Synthetic Zip Mystery"
        return None, None

    with patch.object(repo, "match_title_to_app_id", side_effect=mock_match):
        repo.refresh_patches()

    # Synthetic Renpy AppID 900010
    assert "900010" in repo.available_patches
    renpy_patch = repo.available_patches["900010"]
    assert renpy_patch["actions"][0]["destination"] == "{game_dir}/game/"

    # Synthetic PFS AppID 900020
    assert "900020" in repo.available_patches
    pfs_patch = repo.available_patches["900020"]
    assert pfs_patch["actions"][0]["destination"] == "{game_dir}/"

    # Synthetic Zip AppID 900030
    assert "900030" in repo.available_patches
    zip_patch = repo.available_patches["900030"]
    assert zip_patch["actions"][0]["type"] == "extract_archive"

    # Synthetic Explicit AppID 900040
    assert "900040" in repo.available_patches
    assert repo.available_patches["900040"]["actions"][0]["source"] == "patch_data"


def test_title_map_and_match_title_to_app_id(tmp_path, temp_config_dir):
    fake_db = tmp_path / "vndb_patches.json"
    fake_db.write_text(json.dumps({
        "900001": {
            "vn_title": "Synthetic VN Alpha: Special Edition",
            "patch_releases": [{"title": "Alpha 18+ Restoration DLC Patch"}]
        },
        "900002": {
            "vn_title": "Synthetic Visual Novel Beta",
            "patch_releases": []
        }
    }))

    cm = ConfigManager()
    repo = PatchRepository(cm, bundled_db_path=fake_db)

    # 1. Exact match against VN Title
    aid, title = repo.match_title_to_app_id("Synthetic VN Alpha: Special Edition")
    assert aid == "900001"
    assert title == "Synthetic VN Alpha: Special Edition"

    # 2. Match against patch release title
    aid, title = repo.match_title_to_app_id("Alpha 18+ Restoration DLC Patch")
    assert aid == "900001"

    # 3. Normalized / clean string match
    aid, title = repo.match_title_to_app_id("Synthetic Visual Novel Beta - Perfect Edition")
    assert aid == "900002"

    # 4. A partial title is not an exact normalized match
    assert repo.match_title_to_app_id("Synthetic Beta") == (None, None)

    # 5. Empty or unknown query
    assert repo.match_title_to_app_id("") == (None, None)
    assert repo.match_title_to_app_id("Completely Unrelated Game 2026") == (None, None)


def test_scan_smb_missing_module(temp_config_dir, caplog):
    cm = ConfigManager()
    cm.config["mode"] = "smb"
    cm.config["smb_server"] = "192.168.1.50"
    cm.config["smb_share"] = "Share"

    repo = PatchRepository(cm)
    with patch("vnpatchmanager.patch_repository.smbclient", None):
        repo._scan_smb()
        assert "SMB mode requires 'smbprotocol' package" in caplog.text


def test_scan_smb_rpa_auto_detection_and_oserrors(temp_config_dir, tmp_path):
    cm = ConfigManager()
    cm.config["mode"] = "smb"
    cm.config["smb_server"] = "192.168.1.100"
    cm.config["smb_share"] = "VNShare"
    cm.config["smb_path"] = "Patches/"

    repo = PatchRepository(cm)

    def mock_listdir(unc):
        if unc.endswith("ErrorFolder"):
            raise OSError("Permission denied")
        if unc.endswith("RenpyShare"):
            return ["archive.rpa"]
        return ["RenpyShare", "ErrorFolder"]

    def mock_stat(unc):
        stat_res = MagicMock()
        if unc.endswith("ErrorFolder"):
            raise OSError("Stat failed")
        if unc.endswith(".rpa"):
            stat_res.st_mode = 0o100644
        else:
            stat_res.st_mode = 0o040755
        return stat_res

    with patch("smbclient.register_session"), \
         patch("smbclient.open_file", side_effect=OSError(2, "No patch.json")), \
         patch("smbclient.listdir", side_effect=mock_listdir), \
         patch("smbclient.stat", side_effect=mock_stat), \
         patch.object(repo, "match_title_to_app_id", return_value=("900010", "Synthetic Renpy Adventure")):
        repo.refresh_patches()
        assert "900010" in repo.available_patches
        patch_info = repo.available_patches["900010"]
        assert patch_info["actions"][0]["type"] == "copy_file"
        assert patch_info["actions"][0]["source"] == "archive.rpa"


def test_find_database_file_and_cache_fallback(tmp_path, temp_config_dir):
    cache_db = tmp_path / "vndb_cache.json"
    cache_db.write_text(json.dumps({
        "_schema_version": 3,
        "_timestamp": 12345678,
        "900088": {
            "vn_title": "Cache Fallback Romance VN",
            "has_18plus_en_patch": True
        }
    }))

    with patch.object(PatchRepository, "find_database_file", return_value=cache_db):
        cm = ConfigManager()
        repo = PatchRepository(cm, bundled_db_path=cache_db)
        aid, title = repo.match_title_to_app_id("Cache Fallback Romance VN")
        assert aid == "900088"
        assert title == "Cache Fallback Romance VN"


def test_scan_local_multiple_archives_in_same_folder(temp_config_dir, tmp_path):
    repo_dir = tmp_path / "multi_archives"
    repo_dir.mkdir()

    (repo_dir / "GameA_Patch.zip").write_bytes(b"zip a")
    (repo_dir / "GameB_Patch.zip").write_bytes(b"zip b")

    sub_dir = repo_dir / "subfolder"
    sub_dir.mkdir()
    (sub_dir / "GameC_Patch.7z").write_bytes(b"7z c")

    cm = ConfigManager()
    cm.config["mode"] = "local"
    cm.config["local_path"] = str(repo_dir)

    repo = PatchRepository(cm)

    def mock_match(query):
        if "GameA" in query:
            return "900101", "Game A"
        if "GameB" in query:
            return "900102", "Game B"
        if "GameC" in query:
            return "900103", "Game C"
        return None, None

    with patch.object(repo, "match_title_to_app_id", side_effect=mock_match):
        repo.refresh_patches()

    assert "900101" in repo.available_patches
    assert "900102" in repo.available_patches
    assert "900103" in repo.available_patches


def test_match_installed_steam_game_takes_precedence(temp_config_dir, tmp_path):
    cm = ConfigManager()
    mock_installed = {
        "2552410": {"name": "Liminal Border Part I", "path": "/fake/path", "is_installed": True}
    }
    fake_db = tmp_path / "vndb_empty.json"
    fake_db.write_text(json.dumps({}))

    with patch("vnpatchmanager.steam_scanner.SteamScanner.get_installed_games", return_value=mock_installed), \
         patch("vnpatchmanager.steam_scanner.SteamScanner.get_owned_games", return_value={}):
        repo = PatchRepository(cm, bundled_db_path=fake_db)
        aid, title = repo.match_title_to_app_id("Liminal Border Part I")
        assert aid == "2552410"
        assert title == "Liminal Border Part I"


def test_match_roman_numeral_and_arabic_digit_variants(temp_config_dir, tmp_path):
    cm = ConfigManager()
    mock_installed = {
        "2552410": {"name": "Liminal Border Part I", "path": "/fake/path", "is_installed": True}
    }
    fake_db = tmp_path / "vndb_empty.json"
    fake_db.write_text(json.dumps({}))

    with patch("vnpatchmanager.steam_scanner.SteamScanner.get_installed_games", return_value=mock_installed), \
         patch("vnpatchmanager.steam_scanner.SteamScanner.get_owned_games", return_value={}):
        repo = PatchRepository(cm, bundled_db_path=fake_db)

        # Query with Arabic numeral '1' instead of Roman 'I'
        aid, title = repo.match_title_to_app_id("Liminal Border Part 1")
        assert aid == "2552410"
        assert title == "Liminal Border Part I"

        # Query with underscore and suffix
        aid, title = repo.match_title_to_app_id("Liminal_Border_Part_1_Patch")
        assert aid == "2552410"


def test_patch_release_18plus_regex_stripping(temp_config_dir, tmp_path):
    fake_db = tmp_path / "vndb_test_18.json"
    fake_db.write_text(json.dumps({
        "100001": {
            "vn_title": "Crimson Horizon",
            "patch_releases": [
                {"title": "Crimson Horizon Part I - 18+ DLC"}
            ]
        }
    }))

    cm = ConfigManager()
    with patch("vnpatchmanager.steam_scanner.SteamScanner.get_installed_games", return_value={}), \
         patch("vnpatchmanager.steam_scanner.SteamScanner.get_owned_games", return_value={}):
        repo = PatchRepository(cm, bundled_db_path=fake_db)

        # Exact clean title without '18+ DLC'
        aid, title = repo.match_title_to_app_id("Crimson Horizon Part I")
        assert aid == "100001"

        # Arabic variant
        aid, title = repo.match_title_to_app_id("Crimson Horizon Part 1")
        assert aid == "100001"


def test_multi_release_no_blind_overwrite(temp_config_dir, tmp_path):
    fake_db = tmp_path / "vndb_multi.json"
    fake_db.write_text(json.dumps({
        "2552410": {
            "vn_title": "Criminal Border",
            "steam_title": "Liminal Border Part I",
            "patch_releases": [{"title": "Liminal Border Part I - 18+ DLC"}]
        },
        "3591440": {
            "vn_title": "Criminal Border",
            "steam_title": "Liminal Border Part IV",
            "patch_releases": [
                {"title": "Liminal Border Part I - 18+ DLC"},
                {"title": "Liminal Border Part IV - 18+ DLC"}
            ]
        }
    }))

    cm = ConfigManager()
    with patch("vnpatchmanager.steam_scanner.SteamScanner.get_installed_games", return_value={}), \
         patch("vnpatchmanager.steam_scanner.SteamScanner.get_owned_games", return_value={}):
        repo = PatchRepository(cm, bundled_db_path=fake_db)

        aid_1, _ = repo.match_title_to_app_id("Liminal Border Part I")
        assert aid_1 == "2552410"

        aid_4, _ = repo.match_title_to_app_id("Liminal Border Part IV")
        assert aid_4 == "3591440"


def test_scan_smb_engine_payload_and_archive_auto_detection(temp_config_dir):
    cm = ConfigManager()
    cm.config["mode"] = "smb"
    cm.config["smb_server"] = "192.168.1.100"
    cm.config["smb_share"] = "VNShare"
    cm.config["smb_path"] = "Patches/"

    repo = PatchRepository(cm)

    def mock_listdir(unc):
        if unc.endswith("EnginePatch"):
            return ["update.xp3", "data.arc"]
        if unc.endswith("ArchiveShare"):
            return ["Clannad_Voice_Patch.zip", "Kanon_Patch.7z"]
        return ["EnginePatch", "ArchiveShare"]

    def mock_stat(unc):
        stat_res = MagicMock()
        if unc.endswith((".xp3", ".arc", ".zip", ".7z")):
            stat_res.st_mode = 0o100644
        else:
            stat_res.st_mode = 0o040755
        return stat_res

    def mock_match(title):
        if "EnginePatch" in title:
            return "900020", "Synthetic Engine Game"
        if "Clannad" in title:
            return "900021", "Clannad"
        if "Kanon" in title:
            return "900022", "Kanon"
        return None, None

    with patch("smbclient.register_session"), \
         patch("smbclient.open_file", side_effect=OSError(2, "No patch.json")), \
         patch("smbclient.listdir", side_effect=mock_listdir), \
         patch("smbclient.stat", side_effect=mock_stat), \
         patch.object(repo, "match_title_to_app_id", side_effect=mock_match):
        repo.refresh_patches()

        # Check engine payload auto-detection
        assert "900020" in repo.available_patches
        assert repo.available_patches["900020"]["actions"][0]["type"] == "copy_file"
        assert repo.available_patches["900020"]["actions"][0]["source"] == "."

        # Check archive auto-detection
        assert "900021" in repo.available_patches
        assert repo.available_patches["900021"]["actions"][0]["type"] == "extract_archive"
        assert repo.available_patches["900021"]["actions"][0]["source"] == "Clannad_Voice_Patch.zip"

        assert "900022" in repo.available_patches
        assert repo.available_patches["900022"]["actions"][0]["type"] == "extract_archive"
        assert repo.available_patches["900022"]["actions"][0]["source"] == "Kanon_Patch.7z"


def test_liminal_border_all_parts_match_and_number_variants(temp_config_dir):
    cm = ConfigManager()
    with patch("vnpatchmanager.steam_scanner.SteamScanner.get_installed_games", return_value={}), \
         patch("vnpatchmanager.steam_scanner.SteamScanner.get_owned_games", return_value={}):
        repo = PatchRepository(cm)

        # Roman numeral tests
        assert repo.match_title_to_app_id("Liminal Border Part I")[0] == "2552410"
        assert repo.match_title_to_app_id("Liminal Border Part II")[0] == "2730350"
        assert repo.match_title_to_app_id("Liminal Border Part III")[0] == "3094040"
        assert repo.match_title_to_app_id("Liminal Border Part IV")[0] == "3591440"

        # Arabic numeral tests
        assert repo.match_title_to_app_id("Liminal Border Part 1")[0] == "2552410"
        assert repo.match_title_to_app_id("Liminal Border Part 2")[0] == "2730350"
        assert repo.match_title_to_app_id("Liminal Border Part 3")[0] == "3094040"
        assert repo.match_title_to_app_id("Liminal Border Part 4")[0] == "3591440"


def test_liminal_border_no_cross_part_contamination(temp_config_dir, tmp_path):
    fake_db = tmp_path / "vndb_conflict.json"
    fake_db.write_text(json.dumps({
        "3094040": {
            "vn_title": "Criminal Border",
            "steam_title": "Liminal Border Part III",
            "patch_releases": [
                {"title": "Liminal Border Part II - 18+ DLC"},
                {"title": "Liminal Border Part III - 18+ DLC"},
                {"title": "Liminal Border Part IV - 18+ DLC"}
            ]
        },
        "3591440": {
            "vn_title": "Criminal Border",
            "steam_title": "Liminal Border Part IV",
            "patch_releases": [
                {"title": "Liminal Border Part IV - 18+ DLC"}
            ]
        }
    }))

    cm = ConfigManager()
    with patch("vnpatchmanager.steam_scanner.SteamScanner.get_installed_games", return_value={}), \
         patch("vnpatchmanager.steam_scanner.SteamScanner.get_owned_games", return_value={}):
        repo = PatchRepository(cm, bundled_db_path=fake_db)

        # Part IV must NOT be hijacked by 3094040
        aid_4, _ = repo.match_title_to_app_id("Liminal Border Part IV")
        assert aid_4 == "3591440"

        # Part III must match 3094040
        aid_3, _ = repo.match_title_to_app_id("Liminal Border Part III")
        assert aid_3 == "3094040"


def test_readme_metadata_inspection_utf16_crbd2(temp_config_dir, tmp_path):
    patch_dir = tmp_path / "Liminal Border Part IV"
    patch_dir.mkdir()
    (patch_dir / "patch.xp3").write_bytes(b"dummy payload")

    # Write UTF-16 LE readme with BOM
    readme_content = (
        'This file is the R-18 upgrade patch for the STEAM version of '
        '"Liminal Border Part 2 / Criminal Border 2nd offence".\n'
        'Move "patch.xp3" to the installation folder of "Liminal Border Part 2".'
    )
    (patch_dir / "readme_CRBD2.txt").write_bytes(b"\xff\xfe" + readme_content.encode("utf-16-le"))

    cm = ConfigManager()
    cm.config["mode"] = "local"
    cm.config["local_path"] = str(tmp_path)

    with patch("vnpatchmanager.steam_scanner.SteamScanner.get_installed_games", return_value={}), \
         patch("vnpatchmanager.steam_scanner.SteamScanner.get_owned_games", return_value={}):
        repo = PatchRepository(cm)
        repo.refresh_patches()

        # The patch should be attached to Part II (2730350) despite the folder name being Part IV
        assert "2730350" in repo.available_patches
        assert repo.available_patches["2730350"]["steam_app_id"] == "2730350"
        assert repo.available_patches["2730350"]["game_name"] == "Liminal Border Part II"


def test_title_map_logs_steam_and_database_failures(tmp_path, temp_config_dir, caplog):
    bad_db = tmp_path / "vndb.json"
    bad_db.write_text("{")
    caplog.set_level(logging.DEBUG, logger="vnpatchmanager.patch_repository")
    repo = PatchRepository(ConfigManager(), bundled_db_path=bad_db)
    with patch(
        "vnpatchmanager.steam_scanner.SteamScanner.get_installed_games",
        side_effect=OSError("steam down"),
    ):
        assert repo.match_title_to_app_id("Example Novel") == (None, None)
    assert "Could not index Steam games" in caplog.text
    assert "Error loading title map" in caplog.text


def test_match_title_returns_an_exact_token_set(tmp_path, temp_config_dir):
    fake_db = tmp_path / "vndb.json"
    fake_db.write_text(json.dumps({
        "900001": {"vn_title": "The Example Novel", "patch_releases": []},
    }))
    repo = PatchRepository(ConfigManager(), bundled_db_path=fake_db)
    with patch("vnpatchmanager.steam_scanner.SteamScanner.get_installed_games", return_value={}), \
         patch("vnpatchmanager.steam_scanner.SteamScanner.get_owned_games", return_value={}):
        aid, title = repo.match_title_to_app_id("example novel")
    assert aid == "900001"
    assert title == "The Example Novel"


def _ordered_local_listing(rank):
    """Force sibling directory order. readdir order is not stable."""
    from vnpatchmanager.patch_repository import _LocalPatchSource

    real = _LocalPatchSource.list_children

    def ordered(self, path):
        files, subdirs = real(self, path)
        subdirs = sorted(subdirs, key=lambda item: rank.get(item[0], 100))
        return files, subdirs

    return _LocalPatchSource, ordered


def test_local_first_patch_json_wins_over_later_json_and_xp3(temp_config_dir, tmp_path):
    root = tmp_path / "patches"
    first = root / "first_json"
    later_json = root / "later_json"
    later_xp3 = root / "later_xp3"
    for directory in (first, later_json, later_xp3):
        directory.mkdir(parents=True)
    (first / "patch.json").write_text(json.dumps({
        "steam_app_id": "900501",
        "game_name": "Synthetic Photon Novel",
        "extra_key": "keep",
        "actions": [{"type": "copy_file", "source": "from_first", "destination": "{game_dir}/"}],
    }))
    (later_json / "patch.json").write_text(json.dumps({
        "steam_app_id": "900501",
        "actions": [{"type": "copy_file", "source": "from_later", "destination": "{game_dir}/"}],
    }))
    (later_xp3 / "adult.xp3").write_bytes(b"xp3")

    cm = ConfigManager()
    cm.config["mode"] = "local"
    cm.config["local_path"] = str(root)
    repo = PatchRepository(cm, bundled_db_path=tmp_path / "missing.json")

    def mock_match(query):
        if "later_xp3" in query:
            return "900501", "Synthetic Photon Novel"
        return None, None

    source_cls, ordered = _ordered_local_listing({
        "first_json": 0,
        "later_json": 1,
        "later_xp3": 2,
    })
    with patch.object(source_cls, "list_children", ordered), \
         patch.object(repo, "match_title_to_app_id", side_effect=mock_match):
        repo.refresh_patches()

    saved = repo.available_patches["900501"]
    assert saved["patch_source_dir"] == str(first)
    assert saved["actions"][0]["source"] == "from_first"
    assert saved["extra_key"] == "keep"


def test_subset_title_does_not_assign_archive(temp_config_dir, tmp_path):
    fake_db = tmp_path / "vndb.json"
    fake_db.write_text(json.dumps({
        "900502": {"vn_title": "Synthetic Visual Novel Beta", "patch_releases": []},
    }))
    root = tmp_path / "archives"
    root.mkdir()
    (root / "Synthetic Beta.zip").write_bytes(b"partial")
    (root / "Synthetic Visual Novel Beta.zip").write_bytes(b"exact")

    cm = ConfigManager()
    cm.config["mode"] = "local"
    cm.config["local_path"] = str(root)
    with patch("vnpatchmanager.steam_scanner.SteamScanner.get_installed_games", return_value={}), \
         patch("vnpatchmanager.steam_scanner.SteamScanner.get_owned_games", return_value={}):
        repo = PatchRepository(cm, bundled_db_path=fake_db)
        repo.refresh_patches()

    assert list(repo.available_patches) == ["900502"]
    assert repo.available_patches["900502"]["actions"][0]["source"] == "Synthetic Visual Novel Beta.zip"


def test_smb_first_patch_json_wins_over_later_json_and_xp3(temp_config_dir):
    cm = ConfigManager()
    cm.config["mode"] = "smb"
    cm.config["smb_server"] = "192.168.1.100"
    cm.config["smb_share"] = "VNShare"
    cm.config["smb_path"] = "Patches/"
    repo = PatchRepository(cm)

    def mock_listdir(unc):
        if unc.endswith("FirstJson"):
            return ["patch.json"]
        if unc.endswith("LaterJson"):
            return ["patch.json"]
        if unc.endswith("LaterXp3"):
            return ["adult.xp3"]
        return ["FirstJson", "LaterJson", "LaterXp3"]

    def mock_stat(unc):
        stat_res = MagicMock()
        name = unc.rstrip("\\").split("\\")[-1]
        if name in {"FirstJson", "LaterJson", "LaterXp3"}:
            stat_res.st_mode = 0o040755
        else:
            stat_res.st_mode = 0o100644
        return stat_res

    def mock_open(path, mode="r"):
        if str(path).endswith(r"FirstJson\patch.json"):
            return io.StringIO(json.dumps({
                "steam_app_id": "900501",
                "extra_key": "keep",
                "actions": [{"type": "copy_file", "source": "from_first", "destination": "{game_dir}/"}],
            }))
        if str(path).endswith(r"LaterJson\patch.json"):
            return io.StringIO(json.dumps({
                "steam_app_id": "900501",
                "actions": [{"type": "copy_file", "source": "from_later", "destination": "{game_dir}/"}],
            }))
        raise OSError(2, "missing")

    def mock_match(query):
        if "LaterXp3" in query:
            return "900501", "Synthetic Photon Novel"
        return None, None

    with patch("smbclient.register_session"), \
         patch("smbclient.listdir", side_effect=mock_listdir), \
         patch("smbclient.stat", side_effect=mock_stat), \
         patch("smbclient.open_file", side_effect=mock_open), \
         patch.object(repo, "match_title_to_app_id", side_effect=mock_match):
        repo.refresh_patches()

    saved = repo.available_patches["900501"]
    assert saved["patch_source_dir"].endswith(r"FirstJson")
    assert saved["actions"][0]["source"] == "from_first"
    assert saved["extra_key"] == "keep"



