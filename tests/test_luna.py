"""Optional LunaTranslator install, wrapper, and Steam launch-option tests.

Network and live Steam installs are mocked. Paths and app ids are synthetic.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import stat
import subprocess
import zipfile
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
import requests
import vdf

from vnpatchmanager.exceptions import LunaError
from vnpatchmanager.luna import (
    LUNA_ASSET_NAME,
    can_launch_with_luna,
    fetch_release_asset,
    install_luna,
    launch_game_with_luna,
    luna_exe_path,
    luna_install_dir,
    luna_is_installed,
    luna_userconfig_path,
    luna_wrapper_path,
    parse_asset_digest,
    remove_luna,
    update_luna,
    write_wrapper,
)
from vnpatchmanager.shortcuts_vdf import load_shortcuts_vdf, write_shortcuts_vdf
from vnpatchmanager.steam_launch_options import (
    apply_luna_launch_option,
    insert_wrapper,
    strip_wrapper,
)


class FakeResponse:
    def __init__(self, json_data=None, content=b"", status=200):
        self._json = json_data
        self.content = content
        self.status_code = status

    def json(self):
        return self._json

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(str(self.status_code))

    def iter_content(self, chunk_size=8192):
        yield self.content


def _luna_zip_bytes(*, exe=b"MZ-fake-luna", userconfig=None) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("LunaTranslator_x64/LunaTranslator.exe", exe)
        if userconfig is not None:
            archive.writestr("LunaTranslator_x64/userconfig/settings.json", userconfig)
    return buffer.getvalue()


def _release_payload(size: int, sha256: str, tag: str = "v9.0.0") -> dict:
    return {
        "tag_name": tag,
        "name": tag,
        "assets": [
            {
                "name": "LunaTranslator_x64_win7.zip",
                "size": 12,
                "digest": "sha256:" + ("ab" * 32),
                "browser_download_url": "https://github.com/HIllya51/LunaTranslator/releases/download/v9.0.0/LunaTranslator_x64_win7.zip",
            },
            {
                "name": LUNA_ASSET_NAME,
                "size": size,
                "digest": f"sha256:{sha256}",
                "browser_download_url": "https://github.com/HIllya51/LunaTranslator/releases/download/v9.0.0/LunaTranslator_x64.zip",
            },
        ],
    }


@pytest.fixture
def luna_share(tmp_path, monkeypatch):
    share = tmp_path / "vnpm-share"
    share.mkdir()
    monkeypatch.setenv("VNPM_SHARE_DIR", str(share))
    return share


def _mock_github(zip_bytes: bytes, sha256: str | None = None, size: int | None = None, tag: str = "v9.0.0"):
    digest = sha256 or hashlib.sha256(zip_bytes).hexdigest()
    asset_size = size if size is not None else len(zip_bytes)
    api = FakeResponse(_release_payload(asset_size, digest, tag=tag))
    download = FakeResponse(content=zip_bytes)
    return patch("vnpatchmanager.luna.requests.get", side_effect=[api, download])


def test_parse_asset_digest_requires_sha256():
    assert parse_asset_digest("sha256:" + ("ab" * 32)) == "ab" * 32
    with pytest.raises(LunaError, match="missing"):
        parse_asset_digest("")
    with pytest.raises(LunaError, match="sha256"):
        parse_asset_digest("md5:ffffffffffffffffffffffffffffffff")


def test_without_install_no_download_or_steam_write(luna_share, tmp_path):
    game_data = {"library_path": tmp_path / "Steam", "name": "Example Visual Novel"}
    assert not luna_is_installed(luna_share)
    assert not can_launch_with_luna("900001", game_data, share_dir=luna_share)
    with patch("vnpatchmanager.luna.requests.get") as mocked_get:
        with patch("vnpatchmanager.steam_launch_options.apply_luna_launch_option") as mocked_write:
            assert not luna_is_installed()
            mocked_get.assert_not_called()
            mocked_write.assert_not_called()


def test_install_mocked_zip_places_exe(luna_share):
    payload = _luna_zip_bytes()
    digest = hashlib.sha256(payload).hexdigest()
    config: dict = {}
    with _mock_github(payload, digest, tag="v9.0.0"):
        info = install_luna(share_dir=luna_share, config=config)
    assert info["version"] == "v9.0.0"
    assert luna_exe_path(luna_share).is_file()
    assert luna_exe_path(luna_share).read_bytes() == b"MZ-fake-luna"
    assert luna_wrapper_path(luna_share).is_file()
    assert os.access(luna_wrapper_path(luna_share), os.X_OK)
    assert config["luna"]["sha256"] == digest
    assert config["luna"]["installed"] is True


def test_install_refuses_size_mismatch(luna_share):
    payload = _luna_zip_bytes()
    digest = hashlib.sha256(payload).hexdigest()
    with _mock_github(payload, digest, size=len(payload) + 99):
        with pytest.raises(LunaError, match="size"):
            install_luna(share_dir=luna_share)
    assert not luna_is_installed(luna_share)
    assert not luna_install_dir(luna_share).exists()


def test_install_refuses_checksum_mismatch(luna_share):
    payload = _luna_zip_bytes()
    wrong = "ff" * 32
    with _mock_github(payload, wrong):
        with pytest.raises(LunaError, match="checksum"):
            install_luna(share_dir=luna_share)
    assert not luna_is_installed(luna_share)


def test_install_refuses_missing_digest(luna_share):
    payload = _luna_zip_bytes()
    api = FakeResponse(
        {
            "tag_name": "v9.0.0",
            "assets": [
                {
                    "name": LUNA_ASSET_NAME,
                    "size": len(payload),
                    "browser_download_url": "https://github.com/HIllya51/LunaTranslator/releases/download/v9.0.0/LunaTranslator_x64.zip",
                }
            ],
        }
    )
    with patch("vnpatchmanager.luna.requests.get", return_value=api):
        with pytest.raises(LunaError, match="digest"):
            fetch_release_asset()
    assert not luna_is_installed(luna_share)


def test_install_refuses_symlink_zip(luna_share):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        link = zipfile.ZipInfo("LunaTranslator_x64/LunaTranslator.exe")
        link.create_system = 3
        link.external_attr = (stat.S_IFLNK | 0o777) << 16
        archive.writestr(link, b"/tmp/escape")
    payload = buffer.getvalue()
    digest = hashlib.sha256(payload).hexdigest()
    with _mock_github(payload, digest):
        with pytest.raises(LunaError, match="refused|link"):
            install_luna(share_dir=luna_share)
    assert not luna_is_installed(luna_share)


def test_update_keeps_userconfig(luna_share):
    first = _luna_zip_bytes(userconfig=b'{"theme": "dark"}')
    with _mock_github(first, tag="v9.0.0"):
        install_luna(share_dir=luna_share)
    settings = luna_userconfig_path(luna_share) / "settings.json"
    assert settings.read_bytes() == b'{"theme": "dark"}'
    second = _luna_zip_bytes(exe=b"MZ-updated", userconfig=b'{"theme": "replaced"}')
    with _mock_github(second, tag="v9.1.0"):
        info = update_luna(share_dir=luna_share)
    assert info["version"] == "v9.1.0"
    assert luna_exe_path(luna_share).read_bytes() == b"MZ-updated"
    assert settings.read_bytes() == b'{"theme": "dark"}'


def test_remove_keeps_userconfig_until_asked(luna_share):
    payload = _luna_zip_bytes(userconfig=b'{"keep": true}')
    with _mock_github(payload):
        install_luna(share_dir=luna_share)
    config = {"luna": {"installed": True}}
    result = remove_luna(share_dir=luna_share, config=config, wipe_userconfig=False)
    assert result["kept_userconfig"] is True
    assert luna_userconfig_path(luna_share).is_dir()
    assert not luna_exe_path(luna_share).exists()
    assert not luna_wrapper_path(luna_share).exists()
    remove_luna(share_dir=luna_share, wipe_userconfig=True)
    assert not luna_userconfig_path(luna_share).exists()
    assert not luna_install_dir(luna_share).exists()


def test_wrapper_dry_run_prints_plan_and_starts_nothing(luna_share, tmp_path):
    wrapper = write_wrapper(luna_share)
    marker = tmp_path / "started"
    env = os.environ.copy()
    env["LUNA_DRY_RUN"] = "1"
    env["LUNA_EXE"] = str(luna_exe_path(luna_share))
    env["VNPM_SHARE_DIR"] = str(luna_share)
    env["STEAM_COMPAT_DATA_PATH"] = str(tmp_path / "compat" / "900001")
    env["XDG_CACHE_HOME"] = str(tmp_path / "cache")
    completed = subprocess.run(
        [str(wrapper), "sh", "-c", f"echo ran > '{marker}'"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0
    assert "game:" in completed.stdout
    assert "900001" in completed.stdout
    assert "protontricks-launch" in completed.stdout
    assert not marker.exists()


def test_wrapper_missing_prefix_skips_luna(luna_share, tmp_path):
    wrapper = write_wrapper(luna_share)
    env = os.environ.copy()
    env["LUNA_DRY_RUN"] = "1"
    env["VNPM_SHARE_DIR"] = str(luna_share)
    env.pop("STEAM_COMPAT_DATA_PATH", None)
    env["XDG_CACHE_HOME"] = str(tmp_path / "cache")
    completed = subprocess.run(
        [str(wrapper), "echo", "hello"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0
    assert "appid: <none>" in completed.stdout


def test_wrapper_luna_off_runs_only_the_game(luna_share, tmp_path):
    wrapper = write_wrapper(luna_share)
    env = os.environ.copy()
    env["LUNA_OFF"] = "1"
    env["VNPM_SHARE_DIR"] = str(luna_share)
    env["STEAM_COMPAT_DATA_PATH"] = str(tmp_path / "compat" / "900001")
    env["XDG_CACHE_HOME"] = str(tmp_path / "cache")
    completed = subprocess.run(
        [str(wrapper), "printf", "only-game"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0
    assert completed.stdout == "only-game"


def test_wrapper_skips_luna_when_protontricks_missing(luna_share, tmp_path):
    wrapper = write_wrapper(luna_share)
    exe = luna_exe_path(luna_share)
    exe.parent.mkdir(parents=True, exist_ok=True)
    exe.write_bytes(b"MZ")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    game = bin_dir / "gamecmd"
    game.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    game.chmod(0o755)
    for name in ("bash", "date", "sh", "sleep", "kill", "mkdir", "basename", "printf", "pkill", "dirname"):
        found = shutil.which(name)
        if found and not (bin_dir / name).exists():
            os.symlink(found, bin_dir / name)
    env = os.environ.copy()
    env["PATH"] = str(bin_dir)
    env["LUNA_DELAY"] = "0"
    env["VNPM_SHARE_DIR"] = str(luna_share)
    env["LUNA_EXE"] = str(exe)
    env["STEAM_COMPAT_DATA_PATH"] = str(tmp_path / "compat" / "900001")
    env["XDG_CACHE_HOME"] = str(tmp_path / "cache")
    env["HOME"] = str(tmp_path)
    completed = subprocess.run(
        ["bash", str(wrapper), str(game)],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    log_path = tmp_path / "cache" / "luna-launch.log"
    assert log_path.is_file()
    assert "protontricks-launch not installed" in log_path.read_text(encoding="utf-8")


def test_launch_dry_run_uses_wrapper(luna_share, tmp_path):
    payload = _luna_zip_bytes()
    with _mock_github(payload):
        install_luna(share_dir=luna_share)
    library = tmp_path / "Steam"
    prefix = library / "steamapps" / "compatdata" / "900001"
    prefix.mkdir(parents=True)
    game_data = {"library_path": library, "name": "Example Visual Novel"}
    with patch("vnpatchmanager.luna.protontricks_available", return_value=True):
        result = launch_game_with_luna("900001", game_data, share_dir=luna_share, dry_run=True)
    assert result.returncode == 0
    assert "steam://rungameid/900001" in result.stdout
    assert "protontricks-launch" in result.stdout


def _write_localconfig(path: Path, app_id: str, launch_options: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {
        "UserLocalConfigStore": {
            "Software": {
                "Valve": {
                    "Steam": {
                        "apps": {
                            app_id: {"LaunchOptions": launch_options},
                        }
                    }
                }
            }
        }
    }
    with open(path, "w", encoding="utf-8") as handle:
        vdf.dump(data, handle, pretty=True)


def test_insert_and_strip_preserve_other_tokens(tmp_path):
    wrapper = tmp_path / "bin" / "luna-launch"
    original = "PROTON_LOG=1 %command% -windowed"
    enabled = insert_wrapper(original, wrapper)
    assert str(wrapper) in enabled
    assert "PROTON_LOG=1" in enabled
    assert "-windowed" in enabled
    assert enabled.count("%command%") == 1
    restored = strip_wrapper(enabled, wrapper)
    assert str(wrapper) not in restored
    assert "PROTON_LOG=1" in restored
    assert "-windowed" in restored


def test_write_launch_option_backs_up_and_updates_existing_app(tmp_path):
    profile = tmp_path / "steam" / "userdata" / "90001"
    localconfig = profile / "config" / "localconfig.vdf"
    _write_localconfig(localconfig, "900001", "PROTON_LOG=1 %command%")
    original = localconfig.read_bytes()
    wrapper = tmp_path / "vnpm" / "bin" / "luna-launch"
    wrapper.parent.mkdir(parents=True)
    wrapper.write_text("#!/bin/sh\n", encoding="utf-8")
    result = apply_luna_launch_option(
        "900001",
        True,
        wrapper_path=wrapper,
        userdata_dirs=[profile],
    )
    assert result["success"] is True
    assert result["backups"]
    backup = Path(result["backups"][0])
    assert backup.read_bytes() == original
    parsed = vdf.loads(localconfig.read_text(encoding="utf-8"))
    options = parsed["UserLocalConfigStore"]["Software"]["Valve"]["Steam"]["apps"]["900001"]["LaunchOptions"]
    assert str(wrapper) in options
    assert "PROTON_LOG=1" in options
    off = apply_luna_launch_option(
        "900001",
        False,
        wrapper_path=wrapper,
        userdata_dirs=[profile],
    )
    assert off["success"] is True
    parsed = vdf.loads(localconfig.read_text(encoding="utf-8"))
    options = parsed["UserLocalConfigStore"]["Software"]["Valve"]["Steam"]["apps"]["900001"]["LaunchOptions"]
    assert str(wrapper) not in options
    assert "PROTON_LOG=1" in options
    assert "%command%" in options


def test_corrupt_localconfig_is_left_unchanged(tmp_path):
    profile = tmp_path / "steam" / "userdata" / "90001"
    localconfig = profile / "config" / "localconfig.vdf"
    localconfig.parent.mkdir(parents=True)
    original = b"this is not a vdf file"
    localconfig.write_bytes(original)
    wrapper = tmp_path / "luna-launch"
    wrapper.write_text("#!/bin/sh\n", encoding="utf-8")
    result = apply_luna_launch_option(
        "900001",
        True,
        wrapper_path=wrapper,
        userdata_dirs=[profile],
    )
    assert result["success"] is False
    assert localconfig.read_bytes() == original
    assert result["backups"]
    assert Path(result["backups"][0]).read_bytes() == original


def test_write_launch_option_updates_existing_shortcut(tmp_path):
    profile = tmp_path / "steam" / "userdata" / "90001"
    shortcuts_path = profile / "config" / "shortcuts.vdf"
    shortcuts_path.parent.mkdir(parents=True)
    write_shortcuts_vdf(
        shortcuts_path,
        {
            "shortcuts": {
                "0": {
                    "appid": 900061,
                    "AppName": "Example Visual Novel",
                    "Exe": "/home/deck/Games/example.exe",
                    "LaunchOptions": "",
                }
            }
        },
    )
    original = shortcuts_path.read_bytes()
    wrapper = tmp_path / "luna-launch"
    wrapper.write_text("#!/bin/sh\n", encoding="utf-8")
    result = apply_luna_launch_option(
        "900061",
        True,
        wrapper_path=wrapper,
        is_non_steam=True,
        userdata_dirs=[profile],
    )
    assert result["success"] is True
    assert Path(result["backups"][0]).read_bytes() == original
    data = load_shortcuts_vdf(shortcuts_path)
    options = data["shortcuts"]["0"]["LaunchOptions"]
    assert str(wrapper) in options
    assert "%command%" in options


def test_corrupt_shortcuts_vdf_is_left_unchanged(tmp_path):
    profile = tmp_path / "steam" / "userdata" / "90001"
    shortcuts_path = profile / "config" / "shortcuts.vdf"
    shortcuts_path.parent.mkdir(parents=True)
    original = b"not-binary-vdf"
    shortcuts_path.write_bytes(original)
    wrapper = tmp_path / "luna-launch"
    wrapper.write_text("#!/bin/sh\n", encoding="utf-8")
    result = apply_luna_launch_option(
        "900061",
        True,
        wrapper_path=wrapper,
        is_non_steam=True,
        userdata_dirs=[profile],
    )
    assert result["success"] is False
    assert shortcuts_path.read_bytes() == original


def test_missing_app_is_not_created(tmp_path):
    profile = tmp_path / "steam" / "userdata" / "90001"
    localconfig = profile / "config" / "localconfig.vdf"
    _write_localconfig(localconfig, "900002", "")
    original = localconfig.read_bytes()
    wrapper = tmp_path / "luna-launch"
    wrapper.write_text("#!/bin/sh\n", encoding="utf-8")
    result = apply_luna_launch_option(
        "900001",
        True,
        wrapper_path=wrapper,
        userdata_dirs=[profile],
    )
    assert result["success"] is False
    assert "did not add" in result["message"]
    assert localconfig.read_bytes() == original


def test_config_luna_key_is_optional(temp_config_dir):
    from vnpatchmanager import ConfigManager

    manager = ConfigManager()
    assert "luna" not in manager.config
    manager.save_config()
    saved = json.loads(temp_config_dir[1].read_text(encoding="utf-8"))
    assert "luna" not in saved


def test_game_detail_launch_button_disabled_without_install(luna_share):
    import customtkinter as ctk
    from vnpatchmanager.gui.views.game_detail_view import show_game_detail_modal

    root = ctk.CTk()
    root.withdraw()
    root.cover_manager = MagicMock()
    root.repo = MagicMock()
    root.repo.available_patches = {}
    root.run_luna_launch = MagicMock()
    root.run_luna_steam_option = MagicMock()
    game_data = {
        "name": "Example Visual Novel",
        "path": "/home/deck/Games/example",
        "library_path": "/home/deck/.local/share/Steam",
        "is_non_steam": False,
        "steam_app_id": "900001",
    }
    status_info = {
        "is_patched": False,
        "has_local_patch": False,
        "has_clean_backup": False,
        "is_installed": True,
        "vn_info": {},
    }
    with patch("vnpatchmanager.luna.requests.get") as mocked_get:
        page = show_game_detail_modal(root, "900001", game_data, status_info)
        texts = [button.cget("text") for button in page._action_buttons]
        assert "Launch with LunaTranslator" in texts
        launch = next(button for button in page._action_buttons if button.cget("text") == "Launch with LunaTranslator")
        assert str(launch.cget("state")) == "disabled"
        launch._command()
        root.run_luna_launch.assert_not_called()
        root.run_luna_steam_option.assert_not_called()
        mocked_get.assert_not_called()
        assert str(page.switch_luna_steam.cget("state")) == "disabled"
    root.destroy()


def test_game_detail_launch_button_enabled_when_ready(luna_share, tmp_path):
    import customtkinter as ctk
    from vnpatchmanager.gui.views.game_detail_view import show_game_detail_modal

    payload = _luna_zip_bytes()
    with _mock_github(payload):
        install_luna(share_dir=luna_share)
    library = tmp_path / "Steam"
    (library / "steamapps" / "compatdata" / "900001").mkdir(parents=True)
    root = ctk.CTk()
    root.withdraw()
    root.cover_manager = MagicMock()
    root.repo = MagicMock()
    root.repo.available_patches = {}
    root.run_luna_launch = MagicMock()
    game_data = {
        "name": "Example Visual Novel",
        "path": str(tmp_path / "game"),
        "library_path": library,
        "is_non_steam": False,
        "steam_app_id": "900001",
    }
    status_info = {
        "is_patched": False,
        "has_local_patch": False,
        "has_clean_backup": False,
        "is_installed": True,
        "vn_info": {},
    }
    with patch("vnpatchmanager.luna.protontricks_available", return_value=True):
        page = show_game_detail_modal(root, "900001", game_data, status_info)
        launch = next(button for button in page._action_buttons if button.cget("text") == "Launch with LunaTranslator")
        assert str(launch.cget("state")) == "normal"
        launch._command()
        root.run_luna_launch.assert_called_once_with("900001", game_data)
        assert str(page.switch_luna_steam.cget("state")) == "normal"
    root.destroy()


def test_settings_shows_optional_luna_section(temp_config_dir, luna_share):
    from vnpatchmanager import VNPatchManagerApp

    orig_refresh = VNPatchManagerApp.refresh_data
    with patch.object(VNPatchManagerApp, "refresh_data"):
        app = VNPatchManagerApp()
    app.refresh_data = orig_refresh.__get__(app, VNPatchManagerApp)
    app.withdraw()
    try:
        app._refresh_luna_settings()
        assert "Not installed" in app.lbl_luna_status.cget("text")
        assert str(app._btn_luna_install.cget("state")) == "normal"
        assert str(app._btn_luna_update.cget("state")) == "disabled"
        assert str(app._btn_luna_remove.cget("state")) == "disabled"
        with patch("vnpatchmanager.luna.requests.get") as mocked_get:
            app._open_settings()
            mocked_get.assert_not_called()
    finally:
        app.destroy()


def test_launch_option_toggle_confirms_before_write(luna_share, tmp_path):
    import customtkinter as ctk
    from vnpatchmanager.gui.views.game_detail_view import show_game_detail_modal

    payload = _luna_zip_bytes()
    with _mock_github(payload):
        install_luna(share_dir=luna_share)
    library = tmp_path / "Steam"
    (library / "steamapps" / "compatdata" / "900001").mkdir(parents=True)
    root = ctk.CTk()
    root.withdraw()
    root.cover_manager = MagicMock()
    root.repo = MagicMock()
    root.repo.available_patches = {}
    root.run_luna_steam_option = MagicMock()
    game_data = {
        "name": "Example Visual Novel",
        "path": str(tmp_path / "game"),
        "library_path": library,
        "is_non_steam": False,
        "steam_app_id": "900001",
    }
    status_info = {
        "is_patched": False,
        "has_local_patch": False,
        "has_clean_backup": False,
        "is_installed": True,
        "vn_info": {},
    }
    with patch("vnpatchmanager.luna.protontricks_available", return_value=True):
        page = show_game_detail_modal(root, "900001", game_data, status_info)
        page._luna_toggle_guard = False
        page.switch_luna_steam.select()
        if not page.confirming:
            page._on_luna_option_toggle()
        assert page.confirming is True
        root.run_luna_steam_option.assert_not_called()
        page._accept_confirm()
        root.run_luna_steam_option.assert_called_once_with("900001", game_data, True)
    root.destroy()
