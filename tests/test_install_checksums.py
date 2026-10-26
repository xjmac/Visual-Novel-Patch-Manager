import os
import subprocess
import tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
INSTALL = (ROOT / "install.sh").read_text(encoding="utf-8")
START = (ROOT / "start.sh").read_text(encoding="utf-8")

PY_URL = (
    "https://github.com/astral-sh/python-build-standalone/releases/download/"
    "20240415/cpython-3.11.9+20240415-x86_64-unknown-linux-gnu-install_only.tar.gz"
)
PY_SHA256 = "78b1c16a9fd032997ba92a60f46a64f795cd18ff335659dfdf6096df277b24d5"


def _between(text: str, start: str, end: str) -> str:
    begin = text.index(start) + len(start)
    finish = text.index(end, begin)
    return text[begin:finish]


def test_cpython_download_is_checked_before_extract():
    assert PY_URL in INSTALL
    assert PY_URL in START
    assert PY_SHA256 in INSTALL
    assert PY_SHA256 in START
    assert 'PY_URL="${PY_URL}"' in INSTALL
    assert 'PY_SHA256="${PY_SHA256}"' in INSTALL

    installer_tar = INSTALL.index('tar -xzf "${PY_TAR}" -C "${INSTALL_DIR}"')
    assert "sha256sum -c" in INSTALL[INSTALL.index(PY_SHA256):installer_tar]

    launcher_tar = INSTALL.index('tar -xzf "${PY_TAR}" -C "${SCRIPT_DIR}"')
    assert "sha256sum -c" in INSTALL[installer_tar:launcher_tar]

    start_tar = START.index('tar -xzf "$PY_TAR"')
    assert "sha256sum -c" in START[START.index(PY_SHA256):start_tar]


def test_github_source_is_saved_and_checked_before_extract():
    assert 'curl -sSL "${TARBALL_URL}" | tar' not in INSTALL
    assert "archive/${sha}.tar.gz" in INSTALL
    assert 'pax_headers.get("comment"' in INSTALL
    source = _between(INSTALL, "# --- fetch_source_tree ---", "# --- end fetch_source_tree ---")
    check = source.index("VERIFY_SOURCE")
    extract = source.index('tar -xzf "${tar_file}"')
    assert check < extract


def test_launcher_rotates_a_log_past_one_mebibyte(tmp_path):
    log = tmp_path / "vnpm.log"
    script = tmp_path / "run.sh"
    script.write_text(
        _between(INSTALL, "# --- rotate_vnpm_log ---", "# --- end rotate_vnpm_log ---")
        + f'\nrotate_vnpm_log "{log}"\n',
        encoding="utf-8",
    )

    log.write_bytes(b"x" * 1048576)
    kept = subprocess.run(["bash", str(script)], capture_output=True, text=True)
    assert kept.returncode == 0
    assert log.read_bytes() == b"x" * 1048576
    assert not (tmp_path / "vnpm.log.1").exists()

    log.write_bytes(b"y" * (1048576 + 1))
    rotated = subprocess.run(["bash", str(script)], capture_output=True, text=True)
    assert rotated.returncode == 0
    assert not log.exists()
    assert (tmp_path / "vnpm.log.1").read_bytes() == b"y" * (1048576 + 1)


def test_fetch_checked_rejects_a_bad_digest(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    curl = bin_dir / "curl"
    curl.write_text(
        "#!/bin/sh\n"
        "dest=\n"
        "while [ $# -gt 0 ]; do\n"
        "  if [ \"$1\" = \"-o\" ]; then dest=\"$2\"; shift 2; continue; fi\n"
        "  shift\n"
        "done\n"
        "printf 'bytes' > \"$dest\"\n",
        encoding="utf-8",
    )
    checksum = bin_dir / "sha256sum"
    checksum.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    curl.chmod(0o755)
    checksum.chmod(0o755)
    dest = tmp_path / "runtime.tar.gz"
    script = tmp_path / "run.sh"
    script.write_text(
        _between(INSTALL, "# --- fetch_checked ---", "# --- end fetch_checked ---")
        + f'\nfetch_checked "https://example.invalid/runtime.tar.gz" "{dest}" "deadbeef"\n',
        encoding="utf-8",
    )
    env = os.environ.copy()
    env["PATH"] = f"{bin_dir}:{env.get('PATH', '')}"
    result = subprocess.run(["bash", str(script)], env=env, capture_output=True, text=True)
    assert result.returncode != 0
    assert not dest.exists()


def test_fetch_checked_keeps_a_good_download(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    curl = bin_dir / "curl"
    curl.write_text(
        "#!/bin/sh\n"
        "dest=\n"
        "while [ $# -gt 0 ]; do\n"
        "  if [ \"$1\" = \"-o\" ]; then dest=\"$2\"; shift 2; continue; fi\n"
        "  shift\n"
        "done\n"
        "printf 'bytes' > \"$dest\"\n",
        encoding="utf-8",
    )
    checksum = bin_dir / "sha256sum"
    checksum.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    curl.chmod(0o755)
    checksum.chmod(0o755)
    dest = tmp_path / "runtime.tar.gz"
    script = tmp_path / "run.sh"
    script.write_text(
        _between(INSTALL, "# --- fetch_checked ---", "# --- end fetch_checked ---")
        + f'\nfetch_checked "https://example.invalid/runtime.tar.gz" "{dest}" "{PY_SHA256}"\n',
        encoding="utf-8",
    )
    env = os.environ.copy()
    env["PATH"] = f"{bin_dir}:{env.get('PATH', '')}"
    result = subprocess.run(["bash", str(script)], env=env, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert dest.read_bytes() == b"bytes"


def test_verify_source_archive_accepts_matching_commit(tmp_path):
    sha = "a" * 40
    prefix = f"Visual-Novel-Patch-Manager-{sha}"
    archive_path = tmp_path / "source.tar.gz"
    with tarfile.open(
        archive_path, "w:gz", format=tarfile.PAX_FORMAT, pax_headers={"comment": sha}
    ) as archive:
        info = tarfile.TarInfo(name=prefix)
        info.type = tarfile.DIRTYPE
        archive.addfile(info)
        child = tarfile.TarInfo(name=f"{prefix}/vnpatchmanager.py")
        payload = b"print('ok')\n"
        child.size = len(payload)
        import io
        archive.addfile(child, io.BytesIO(payload))
    script = _between(INSTALL, "<< 'VERIFY_SOURCE'\n", "\nVERIFY_SOURCE")
    result = subprocess.run(
        ["python3", "-", str(archive_path), sha],
        input=script,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr


def test_verify_source_archive_rejects_a_different_commit(tmp_path):
    sha = "b" * 40
    other = "c" * 40
    prefix = f"Visual-Novel-Patch-Manager-{other}"
    archive_path = tmp_path / "source.tar.gz"
    with tarfile.open(
        archive_path, "w:gz", format=tarfile.PAX_FORMAT, pax_headers={"comment": other}
    ) as archive:
        info = tarfile.TarInfo(name=prefix)
        info.type = tarfile.DIRTYPE
        archive.addfile(info)
    script = _between(INSTALL, "<< 'VERIFY_SOURCE'\n", "\nVERIFY_SOURCE")
    result = subprocess.run(
        ["python3", "-", str(archive_path), sha],
        input=script,
        capture_output=True,
        text=True,
    )
    assert result.returncode != 0, result.stdout + result.stderr
