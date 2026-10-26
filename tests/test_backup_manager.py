import hashlib
import json
import logging
import os
from pathlib import Path
from unittest.mock import patch
import pytest
from vnpatchmanager import BackupManager
from vnpatchmanager.exceptions import BackupError


def test_compute_sha256(tmp_path):
    test_file = tmp_path / "test.txt"
    content = b"VN Patch Manager Automated Backup System"
    test_file.write_bytes(content)

    expected_hash = hashlib.sha256(content).hexdigest()
    assert BackupManager.compute_sha256(test_file) == expected_hash


def test_create_backup_success(tmp_path):
    game_dir = tmp_path / "MockVN1"
    game_dir.mkdir()
    (game_dir / "game.exe").write_text("original game executable")
    (game_dir / "data").mkdir()
    (game_dir / "data" / "script.dat").write_text("original script data")

    logs = []
    backup_dir = BackupManager.create_backup(
        game_dir,
        app_id="900001",
        game_name="Mock Visual Novel 1",
        log_callback=lambda m: logs.append(m)
    )

    assert backup_dir.exists()
    assert (backup_dir / "manifest.json").exists()
    assert (backup_dir / "files").exists()

    with open(backup_dir / "manifest.json", "r") as f:
        manifest = json.load(f)

    assert manifest["steam_app_id"] == "900001"
    assert manifest["game_name"] == "Mock Visual Novel 1"
    assert "game.exe" in manifest["files"]
    assert "data/script.dat" in manifest["files"]

    game_exe_hash = hashlib.sha256(b"original game executable").hexdigest()
    assert manifest["files"]["game.exe"]["sha256"] == game_exe_hash

    # Check that backed-up files exist in files/ folder
    assert (backup_dir / "files" / "game.exe").read_text() == "original game executable"
    assert (backup_dir / "files" / "data" / "script.dat").read_text() == "original script data"
    assert any("Backup complete" in log for log in logs)


def test_create_backup_ignores_existing_backup_and_tracking_file(tmp_path):
    game_dir = tmp_path / "Game"
    game_dir.mkdir()
    (game_dir / "main.exe").write_text("main binary")
    (game_dir / ".patch_applied.json").write_text('{"status": "old"}')

    backup_dir = BackupManager.create_backup(game_dir, "2000", "Game")
    with open(backup_dir / "manifest.json", "r") as f:
        manifest = json.load(f)

    assert "main.exe" in manifest["files"]
    assert ".patch_applied.json" not in manifest["files"]
    assert not any(".backup" in k for k in manifest["files"])


def test_create_backup_nonexistent_dir(tmp_path):
    with pytest.raises(Exception) as exc_info:
        BackupManager.create_backup(tmp_path / "NonExistent", "123", "Game")
    assert "does not exist" in str(exc_info.value)


def test_has_backup(tmp_path):
    game_dir = tmp_path / "Game"
    game_dir.mkdir()
    assert not BackupManager.has_backup(game_dir)

    (game_dir / "file.txt").write_text("abc")
    BackupManager.create_backup(game_dir, "100", "Game")
    assert BackupManager.has_backup(game_dir)


def test_get_latest_backup_ordering(tmp_path):
    game_dir = tmp_path / "Game"
    game_dir.mkdir()
    (game_dir / "file.txt").write_text("v1")

    with patch("time.time", side_effect=[1000.0, 2000.0]):
        backup_dir_1 = BackupManager.create_backup(game_dir, "100", "Game")
        (game_dir / "file.txt").write_text("v2")
        backup_dir_2 = BackupManager.create_backup(game_dir, "100", "Game")

    latest_dir, latest_manifest = BackupManager.get_latest_backup(game_dir)
    assert latest_dir == backup_dir_2
    assert backup_dir_1 != backup_dir_2
    assert latest_manifest["timestamp"] >= 0


def test_restore_backup_atomic_success(tmp_path):
    game_dir = tmp_path / "Clannad"
    game_dir.mkdir()

    # Original files
    (game_dir / "clannad.exe").write_text("original clannad binary")
    (game_dir / "data").mkdir()
    (game_dir / "data" / "voice.bin").write_text("original voice data")

    # Create original backup
    BackupManager.create_backup(game_dir, "1002", "Clannad")

    # Simulate patch modification and patch files addition
    (game_dir / "clannad.exe").write_text("PATCHED clannad binary")
    (game_dir / "data" / "voice.bin").write_text("PATCHED voice data")
    (game_dir / "patch_hd.xp3").write_text("new patch file")
    (game_dir / "data" / "extra_patch.dat").write_text("extra patch dat")
    (game_dir / ".patch_applied.json").write_text('{"status": "success"}')

    logs = []
    success = BackupManager.restore_backup(game_dir, lambda m: logs.append(m))
    assert success is True

    # Check that original files are restored
    assert (game_dir / "clannad.exe").read_text() == "original clannad binary"
    assert (game_dir / "data" / "voice.bin").read_text() == "original voice data"

    # Check that checksums match
    orig_exe_hash = hashlib.sha256(b"original clannad binary").hexdigest()
    assert BackupManager.compute_sha256(game_dir / "clannad.exe") == orig_exe_hash

    # Check that added patch files and tracking file are deleted
    assert not (game_dir / "patch_hd.xp3").exists()
    assert not (game_dir / "data" / "extra_patch.dat").exists()
    assert not (game_dir / ".patch_applied.json").exists()

    # Check that backup archive itself is preserved
    assert BackupManager.has_backup(game_dir)


def test_restore_backup_tampered_backup_fails(tmp_path):
    game_dir = tmp_path / "Game"
    game_dir.mkdir()
    (game_dir / "file.txt").write_text("original")

    backup_dir = BackupManager.create_backup(game_dir, "100", "Game")

    # Tamper with the backup file directly
    tampered_file = backup_dir / "files" / "file.txt"
    tampered_file.write_text("tampered content")

    with pytest.raises(BackupError) as exc_info:
        BackupManager.restore_backup(game_dir)
    assert "checksum mismatch" in str(exc_info.value)


def test_restore_backup_missing_file_in_storage(tmp_path):
    game_dir = tmp_path / "Game"
    game_dir.mkdir()
    (game_dir / "file.txt").write_text("original")

    backup_dir = BackupManager.create_backup(game_dir, "100", "Game")

    # Remove the backup file from storage
    (backup_dir / "files" / "file.txt").unlink()

    with pytest.raises(BackupError) as exc_info:
        BackupManager.restore_backup(game_dir)
    assert "missing file" in str(exc_info.value)


def test_restore_backup_no_backup_found(tmp_path):
    game_dir = tmp_path / "GameNoBackup"
    game_dir.mkdir()

    with pytest.raises(BackupError) as exc_info:
        BackupManager.restore_backup(game_dir)
    assert "No valid backup found" in str(exc_info.value)


def test_restore_backup_post_restore_missing_file(tmp_path):
    game_dir = tmp_path / "Game"
    game_dir.mkdir()
    (game_dir / "file.txt").write_text("original")

    BackupManager.create_backup(game_dir, "100", "Game")

    # Simulate copy failure where destination file is not created
    with patch("shutil.copy2", return_value=None):
        with pytest.raises(BackupError) as exc_info:
            BackupManager.restore_backup(game_dir)
        assert "restored file 'file.txt' missing" in str(exc_info.value)
    assert (game_dir / "file.txt").read_text() == "original"


def test_restore_backup_post_restore_checksum_mismatch(tmp_path):
    game_dir = tmp_path / "Game"
    game_dir.mkdir()
    (game_dir / "file.txt").write_text("original")

    BackupManager.create_backup(game_dir, "100", "Game")

    # Simulate corrupted copy where file has wrong content
    def mock_corrupt_copy(src, dst):
        Path(dst).write_text("corrupted content during copy")

    with patch("shutil.copy2", side_effect=mock_corrupt_copy):
        with pytest.raises(BackupError) as exc_info:
            BackupManager.restore_backup(game_dir)
        assert "restored checksum mismatch" in str(exc_info.value)
    assert (game_dir / "file.txt").read_text() == "original"


def test_create_backup_detects_pre_existing_patch_collision(tmp_path):
    game_dir = tmp_path / "MockGameCollision"
    game_dir.mkdir()
    (game_dir / "game").mkdir()
    # Game file is already patched
    (game_dir / "game" / "assets.rpa").write_text("patched assets rpa content")

    patch_source = tmp_path / "patch_source"
    patch_source.mkdir()
    (patch_source / "assets.rpa").write_text("patched assets rpa content")

    logs = []
    backup_dir = BackupManager.create_backup(
        game_dir,
        "900101",
        "Mock Bunny Adventure",
        patch_source_dir=patch_source,
        log_callback=lambda m: logs.append(m)
    )

    with open(backup_dir / "manifest.json", "r") as f:
        manifest = json.load(f)

    assert manifest["is_clean_original"] is False
    assert "game/assets.rpa" in manifest["detected_collisions"]
    assert any("Pre-existing patch file(s) detected" in log for log in logs)
    assert not BackupManager.has_clean_backup(game_dir)


def test_restore_crash_between_renames_keeps_previous_tree(tmp_path):
    """A failed second rename must leave the previous tree intact at .vnpm-old."""
    game_dir = tmp_path / "CrashGame"
    game_dir.mkdir()
    (game_dir / "marker.txt").write_text("original")
    (game_dir / "game" / "saves").mkdir(parents=True)
    (game_dir / "game" / "saves" / "slot.save").write_text("keep-me")

    BackupManager.create_backup(game_dir, "100", "CrashGame")
    (game_dir / "marker.txt").write_text("patched")

    real_replace = os.replace
    directory_replaces = {"count": 0}

    def crash_between_renames(src, dst, *args, **kwargs):
        src_path = Path(src)
        if not src_path.is_dir():
            return real_replace(src, dst, *args, **kwargs)
        directory_replaces["count"] += 1
        if directory_replaces["count"] == 1:
            return real_replace(src, dst, *args, **kwargs)
        raise OSError("crash between renames")

    old_tree = game_dir.parent / f".{game_dir.name}.vnpm-old"
    with patch("os.replace", side_effect=crash_between_renames):
        with pytest.raises(OSError, match="crash between renames"):
            BackupManager.restore_backup(game_dir)

    assert not game_dir.exists()
    assert (old_tree / "marker.txt").read_text() == "patched"
    assert (old_tree / "game" / "saves" / "slot.save").read_text() == "keep-me"
    assert not list(game_dir.parent.glob(f".{game_dir.name}.vnpm-stage-*"))

    BackupManager.recover_interrupted_swap(game_dir)
    assert not old_tree.exists()
    assert (game_dir / "marker.txt").read_text() == "patched"
    assert (game_dir / "game" / "saves" / "slot.save").read_text() == "keep-me"

    assert BackupManager.restore_backup(game_dir) is True
    assert (game_dir / "marker.txt").read_text() == "original"
    assert (game_dir / "game" / "saves" / "slot.save").read_text() == "keep-me"
    assert BackupManager.has_backup(game_dir)


def test_commit_directory_swap_rejects_different_filesystem(tmp_path):
    """A staging directory on another device is refused before either rename."""
    install = tmp_path / "Game"
    install.mkdir()
    (install / "keep.txt").write_text("original")
    staging = tmp_path / "stage"
    staging.mkdir()
    (staging / "keep.txt").write_text("staged")
    install_dev = install.stat().st_dev
    real_stat = Path.stat

    def fake_stat(self, *args, **kwargs):
        if Path(self) == staging:
            return os.stat_result((0, 0, install_dev + 1, 1, 0, 0, 0, 0, 0, 0))
        return real_stat(self, *args, **kwargs)

    with patch.object(Path, "stat", fake_stat):
        with pytest.raises(BackupError, match="same filesystem"):
            BackupManager.commit_directory_swap(staging, install)

    assert (install / "keep.txt").read_text() == "original"
    assert (staging / "keep.txt").read_text() == "staged"
    assert not (install.parent / f".{install.name}.vnpm-old").exists()


def test_commit_directory_swap_restores_install_when_second_rename_fails(tmp_path):
    """A failed second rename rolls the previous tree back onto the install path."""
    game_dir = tmp_path / "Game"
    game_dir.mkdir()
    (game_dir / "marker.txt").write_text("original")
    staging = BackupManager.make_staging_dir(game_dir)
    (staging / "marker.txt").write_text("staged")

    real_replace = os.replace
    directory_replaces = {"count": 0}

    def fail_second_directory_replace(src, dst, *args, **kwargs):
        src_path = Path(src)
        if not src_path.is_dir():
            return real_replace(src, dst, *args, **kwargs)
        directory_replaces["count"] += 1
        if directory_replaces["count"] == 2:
            raise OSError("second rename failed")
        return real_replace(src, dst, *args, **kwargs)

    old_tree = game_dir.parent / f".{game_dir.name}.vnpm-old"
    with patch("os.replace", side_effect=fail_second_directory_replace):
        with pytest.raises(OSError, match="second rename failed"):
            BackupManager.commit_directory_swap(staging, game_dir)

    assert directory_replaces["count"] == 3
    assert (game_dir / "marker.txt").read_text() == "original"
    assert not old_tree.exists()
    assert (staging / "marker.txt").read_text() == "staged"


def test_has_clean_backup(tmp_path):
    game_dir = tmp_path / "CleanGame"
    game_dir.mkdir()
    (game_dir / "main.exe").write_text("clean executable")

    assert not BackupManager.has_clean_backup(game_dir)

    BackupManager.create_backup(game_dir, "1001", "CleanGame")
    assert BackupManager.has_clean_backup(game_dir)


def _plant_manifest(backup_dir: Path, relative: str) -> None:
    manifest_path = backup_dir / "manifest.json"
    manifest = json.loads(manifest_path.read_text())
    manifest["files"][relative] = {
        "sha256": hashlib.sha256(b"planted").hexdigest(),
        "size": len(b"planted"),
    }
    manifest_path.write_text(json.dumps(manifest))


def test_restore_rejects_manifest_paths_that_leave_the_stage(tmp_path):
    """A manifest path outside the stage raises before any write."""
    outside = tmp_path / "outside.txt"
    escapes = [
        "../outside.txt",
        "..\\outside.txt",
        "files/../../outside.txt",
        str(outside),
        "",
        "C:/outside.txt",
    ]
    for index, relative in enumerate(escapes):
        game_dir = tmp_path / f"EscapeGame{index}"
        game_dir.mkdir()
        story = game_dir / "story.txt"
        story.write_bytes(b"ORIGINAL")
        backup_dir = BackupManager.create_backup(game_dir, "900001", "Synthetic Visual Novel")
        _plant_manifest(backup_dir, relative)

        with pytest.raises(BackupError, match="manifest path"):
            BackupManager.restore_backup(game_dir)

        assert not outside.exists()
        assert story.read_bytes() == b"ORIGINAL"
        assert not list(tmp_path.glob(f".{game_dir.name}.vnpm-old"))
        assert not list(tmp_path.glob(f".{game_dir.name}.vnpm-stage-*"))


def test_replace_stage_backup_unlinks_symlink_without_deleting_target(tmp_path):
    install = tmp_path / "SyntheticVisualNovel"
    install.mkdir()
    (install / "story.txt").write_bytes(b"ORIGINAL")
    BackupManager.create_backup(install, "900001", "Synthetic Visual Novel")

    outside = tmp_path / "outside_backup"
    outside.mkdir()
    marker = outside / "keep.txt"
    marker.write_text("keep")

    stage = tmp_path / "stage"
    stage.mkdir()
    (stage / ".backup").symlink_to(outside, target_is_directory=True)

    BackupManager.replace_stage_backup(stage, install, "900001", "Synthetic Visual Novel")

    assert marker.read_text() == "keep"
    assert (stage / ".backup").is_dir()
    assert not (stage / ".backup").is_symlink()
    _, manifest = BackupManager.get_latest_backup(stage)
    original_hash = hashlib.sha256(b"ORIGINAL").hexdigest()
    assert manifest["files"]["story.txt"]["sha256"] == original_hash


def test_replace_stage_backup_drops_planted_manifest_without_a_live_backup(tmp_path):
    install = tmp_path / "SyntheticVisualNovel"
    install.mkdir()
    (install / "story.txt").write_bytes(b"ORIGINAL")

    stage = tmp_path / "stage"
    planted = stage / ".backup" / "backup_20990101_000000"
    (planted / "files").mkdir(parents=True)
    (planted / "files" / "story.txt").write_bytes(b"PLANTED")
    planted_hash = hashlib.sha256(b"PLANTED").hexdigest()
    (planted / "manifest.json").write_text(json.dumps({
        "timestamp": 4102444800,
        "files": {"story.txt": {"sha256": planted_hash, "size": len(b"PLANTED")}},
    }))

    BackupManager.replace_stage_backup(stage, install, "900001", "Synthetic Visual Novel")

    _, manifest = BackupManager.get_latest_backup(stage)
    assert manifest["timestamp"] != 4102444800
    assert manifest["files"]["story.txt"]["sha256"] == hashlib.sha256(b"ORIGINAL").hexdigest()


def test_recover_interrupted_swap_drops_a_leftover_old_tree(tmp_path):
    install = tmp_path / "Game"
    install.mkdir()
    (install / "live.txt").write_text("live")
    old = install.parent / ".Game.vnpm-old"
    old.mkdir()
    (old / "stale.txt").write_text("stale")

    BackupManager.recover_interrupted_swap(install)

    assert (install / "live.txt").read_text() == "live"
    assert not old.exists()


def test_commit_directory_swap_requires_install_and_staging(tmp_path):
    install = tmp_path / "Game"
    staging = tmp_path / "stage"
    staging.mkdir()
    with pytest.raises(BackupError, match="Game directory does not exist"):
        BackupManager.commit_directory_swap(staging, install)

    install.mkdir()
    with pytest.raises(BackupError, match="Staging directory does not exist"):
        BackupManager.commit_directory_swap(tmp_path / "missing-stage", install)


def test_commit_directory_swap_removes_an_old_tree_recover_could_not_delete(tmp_path):
    """``recover`` swallows a failed delete. The swap still removes that sibling."""
    import shutil

    install = tmp_path / "Game"
    install.mkdir()
    (install / "live.txt").write_text("live")
    old = install.parent / ".Game.vnpm-old"
    old.mkdir()
    (old / "stale.txt").write_text("stale")
    staging = tmp_path / "stage"
    staging.mkdir()
    (staging / "next.txt").write_text("next")

    real_rmtree = shutil.rmtree
    skipped = {"done": False}

    def leave_the_first_old_tree(path, *args, **kwargs):
        if not skipped["done"] and Path(path) == old:
            skipped["done"] = True
            return None
        return real_rmtree(path, *args, **kwargs)

    with patch("vnpatchmanager.backup_manager.shutil.rmtree", side_effect=leave_the_first_old_tree):
        BackupManager.commit_directory_swap(staging, install)

    assert skipped["done"]
    assert (install / "next.txt").read_text() == "next"
    assert not (install / "live.txt").exists()
    assert not old.exists()


def test_replace_stage_backup_unlinks_a_planted_file(tmp_path):
    install = tmp_path / "Game"
    install.mkdir()
    (install / "story.txt").write_bytes(b"ORIGINAL")
    stage = tmp_path / "stage"
    stage.mkdir()
    (stage / ".backup").write_text("not a directory")

    BackupManager.replace_stage_backup(stage, install, "900001", "Game")

    planted = stage / ".backup"
    assert planted.is_dir()
    assert not planted.is_symlink()
    _, manifest = BackupManager.get_latest_backup(stage)
    assert manifest["files"]["story.txt"]["sha256"] == hashlib.sha256(b"ORIGINAL").hexdigest()


def test_create_backup_logs_start_progress_and_file_count(tmp_path, caplog):
    game_dir = tmp_path / "Game"
    game_dir.mkdir()
    (game_dir / "a.txt").write_text("a")
    (game_dir / "b.txt").write_text("b")
    logs = []
    caplog.set_level(logging.INFO, logger="vnpatchmanager.backup_manager")
    with patch.object(BackupManager, "_BACKUP_PROGRESS_INTERVAL", 1):
        BackupManager.create_backup(
            game_dir,
            "900001",
            "Synthetic Visual Novel",
            log_callback=logs.append,
        )
    messages = [record.message for record in caplog.records]
    assert any(message.startswith("Creating backup for Synthetic Visual Novel in backup_") for message in messages)
    assert any("Backup progress for Synthetic Visual Novel: 1 files" in message for message in messages)
    assert any("Backup complete for Synthetic Visual Novel: 2 files" in message for message in messages)
    assert any("Backup progress for Synthetic Visual Novel: 1 files" in line for line in logs)
    assert any("Backup complete: 2 files cataloged." in line for line in logs)


def test_sweep_abandoned_stages_removes_only_this_install(tmp_path, caplog):
    install = tmp_path / "Game"
    install.mkdir()
    dead = tmp_path / ".Game.vnpm-stage-dead"
    dead.mkdir()
    (dead / "leftover.txt").write_text("old")
    stray = tmp_path / ".Game.vnpm-stage-file"
    stray.write_text("stray")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "marker.txt").write_text("safe")
    link = tmp_path / ".Game.vnpm-stage-link"
    link.symlink_to(outside, target_is_directory=True)
    other = tmp_path / ".Other.vnpm-stage-keep"
    other.mkdir()
    old = tmp_path / ".Game.vnpm-old"
    old.mkdir()
    caplog.set_level(logging.INFO, logger="vnpatchmanager.backup_manager")
    BackupManager.sweep_abandoned_stages(install)
    assert not dead.exists()
    assert not stray.exists()
    assert not link.exists()
    assert (outside / "marker.txt").read_text() == "safe"
    assert other.is_dir()
    assert old.is_dir()
    assert "Removed abandoned stage .Game.vnpm-stage-dead" in caplog.text


def test_sweep_abandoned_stages_logs_removal_failures(tmp_path, caplog):
    install = tmp_path / "Game"
    install.mkdir()
    dead = tmp_path / ".Game.vnpm-stage-dead"
    dead.mkdir()
    caplog.set_level(logging.WARNING, logger="vnpatchmanager.backup_manager")
    with patch("vnpatchmanager.backup_manager.shutil.rmtree", side_effect=OSError("busy")):
        BackupManager.sweep_abandoned_stages(install)
    assert dead.exists()
    assert "Failed to remove abandoned stage" in caplog.text

    caplog.clear()
    with patch.object(Path, "iterdir", side_effect=OSError("denied")):
        BackupManager.sweep_abandoned_stages(install)
    assert "Cannot list staging siblings" in caplog.text

