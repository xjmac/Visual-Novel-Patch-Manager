import json
import tempfile
from pathlib import Path
from unittest.mock import patch, MagicMock
import pytest
from vnpatchmanager import PatchExecutionEngine, ConfigManager, SteamScanner, BackupManager
from vnpatchmanager.exceptions import ProtonExecutionError
from vnpatchmanager.patch_execution import resolve_tool


def _empty_tool_bin(tmp_path):
    """Point tool lookup at an empty directory so PATH mocks stay in control."""
    empty = tmp_path / "empty-tool-bin"
    empty.mkdir(exist_ok=True)
    return patch.dict("os.environ", {"VNPM_TOOL_BIN": str(empty)})


def test_get_patch_status(tmp_path):
    # 1. Nonexistent / empty
    assert not PatchExecutionEngine.get_patch_status(None)
    assert not PatchExecutionEngine.get_patch_status(tmp_path / "Nonexistent")

    game_dir = tmp_path / "Game"
    game_dir.mkdir()
    assert not PatchExecutionEngine.get_patch_status(game_dir)

    # 2. Tracking file
    tracking_file = game_dir / ".patch_applied.json"
    tracking_file.write_text("{}")
    assert PatchExecutionEngine.get_patch_status(game_dir)
    tracking_file.unlink()

    # 3. Known Ren'Py patch signature
    game_sub = game_dir / "game"
    game_sub.mkdir()
    (game_sub / "r18.rpa").write_bytes(b"rpa")
    assert PatchExecutionEngine.get_patch_status(game_dir)
    (game_sub / "r18.rpa").unlink()

    # 4. CatSystem2 patch1.noa
    (game_dir / "patch1.noa").write_bytes(b"noa")
    assert PatchExecutionEngine.get_patch_status(game_dir)
    (game_dir / "patch1.noa").unlink()

    # 5. BGI ReadMe is not proof of a patch
    (game_dir / "ReadMe-Install Instruction.txt").write_text("patch")
    assert not PatchExecutionEngine.get_patch_status(game_dir)
    (game_dir / "ReadMe-Install Instruction.txt").unlink()

    # 6. An older tracking file without source hashes still counts
    tracking_file.write_text('{"status": "success", "actions_applied": 1}')
    assert PatchExecutionEngine.get_patch_status(game_dir)
    tracking_file.unlink()

    # 7. A same-size installed file is not proof
    patch_dir = tmp_path / "PatchSource"
    patch_dir.mkdir()
    (patch_dir / "patch_file.bin").write_bytes(b"data")
    (game_dir / "patch_file.bin").write_bytes(b"data")
    patch_data = {
        "patch_source_dir": str(patch_dir),
        "actions": [{"type": "copy_file", "source": "patch_file.bin", "destination": "{game_dir}/"}]
    }
    assert not PatchExecutionEngine.get_patch_status(game_dir, patch_data=patch_data)


def test_get_patch_status_zip_archive(tmp_path):
    import zipfile

    game_dir = tmp_path / "Game"
    game_dir.mkdir()
    patch_dir = tmp_path / "PatchSource"
    patch_dir.mkdir()

    # Create a zip containing a patch file
    zip_path = patch_dir / "patch.zip"
    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr("patch_content.dat", b"18plus_data")

    patch_data = {
        "patch_source_dir": str(patch_dir),
        "actions": [{"type": "extract_archive", "source": "patch.zip", "destination": "{game_dir}/"}]
    }

    # Not installed yet -> False
    assert not PatchExecutionEngine.get_patch_status(game_dir, patch_data=patch_data)

    # Installed in game dir with matching size is not proof
    (game_dir / "patch_content.dat").write_bytes(b"18plus_data")
    assert not PatchExecutionEngine.get_patch_status(game_dir, patch_data=patch_data)


def test_get_patch_status_copy_directory(tmp_path):
    game_dir = tmp_path / "Game"
    game_dir.mkdir()
    patch_dir = tmp_path / "PatchSource"
    patch_dir.mkdir()

    source_sub = patch_dir / "unpacked_patch"
    source_sub.mkdir()
    (source_sub / "update.xp3").write_bytes(b"xp3_data")

    patch_data = {
        "patch_source_dir": str(patch_dir),
        "actions": [{"type": "copy_directory", "source": "unpacked_patch", "destination": "{game_dir}/"}]
    }

    # Not installed -> False
    assert not PatchExecutionEngine.get_patch_status(game_dir, patch_data=patch_data)

    # A directory copy with a matching file is not proof
    (game_dir / "update.xp3").write_bytes(b"xp3_data")
    assert not PatchExecutionEngine.get_patch_status(game_dir, patch_data=patch_data)


def test_get_patch_status_artemis_and_kirikiri_signatures(tmp_path):
    game_dir = tmp_path / "Game"
    game_dir.mkdir()

    # Artemis PFS patch increment (e.g. game.pfs.040)
    pfs_file = game_dir / "root.pfs.040"
    pfs_file.write_bytes(b"pfs")
    assert PatchExecutionEngine.get_patch_status(game_dir)
    pfs_file.unlink()

    # Kirikiri adult.xp3
    xp3_file = game_dir / "adult.xp3"
    xp3_file.write_bytes(b"xp3")
    assert PatchExecutionEngine.get_patch_status(game_dir)
    xp3_file.unlink()


def test_find_proton_executable(mock_steam_structure, tmp_path):
    primary_lib = mock_steam_structure["steam_root"]
    secondary_lib = mock_steam_structure["secondary_library"]

    with patch.object(SteamScanner, "get_steam_root", return_value=primary_lib):
        # 1. Primary library direct search -> picks Proton 9.0 over Proton 8.0
        proton_bin = PatchExecutionEngine._find_proton_executable(primary_lib)
        assert proton_bin is not None
        assert "Proton 9.0" in str(proton_bin)

        # 2. Secondary library (SD Card on Steam Deck without Proton) finds Proton on Primary Library
        proton_sdcard = PatchExecutionEngine._find_proton_executable(secondary_lib)
        assert proton_sdcard is not None
        assert "Proton 9.0" in str(proton_sdcard)

    # 3. Custom Compatibility Tools (GE-Proton)
    compat_tools_dir = primary_lib / "compatibilitytools.d" / "GE-Proton10-25"
    compat_tools_dir.mkdir(parents=True, exist_ok=True)
    ge_bin = compat_tools_dir / "proton"
    ge_bin.write_text("#!/bin/sh\nexit 0\n")
    ge_bin.chmod(0o755)

    with patch.object(SteamScanner, "get_steam_root", return_value=primary_lib):
        proton_ge = PatchExecutionEngine._find_proton_executable()
        assert proton_ge is not None
        assert "GE-Proton10-25" in str(proton_ge)

    # 4. No Steam root and no Proton in empty library
    with patch.object(SteamScanner, "get_steam_root", return_value=None):
        empty_lib = tmp_path / "EmptyLib"
        empty_lib.mkdir()
        assert PatchExecutionEngine._find_proton_executable(empty_lib) is None


def test_apply_patch_copy_file_and_dir_local(temp_config_dir, mock_steam_structure, mock_patch_repo):
    cm = ConfigManager()
    cm.config["mode"] = "local"

    game_data = {
        "name": mock_steam_structure["game1"]["name"],
        "path": mock_steam_structure["game1"]["path"],
        "library_path": mock_steam_structure["game1"]["library_path"]
    }
    patch_data = mock_patch_repo["patch1_manifest"].copy()
    patch_data["patch_source_dir"] = str(mock_patch_repo["patch1_dir"])

    logs = []
    def log_callback(msg):
        logs.append(msg)

    success = PatchExecutionEngine.apply_patch(game_data, patch_data, cm, log_callback)
    assert success is True

    # Verify copied file and folder
    game_path = mock_steam_structure["game1"]["path"]
    assert (game_path / "update.xp3").exists()
    assert (game_path / "update.xp3").read_text() == "patch content xp3"
    assert (game_path / "data" / "extra.bin").exists()
    assert (game_path / "data" / "extra.bin").read_text() == "extra binary content"

    # Verify .patch_applied.json tracking file
    tracking_file = game_path / ".patch_applied.json"
    assert tracking_file.exists()
    with open(tracking_file, "r") as f:
        meta = json.load(f)
    assert meta["steam_app_id"] == 900001
    assert meta["status"] == "success"
    assert meta["actions_applied"] == 2
    assert meta["proton_action_ran"] is False
    assert meta["source_path"] == str(mock_patch_repo["patch1_dir"])
    assert meta["actions"] == patch_data["actions"]
    source_root = mock_patch_repo["patch1_dir"]
    expected_files = {}
    for path in source_root.rglob("*"):
        if path.is_file() and not path.is_symlink():
            expected_files[path.relative_to(source_root).as_posix()] = BackupManager.compute_sha256(path)
    assert meta["source_files"] == expected_files

    # Verify backup was automatically created in .backup
    assert BackupManager.has_backup(game_path)
    latest_dir, manifest = BackupManager.get_latest_backup(game_path)
    assert manifest["steam_app_id"] == "900001"
    assert "game.exe" in manifest["files"]


def test_apply_patch_copy_file_missing_source(temp_config_dir, mock_steam_structure, tmp_path):
    cm = ConfigManager()
    cm.config["mode"] = "local"

    source_dir = tmp_path / "empty_patch"
    source_dir.mkdir()

    game_data = {
        "name": "Dummy Game",
        "path": tmp_path / "GameDir",
        "library_path": tmp_path / "Steam"
    }
    game_data["path"].mkdir(parents=True)

    patch_data = {
        "steam_app_id": 999,
        "patch_source_dir": str(source_dir),
        "actions": [
            {
                "type": "copy_file",
                "source": "nonexistent.dat",
                "destination": "{game_dir}/nonexistent.dat"
            }
        ]
    }

    logs = []
    with pytest.raises(Exception) as exc_info:
        PatchExecutionEngine.apply_patch(game_data, patch_data, cm, lambda m: logs.append(m))
    assert "Source file/folder does not exist" in str(exc_info.value)


def test_apply_patch_extract_inno_setup_success(temp_config_dir, mock_steam_structure, mock_patch_repo, tmp_path):
    cm = ConfigManager()
    cm.config["mode"] = "local"

    game_data = {
        "name": mock_steam_structure["game2"]["name"],
        "path": mock_steam_structure["game2"]["path"],
        "library_path": mock_steam_structure["game2"]["library_path"]
    }
    patch_data = mock_patch_repo["patch2_manifest"].copy()
    patch_data["patch_source_dir"] = str(mock_patch_repo["patch2_dir"])

    logs = []

    # Mock innoextract command to populate simulated app/ folder in extract_tmp
    def fake_subprocess_run(cmd, capture_output=True, text=True, **kwargs):
        # cmd format: ["innoextract", "-s", "-d", str(extract_tmp), str(exe_file)]
        extract_tmp = Path(cmd[3])
        app_dir = extract_tmp / "app"
        app_dir.mkdir(parents=True, exist_ok=True)
        (app_dir / "voice.pak").write_text("voice package data")
        res = MagicMock()
        res.returncode = 0
        return res

    with _empty_tool_bin(tmp_path), \
         patch("shutil.which", return_value="/usr/bin/innoextract"), \
         patch("subprocess.run", side_effect=fake_subprocess_run) as mock_run:
        success = PatchExecutionEngine.apply_patch(game_data, patch_data, cm, lambda m: logs.append(m))
        assert success is True
        mock_run.assert_called_once()

    game_path = mock_steam_structure["game2"]["path"]
    assert (game_path / "voice.pak").exists()
    assert (game_path / "voice.pak").read_text() == "voice package data"
    assert (game_path / ".patch_applied.json").exists()


def test_apply_patch_extract_inno_setup_missing_binary(temp_config_dir, mock_steam_structure, mock_patch_repo, tmp_path):
    cm = ConfigManager()
    cm.config["mode"] = "local"

    game_data = {
        "name": mock_steam_structure["game2"]["name"],
        "path": mock_steam_structure["game2"]["path"],
        "library_path": mock_steam_structure["game2"]["library_path"]
    }
    patch_data = mock_patch_repo["patch2_manifest"].copy()
    patch_data["patch_source_dir"] = str(mock_patch_repo["patch2_dir"])

    with _empty_tool_bin(tmp_path), patch("shutil.which", return_value=None):
        with pytest.raises(Exception) as exc_info:
            PatchExecutionEngine.apply_patch(game_data, patch_data, cm, lambda m: None)
        assert "innoextract was not found" in str(exc_info.value)
        assert "pacman" not in str(exc_info.value)


def test_apply_patch_extract_inno_setup_failure_exit_code(temp_config_dir, mock_steam_structure, mock_patch_repo, tmp_path):
    cm = ConfigManager()
    cm.config["mode"] = "local"

    game_data = {
        "name": mock_steam_structure["game2"]["name"],
        "path": mock_steam_structure["game2"]["path"],
        "library_path": mock_steam_structure["game2"]["library_path"]
    }
    patch_data = mock_patch_repo["patch2_manifest"].copy()
    patch_data["patch_source_dir"] = str(mock_patch_repo["patch2_dir"])

    mock_res = MagicMock(returncode=1, stderr="Corrupted Inno installer", stdout="")
    with _empty_tool_bin(tmp_path), \
         patch("shutil.which", return_value="/usr/bin/innoextract"), \
         patch("subprocess.run", return_value=mock_res):
        with pytest.raises(Exception) as exc_info:
            PatchExecutionEngine.apply_patch(game_data, patch_data, cm, lambda m: None)
        assert "innoextract failed with code 1" in str(exc_info.value)


def test_apply_patch_run_proton_executable_success(temp_config_dir, mock_steam_structure, mock_patch_repo):
    cm = ConfigManager()
    cm.config["mode"] = "local"

    game_data = {
        "name": mock_steam_structure["game1"]["name"],
        "path": mock_steam_structure["game1"]["path"],
        "library_path": mock_steam_structure["game1"]["library_path"]
    }
    patch_data = mock_patch_repo["patch3_manifest"].copy()
    patch_data["steam_app_id"] = 900001 # Set to installed game
    patch_data["patch_source_dir"] = str(mock_patch_repo["patch3_dir"])

    executed_cmd = None
    executed_env = None
    executed_cwd = None

    def fake_subprocess_run(cmd, env=None, cwd=None, capture_output=True, text=True, **kwargs):
        nonlocal executed_cmd, executed_env, executed_cwd
        executed_cmd = cmd
        executed_env = env
        executed_cwd = cwd
        res = MagicMock()
        res.returncode = 0
        return res

    with patch("subprocess.run", side_effect=fake_subprocess_run), \
         patch.object(SteamScanner, "get_steam_root", return_value=mock_steam_structure["steam_root"]):
        success = PatchExecutionEngine.apply_patch(game_data, patch_data, cm, lambda m: None)
        assert success is True

    # Assert correct proton binary used (Proton 9.0)
    assert "Proton 9.0/proton" in executed_cmd[0]
    assert executed_cmd[1] == "run"
    assert "patch_installer.exe" in executed_cmd[2]
    assert executed_cmd[3] == "/SILENT"

    # Proton must be aimed at the sibling staging tree, not the live install.
    live_game = Path(mock_steam_structure["game1"]["path"])
    dir_arg = executed_cmd[4]
    assert dir_arg.startswith('/DIR="Z:')
    assert dir_arg.endswith('"')
    staged_win = dir_arg[len('/DIR="'):-1]
    staged_linux = Path(staged_win[2:].replace("\\", "/"))
    assert staged_linux != live_game
    assert staged_linux.parent == live_game.parent
    assert ".vnpm-stage-" in staged_linux.name
    assert (live_game / "game.exe").read_text() == "dummy game executable"
    assert (live_game / ".patch_applied.json").exists()

    # Assert Environment Variables
    assert executed_env["STEAM_COMPAT_APP_ID"] == "900001"
    assert executed_env["STEAM_COMPAT_DATA_PATH"] == str(mock_steam_structure["steam_root"] / "steamapps" / "compatdata" / "900001")
    assert executed_env["WINEPREFIX"] == str(mock_steam_structure["steam_root"] / "steamapps" / "compatdata" / "900001" / "pfx")
    with open(live_game / ".patch_applied.json", "r") as f:
        proton_meta = json.load(f)
    assert proton_meta["proton_action_ran"] is True

    # Assert CWD is the directory containing the exe in the staged temp dir
    assert "vnpatch_900001" in str(executed_cwd)


def test_apply_patch_run_proton_executable_failure_exit_code(temp_config_dir, mock_steam_structure, mock_patch_repo):
    cm = ConfigManager()
    cm.config["mode"] = "local"

    game_data = {
        "name": mock_steam_structure["game1"]["name"],
        "path": mock_steam_structure["game1"]["path"],
        "library_path": mock_steam_structure["game1"]["library_path"]
    }
    patch_data = mock_patch_repo["patch3_manifest"].copy()
    patch_data["steam_app_id"] = 900001
    patch_data["patch_source_dir"] = str(mock_patch_repo["patch3_dir"])

    mock_res = MagicMock(returncode=255, stderr="Wine crash")
    with patch("subprocess.run", return_value=mock_res), \
         patch.object(SteamScanner, "get_steam_root", return_value=mock_steam_structure["steam_root"]):
        with pytest.raises(Exception) as exc_info:
            PatchExecutionEngine.apply_patch(game_data, patch_data, cm, lambda m: None)
        assert "Proton executable failed with code 255" in str(exc_info.value)


@pytest.mark.parametrize("library_path", ["", "Steam", None])
def test_apply_patch_proton_refuses_relative_library_path(
    temp_config_dir, mock_steam_structure, mock_patch_repo, library_path
):
    cm = ConfigManager()
    cm.config["mode"] = "local"

    game_data = {
        "name": mock_steam_structure["game1"]["name"],
        "path": mock_steam_structure["game1"]["path"],
    }
    if library_path is not None:
        game_data["library_path"] = library_path
    patch_data = mock_patch_repo["patch3_manifest"].copy()
    patch_data["steam_app_id"] = 900001
    patch_data["patch_source_dir"] = str(mock_patch_repo["patch3_dir"])

    live_game = Path(mock_steam_structure["game1"]["path"])
    before = (live_game / "game.exe").read_text()

    with patch("subprocess.run") as mock_run, \
         patch.object(SteamScanner, "get_steam_root", return_value=mock_steam_structure["steam_root"]):
        with pytest.raises(ProtonExecutionError, match="absolute Steam library path"):
            PatchExecutionEngine.apply_patch(game_data, patch_data, cm, lambda m: None)

    mock_run.assert_not_called()
    assert (live_game / "game.exe").read_text() == before
    assert not (live_game / ".patch_applied.json").exists()
    assert not (live_game / ".backup").exists()


def test_apply_patch_copy_file_allows_empty_library_path(temp_config_dir, mock_steam_structure, mock_patch_repo):
    cm = ConfigManager()
    cm.config["mode"] = "local"

    game_data = {
        "name": mock_steam_structure["game1"]["name"],
        "path": mock_steam_structure["game1"]["path"],
        "library_path": "",
    }
    patch_data = mock_patch_repo["patch1_manifest"].copy()
    patch_data["patch_source_dir"] = str(mock_patch_repo["patch1_dir"])

    success = PatchExecutionEngine.apply_patch(game_data, patch_data, cm, lambda m: None)
    assert success is True

    game_path = mock_steam_structure["game1"]["path"]
    assert (game_path / "update.xp3").read_text() == "patch content xp3"
    with open(game_path / ".patch_applied.json", "r") as f:
        meta = json.load(f)
    assert meta["proton_action_ran"] is False


def test_apply_patch_run_proton_missing_proton(temp_config_dir, mock_steam_structure, mock_patch_repo):
    cm = ConfigManager()
    cm.config["mode"] = "local"

    game_data = {
        "name": mock_steam_structure["game1"]["name"],
        "path": mock_steam_structure["game1"]["path"],
        "library_path": mock_steam_structure["game1"]["library_path"]
    }
    patch_data = mock_patch_repo["patch3_manifest"].copy()
    patch_data["steam_app_id"] = 900001
    patch_data["patch_source_dir"] = str(mock_patch_repo["patch3_dir"])

    with patch.object(PatchExecutionEngine, "_find_proton_executable", return_value=None):
        with pytest.raises(Exception) as exc_info:
            PatchExecutionEngine.apply_patch(game_data, patch_data, cm, lambda m: None)
        assert "Could not find a Proton installation" in str(exc_info.value)


def test_apply_patch_smb_staging(temp_config_dir, mock_steam_structure):
    cm = ConfigManager()
    cm.config["mode"] = "smb"

    game_data = {
        "name": mock_steam_structure["game1"]["name"],
        "path": mock_steam_structure["game1"]["path"],
        "library_path": mock_steam_structure["game1"]["library_path"]
    }

    patch_data = {
        "steam_app_id": 1001,
        "patch_source_dir": r"\\192.168.1.100\Share\VN\Patch1",
        "actions": [
            {
                "type": "copy_file",
                "source": "smb_patch.dat",
                "destination": "{game_dir}/smb_patch.dat"
            }
        ]
    }

    def fake_smb_copyfile(src, dst):
        Path(dst).write_text("staged smb data")

    stat_mock = MagicMock()
    stat_mock.st_mode = 0o100644

    with patch("smbclient.listdir", return_value=["smb_patch.dat"]), \
         patch("smbclient.stat", return_value=stat_mock), \
         patch("smbclient.shutil.copyfile", side_effect=fake_smb_copyfile):
        success = PatchExecutionEngine.apply_patch(game_data, patch_data, cm, lambda m: None)
        assert success is True

    assert (mock_steam_structure["game1"]["path"] / "smb_patch.dat").read_text() == "staged smb data"


def test_apply_patch_unknown_action(temp_config_dir, mock_steam_structure, tmp_path):
    cm = ConfigManager()
    cm.config["mode"] = "local"

    source_dir = tmp_path / "patch_unknown"
    source_dir.mkdir()

    game_data = {
        "name": "Game",
        "path": tmp_path / "GameDir",
        "library_path": tmp_path / "Steam"
    }
    game_data["path"].mkdir(parents=True)

    patch_data = {
        "steam_app_id": 1001,
        "patch_source_dir": str(source_dir),
        "actions": [
            {
                "type": "unsupported_action_type"
            }
        ]
    }

    logs = []
    with pytest.raises(Exception, match="Unknown patch action type"):
        PatchExecutionEngine.apply_patch(game_data, patch_data, cm, lambda m: logs.append(m))


def test_apply_patch_cleans_up_temp_on_failure(temp_config_dir, mock_steam_structure, tmp_path):
    cm = ConfigManager()
    cm.config["mode"] = "local"

    source_dir = tmp_path / "patch_fail"
    source_dir.mkdir()

    game_data = {
        "name": "Game",
        "path": tmp_path / "GameDir",
        "library_path": tmp_path / "Steam"
    }
    game_data["path"].mkdir(parents=True)
    (game_data["path"] / "keep.txt").write_text("untouched")

    patch_data = {
        "steam_app_id": 1001,
        "patch_source_dir": str(source_dir),
        "actions": [
            {
                "type": "copy_file",
                "source": "missing.txt",
                "destination": "{game_dir}/missing.txt"
            }
        ]
    }

    created_temp_dirs = []
    orig_mkdtemp = tempfile.mkdtemp

    def tracked_mkdtemp(*args, **kwargs):
        td = orig_mkdtemp(*args, **kwargs)
        created_temp_dirs.append(td)
        return td

    with patch("tempfile.mkdtemp", side_effect=tracked_mkdtemp):
        with pytest.raises(Exception):
            PatchExecutionEngine.apply_patch(game_data, patch_data, cm, lambda m: None)

    assert created_temp_dirs
    for created in created_temp_dirs:
        assert not Path(created).exists()
    assert (game_data["path"] / "keep.txt").read_text() == "untouched"
    assert not (game_data["path"] / "missing.txt").exists()
    assert not list(game_data["path"].parent.glob(f".{game_data['path'].name}.vnpm-stage-*"))


def test_rollback_patch_success(temp_config_dir, mock_steam_structure, mock_patch_repo):
    cm = ConfigManager()
    cm.config["mode"] = "local"

    game_data = {
        "name": mock_steam_structure["game1"]["name"],
        "path": mock_steam_structure["game1"]["path"],
        "library_path": mock_steam_structure["game1"]["library_path"]
    }
    patch_data = mock_patch_repo["patch1_manifest"].copy()
    patch_data["patch_source_dir"] = str(mock_patch_repo["patch1_dir"])

    # 1. Apply patch (which also creates backup)
    PatchExecutionEngine.apply_patch(game_data, patch_data, cm, lambda m: None)
    game_path = mock_steam_structure["game1"]["path"]
    assert (game_path / "update.xp3").exists()
    assert (game_path / ".patch_applied.json").exists()

    # 2. Rollback patch
    logs = []
    success = PatchExecutionEngine.rollback_patch(game_data, lambda m: logs.append(m))
    assert success is True

    # 3. Assert original state restored
    assert not (game_path / "update.xp3").exists()
    assert not (game_path / ".patch_applied.json").exists()
    assert (game_path / "game.exe").read_text() == "dummy game executable"
    assert any("Rollback successful" in log for log in logs)


def test_restore_via_steam_success(tmp_path):
    game_dir = tmp_path / "SyntheticGameRestore"
    game_dir.mkdir()
    (game_dir / "update.xp3").write_text("patch xp3 file")
    (game_dir / ".patch_applied.json").write_text('{"steam_app_id": "900050"}')

    game_data = {
        "name": "Synthetic Restore Game",
        "path": game_dir,
        "steam_app_id": "900050"
    }
    patch_data = {
        "steam_app_id": "900050",
        "actions": [
            {
                "type": "copy_file",
                "source": "update.xp3",
                "destination": "{game_dir}/update.xp3"
            }
        ]
    }

    logs = []
    with patch("subprocess.Popen") as mock_popen:
        success = PatchExecutionEngine.restore_via_steam(game_data, patch_data, lambda m: logs.append(m))
        assert success is True
        mock_popen.assert_called_once_with(["steam", "steam://validate/900050"])

    # Check that patch file and tracking file were purged
    assert not (game_dir / "update.xp3").exists()
    assert not (game_dir / ".patch_applied.json").exists()
    assert any("Steam verification initiated" in log for log in logs)


def test_restore_via_steam_xdg_fallback(tmp_path):
    game_dir = tmp_path / "Game"
    game_dir.mkdir()
    (game_dir / ".patch_applied.json").write_text('{"steam_app_id": "2000"}')

    game_data = {
        "name": "Game",
        "path": game_dir,
        "steam_app_id": "2000"
    }

    def popen_side_effect(cmd, *args, **kwargs):
        if cmd[0] == "steam":
            raise FileNotFoundError("No steam command")
        return MagicMock()

    with patch("subprocess.Popen", side_effect=popen_side_effect) as mock_popen:
        success = PatchExecutionEngine.restore_via_steam(game_data, None)
        assert success is True
        assert mock_popen.call_count == 2
        assert mock_popen.call_args[0][0] == ["xdg-open", "steam://validate/2000"]


def test_apply_patch_extract_archive_zip(tmp_path, temp_config_dir):
    import zipfile

    # Create dummy game dir
    game_dir = tmp_path / "Game"
    game_dir.mkdir()
    (game_dir / "game.exe").write_text("dummy exe")

    # Create dummy zip patch
    patch_dir = tmp_path / "Patch"
    patch_dir.mkdir()
    zip_path = patch_dir / "patch.zip"

    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr("patch_content.dat", "18+ unlocked content")

    game_data = {
        "name": "Game",
        "path": game_dir,
        "library_path": tmp_path
    }
    patch_data = {
        "steam_app_id": "9999",
        "patch_source_dir": str(patch_dir),
        "actions": [
            {
                "type": "extract_archive",
                "source": "patch.zip",
                "destination": "{game_dir}/"
            }
        ]
    }

    cm = ConfigManager()
    cm.config["mode"] = "local"

    logs = []
    success = PatchExecutionEngine.apply_patch(game_data, patch_data, cm, lambda m: logs.append(m))
    assert success is True
    assert (game_dir / "patch_content.dat").exists()
    assert (game_dir / "patch_content.dat").read_text() == "18+ unlocked content"


def test_get_patch_status_manual_rpa(tmp_path):
    game_dir = tmp_path / "SakuraGame"
    game_dir.mkdir()
    game_sub = game_dir / "game"
    game_sub.mkdir()
    assert not PatchExecutionEngine.get_patch_status(game_dir)

    # Adding stock assets.rpa alone is not considered patched without patch_data
    (game_sub / "assets.rpa").write_bytes(b"stock rpa data")
    assert PatchExecutionEngine.get_patch_status(game_dir) is False

    # Adding dedicated patch rpa (e.g. r18.rpa or patch.rpa) is detected
    (game_sub / "r18.rpa").write_bytes(b"rpa data")
    assert PatchExecutionEngine.get_patch_status(game_dir) is True


def test_get_patch_status_manual_pfs_and_xp3(tmp_path):
    game_dir = tmp_path / "YuzusoftGame"
    game_dir.mkdir()
    assert not PatchExecutionEngine.get_patch_status(game_dir)

    # XP3 signature
    (game_dir / "adult.xp3").write_bytes(b"xp3 data")
    assert PatchExecutionEngine.get_patch_status(game_dir) is True

    # PFS patch increment
    pfs_game_dir = tmp_path / "AmanatsuGame"
    pfs_game_dir.mkdir()
    (pfs_game_dir / "amanatu.pfs.040").write_bytes(b"pfs data")
    assert PatchExecutionEngine.get_patch_status(pfs_game_dir) is True


def test_get_patch_status_manual_archive(tmp_path):
    import zipfile

    game_dir = tmp_path / "SyntheticNoaGame"
    game_dir.mkdir()

    patch_dir = tmp_path / "SyntheticArchivePatch"
    patch_dir.mkdir()
    zip_path = patch_dir / "patch.zip"
    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr("patch1.noa", "noa data")

    patch_data = {
        "steam_app_id": "900060",
        "patch_source_dir": str(patch_dir),
        "actions": [{"type": "extract_archive", "source": "patch.zip", "destination": "{game_dir}/"}]
    }

    # Unpatched
    assert not PatchExecutionEngine.get_patch_status(game_dir, patch_data)

    # Manually extracted patch1.noa
    (game_dir / "patch1.noa").write_text("noa data")
    assert PatchExecutionEngine.get_patch_status(game_dir, patch_data) is True


def test_apply_patch_zip_slip_prevention(temp_config_dir, mock_steam_structure, tmp_path):
    """Verifies that archives containing path traversal entries ('../') are rejected safely."""
    import zipfile

    cm = ConfigManager()
    cm.config["mode"] = "local"

    source_dir = tmp_path / "patch_zipslip"
    source_dir.mkdir()

    # Create a malicious zip file with path traversal entry
    malicious_zip = source_dir / "malicious.zip"
    with zipfile.ZipFile(malicious_zip, "w") as zf:
        zf.writestr("../../escaped_file.txt", "pwned")

    game_dir = tmp_path / "ZipSlipGame"
    game_dir.mkdir()

    game_data = {
        "name": "ZipSlipGame",
        "path": game_dir,
        "library_path": tmp_path / "Steam"
    }

    patch_data = {
        "steam_app_id": 900001,
        "patch_source_dir": str(source_dir),
        "actions": [
            {
                "type": "extract_archive",
                "source": "malicious.zip",
                "destination": "{game_dir}/"
            }
        ]
    }

    from vnpatchmanager.exceptions import PatchSecurityError
    with pytest.raises(PatchSecurityError, match=r"(?i)zip slip"):
        PatchExecutionEngine.apply_patch(game_data, patch_data, cm, lambda m: None)

    # Ensure the escaped file was never written outside the target directory
    assert not (tmp_path / "escaped_file.txt").exists()


def test_apply_patch_extract_archive_tar_gz(temp_config_dir, mock_steam_structure, tmp_path):
    """Verifies that .tar.gz archives are extracted cleanly."""
    import tarfile
    import io

    cm = ConfigManager()
    cm.config["mode"] = "local"

    source_dir = tmp_path / "patch_targz"
    source_dir.mkdir()

    # Create a valid tar.gz file
    tar_path = source_dir / "patch.tar.gz"
    with tarfile.open(tar_path, "w:gz") as tf:
        data = b"tar gz patch content"
        tarinfo = tarfile.TarInfo(name="patch_data.rpa")
        tarinfo.size = len(data)
        tf.addfile(tarinfo, io.BytesIO(data))

    game_dir = tmp_path / "TarGzGame"
    game_dir.mkdir()

    game_data = {
        "name": "TarGzGame",
        "path": game_dir,
        "library_path": tmp_path / "Steam"
    }

    patch_data = {
        "steam_app_id": 900001,
        "patch_source_dir": str(source_dir),
        "actions": [
            {
                "type": "extract_archive",
                "source": "patch.tar.gz",
                "destination": "{game_dir}/"
            }
        ]
    }

    success = PatchExecutionEngine.apply_patch(game_data, patch_data, cm, lambda m: None)
    assert success is True
    assert (game_dir / "patch_data.rpa").exists()
    assert (game_dir / "patch_data.rpa").read_bytes() == b"tar gz patch content"


def test_apply_patch_tar_slip_prevention(temp_config_dir, tmp_path):
    """Verifies that malicious tar archives with traversal paths (../) are blocked with PatchSecurityError."""
    import tarfile
    import io
    from vnpatchmanager.exceptions import PatchSecurityError

    cm = ConfigManager()
    cm.config["mode"] = "local"

    source_dir = tmp_path / "patch_tarslip"
    source_dir.mkdir()

    tar_path = source_dir / "malicious.tar"
    with tarfile.open(tar_path, "w") as tf:
        data = b"malicious content"
        tarinfo = tarfile.TarInfo(name="../../escaped_tar.txt")
        tarinfo.size = len(data)
        tf.addfile(tarinfo, io.BytesIO(data))

    game_dir = tmp_path / "TarSlipGame"
    game_dir.mkdir()

    game_data = {
        "name": "TarSlipGame",
        "path": game_dir,
        "library_path": tmp_path / "Steam"
    }

    patch_data = {
        "steam_app_id": 900001,
        "patch_source_dir": str(source_dir),
        "actions": [
            {
                "type": "extract_archive",
                "source": "malicious.tar",
                "destination": "{game_dir}/"
            }
        ]
    }

    with pytest.raises(PatchSecurityError, match=r"(?i)tar slip"):
        PatchExecutionEngine.apply_patch(game_data, patch_data, cm, lambda m: None)

    assert not (tmp_path / "escaped_tar.txt").exists()


def test_apply_patch_subprocess_timeouts(temp_config_dir, mock_steam_structure, mock_patch_repo):
    """Verifies that subprocess timeouts raise appropriate custom exceptions."""
    import subprocess
    from vnpatchmanager.exceptions import ProtonExecutionError

    cm = ConfigManager()
    cm.config["mode"] = "local"

    game_data = {
        "name": mock_steam_structure["game1"]["name"],
        "path": mock_steam_structure["game1"]["path"],
        "library_path": mock_steam_structure["game1"]["library_path"]
    }
    patch_data = mock_patch_repo["patch3_manifest"].copy()
    patch_data["steam_app_id"] = 900001
    patch_data["patch_source_dir"] = str(mock_patch_repo["patch3_dir"])

    with patch("subprocess.run", side_effect=subprocess.TimeoutExpired(cmd="proton", timeout=900)), \
         patch.object(SteamScanner, "get_steam_root", return_value=mock_steam_structure["steam_root"]):
        with pytest.raises(ProtonExecutionError, match="timed out"):
            PatchExecutionEngine.apply_patch(game_data, patch_data, cm, lambda m: None)


def test_apply_patch_archive_tools_and_fallbacks(temp_config_dir, tmp_path):
    from vnpatchmanager.exceptions import PatchExtractionError, ProtonExecutionError

    cm = ConfigManager()
    cm.config["mode"] = "local"

    game_dir = tmp_path / "Game"
    game_dir.mkdir()
    source_dir = tmp_path / "Patches"
    source_dir.mkdir()

    game_data = {"name": "Synthetic VN", "path": game_dir, "library_path": tmp_path / "Steam"}

    # 1. Missing archive file
    patch_missing = {
        "steam_app_id": 900001,
        "patch_source_dir": str(source_dir),
        "actions": [{"type": "extract_archive", "source": "missing.zip", "destination": "{game_dir}/"}]
    }
    with pytest.raises(PatchExtractionError, match="Archive file not found"):
        PatchExecutionEngine.apply_patch(game_data, patch_missing, cm, lambda m: None)

    # 2. .7z extraction tool found
    (source_dir / "patch.7z").write_bytes(b"dummy 7z")
    patch_7z = {
        "steam_app_id": 900001,
        "patch_source_dir": str(source_dir),
        "actions": [{"type": "extract_archive", "source": "patch.7z", "destination": "{game_dir}/"}]
    }
    def list_then_extract(list_token, list_stdout):
        def runner(cmd, *args, **kwargs):
            if len(cmd) > 1 and cmd[1] == list_token:
                return MagicMock(returncode=0, stdout=list_stdout, stderr="")
            return MagicMock(returncode=0, stdout="", stderr="")
        return runner

    with _empty_tool_bin(tmp_path), \
         patch("shutil.which", return_value="/usr/bin/7z"), \
         patch("subprocess.run", side_effect=list_then_extract("l", "Path = patch.dat\nSize = 9\n")) as mock_run:
        PatchExecutionEngine.apply_patch(game_data, patch_7z, cm, lambda m: None)
        assert [call.args[0][1] for call in mock_run.call_args_list] == ["l", "x"]

    # 3. .7z extraction tool missing
    with _empty_tool_bin(tmp_path), \
         patch("shutil.which", return_value=None), \
         patch("subprocess.run") as mock_run:
        with pytest.raises(PatchExtractionError, match="7z was not found") as exc_info:
            PatchExecutionEngine.apply_patch(game_data, patch_7z, cm, lambda m: None)
        assert "pacman" not in str(exc_info.value)
        mock_run.assert_not_called()

    # 4. .rar ignores unrar and requires 7z
    (source_dir / "patch.rar").write_bytes(b"dummy rar")
    patch_rar = {
        "steam_app_id": 900001,
        "patch_source_dir": str(source_dir),
        "actions": [{"type": "extract_archive", "source": "patch.rar", "destination": "{game_dir}/"}]
    }
    with _empty_tool_bin(tmp_path), \
         patch("shutil.which", side_effect=lambda x: "/usr/bin/unrar" if x == "unrar" else None), \
         patch("subprocess.run") as mock_run:
        with pytest.raises(PatchExtractionError, match="7z was not found") as exc_info:
            PatchExecutionEngine.apply_patch(game_data, patch_rar, cm, lambda m: None)
        message = str(exc_info.value)
        assert "pacman" not in message
        assert "unrar" not in message
        mock_run.assert_not_called()

    # 5. .rar extraction with 7z
    with _empty_tool_bin(tmp_path), \
         patch("shutil.which", side_effect=lambda x: "/usr/bin/7z" if x == "7z" else None), \
         patch("subprocess.run", side_effect=list_then_extract("l", "Path = patch.dat\nSize = 9\n")) as mock_run:
        PatchExecutionEngine.apply_patch(game_data, patch_rar, cm, lambda m: None)
        assert [call.args[0][1] for call in mock_run.call_args_list] == ["l", "x"]

    # 6. .rar extraction with no tools
    with _empty_tool_bin(tmp_path), \
         patch("shutil.which", return_value=None), \
         patch("subprocess.run") as mock_run:
        with pytest.raises(PatchExtractionError, match="7z was not found") as exc_info:
            PatchExecutionEngine.apply_patch(game_data, patch_rar, cm, lambda m: None)
        assert "pacman" not in str(exc_info.value)
        mock_run.assert_not_called()

    # 7. Unknown suffix does not call shutil.unpack_archive
    (source_dir / "patch.cab").write_bytes(b"not an archive")
    patch_cab = {
        "steam_app_id": 900001,
        "patch_source_dir": str(source_dir),
        "actions": [{"type": "extract_archive", "source": "patch.cab", "destination": "{game_dir}/"}]
    }
    with patch("shutil.unpack_archive") as mock_unpack:
        with pytest.raises(PatchExtractionError, match="Unsupported archive type"):
            PatchExecutionEngine.apply_patch(game_data, patch_cab, cm, lambda m: None)
        mock_unpack.assert_not_called()

    # 8. Missing proton executable file check
    patch_missing_exe = {
        "steam_app_id": 900001,
        "patch_source_dir": str(source_dir),
        "actions": [{"type": "run_proton_executable", "source": "missing_installer.exe"}]
    }
    with pytest.raises(ProtonExecutionError, match="File not found"):
        PatchExecutionEngine.apply_patch(game_data, patch_missing_exe, cm, lambda m: None)


def _write_fake_tool(directory: Path, name: str) -> Path:
    path = directory / name
    path.write_text("#!/bin/sh\nexit 0\n")
    path.chmod(0o755)
    return path


def test_archive_tools_prefer_vnpm_bin(temp_config_dir, tmp_path, monkeypatch):
    """A fake 7z and innoextract in VNPM_TOOL_BIN win over a different PATH copy."""
    from vnpatchmanager.exceptions import PatchExtractionError

    tool_bin = tmp_path / "toolbin"
    tool_bin.mkdir()
    seven_zip = _write_fake_tool(tool_bin, "7z")
    innoextract = _write_fake_tool(tool_bin, "innoextract")
    monkeypatch.setenv("VNPM_TOOL_BIN", str(tool_bin))

    ignored = tool_bin / "ignored"
    ignored.write_text("#!/bin/sh\nexit 0\n")
    ignored.chmod(0o644)
    with patch("shutil.which", return_value="/usr/bin/other"):
        assert resolve_tool("7z") == str(seven_zip)
        assert resolve_tool("innoextract") == str(innoextract)
        assert resolve_tool("ignored") == "/usr/bin/other"

    cm = ConfigManager()
    cm.config["mode"] = "local"
    game_dir = tmp_path / "Game"
    game_dir.mkdir()
    source_dir = tmp_path / "Patches"
    source_dir.mkdir()
    (source_dir / "patch.7z").write_bytes(b"dummy 7z")
    (source_dir / "setup.exe").write_bytes(b"dummy exe")
    game_data = {"name": "Synthetic VN", "path": game_dir, "library_path": tmp_path / "Steam"}

    seen = []

    def runner(cmd, *args, **kwargs):
        seen.append(list(cmd))
        if len(cmd) > 1 and cmd[1] == "l":
            return MagicMock(returncode=0, stdout="Path = patch.dat\nSize = 9\n", stderr="")
        if len(cmd) > 1 and cmd[1] == "-s":
            extract_tmp = Path(cmd[3])
            extract_tmp.mkdir(parents=True, exist_ok=True)
            (extract_tmp / "voice.pak").write_text("voice")
            return MagicMock(returncode=0, stdout="", stderr="")
        return MagicMock(returncode=0, stdout="", stderr="")

    patch_7z = {
        "steam_app_id": 900001,
        "patch_source_dir": str(source_dir),
        "actions": [{"type": "extract_archive", "source": "patch.7z", "destination": "{game_dir}/"}],
    }
    patch_inno = {
        "steam_app_id": 900001,
        "patch_source_dir": str(source_dir),
        "actions": [{"type": "extract_inno_setup", "source": "setup.exe", "destination": "{game_dir}/"}],
    }
    with patch("shutil.which", return_value="/usr/bin/other"), \
         patch("subprocess.run", side_effect=runner):
        assert PatchExecutionEngine.apply_patch(game_data, patch_7z, cm, lambda m: None) is True
        assert PatchExecutionEngine.apply_patch(game_data, patch_inno, cm, lambda m: None) is True

    assert seen[0][0] == str(seven_zip)
    assert seen[1][0] == str(seven_zip)
    assert seen[2][0] == str(innoextract)
    assert all(cmd[0] != "/usr/bin/other" for cmd in seen)
    assert (game_dir / "voice.pak").read_text() == "voice"

    empty = tmp_path / "missing-tools"
    empty.mkdir()
    monkeypatch.setenv("VNPM_TOOL_BIN", str(empty))
    with patch("shutil.which", return_value=None):
        with pytest.raises(PatchExtractionError, match="7z was not found") as exc_info:
            PatchExecutionEngine.apply_patch(game_data, patch_7z, cm, lambda m: None)
    assert "pacman" not in str(exc_info.value)
    assert str(empty) in str(exc_info.value)


def test_restore_via_steam_all_branches(tmp_path):
    game_dir = tmp_path / "Game"
    game_dir.mkdir()
    tracking_file = game_dir / ".patch_applied.json"
    tracking_file.write_text("{}")
    patch_file = game_dir / "patch.rpa"
    patch_file.write_bytes(b"data")

    backup_dir = game_dir / BackupManager.BACKUP_DIR_NAME
    backup_dir.mkdir()

    game_data = {"name": "Synthetic VN", "path": game_dir, "steam_app_id": 900001}
    patch_data = {
        "steam_app_id": 900001,
        "actions": [{"type": "copy_file", "source": "patch.rpa", "destination": "{game_dir}/patch.rpa"}]
    }

    # 1. Success via steam binary
    with patch("subprocess.Popen") as mock_popen:
        assert PatchExecutionEngine.restore_via_steam(game_data, patch_data, lambda m: None) is True
        assert not tracking_file.exists()
        assert not patch_file.exists()
        assert not backup_dir.exists()
        mock_popen.assert_called_once_with(["steam", "steam://validate/900001"])

    # 2. Fallback to xdg-open when steam command fails
    def popen_side_effect(cmd):
        if cmd[0] == "steam":
            raise OSError("steam not in PATH")
        return MagicMock()

    with patch("subprocess.Popen", side_effect=popen_side_effect):
        assert PatchExecutionEngine.restore_via_steam(game_data, patch_data, lambda m: None) is True

    # 3. Both steam and xdg-open fail
    with patch("subprocess.Popen", side_effect=OSError("No launcher")):
        assert PatchExecutionEngine.restore_via_steam(game_data, patch_data, lambda m: None) is False

    # 4. AppID not determinable
    no_id_game = {"name": "Synthetic VN", "path": game_dir}
    with patch("subprocess.Popen") as mock_popen:
        assert PatchExecutionEngine.restore_via_steam(no_id_game, None, lambda m: None) is False
        mock_popen.assert_not_called()


def test_restore_via_steam_purges_manifest_extraneous_files(tmp_path):
    """Tests that restore_via_steam purges all files not recorded in a clean backup manifest."""
    game_dir = tmp_path / "SyntheticNoaGame"
    game_dir.mkdir()

    # Original files recorded in manifest
    orig_file1 = game_dir / "script.noa"
    orig_file1.write_text("vanilla script")
    orig_file2 = game_dir / "title.noa"
    orig_file2.write_text("vanilla title")

    # Extraneous files added by patch. Saves must survive the purge.
    patch1_noa = game_dir / "patch1.noa"
    patch1_noa.write_text("18+ patch content")
    save_file = game_dir / "game" / "saves" / "1-1.save"
    save_file.parent.mkdir(parents=True)
    save_file.write_text("played after backup")
    hpatch_exe = game_dir / "HPatch.exe"
    hpatch_exe.write_text("binary patch tool")
    tracking_file = game_dir / ".patch_applied.json"
    tracking_file.write_text('{"status": "success"}')

    # Create clean backup with manifest
    backup_folder = game_dir / BackupManager.BACKUP_DIR_NAME / "backup_20260924_000000"
    backup_folder.mkdir(parents=True)
    manifest = {
        "timestamp": 1234567890.0,
        "is_clean_original": True,
        "files": {
            "script.noa": {"sha256": "fakehash1", "size": 14},
            "title.noa": {"sha256": "fakehash2", "size": 13},
        },
    }
    with open(backup_folder / "manifest.json", "w") as f:
        json.dump(manifest, f)

    # Initially, game is recognized as patched due to patch1.noa and tracking file
    assert PatchExecutionEngine.get_patch_status(game_dir) is True

    game_data = {
        "name": "Synthetic Noa Novel",
        "path": game_dir,
        "steam_app_id": "900001",
    }

    with patch("subprocess.Popen") as mock_popen:
        success = PatchExecutionEngine.restore_via_steam(game_data, patch_data=None)
        assert success is True
        mock_popen.assert_called_once_with(["steam", "steam://validate/900001"])

    # Extraneous patch files and tracking file must be purged
    assert not patch1_noa.exists()
    assert not hpatch_exe.exists()
    assert not tracking_file.exists()

    # Original files must remain untouched, including saves absent from the manifest
    assert orig_file1.exists()
    assert orig_file2.exists()
    assert save_file.read_text() == "played after backup"

    # Post-restore, game is clean and no longer recognized as patched
    assert PatchExecutionEngine.get_patch_status(game_dir) is False


def test_restore_via_steam_purges_signature_files_without_manifest(tmp_path):
    """Tests that restore_via_steam purges known engine signature files even when no backup exists."""
    game_dir = tmp_path / "SignatureGame"
    game_dir.mkdir()
    (game_dir / "game").mkdir()

    # Add signature files across various engines
    cat_patch = game_dir / "patch1.noa"
    cat_patch.write_text("noa patch")
    renpy_patch = game_dir / "game" / "patch.rpa"
    renpy_patch.write_text("rpa patch")
    kiri_patch = game_dir / "adult.xp3"
    kiri_patch.write_text("xp3 patch")
    artemis_patch = game_dir / "root.pfs.040"
    artemis_patch.write_text("pfs patch")
    patcher_tool = game_dir / "HPatch.exe"
    patcher_tool.write_text("exe tool")

    assert PatchExecutionEngine.get_patch_status(game_dir) is True

    game_data = {
        "name": "Multi-Engine VN",
        "path": game_dir,
        "steam_app_id": "999888",
    }

    with patch("subprocess.Popen"):
        success = PatchExecutionEngine.restore_via_steam(game_data, patch_data=None)
        assert success is True

    assert not cat_patch.exists()
    assert not renpy_patch.exists()
    assert not kiri_patch.exists()
    assert not artemis_patch.exists()
    assert not patcher_tool.exists()

    assert PatchExecutionEngine.get_patch_status(game_dir) is False


def test_find_proton_experimental_and_custom_sorting(mock_steam_structure):
    steam_root = mock_steam_structure["steam_root"]
    common_dir = steam_root / "steamapps" / "common"

    # Create Proton Experimental
    exp_dir = common_dir / "Proton - Experimental"
    exp_dir.mkdir(parents=True, exist_ok=True)
    (exp_dir / "proton").write_text("#!/bin/sh\n")
    (exp_dir / "proton").chmod(0o755)

    with patch.object(SteamScanner, "get_steam_root", return_value=steam_root):
        proton_bin = PatchExecutionEngine._find_proton_executable()
        assert proton_bin is not None
        assert "Experimental" in str(proton_bin)


def test_get_patch_status_replacement_rpa_size_verification(tmp_path):
    game_dir = tmp_path / "RenpyGame"
    game_dir.mkdir()
    game_sub = game_dir / "game"
    game_sub.mkdir()

    # Stock unpatched game has small assets.rpa (3.9 MB)
    stock_rpa = game_sub / "assets.rpa"
    stock_rpa.write_bytes(b"A" * 1000)

    # Patch source has replacement assets.rpa (98 MB)
    patch_dir = tmp_path / "PatchSource"
    patch_data_dir = patch_dir / "patch_data"
    patch_data_dir.mkdir(parents=True)
    patch_rpa = patch_data_dir / "assets.rpa"
    patch_rpa.write_bytes(b"B" * 5000)

    patch_manifest = {
        "steam_app_id": "900061",
        "actions": [
            {
                "type": "copy_file",
                "source": "patch_data",
                "destination": "{game_dir}/game/"
            }
        ],
        "patch_source_dir": str(patch_dir)
    }

    # A same-size assets.rpa from a directory copy is not proof, before or after.
    status_unpatched = PatchExecutionEngine.get_patch_status(
        game_dir,
        patch_data=patch_manifest,
        vn_info={"has_18plus_en_patch": True, "is_vn": True}
    )
    assert status_unpatched is False

    stock_rpa.write_bytes(b"B" * 5000)
    status_patched = PatchExecutionEngine.get_patch_status(
        game_dir,
        patch_data=patch_manifest,
        vn_info={"has_18plus_en_patch": True, "is_vn": True}
    )
    assert status_patched is False


def test_validate_extracted_tree_valid(tmp_path):
    extract_dir = tmp_path / "valid_extract"
    extract_dir.mkdir()
    (extract_dir / "safe_file.txt").write_text("safe")
    sub = extract_dir / "subdir"
    sub.mkdir()
    (sub / "nested.dat").write_text("nested")

    # Internal symlink within extract_dir is safe
    safe_symlink = sub / "symlink_to_safe.txt"
    safe_symlink.symlink_to(extract_dir / "safe_file.txt")

    PatchExecutionEngine._validate_extracted_tree(extract_dir)


def test_validate_extracted_tree_symlink_traversal(tmp_path):
    from vnpatchmanager.exceptions import PatchSecurityError

    extract_dir = tmp_path / "unsafe_extract"
    extract_dir.mkdir()
    (extract_dir / "safe.txt").write_text("safe")

    sensitive_file = tmp_path / "outside_secret.txt"
    sensitive_file.write_text("top_secret")

    malicious_symlink = extract_dir / "evil_link"
    malicious_symlink.symlink_to(sensitive_file)

    with pytest.raises(PatchSecurityError, match="Symlink traversal detected"):
        PatchExecutionEngine._validate_extracted_tree(extract_dir)


def test_extract_archive_traversal_protection(tmp_path):
    from vnpatchmanager.exceptions import PatchSecurityError

    game_dir = tmp_path / "Game"
    game_dir.mkdir()
    patch_dir = tmp_path / "PatchSource"
    patch_dir.mkdir()

    arc_path = patch_dir / "mod.7z"
    arc_path.write_bytes(b"dummy_7z")

    patch_data = {
        "steam_app_id": "999999",
        "actions": [
            {
                "type": "extract_archive",
                "source": "mod.7z",
                "destination": "{game_dir}/"
            }
        ],
        "patch_source_dir": str(patch_dir)
    }

    game_data = {
        "name": "Synthetic VN Security",
        "path": str(game_dir),
        "library_path": str(tmp_path),
        "app_id": "999999"
    }

    cm = ConfigManager()
    cm.config["mode"] = "local"
    cm.config["local_path"] = str(tmp_path)

    def mock_7z_run(cmd, *args, **kwargs):
        if len(cmd) > 1 and cmd[1] == "l":
            return MagicMock(returncode=0, stdout="Path = escaped_link\nSize = 9\n", stderr="")
        for arg in cmd:
            if isinstance(arg, str) and arg.startswith("-o"):
                extract_tmp = Path(arg[2:])
                outside_target = tmp_path / "escaped_outside.txt"
                outside_target.write_text("outside")
                evil = extract_tmp / "escaped_link"
                evil.symlink_to(outside_target)
                break
        return MagicMock(returncode=0, stdout="", stderr="")

    with _empty_tool_bin(tmp_path), \
         patch("shutil.which", return_value="/usr/bin/7z"), \
         patch("subprocess.run", side_effect=mock_7z_run), \
         patch.object(BackupManager, "has_backup", return_value=True):
        with pytest.raises(PatchSecurityError, match="Symlink traversal detected"):
            PatchExecutionEngine.apply_patch(game_data, patch_data, cm, lambda m: None)


def _prepare_local_patch(tmp_path, source_name="payload.bin"):
    cm = ConfigManager()
    cm.config["mode"] = "local"
    game_dir = tmp_path / "Game"
    game_dir.mkdir()
    (game_dir / "keep.txt").write_text("untouched")
    source_dir = tmp_path / "Patch"
    source_dir.mkdir()
    (source_dir / source_name).write_bytes(b"payload")
    game_data = {
        "name": "Game",
        "path": game_dir,
        "library_path": tmp_path / "Steam",
        "steam_app_id": 900001,
    }
    return cm, game_dir, source_dir, game_data


def _assert_live_tree_untouched(game_dir):
    assert (game_dir / "keep.txt").read_text() == "untouched"
    assert not list(game_dir.parent.glob(f".{game_dir.name}.vnpm-stage-*"))


def test_apply_patch_rejects_absolute_destination_before_write(temp_config_dir, tmp_path):
    from vnpatchmanager.exceptions import PatchSecurityError

    cm, game_dir, source_dir, game_data = _prepare_local_patch(tmp_path)
    sentinel = tmp_path.parent / f"vnpm-dest-sentinel-{tmp_path.name}"
    patch_data = {
        "steam_app_id": 900001,
        "patch_source_dir": str(source_dir),
        "actions": [{
            "type": "copy_file",
            "source": "payload.bin",
            "destination": str(sentinel),
        }],
    }
    try:
        with pytest.raises(PatchSecurityError, match="Destination escapes the install directory"):
            PatchExecutionEngine.apply_patch(game_data, patch_data, cm, lambda m: None)
        assert not sentinel.exists()
        _assert_live_tree_untouched(game_dir)
    finally:
        if sentinel.exists():
            sentinel.unlink()


def test_apply_patch_rejects_relative_destination_escape(temp_config_dir, tmp_path):
    from vnpatchmanager.exceptions import PatchSecurityError

    cm, game_dir, source_dir, game_data = _prepare_local_patch(tmp_path)
    escaped = tmp_path.parent / "escaped_rel.txt"
    patch_data = {
        "steam_app_id": 900001,
        "patch_source_dir": str(source_dir),
        "actions": [{
            "type": "copy_file",
            "source": "payload.bin",
            "destination": "{game_dir}/../../escaped_rel.txt",
        }],
    }
    try:
        with pytest.raises(PatchSecurityError, match="Destination escapes the install directory"):
            PatchExecutionEngine.apply_patch(game_data, patch_data, cm, lambda m: None)
        assert not escaped.exists()
        _assert_live_tree_untouched(game_dir)
    finally:
        if escaped.exists():
            escaped.unlink()


def test_apply_patch_rejects_extract_destination_before_extract(temp_config_dir, tmp_path):
    import zipfile
    from vnpatchmanager.exceptions import PatchSecurityError

    cm, game_dir, source_dir, game_data = _prepare_local_patch(tmp_path, source_name="patch.zip")
    with zipfile.ZipFile(source_dir / "patch.zip", "w") as zf:
        zf.writestr("inner.txt", "content")
    sentinel_dir = tmp_path.parent / f"vnpm-extract-sentinel-{tmp_path.name}"
    patch_data = {
        "steam_app_id": 900001,
        "patch_source_dir": str(source_dir),
        "actions": [{
            "type": "extract_archive",
            "source": "patch.zip",
            "destination": str(sentinel_dir / "nested"),
        }],
    }
    try:
        with patch.object(PatchExecutionEngine, "_safe_extract_zip", side_effect=AssertionError("extracted")), \
             pytest.raises(PatchSecurityError, match="Destination escapes the install directory"):
            PatchExecutionEngine.apply_patch(game_data, patch_data, cm, lambda m: None)
        assert not sentinel_dir.exists()
        _assert_live_tree_untouched(game_dir)
    finally:
        if sentinel_dir.exists():
            import shutil
            shutil.rmtree(sentinel_dir)


def _assert_archive_slip_rejected(
    tmp_path,
    suffix,
    which_side_effect,
    list_token,
    list_stdout,
    match="escapes the extract directory",
):
    from vnpatchmanager.exceptions import PatchSecurityError

    cm, game_dir, source_dir, game_data = _prepare_local_patch(tmp_path, source_name=f"patch{suffix}")
    (source_dir / f"patch{suffix}").write_bytes(b"dummy")
    outside = tmp_path.parent / f"vnpm-slip-sentinel-{tmp_path.name}"
    extract_calls = []

    def runner(cmd, *args, **kwargs):
        if len(cmd) > 1 and cmd[1] == "x":
            extract_calls.append(cmd)
            outside.write_text("pwned")
            return MagicMock(returncode=0, stdout="", stderr="")
        if len(cmd) > 1 and cmd[1] == list_token:
            return MagicMock(returncode=0, stdout=list_stdout, stderr="")
        return MagicMock(returncode=0, stdout="", stderr="")

    patch_data = {
        "steam_app_id": 900001,
        "patch_source_dir": str(source_dir),
        "actions": [{
            "type": "extract_archive",
            "source": f"patch{suffix}",
            "destination": "{game_dir}/",
        }],
    }
    try:
        with _empty_tool_bin(tmp_path), \
             patch("shutil.which", side_effect=which_side_effect), \
             patch("subprocess.run", side_effect=runner), \
             pytest.raises(PatchSecurityError, match=match):
            PatchExecutionEngine.apply_patch(game_data, patch_data, cm, lambda m: None)
        assert extract_calls == []
        assert not outside.exists()
        _assert_live_tree_untouched(game_dir)
    finally:
        if outside.exists():
            outside.unlink()


def test_apply_patch_7z_slip_rejected_before_extract(temp_config_dir, tmp_path):
    _assert_archive_slip_rejected(
        tmp_path,
        ".7z",
        lambda name: "/usr/bin/7z" if name == "7z" else None,
        "l",
        "Path = ../escaped_file.txt\n",
    )


def test_apply_patch_rar_slip_rejected_before_extract(temp_config_dir, tmp_path):
    _assert_archive_slip_rejected(
        tmp_path,
        ".rar",
        lambda name: "/usr/bin/7z" if name == "7z" else None,
        "l",
        "Path = ../escaped_file.txt\n",
    )


@pytest.mark.parametrize(
    ("suffix", "which_side_effect", "list_token", "list_stdout", "match"),
    [
        (".7z", lambda name: "/usr/bin/7z" if name == "7z" else None, "l", "Path = /etc/passwd\n", "escapes the extract directory"),
        (
            ".7z",
            lambda name: "/usr/bin/7z" if name == "7z" else None,
            "l",
            "Path = C:/Windows/system.ini\n",
            "escapes the extract directory",
        ),
        (
            ".rar",
            lambda name: "/usr/bin/7z" if name == "7z" else None,
            "l",
            "Path = /etc/passwd\n",
            "escapes the extract directory",
        ),
        (
            ".rar",
            lambda name: "/usr/bin/7z" if name == "7z" else None,
            "l",
            "Path = C:/Windows/system.ini\n",
            "escapes the extract directory",
        ),
    ],
)
def test_apply_patch_rejects_unsafe_archive_member_names(
    temp_config_dir, tmp_path, suffix, which_side_effect, list_token, list_stdout, match
):
    """Absolute and drive-prefixed members are rejected before extract.

    A blank ``Path =`` line is stripped by the 7z lister and becomes "no members"
    rather than an empty name. ``_reject_archive_member`` still rejects an empty name.
    """
    _assert_archive_slip_rejected(tmp_path, suffix, which_side_effect, list_token, list_stdout, match)


def test_reject_archive_member_empty_name(tmp_path):
    from vnpatchmanager.exceptions import PatchSecurityError

    extract_dir = tmp_path / "extract"
    extract_dir.mkdir()
    with pytest.raises(PatchSecurityError, match="Archive member path is empty"):
        PatchExecutionEngine._reject_archive_member("", extract_dir)
    with pytest.raises(PatchSecurityError, match="Archive member path is empty"):
        PatchExecutionEngine._reject_archive_member("   ", extract_dir)


def _assert_archive_listing_failure(tmp_path, suffix, which_side_effect, list_token, returncode, stdout, match):
    from vnpatchmanager.exceptions import PatchExtractionError

    cm, game_dir, source_dir, game_data = _prepare_local_patch(tmp_path, source_name=f"patch{suffix}")
    (source_dir / f"patch{suffix}").write_bytes(b"dummy")
    extract_calls = []

    def runner(cmd, *args, **kwargs):
        if len(cmd) > 1 and cmd[1] == "x":
            extract_calls.append(cmd)
            return MagicMock(returncode=0, stdout="", stderr="")
        if len(cmd) > 1 and cmd[1] == list_token:
            return MagicMock(returncode=returncode, stdout=stdout, stderr="bad archive")
        return MagicMock(returncode=0, stdout="", stderr="")

    patch_data = {
        "steam_app_id": 900001,
        "patch_source_dir": str(source_dir),
        "actions": [{
            "type": "extract_archive",
            "source": f"patch{suffix}",
            "destination": "{game_dir}/",
        }],
    }
    with _empty_tool_bin(tmp_path), \
         patch("shutil.which", side_effect=which_side_effect), \
         patch("subprocess.run", side_effect=runner), \
         pytest.raises(PatchExtractionError, match=match):
        PatchExecutionEngine.apply_patch(game_data, patch_data, cm, lambda m: None)
    assert extract_calls == []
    _assert_live_tree_untouched(game_dir)


@pytest.mark.parametrize(
    ("suffix", "which_side_effect", "list_token", "returncode", "stdout", "match"),
    [
        (".7z", lambda name: "/usr/bin/7z" if name == "7z" else None, "l", 1, "", "Failed to list archive"),
        (".rar", lambda name: "/usr/bin/7z" if name == "7z" else None, "l", 1, "", "Failed to list archive"),
        (".7z", lambda name: "/usr/bin/7z" if name == "7z" else None, "l", 0, "\n", "produced no members"),
        (".rar", lambda name: "/usr/bin/7z" if name == "7z" else None, "l", 0, "", "produced no members"),
    ],
)
def test_apply_patch_archive_listing_failure_skips_extract(
    temp_config_dir, tmp_path, suffix, which_side_effect, list_token, returncode, stdout, match
):
    _assert_archive_listing_failure(
        tmp_path, suffix, which_side_effect, list_token, returncode, stdout, match
    )


def test_apply_patch_stages_sources_under_cache_root(temp_config_dir, tmp_path):
    import vnpatchmanager.patch_execution as patch_execution

    cm, game_dir, source_dir, game_data = _prepare_local_patch(tmp_path)
    outer_mode = tmp_path.stat().st_mode & 0o777
    parent = tmp_path / "vnpatchmanager"
    parent.mkdir()
    parent.chmod(0o755)
    cache_root = parent / "patch-sources"
    recorded = []
    real_mkdtemp = tempfile.mkdtemp

    def track(*args, **kwargs):
        recorded.append(kwargs.get("dir"))
        return real_mkdtemp(*args, **kwargs)

    patch_data = {
        "steam_app_id": 900001,
        "patch_source_dir": str(source_dir),
        "actions": [{
            "type": "copy_file",
            "source": "payload.bin",
            "destination": "{game_dir}/sub/payload.bin",
        }],
    }
    with patch.object(patch_execution, "PATCH_SOURCE_ROOT", cache_root), \
         patch("tempfile.mkdtemp", side_effect=track):
        assert PatchExecutionEngine.apply_patch(game_data, patch_data, cm, lambda m: None) is True

    assert cache_root in [Path(item) for item in recorded if item is not None]
    assert (game_dir / "sub" / "payload.bin").read_bytes() == b"payload"
    assert cache_root.exists()
    assert list(cache_root.iterdir()) == []
    assert cache_root.stat().st_mode & 0o777 == 0o700
    assert parent.stat().st_mode & 0o777 == 0o700
    assert (tmp_path.stat().st_mode & 0o777) == outer_mode


def test_get_patch_status_skips_escaped_destination(tmp_path):
    game_dir = tmp_path / "Game"
    game_dir.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_text("secret")
    patch_data = {
        "patch_source_dir": str(tmp_path),
        "actions": [{
            "type": "copy_file",
            "source": "outside.txt",
            "destination": str(outside),
        }],
    }
    assert PatchExecutionEngine.get_patch_status(game_dir, patch_data) is False
    assert outside.read_text() == "secret"
    (game_dir / "adult.xp3").write_bytes(b"xp3")
    assert PatchExecutionEngine.get_patch_status(game_dir, patch_data) is True


def test_apply_patch_aborts_when_live_install_changes_during_staging(temp_config_dir, tmp_path):
    """A live-tree write during staging aborts the swap and leaves the clone behind nothing."""
    from vnpatchmanager.exceptions import PatchExtractionError

    cm, game_dir, source_dir, game_data = _prepare_local_patch(tmp_path)
    real_place = BackupManager._place_file

    def tamper(src, dest):
        real_place(src, dest)
        (game_dir / "keep.txt").write_text("tampered")

    patch_data = {
        "steam_app_id": 900001,
        "patch_source_dir": str(source_dir),
        "actions": [{
            "type": "copy_file",
            "source": "payload.bin",
            "destination": "{game_dir}/sub/payload.bin",
        }],
    }
    with patch.object(BackupManager, "_place_file", side_effect=tamper):
        with pytest.raises(PatchExtractionError, match="Live install was modified during staging"):
            PatchExecutionEngine.apply_patch(game_data, patch_data, cm, lambda m: None)

    assert (game_dir / "keep.txt").read_text() == "tampered"
    assert not (game_dir / "sub" / "payload.bin").exists()
    assert not (game_dir / ".patch_applied.json").exists()
    assert not list(game_dir.parent.glob(f".{game_dir.name}.vnpm-stage-*"))


def test_apply_patch_innoextract_symlink_rejected_after_write(temp_config_dir, tmp_path):
    """innoextract may write first; a symlink that leaves the extract dir is not merged."""
    import vnpatchmanager.patch_execution as patch_execution
    from vnpatchmanager.exceptions import PatchSecurityError

    cm, game_dir, source_dir, game_data = _prepare_local_patch(tmp_path, source_name="setup.exe")
    cache_root = tmp_path / "cache-sources"
    outside = tmp_path / "outside_secret.txt"
    outside.write_text("secret")
    merge_calls = []

    def fake_run(cmd, *args, **kwargs):
        extract_tmp = Path(cmd[3])
        extract_tmp.mkdir(parents=True, exist_ok=True)
        (extract_tmp / "evil_link").symlink_to(outside)
        return MagicMock(returncode=0, stdout="", stderr="")

    def track_merge(*args, **kwargs):
        merge_calls.append(args)

    patch_data = {
        "steam_app_id": 900001,
        "patch_source_dir": str(source_dir),
        "actions": [{
            "type": "extract_inno_setup",
            "source": "setup.exe",
            "destination": "{game_dir}/",
        }],
    }
    with patch.object(patch_execution, "PATCH_SOURCE_ROOT", cache_root), \
         _empty_tool_bin(tmp_path), \
         patch("shutil.which", return_value="/usr/bin/innoextract"), \
         patch("subprocess.run", side_effect=fake_run), \
         patch.object(PatchExecutionEngine, "_merge_tree", side_effect=track_merge):
        with pytest.raises(PatchSecurityError, match="Symlink traversal detected"):
            PatchExecutionEngine.apply_patch(game_data, patch_data, cm, lambda m: None)

    assert merge_calls == []
    assert outside.read_text() == "secret"
    _assert_live_tree_untouched(game_dir)
    assert cache_root.exists()
    assert list(cache_root.iterdir()) == []


def test_apply_patch_zip_symlink_then_file_is_not_written(temp_config_dir, tmp_path):
    """A zip symlink followed by a file through that name never creates the outside file."""
    import stat
    import zipfile
    from vnpatchmanager.exceptions import PatchSecurityError

    cm, game_dir, source_dir, game_data = _prepare_local_patch(tmp_path, source_name="patch.zip")
    outside = tmp_path / "outside-payload.txt"
    with zipfile.ZipFile(source_dir / "patch.zip", "w") as zf:
        link = zipfile.ZipInfo("looks_safe")
        link.create_system = 3
        link.external_attr = (stat.S_IFLNK | 0o777) << 16
        zf.writestr(link, str(outside).encode())
        payload = zipfile.ZipInfo("looks_safe/payload.txt")
        payload.create_system = 3
        payload.external_attr = (stat.S_IFREG | 0o644) << 16
        zf.writestr(payload, b"pwned")
    patch_data = {
        "steam_app_id": 900001,
        "patch_source_dir": str(source_dir),
        "actions": [{"type": "extract_archive", "source": "patch.zip", "destination": "{game_dir}/"}],
    }
    with pytest.raises(PatchSecurityError, match="link"):
        PatchExecutionEngine.apply_patch(game_data, patch_data, cm, lambda m: None)
    assert not outside.exists()
    assert not (game_dir / "looks_safe").exists()
    assert not (game_dir / "payload.txt").exists()
    _assert_live_tree_untouched(game_dir)


def _write_tar_link_then_file(path, outside):
    import io
    import tarfile

    with tarfile.open(path, "w") as tf:
        link = tarfile.TarInfo(name="looks_safe")
        link.type = tarfile.SYMTYPE
        link.linkname = str(outside)
        tf.addfile(link)
        data = b"pwned"
        payload = tarfile.TarInfo(name="looks_safe/payload.txt")
        payload.size = len(data)
        tf.addfile(payload, io.BytesIO(data))


def test_apply_patch_tar_symlink_then_file_is_not_written(temp_config_dir, tmp_path):
    """A tar symlink followed by a file through that name is rejected before extract."""
    from vnpatchmanager.exceptions import PatchSecurityError

    cm, game_dir, source_dir, game_data = _prepare_local_patch(tmp_path, source_name="patch.tar")
    outside = tmp_path / "outside-payload.txt"
    _write_tar_link_then_file(source_dir / "patch.tar", outside)
    patch_data = {
        "steam_app_id": 900001,
        "patch_source_dir": str(source_dir),
        "actions": [{"type": "extract_archive", "source": "patch.tar", "destination": "{game_dir}/"}],
    }
    with pytest.raises(PatchSecurityError, match="link"):
        PatchExecutionEngine.apply_patch(game_data, patch_data, cm, lambda m: None)
    assert not outside.exists()
    assert not (game_dir / "looks_safe").exists()
    assert not (game_dir / "payload.txt").exists()
    _assert_live_tree_untouched(game_dir)


def test_tar_extract_passes_data_filter(temp_config_dir, tmp_path):
    """A benign tar extract passes filter='data' on interpreters that support it."""
    import inspect
    import io
    import tarfile

    if "filter" not in inspect.signature(tarfile.TarFile.extractall).parameters:
        pytest.skip("tarfile extraction filter requires Python 3.10.12 or newer")

    cm, game_dir, source_dir, game_data = _prepare_local_patch(tmp_path, source_name="patch.tar")
    data = b"benign tar"
    with tarfile.open(source_dir / "patch.tar", "w") as tf:
        info = tarfile.TarInfo(name="patch_data.rpa")
        info.size = len(data)
        tf.addfile(info, io.BytesIO(data))
    patch_data = {
        "steam_app_id": 900001,
        "patch_source_dir": str(source_dir),
        "actions": [{"type": "extract_archive", "source": "patch.tar", "destination": "{game_dir}/"}],
    }
    real_extractall = tarfile.TarFile.extractall
    seen = {}

    def spy_extractall(self, path=".", members=None, *, numeric_owner=False, filter=None):
        seen["filter"] = filter
        return real_extractall(self, path, members, numeric_owner=numeric_owner, filter=filter)

    with patch.object(tarfile.TarFile, "extractall", spy_extractall):
        assert PatchExecutionEngine.apply_patch(game_data, patch_data, cm, lambda m: None) is True
    assert seen.get("filter") == "data"
    assert (game_dir / "patch_data.rpa").read_bytes() == data


def test_tar_extract_falls_back_when_filter_is_unsupported(temp_config_dir, tmp_path):
    """A TypeError for the filter keyword uses the manual writer and stays inside the extract dir."""
    import io
    import tarfile

    cm, game_dir, source_dir, game_data = _prepare_local_patch(tmp_path, source_name="patch.tar")
    outside = tmp_path / "outside-payload.txt"
    data = b"manual tar"
    with tarfile.open(source_dir / "patch.tar", "w") as tf:
        info = tarfile.TarInfo(name="patch_data.rpa")
        info.size = len(data)
        tf.addfile(info, io.BytesIO(data))
    patch_data = {
        "steam_app_id": 900001,
        "patch_source_dir": str(source_dir),
        "actions": [{"type": "extract_archive", "source": "patch.tar", "destination": "{game_dir}/"}],
    }

    def reject_filter(self, path=".", members=None, *, numeric_owner=False, filter=None):
        if filter is not None:
            raise TypeError("extractall() got an unexpected keyword argument 'filter'")
        raise AssertionError("extractall ran without filter='data'")

    with patch.object(tarfile.TarFile, "extractall", reject_filter):
        assert PatchExecutionEngine.apply_patch(game_data, patch_data, cm, lambda m: None) is True
    assert (game_dir / "patch_data.rpa").read_bytes() == data
    assert not outside.exists()
    assert (game_dir / "keep.txt").read_text() == "untouched"


def test_tar_hardlink_rejected_before_write(tmp_path):
    import io
    import tarfile
    from vnpatchmanager.exceptions import PatchSecurityError

    arc = tmp_path / "hard.tar"
    with tarfile.open(arc, "w") as tf:
        data = b"pwned"
        regular = tarfile.TarInfo(name="payload.txt")
        regular.size = len(data)
        tf.addfile(regular, io.BytesIO(data))
        link = tarfile.TarInfo(name="hard")
        link.type = tarfile.LNKTYPE
        link.linkname = "payload.txt"
        tf.addfile(link)
    extract = tmp_path / "extract"
    extract.mkdir()
    with tarfile.open(arc) as tf:
        with pytest.raises(PatchSecurityError, match="link"):
            PatchExecutionEngine._safe_extract_tar(tf, extract)
    assert list(extract.iterdir()) == []


def test_tar_special_file_rejected_before_write(tmp_path):
    import tarfile
    from vnpatchmanager.exceptions import PatchSecurityError

    arc = tmp_path / "fifo.tar"
    with tarfile.open(arc, "w") as tf:
        info = tarfile.TarInfo(name="fifo")
        info.type = tarfile.FIFOTYPE
        tf.addfile(info)
    extract = tmp_path / "extract"
    extract.mkdir()
    with tarfile.open(arc) as tf:
        with pytest.raises(PatchSecurityError, match="special file"):
            PatchExecutionEngine._safe_extract_tar(tf, extract)
    assert list(extract.iterdir()) == []


def test_tar_extractall_typeerror_without_filter_propagates(tmp_path):
    class Boom:
        def getmembers(self):
            return []

        def extractall(self, path=".", members=None, *, numeric_owner=False, filter=None):
            raise TypeError("disk full")

    with pytest.raises(TypeError, match="disk full"):
        PatchExecutionEngine._safe_extract_tar(Boom(), tmp_path)


def test_member_destination_refuses_symlink_parent(tmp_path):
    from vnpatchmanager.exceptions import PatchSecurityError

    extract = tmp_path / "extract"
    extract.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (extract / "looks_safe").symlink_to(outside, target_is_directory=True)
    with pytest.raises(PatchSecurityError, match="Symlink traversal detected"):
        PatchExecutionEngine._member_destination(extract, "looks_safe/payload.txt", False)
    assert not (outside / "payload.txt").exists()


def test_write_new_file_refuses_symlink(tmp_path):
    from vnpatchmanager.exceptions import PatchSecurityError

    outside = tmp_path / "outside-payload.txt"
    link = tmp_path / "looks_safe"
    link.symlink_to(outside)
    with pytest.raises(PatchSecurityError, match="Symlink traversal detected"):
        PatchExecutionEngine._write_new_file(link, b"pwned")
    assert not outside.exists()


def test_record_is_link_matches_symlink_records_only():
    assert PatchExecutionEngine._record_is_link({"Path": "game.exe", "Attributes": "A"}) is False
    assert PatchExecutionEngine._record_is_link({"Attributes": "_ -rw-r--r--"}) is False
    assert PatchExecutionEngine._record_is_link({"Attributes": "_ lrwxrwxrwx"}) is True
    assert PatchExecutionEngine._record_is_link({"Symbolic Link": "/tmp/outside"}) is True
    assert PatchExecutionEngine._record_is_link({"Hard Link": "payload.txt"}) is True


def test_apply_patch_7z_symlink_rejected_before_extract(temp_config_dir, tmp_path):
    listing = (
        "Path = looks_safe\n"
        "Attributes = _ lrwxrwxrwx\n"
        "Symbolic Link = /tmp/outside-payload.txt\n"
        "\n"
        "Path = looks_safe/payload.txt\n"
        "Attributes = _ -rw-r--r--\n"
    )
    _assert_archive_slip_rejected(
        tmp_path,
        ".7z",
        lambda name: "/usr/bin/7z" if name == "7z" else None,
        "l",
        listing,
        "link",
    )


def _assert_tool_wrote_escape_is_deleted(tmp_path, source_name, tool_name, plant):
    import vnpatchmanager.patch_execution as patch_execution
    from vnpatchmanager.exceptions import PatchSecurityError

    cm, game_dir, source_dir, game_data = _prepare_local_patch(tmp_path, source_name=source_name)
    cache_root = tmp_path / "cache-sources"
    outside = cache_root / "escaped-payload.txt"
    merge_calls = []

    def track_merge(*args, **kwargs):
        merge_calls.append(args)

    patch_data = {
        "steam_app_id": 900001,
        "patch_source_dir": str(source_dir),
        "actions": [{
            "type": "extract_inno_setup" if tool_name == "innoextract" else "extract_archive",
            "source": source_name,
            "destination": "{game_dir}/",
        }],
    }
    with patch.object(patch_execution, "PATCH_SOURCE_ROOT", cache_root), \
         _empty_tool_bin(tmp_path), \
         patch("shutil.which", side_effect=lambda name: f"/usr/bin/{tool_name}" if name == tool_name else None), \
         patch("subprocess.run", side_effect=plant(outside)), \
         patch.object(PatchExecutionEngine, "_merge_tree", side_effect=track_merge), \
         pytest.raises(PatchSecurityError, match="Symlink traversal detected"):
        PatchExecutionEngine.apply_patch(game_data, patch_data, cm, lambda m: None)
    assert merge_calls == []
    assert not outside.exists()
    assert not (game_dir / "looks_safe").exists()
    assert not (game_dir / "payload.txt").exists()
    _assert_live_tree_untouched(game_dir)


def test_apply_patch_7z_deletes_cache_file_written_through_symlink(temp_config_dir, tmp_path):
    def plant(outside):
        def runner(cmd, *args, **kwargs):
            if len(cmd) > 1 and cmd[1] == "l":
                return MagicMock(returncode=0, stdout="Path = looks_safe\nSize = 5\n", stderr="")
            for arg in cmd:
                if isinstance(arg, str) and arg.startswith("-o"):
                    extract_tmp = Path(arg[2:])
                    extract_tmp.mkdir(parents=True, exist_ok=True)
                    link = extract_tmp / "looks_safe"
                    link.symlink_to(outside)
                    link.write_bytes(b"pwned")
            return MagicMock(returncode=0, stdout="", stderr="")
        return runner

    _assert_tool_wrote_escape_is_deleted(tmp_path, "patch.7z", "7z", plant)


def test_apply_patch_innoextract_deletes_cache_file_written_through_symlink(temp_config_dir, tmp_path):
    def plant(outside):
        def runner(cmd, *args, **kwargs):
            extract_tmp = Path(cmd[3])
            extract_tmp.mkdir(parents=True, exist_ok=True)
            link = extract_tmp / "looks_safe"
            link.symlink_to(outside)
            link.write_bytes(b"pwned")
            return MagicMock(returncode=0, stdout="", stderr="")
        return runner

    _assert_tool_wrote_escape_is_deleted(tmp_path, "setup.exe", "innoextract", plant)


def test_restore_via_steam_skips_destination_outside_install(tmp_path):
    game_dir = tmp_path / "Game"
    game_dir.mkdir()
    inside = game_dir / "patch.rpa"
    inside.write_bytes(b"patch")
    outside = tmp_path / "sentinel.txt"
    outside.write_text("keep")
    game_data = {"name": "Synthetic VN", "path": game_dir, "steam_app_id": 900001}
    patch_data = {
        "steam_app_id": 900001,
        "actions": [
            {"type": "copy_file", "source": "x", "destination": str(outside)},
            {"type": "copy_file", "source": "patch.rpa", "destination": "{game_dir}/patch.rpa"},
        ],
    }
    with patch("subprocess.Popen"):
        assert PatchExecutionEngine.restore_via_steam(game_data, patch_data, lambda m: None) is True
    assert outside.read_text() == "keep"
    assert not inside.exists()


def _stage_siblings(directory: Path) -> list:
    return [path.name for path in directory.iterdir() if ".vnpm-stage-" in path.name or path.name.endswith(".vnpm-old")]


def test_restore_via_steam_popen_failure_leaves_the_install(tmp_path):
    game_dir = tmp_path / "SyntheticVN"
    game_dir.mkdir()
    (game_dir / "game.exe").write_text("vanilla")
    (game_dir / ".patch_applied.json").write_text('{"status": "success"}')
    backup = game_dir / ".backup" / "backup_1"
    backup.mkdir(parents=True)
    (backup / "keep.txt").write_text("dirty")
    game_data = {"name": "Synthetic VN", "path": game_dir, "steam_app_id": "900001"}

    with patch("subprocess.Popen", side_effect=OSError("No launcher")):
        assert PatchExecutionEngine.restore_via_steam(game_data, None, lambda m: None) is False

    assert (game_dir / "game.exe").read_text() == "vanilla"
    assert (game_dir / ".patch_applied.json").read_text() == '{"status": "success"}'
    assert (backup / "keep.txt").read_text() == "dirty"
    assert _stage_siblings(tmp_path) == []


def test_restore_via_steam_missing_app_id_deletes_nothing(tmp_path):
    game_dir = tmp_path / "SyntheticVN"
    game_dir.mkdir()
    (game_dir / "patch.rpa").write_bytes(b"patch")
    (game_dir / ".patch_applied.json").write_text("{}")
    backup = game_dir / ".backup"
    backup.mkdir()
    (backup / "keep.txt").write_text("dirty")
    game_data = {"name": "Synthetic VN", "path": game_dir}

    with patch("subprocess.Popen") as popen:
        assert PatchExecutionEngine.restore_via_steam(game_data, None, lambda m: None) is False
        popen.assert_not_called()

    assert (game_dir / "patch.rpa").read_bytes() == b"patch"
    assert (game_dir / ".patch_applied.json").read_text() == "{}"
    assert (backup / "keep.txt").read_text() == "dirty"
    assert _stage_siblings(tmp_path) == []


def test_restore_via_steam_keeps_the_game_directory(tmp_path):
    game_dir = tmp_path / "SyntheticVN"
    game_tree = game_dir / "game"
    game_tree.mkdir(parents=True)
    (game_tree / "script.rpy").write_text("vanilla")
    (game_tree / "extra.txt").write_text("added")
    save = game_tree / "saves" / "1.save"
    save.parent.mkdir()
    save.write_text("played")
    source = tmp_path / "Patch" / "unpacked"
    source.mkdir(parents=True)
    (source / "extra.txt").write_text("added")
    (source / "saves").mkdir()
    (source / "saves" / "1.save").write_text("from the patch")
    game_data = {"name": "Synthetic VN", "path": game_dir, "steam_app_id": "900001"}
    patch_data = {
        "steam_app_id": "900001",
        "patch_source_dir": str(source.parent),
        "actions": [{
            "type": "copy_directory",
            "source": "unpacked",
            "destination": "{game_dir}/game",
        }],
    }

    with patch("subprocess.Popen") as popen:
        assert PatchExecutionEngine.restore_via_steam(game_data, patch_data, lambda m: None) is True
        popen.assert_called_once_with(["steam", "steam://validate/900001"])

    assert game_tree.is_dir()
    assert (game_tree / "script.rpy").read_text() == "vanilla"
    assert (game_tree / "saves" / "1.save").read_text() == "played"
    assert not (game_tree / "extra.txt").exists()

    bare = tmp_path / "Bare"
    bare_game = bare / "game"
    bare_game.mkdir(parents=True)
    (bare_game / "script.rpy").write_text("vanilla")
    bare_data = {"name": "Synthetic VN", "path": bare, "steam_app_id": "900001"}
    bare_patch = {
        "actions": [{
            "type": "copy_directory",
            "source": "missing",
            "destination": "{game_dir}/game",
        }],
    }
    with patch("subprocess.Popen"):
        assert PatchExecutionEngine.restore_via_steam(bare_data, bare_patch, lambda m: None) is True
    assert bare_game.is_dir()
    assert (bare_game / "script.rpy").read_text() == "vanilla"

    root_game = tmp_path / "RootCopy"
    root_game.mkdir()
    (root_game / "game.exe").write_text("vanilla")
    root_data = {"name": "Synthetic VN", "path": root_game, "steam_app_id": "900001"}
    root_patch = {
        "patch_source_dir": str(source.parent),
        "actions": [{
            "type": "copy_directory",
            "source": "unpacked",
            "destination": "{game_dir}/",
        }],
    }
    with patch("subprocess.Popen"):
        assert PatchExecutionEngine.restore_via_steam(root_data, root_patch, lambda m: None) is True
    assert (root_game / "game.exe").read_text() == "vanilla"
    assert root_game.is_dir()


def test_restore_via_steam_aborts_when_the_live_tree_changes(tmp_path):
    game_dir = tmp_path / "SyntheticVN"
    game_dir.mkdir()
    (game_dir / "patch.rpa").write_bytes(b"patch")
    (game_dir / ".patch_applied.json").write_text("{}")
    game_data = {"name": "Synthetic VN", "path": game_dir, "steam_app_id": "900001"}
    baseline = PatchExecutionEngine._fingerprint_install(game_dir)
    calls = {"n": 0}

    def changing(path):
        calls["n"] += 1
        if calls["n"] == 1:
            return baseline
        return {**baseline, "touched.txt": (0, 0, 1, 1)}

    with patch.object(PatchExecutionEngine, "_fingerprint_install", side_effect=changing), \
         patch("subprocess.Popen") as popen:
        assert PatchExecutionEngine.restore_via_steam(game_data, None, lambda m: None) is False
        popen.assert_not_called()

    assert (game_dir / "patch.rpa").read_bytes() == b"patch"
    assert (game_dir / ".patch_applied.json").read_text() == "{}"
    assert _stage_siblings(tmp_path) == []


def test_restore_via_steam_does_not_commit_when_the_tree_changes_after_launch(tmp_path):
    game_dir = tmp_path / "SyntheticVN"
    game_dir.mkdir()
    (game_dir / "patch.rpa").write_bytes(b"patch")
    game_data = {"name": "Synthetic VN", "path": game_dir, "steam_app_id": "900001"}
    baseline = PatchExecutionEngine._fingerprint_install(game_dir)
    calls = {"n": 0}
    logs = []

    def changing(path):
        calls["n"] += 1
        if calls["n"] < 3:
            return baseline
        return {**baseline, "touched.txt": (0, 0, 1, 1)}

    with patch.object(PatchExecutionEngine, "_fingerprint_install", side_effect=changing), \
         patch("subprocess.Popen") as popen:
        assert PatchExecutionEngine.restore_via_steam(game_data, None, logs.append) is False
        popen.assert_called_once_with(["steam", "steam://validate/900001"])

    assert (game_dir / "patch.rpa").read_bytes() == b"patch"
    assert any("not committed" in line for line in logs)
    assert not any("Steam verification initiated" in line for line in logs)
    assert _stage_siblings(tmp_path) == []


def test_restore_via_steam_unlinks_a_backup_symlink_without_following_it(tmp_path):
    game_dir = tmp_path / "SyntheticVN"
    game_dir.mkdir()
    (game_dir / "adult.xp3").write_bytes(b"patch")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_text("keep")
    (game_dir / ".backup").symlink_to(outside)
    game_data = {"name": "Synthetic VN", "path": game_dir, "steam_app_id": "900001"}

    with patch("subprocess.Popen"):
        assert PatchExecutionEngine.restore_via_steam(game_data, None, lambda m: None) is True

    assert (outside / "keep.txt").read_text() == "keep"
    assert not (game_dir / ".backup").exists()
    assert not (game_dir / ".backup").is_symlink()
    assert not (game_dir / "adult.xp3").exists()


def test_restore_via_steam_missing_install_launches_without_a_stage(tmp_path):
    missing = tmp_path / "missing"
    game_data = {"name": "Synthetic VN", "path": missing, "steam_app_id": "900001"}

    with patch("subprocess.Popen") as popen:
        assert PatchExecutionEngine.restore_via_steam(game_data, None, lambda m: None) is True
        popen.assert_called_once_with(["steam", "steam://validate/900001"])

    assert not missing.exists()
    assert _stage_siblings(tmp_path) == []


def test_tool_bin_dir_uses_the_launcher_directory(monkeypatch):
    from vnpatchmanager.patch_execution import tool_bin_dir

    monkeypatch.delenv("VNPM_TOOL_BIN", raising=False)
    assert tool_bin_dir() == Path.home() / ".local" / "share" / "vnpm" / "bin"


def test_member_destination_rejects_parents_that_are_not_directories(tmp_path):
    from vnpatchmanager.exceptions import PatchSecurityError

    extract = tmp_path / "extract"
    extract.mkdir()
    with pytest.raises(PatchSecurityError, match="escapes the extract directory"):
        PatchExecutionEngine._member_destination(extract, "foo/../../payload.txt", False)
    (extract / "not-dir").write_text("x")
    with pytest.raises(PatchSecurityError, match="escapes the extract directory"):
        PatchExecutionEngine._member_destination(extract, "not-dir/child.txt", False)

    made = PatchExecutionEngine._member_destination(extract, "nested/child.txt", False)
    assert made == extract / "nested" / "child.txt"
    assert (extract / "nested").is_dir()
    assert not made.exists()
    directory = PatchExecutionEngine._member_destination(extract, "only-dir", True)
    assert directory == extract / "only-dir"
    assert directory.is_dir()


def test_write_new_file_replaces_a_regular_file_and_rejects_a_directory(tmp_path):
    from vnpatchmanager.exceptions import PatchExtractionError, PatchSecurityError

    target = tmp_path / "payload.bin"
    target.write_bytes(b"old")
    PatchExecutionEngine._write_new_file(target, b"new")
    assert target.read_bytes() == b"new"

    folder = tmp_path / "folder"
    folder.mkdir()
    with pytest.raises(PatchSecurityError, match="escapes the extract directory"):
        PatchExecutionEngine._write_new_file(folder, b"x")

    with patch("vnpatchmanager.patch_execution.os.write", return_value=0):
        with pytest.raises(PatchExtractionError, match="Failed to write"):
            PatchExecutionEngine._write_new_file(tmp_path / "short.bin", b"abc")


def test_safe_extract_zip_writes_directory_members(tmp_path):
    import io
    import zipfile

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("subdir/", b"")
        archive.writestr("subdir/note.txt", b"hi")
    buffer.seek(0)
    extract = tmp_path / "extract"
    extract.mkdir()
    with zipfile.ZipFile(buffer) as archive:
        PatchExecutionEngine._safe_extract_zip(archive, extract)
    assert (extract / "subdir" / "note.txt").read_bytes() == b"hi"


def test_extract_tar_manually_writes_directories_and_rejects_special_files(tmp_path):
    import io
    import tarfile
    from vnpatchmanager.exceptions import PatchSecurityError

    archive_path = tmp_path / "manual.tar"
    payload = b"hello"
    with tarfile.open(archive_path, "w") as archive:
        directory = tarfile.TarInfo("subdir")
        directory.type = tarfile.DIRTYPE
        archive.addfile(directory)
        info = tarfile.TarInfo("subdir/note.txt")
        info.size = len(payload)
        archive.addfile(info, io.BytesIO(payload))
        fifo = tarfile.TarInfo("subdir/fifo")
        fifo.type = tarfile.FIFOTYPE
        archive.addfile(fifo)
    extract = tmp_path / "extract"
    extract.mkdir()
    with tarfile.open(archive_path) as archive:
        with pytest.raises(PatchSecurityError, match="special file"):
            PatchExecutionEngine._extract_tar_manually(archive, extract)
    assert (extract / "subdir" / "note.txt").read_bytes() == payload


def test_empty_destination_stays_at_the_install_root(tmp_path):
    root = tmp_path / "Game"
    root.mkdir()
    assert PatchExecutionEngine._resolve_action_destination("", root) == root.resolve()
    assert PatchExecutionEngine._resolve_action_destination(None, root) == root.resolve()


def test_reject_archive_member_follows_a_symlink_parent(tmp_path):
    from vnpatchmanager.exceptions import PatchSecurityError

    extract = tmp_path / "extract"
    extract.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (extract / "link").symlink_to(outside, target_is_directory=True)
    with pytest.raises(PatchSecurityError, match="escapes the extract directory"):
        PatchExecutionEngine._reject_archive_member("link/payload.txt", extract)
    assert not (outside / "payload.txt").exists()


def test_run_archive_listing_wraps_oserror():
    from vnpatchmanager.exceptions import PatchExtractionError

    with patch("vnpatchmanager.patch_execution.subprocess.run", side_effect=OSError("missing")):
        with pytest.raises(PatchExtractionError, match="Failed to list archive patch.7z"):
            PatchExecutionEngine._run_archive_listing(["7z", "l", "patch.7z"], "patch.7z")


def test_parse_7z_records_skips_junk_and_empty_paths(tmp_path):
    records = PatchExecutionEngine._parse_7z_records("header junk\n\nPath = game.exe\nSize = 1\n")
    assert records == [{"Path": "game.exe", "Size": "1"}]

    archive = tmp_path / "patch.7z"
    archive.write_bytes(b"not-an-archive")
    extract = tmp_path / "extract"
    extract.mkdir()
    PatchExecutionEngine._reject_7z_records(
        [{"Path": ""}, {"Path": archive.name}, {"Path": "game.exe", "Size": "1"}],
        archive,
        extract,
    )


def test_snapshot_cache_files_skips_missing_roots_links_and_unreadable_files(tmp_path):
    assert PatchExecutionEngine._snapshot_cache_files(tmp_path / "missing-cache") == set()

    cache = tmp_path / "cache"
    cache.mkdir()
    real = cache / "real.txt"
    real.write_text("r")
    (cache / "alias").symlink_to(real)
    odd = cache / "odd.txt"
    odd.write_text("o")
    real_resolve = Path.resolve

    def resolve(self, *args, **kwargs):
        if self.name == "odd.txt":
            raise OSError("gone")
        return real_resolve(self, *args, **kwargs)

    with patch.object(Path, "resolve", resolve):
        found = PatchExecutionEngine._snapshot_cache_files(cache)
    assert str(real_resolve(real)) in found
    assert all(Path(path).name != "alias" for path in found)
    assert all(Path(path).name != "odd.txt" for path in found)


def test_reject_extract_escapes_ignores_an_internal_link_and_fails_a_broken_one(tmp_path):
    from vnpatchmanager.exceptions import PatchSecurityError

    extract = tmp_path / "extract"
    extract.mkdir()
    (extract / "inside.txt").write_text("ok")
    (extract / "alias").symlink_to(extract / "inside.txt")
    PatchExecutionEngine._reject_extract_escapes(extract, tmp_path / "absent-cache", set())
    assert (extract / "alias").is_symlink()
    assert (extract / "inside.txt").read_text() == "ok"

    (extract / "loop").symlink_to("loop")
    real_resolve = Path.resolve

    def resolve(self, *args, **kwargs):
        if self.name == "loop":
            raise OSError("too many links")
        return real_resolve(self, *args, **kwargs)

    with patch.object(Path, "resolve", resolve):
        with pytest.raises(PatchSecurityError, match="Symlink traversal detected"):
            PatchExecutionEngine._reject_extract_escapes(extract, tmp_path / "absent-cache", set())
    assert (extract / "inside.txt").read_text() == "ok"


def test_fingerprint_skips_a_missing_install_backup_parents_and_unreadable_files(tmp_path):
    assert PatchExecutionEngine._fingerprint_install(tmp_path / "missing-install") == {}

    nested = tmp_path / ".backup" / "Game"
    nested.mkdir(parents=True)
    (nested / "story.txt").write_text("story")
    assert PatchExecutionEngine._fingerprint_install(nested) == {}

    install = tmp_path / "Game"
    install.mkdir()
    (install / "story.txt").write_text("story")
    real_stat = Path.stat

    def stat(self, *args, **kwargs):
        if self.name == "story.txt":
            raise OSError("busy")
        return real_stat(self, *args, **kwargs)

    with patch.object(Path, "stat", stat):
        assert PatchExecutionEngine._fingerprint_install(install) == {}


def test_merge_tree_recreates_symlinks_without_following_the_destination(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    (src / "dir-over-dir").symlink_to("replacement-dir", target_is_directory=True)
    (src / "dir-over-file").symlink_to("replacement-file", target_is_directory=True)
    (src / "file-over-dir").symlink_to("payload-a")
    (src / "file-over-file").symlink_to("payload-b")
    (src / "plain.txt").write_text("plain")

    dest = tmp_path / "dest"
    dest.mkdir()
    (dest / "dir-over-dir").mkdir()
    (dest / "dir-over-dir" / "old.txt").write_text("old")
    (dest / "dir-over-file").write_text("old")
    (dest / "file-over-dir").mkdir()
    (dest / "file-over-dir" / "old.txt").write_text("old")
    (dest / "file-over-file").write_text("old")

    PatchExecutionEngine._merge_tree(src, dest)
    assert (dest / "dir-over-dir").is_symlink()
    assert (dest / "dir-over-dir").readlink() == Path("replacement-dir")
    assert (dest / "dir-over-file").readlink() == Path("replacement-file")
    assert (dest / "file-over-dir").readlink() == Path("payload-a")
    assert (dest / "file-over-file").readlink() == Path("payload-b")
    assert (dest / "plain.txt").read_text() == "plain"
    assert not (dest / "dir-over-dir" / "old.txt").exists()

    real = tmp_path / "real"
    real.mkdir()
    (real / "keep.txt").write_text("keep")
    link_dest = tmp_path / "link-dest"
    link_dest.symlink_to(real, target_is_directory=True)
    src_link = tmp_path / "src-link"
    src_link.mkdir()
    (src_link / "note.txt").write_text("note")
    PatchExecutionEngine._merge_tree(src_link, link_dest)
    assert (real / "keep.txt").read_text() == "keep"
    assert not (real / "note.txt").exists()
    assert link_dest.is_dir() and not link_dest.is_symlink()
    assert (link_dest / "note.txt").read_text() == "note"


def test_merge_tree_replaces_directory_entries_that_are_symlinks(tmp_path):
    """os.walk lists symlinks as files. Feed directory entries directly."""
    src = tmp_path / "src"
    src.mkdir()
    (src / "dir-over-dir").symlink_to("replacement-dir")
    (src / "dir-over-file").symlink_to("replacement-file")
    dest = tmp_path / "dest"
    dest.mkdir()
    (dest / "dir-over-dir").mkdir()
    (dest / "dir-over-dir" / "old.txt").write_text("old")
    (dest / "dir-over-file").write_text("old")

    def walk_directories(top, followlinks=False):
        yield top, ["dir-over-dir", "dir-over-file"], []

    with patch("vnpatchmanager.patch_execution.os.walk", side_effect=walk_directories):
        PatchExecutionEngine._merge_tree(src, dest)
    assert (dest / "dir-over-dir").is_symlink()
    assert (dest / "dir-over-dir").readlink() == Path("replacement-dir")
    assert not (dest / "dir-over-dir" / "old.txt").exists()
    assert (dest / "dir-over-file").readlink() == Path("replacement-file")


def test_get_patch_status_archive_and_copy_edges(tmp_path):
    import zipfile

    game = tmp_path / "Game"
    game.mkdir()
    (game / "payload.bin").write_bytes(b"data")
    (game / "missing.bin").write_bytes(b"present")
    patch_src = tmp_path / "Patch"
    patch_src.mkdir()
    with zipfile.ZipFile(patch_src / "patch.zip", "w") as archive:
        archive.writestr("docs/", b"")
        archive.writestr("readme.txt", b"hi")
        archive.writestr("payload.bin", b"data")
    (patch_src / "broken.zip").write_bytes(b"PK\x03\x04not-a-zip")
    (patch_src / "payload.bin").write_bytes(b"data")

    matched = {
        "patch_source_dir": str(patch_src),
        "actions": [
            {"type": "extract_archive", "source": "broken.zip", "destination": "{game_dir}/"},
            {"type": "extract_archive", "source": "patch.zip", "destination": "{game_dir}/"},
        ],
    }
    assert PatchExecutionEngine.get_patch_status(game, matched) is False

    copied = {
        "patch_source_dir": str(patch_src),
        "actions": [{"type": "copy_file", "source": "missing.bin", "destination": "{game_dir}/"}],
    }
    assert PatchExecutionEngine.get_patch_status(game, copied) is True

    sized = {
        "patch_source_dir": str(patch_src),
        "actions": [{"type": "copy_file", "source": "payload.bin", "destination": "{game_dir}/"}],
    }
    assert PatchExecutionEngine.get_patch_status(game, sized) is False

    (game / "assets.rpa").write_bytes(b"stock")
    stock = {
        "patch_source_dir": str(patch_src),
        "actions": [{"type": "copy_file", "source": "assets.rpa", "destination": "{game_dir}/"}],
    }
    assert PatchExecutionEngine.get_patch_status(game, stock) is False

    game_sub = game / "game"
    game_sub.mkdir()
    (game_sub / "extra.rpa").write_bytes(b"extra")
    extra = {
        "patch_source_dir": str(patch_src),
        "actions": [{"type": "copy_file", "source": "extra.rpa", "destination": "{game_dir}/"}],
    }
    assert PatchExecutionEngine.get_patch_status(game, extra) is True


def test_apply_patch_innoextract_missing_source_names_the_folder(temp_config_dir, tmp_path):
    from vnpatchmanager.exceptions import PatchExtractionError

    cm, game_dir, source_dir, game_data = _prepare_local_patch(tmp_path, source_name="readme.txt")
    patch_data = {
        "steam_app_id": 900001,
        "patch_source_dir": str(source_dir),
        "actions": [{
            "type": "extract_inno_setup",
            "source": "Setup.exe",
            "destination": "{game_dir}/",
        }],
    }
    with _empty_tool_bin(tmp_path), patch("shutil.which", return_value="/usr/bin/innoextract"):
        with pytest.raises(PatchExtractionError, match="File not found: 'Setup.exe'"):
            PatchExecutionEngine.apply_patch(game_data, patch_data, cm, lambda m: None)
    _assert_live_tree_untouched(game_dir)


def test_apply_patch_innoextract_chmod_then_timeout(temp_config_dir, tmp_path):
    import os
    import subprocess
    from vnpatchmanager.exceptions import PatchExtractionError

    cm, game_dir, source_dir, game_data = _prepare_local_patch(tmp_path, source_name="setup.exe")
    patch_data = {
        "steam_app_id": 900001,
        "patch_source_dir": str(source_dir),
        "actions": [{
            "type": "extract_inno_setup",
            "source": "setup.exe",
            "destination": "{game_dir}/",
        }],
    }
    real_access = os.access

    def deny_setup(path, mode, *args, **kwargs):
        if Path(path).name == "setup.exe" and mode == os.R_OK:
            return False
        return real_access(path, mode, *args, **kwargs)

    with _empty_tool_bin(tmp_path), \
         patch("shutil.which", return_value="/usr/bin/innoextract"), \
         patch("vnpatchmanager.patch_execution.os.access", side_effect=deny_setup), \
         patch("subprocess.run", side_effect=subprocess.TimeoutExpired(["innoextract"], 300)):
        with pytest.raises(PatchExtractionError, match="timed out"):
            PatchExecutionEngine.apply_patch(game_data, patch_data, cm, lambda m: None)
    _assert_live_tree_untouched(game_dir)


def test_restore_via_steam_removes_archive_members_and_an_added_directory(tmp_path):
    import io
    import os
    import shutil
    import tarfile
    import zipfile

    game_dir = tmp_path / "Game"
    game_dir.mkdir()
    added = game_dir / "added"
    added.mkdir()
    (added / "extra.txt").write_text("extra")
    locked_dir = game_dir / "locked-dir"
    locked_dir.mkdir()
    (locked_dir / "keep.txt").write_text("keep")
    (game_dir / "stuck.bin").write_bytes(b"stuck")
    (game_dir / "from_zip.rpa").write_bytes(b"zip-member")
    (game_dir / "locked.rpa").write_bytes(b"locked")
    (game_dir / "from_tar.rpa").write_bytes(b"tar-member")

    patch_src = tmp_path / "Patch"
    patch_src.mkdir()
    with zipfile.ZipFile(patch_src / "extra.zip", "w") as archive:
        archive.writestr("from_zip.rpa", b"zip-member")
        archive.writestr("locked.rpa", b"locked")
    payload = b"tar-member"
    info = tarfile.TarInfo(name="from_tar.rpa")
    info.size = len(payload)
    with tarfile.open(patch_src / "extra.tar.gz", "w:gz") as archive:
        archive.addfile(info, io.BytesIO(payload))
    with zipfile.ZipFile(patch_src / "broken.zip", "w") as archive:
        archive.writestr("unread.txt", b"x")

    real_zip = zipfile.ZipFile

    class RaisingZip(real_zip):
        def namelist(self):
            if Path(self.filename).name == "broken.zip":
                raise OSError("unreadable central directory")
            return super().namelist()

    real_unlink = Path.unlink

    def selective_unlink(self, *args, **kwargs):
        if self.name in {"stuck.bin", "locked.rpa"}:
            raise OSError("busy")
        return real_unlink(self, *args, **kwargs)

    real_rmtree = shutil.rmtree

    def selective_rmtree(path, *args, **kwargs):
        if Path(path).name == "locked-dir":
            raise OSError("busy")
        return real_rmtree(path, *args, **kwargs)

    game_data = {"name": "Game", "path": game_dir, "steam_app_id": 900001}
    patch_data = {
        "patch_source_dir": str(patch_src),
        "actions": [
            {"type": "run_command", "destination": "{game_dir}/"},
            {"type": "copy_file", "source": "stuck.bin", "destination": "{game_dir}/stuck.bin"},
            {"type": "copy_directory", "source": "added", "destination": "{game_dir}/added"},
            {"type": "copy_directory", "source": "locked-dir", "destination": "{game_dir}/locked-dir"},
            {"type": "extract_archive", "source": "extra.zip", "destination": "{game_dir}"},
            {"type": "extract_archive", "source": "extra.tar.gz", "destination": "{game_dir}"},
            {"type": "extract_archive", "source": "broken.zip", "destination": "{game_dir}"},
        ],
    }
    with patch.object(Path, "unlink", selective_unlink), \
         patch("vnpatchmanager.patch_execution.shutil.rmtree", side_effect=selective_rmtree), \
         patch("zipfile.ZipFile", RaisingZip), \
         patch("subprocess.Popen") as popen:
        assert PatchExecutionEngine.restore_via_steam(game_data, patch_data, lambda m: None) is True
        popen.assert_called_once_with(["steam", "steam://validate/900001"])

    assert not added.exists()
    assert (locked_dir / "keep.txt").read_text() == "keep"
    assert (game_dir / "stuck.bin").read_bytes() == b"stuck"
    assert (game_dir / "locked.rpa").read_bytes() == b"locked"
    assert not (game_dir / "from_zip.rpa").exists()
    assert not (game_dir / "from_tar.rpa").exists()
    assert os.listdir(game_dir)  # the install itself was not removed


def test_patch_applied_round_trips_source_hash_and_actions(temp_config_dir, tmp_path):
    cm, game_dir, source_dir, game_data = _prepare_local_patch(tmp_path)
    nested = source_dir / "data"
    nested.mkdir()
    (nested / "extra.bin").write_bytes(b"extra")
    actions = [
        {"type": "copy_file", "source": "payload.bin", "destination": "{game_dir}/payload.bin"},
    ]
    patch_data = {
        "steam_app_id": 900001,
        "patch_source_dir": str(source_dir),
        "actions": actions,
    }
    assert PatchExecutionEngine.apply_patch(game_data, patch_data, cm, lambda m: None) is True
    meta = json.loads((game_dir / ".patch_applied.json").read_text())
    assert meta["source_path"] == str(source_dir)
    assert meta["actions"] == actions
    assert meta["actions_applied"] == 1
    assert meta["proton_action_ran"] is False
    assert meta["source_files"] == {
        "payload.bin": BackupManager.compute_sha256(source_dir / "payload.bin"),
        "data/extra.bin": BackupManager.compute_sha256(nested / "extra.bin"),
    }


def test_hash_source_files_skips_symlinks(tmp_path):
    root = tmp_path / "src"
    root.mkdir()
    (root / "payload.bin").write_bytes(b"payload")
    (root / "skip.lnk").symlink_to(root / "payload.bin")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "hidden.bin").write_bytes(b"hidden")
    (root / "linked").symlink_to(outside, target_is_directory=True)
    hashed = PatchExecutionEngine._hash_source_files(root)
    assert hashed == {"payload.bin": BackupManager.compute_sha256(root / "payload.bin")}


def test_apply_patch_sweeps_abandoned_stages(temp_config_dir, tmp_path):
    cm, game_dir, source_dir, game_data = _prepare_local_patch(tmp_path)
    dead = game_dir.parent / f".{game_dir.name}.vnpm-stage-dead"
    dead.mkdir()
    (dead / "leftover.txt").write_text("old")
    stray = game_dir.parent / f".{game_dir.name}.vnpm-stage-file"
    stray.write_text("stray")
    other = game_dir.parent / ".OtherGame.vnpm-stage-keep"
    other.mkdir()
    (other / "keep.txt").write_text("keep")
    outside = tmp_path / "outside-stage"
    outside.mkdir()
    (outside / "marker.txt").write_text("safe")
    link = game_dir.parent / f".{game_dir.name}.vnpm-stage-link"
    link.symlink_to(outside, target_is_directory=True)
    old = game_dir.parent / f".{game_dir.name}.vnpm-old"
    old.mkdir()
    (old / "previous.txt").write_text("previous")
    patch_data = {
        "steam_app_id": 900001,
        "patch_source_dir": str(source_dir),
        "actions": [{"type": "copy_file", "source": "payload.bin", "destination": "{game_dir}/payload.bin"}],
    }
    assert PatchExecutionEngine.apply_patch(game_data, patch_data, cm, lambda m: None) is True
    assert not dead.exists()
    assert not stray.exists()
    assert not link.exists()
    assert (outside / "marker.txt").read_text() == "safe"
    assert (other / "keep.txt").read_text() == "keep"
    assert not old.exists()
    assert (game_dir / "payload.bin").read_bytes() == b"payload"
    assert (game_dir / "keep.txt").read_text() == "untouched"


def _fake_zip(infos):
    class _Zip:
        def infolist(self):
            return infos

        def read(self, info):
            raise AssertionError("archive bytes were read")

    return _Zip()


def _zip_info(name, size, directory=False):
    class _Info:
        def __init__(self):
            self.filename = name
            self.file_size = size
            self.external_attr = 0

        def is_dir(self):
            return directory

    return _Info()


def test_safe_extract_zip_refuses_declared_bounds_before_read(tmp_path):
    from vnpatchmanager.exceptions import PatchExtractionError

    extract = tmp_path / "out"
    extract.mkdir()
    huge = _fake_zip([_zip_info("big.bin", BackupManager.MAX_BOUND_BYTES + 1)])
    with pytest.raises(PatchExtractionError, match="bytes"):
        PatchExecutionEngine._safe_extract_zip(huge, extract)
    assert not (extract / "big.bin").exists()

    many = _fake_zip([_zip_info("a.bin", 1), _zip_info("b.bin", 1)])
    with patch.object(BackupManager, "MAX_BOUND_FILES", 1):
        with pytest.raises(PatchExtractionError, match="files"):
            PatchExecutionEngine._safe_extract_zip(many, extract)


def test_safe_extract_tar_refuses_declared_bounds_before_extract(tmp_path):
    from vnpatchmanager.exceptions import PatchExtractionError

    class _Member:
        def __init__(self, name, size, kind="file"):
            self.name = name
            self.size = size
            self.kind = kind

        def isfile(self):
            return self.kind == "file"

        def isdir(self):
            return self.kind == "dir"

        def issym(self):
            return False

        def islnk(self):
            return False

    class _Tar:
        def __init__(self, members):
            self.members = members
            self.extracted = False

        def getmembers(self):
            return self.members

        def extractall(self, *args, **kwargs):
            self.extracted = True

    extract = tmp_path / "out"
    extract.mkdir()
    huge = _Tar([_Member("big.bin", BackupManager.MAX_BOUND_BYTES + 1)])
    with pytest.raises(PatchExtractionError, match="bytes"):
        PatchExecutionEngine._safe_extract_tar(huge, extract)
    assert huge.extracted is False

    many = _Tar([_Member("a.bin", 1), _Member("dir", 0, "dir"), _Member("b.bin", 1)])
    with patch.object(BackupManager, "MAX_BOUND_FILES", 1):
        with pytest.raises(PatchExtractionError, match="files"):
            PatchExecutionEngine._safe_extract_tar(many, extract)
    assert many.extracted is False


def test_reject_7z_records_requires_size_and_bounds(tmp_path):
    from vnpatchmanager.exceptions import PatchExtractionError

    archive = tmp_path / "patch.7z"
    extract = tmp_path / "out"
    extract.mkdir()
    with pytest.raises(PatchExtractionError, match="no declared size"):
        PatchExecutionEngine._reject_7z_records([{"Path": "patch.dat"}], archive, extract)
    with pytest.raises(PatchExtractionError, match="no declared size"):
        PatchExecutionEngine._reject_7z_records([{"Path": "patch.dat", "Size": "-1"}], archive, extract)
    with pytest.raises(PatchExtractionError, match="bytes"):
        PatchExecutionEngine._reject_7z_records(
            [{"Path": "patch.dat", "Size": str(BackupManager.MAX_BOUND_BYTES + 1)}],
            archive,
            extract,
        )
    with patch.object(BackupManager, "MAX_BOUND_FILES", 1):
        with pytest.raises(PatchExtractionError, match="files"):
            PatchExecutionEngine._reject_7z_records(
                [{"Path": "a.txt", "Size": "1"}, {"Path": "b.txt", "Size": "1"}],
                archive,
                extract,
            )
    PatchExecutionEngine._reject_7z_records(
        [
            {"Path": "data", "Folder": "+"},
            {"Path": "nested", "Attributes": "drwxr-xr-x"},
            {"Path": "pack\\"},
            {"Path": "data/patch.dat", "Size": "4"},
        ],
        archive,
        extract,
    )


def test_apply_patch_7z_listing_and_extract_time_out(temp_config_dir, tmp_path):
    import subprocess
    from vnpatchmanager.exceptions import PatchExtractionError

    def list_times_out(cmd, *args, **kwargs):
        assert kwargs.get("timeout") == PatchExecutionEngine._SEVEN_ZIP_LIST_TIMEOUT
        raise subprocess.TimeoutExpired(cmd, kwargs["timeout"])

    cm, game_dir, source_dir, game_data = _prepare_local_patch(tmp_path, source_name="patch.7z")
    patch_data = {
        "steam_app_id": 900001,
        "patch_source_dir": str(source_dir),
        "actions": [{"type": "extract_archive", "source": "patch.7z", "destination": "{game_dir}/"}],
    }
    with _empty_tool_bin(tmp_path), \
         patch("shutil.which", return_value="/usr/bin/7z"), \
         patch("subprocess.run", side_effect=list_times_out):
        with pytest.raises(PatchExtractionError, match="7z timed out after 5 minutes"):
            PatchExecutionEngine.apply_patch(game_data, patch_data, cm, lambda m: None)
    _assert_live_tree_untouched(game_dir)

    seen = []

    def extract_times_out(cmd, *args, **kwargs):
        seen.append((cmd[1], kwargs.get("timeout")))
        if cmd[1] == "l":
            return MagicMock(returncode=0, stdout="Path = patch.dat\nSize = 4\n", stderr="")
        raise subprocess.TimeoutExpired(cmd, kwargs.get("timeout"))

    with _empty_tool_bin(tmp_path), \
         patch("shutil.which", return_value="/usr/bin/7z"), \
         patch("subprocess.run", side_effect=extract_times_out):
        with pytest.raises(PatchExtractionError, match="7z timed out after 15 minutes"):
            PatchExecutionEngine.apply_patch(game_data, patch_data, cm, lambda m: None)
    assert seen == [("l", 300), ("x", 900)]
    _assert_live_tree_untouched(game_dir)


def test_apply_patch_7z_refuses_oversize_listing_before_extract(temp_config_dir, tmp_path):
    from vnpatchmanager.exceptions import PatchExtractionError

    cm, game_dir, source_dir, game_data = _prepare_local_patch(tmp_path, source_name="patch.7z")
    patch_data = {
        "steam_app_id": 900001,
        "patch_source_dir": str(source_dir),
        "actions": [{"type": "extract_archive", "source": "patch.7z", "destination": "{game_dir}/"}],
    }
    extract_calls = []

    def runner(cmd, *args, **kwargs):
        if len(cmd) > 1 and cmd[1] == "x":
            extract_calls.append(cmd)
            return MagicMock(returncode=0, stdout="", stderr="")
        if len(cmd) > 1 and cmd[1] == "l":
            return MagicMock(returncode=0, stdout="Path = patch.dat\n", stderr="")
        return MagicMock(returncode=0, stdout="", stderr="")

    with _empty_tool_bin(tmp_path), \
         patch("shutil.which", return_value="/usr/bin/7z"), \
         patch("subprocess.run", side_effect=runner):
        with pytest.raises(PatchExtractionError, match="no declared size"):
            PatchExecutionEngine.apply_patch(game_data, patch_data, cm, lambda m: None)
    assert extract_calls == []
    _assert_live_tree_untouched(game_dir)

    extract_calls.clear()

    def huge(cmd, *args, **kwargs):
        if len(cmd) > 1 and cmd[1] == "x":
            extract_calls.append(cmd)
        if len(cmd) > 1 and cmd[1] == "l":
            size = BackupManager.MAX_BOUND_BYTES + 1
            return MagicMock(returncode=0, stdout=f"Path = patch.dat\nSize = {size}\n", stderr="")
        return MagicMock(returncode=0, stdout="", stderr="")

    with _empty_tool_bin(tmp_path), \
         patch("shutil.which", return_value="/usr/bin/7z"), \
         patch("subprocess.run", side_effect=huge):
        with pytest.raises(PatchExtractionError, match="bytes"):
            PatchExecutionEngine.apply_patch(game_data, patch_data, cm, lambda m: None)
    assert extract_calls == []
    _assert_live_tree_untouched(game_dir)


def test_reject_unpacked_tree_bounds(tmp_path):
    from vnpatchmanager.exceptions import PatchExtractionError

    extract = tmp_path / "out"
    extract.mkdir()
    (extract / "a.bin").write_bytes(b"abcd")
    (extract / "b.bin").write_bytes(b"ef")
    outside = tmp_path / "outside.bin"
    outside.write_bytes(b"x" * 50)
    (extract / "link.bin").symlink_to(outside)
    linked = tmp_path / "linked"
    linked.mkdir()
    (linked / "hidden.bin").write_bytes(b"y" * 50)
    (extract / "linked").symlink_to(linked, target_is_directory=True)

    with patch.object(BackupManager, "MAX_BOUND_BYTES", 3):
        with pytest.raises(PatchExtractionError, match="bytes"):
            PatchExecutionEngine._reject_unpacked_tree(extract)
    with patch.object(BackupManager, "MAX_BOUND_FILES", 1):
        with pytest.raises(PatchExtractionError, match="files"):
            PatchExecutionEngine._reject_unpacked_tree(extract)
    with patch.object(BackupManager, "MAX_BOUND_BYTES", 10):
        PatchExecutionEngine._reject_unpacked_tree(extract)

    real_stat = Path.stat

    def busy(self, *args, **kwargs):
        if self.name == "a.bin":
            raise OSError("busy")
        return real_stat(self, *args, **kwargs)

    with patch.object(Path, "stat", busy):
        with pytest.raises(PatchExtractionError, match="Cannot measure"):
            PatchExecutionEngine._reject_unpacked_tree(extract)


def test_apply_patch_refuses_unpacked_tree_before_merge(temp_config_dir, tmp_path):
    import zipfile
    from vnpatchmanager.exceptions import PatchExtractionError

    cm, game_dir, source_dir, game_data = _prepare_local_patch(tmp_path, source_name="patch.zip")
    with zipfile.ZipFile(source_dir / "patch.zip", "w") as archive:
        archive.writestr("added.bin", b"added")
    patch_data = {
        "steam_app_id": 900001,
        "patch_source_dir": str(source_dir),
        "actions": [{"type": "extract_archive", "source": "patch.zip", "destination": "{game_dir}/"}],
    }

    def boom(extract_dir):
        raise PatchExtractionError("unpacked tree over the limit of 1")

    with patch.object(PatchExecutionEngine, "_reject_unpacked_tree", side_effect=boom):
        with pytest.raises(PatchExtractionError, match="unpacked tree"):
            PatchExecutionEngine.apply_patch(game_data, patch_data, cm, lambda m: None)
    _assert_live_tree_untouched(game_dir)
    assert not (game_dir / "added.bin").exists()

