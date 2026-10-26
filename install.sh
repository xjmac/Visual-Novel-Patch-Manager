#!/usr/bin/env bash
set -e

# ==============================================================================
#  🎮 Visual Novel Patch Manager (VNPM) - Steam Deck & Linux Installer
# ==============================================================================
#  Installs completely into user-space (~/.local/share/vnpm)
#  100% persistent across SteamOS system updates (No sudo or read-only bypass required)
# ==============================================================================

INSTALL_DIR="${HOME}/.local/share/vnpm"
BIN_DIR="${HOME}/.local/bin"
APPS_DIR="${HOME}/.local/share/applications"
DESKTOP_DIR="${HOME}/Desktop"

# 7-Zip 26.04 standalone console build. `l -ba -slt` lists members and
# `x -y -oDIR` extracts. The archive's 7zz is installed under the name 7z.
SEVEN_ZIP_VERSION="26.04"
SEVEN_ZIP_URL="https://github.com/ip7z/7zip/releases/download/${SEVEN_ZIP_VERSION}/7z2604-linux-x64.tar.xz"
SEVEN_ZIP_SHA256="fc0327ba27e89bd086cf426dff17d77de582953cdbbc10a6576540a06853ffcd"

# python-build-standalone release 20240415, install_only, from that release's SHA256SUMS.
PY_URL="https://github.com/astral-sh/python-build-standalone/releases/download/20240415/cpython-3.11.9+20240415-x86_64-unknown-linux-gnu-install_only.tar.gz"
PY_SHA256="78b1c16a9fd032997ba92a60f46a64f795cd18ff335659dfdf6096df277b24d5"

# --- fetch_checked ---
fetch_checked() {
    local url="$1"
    local dest="$2"
    local sha256="$3"
    if ! curl -fL -o "${dest}" "${url}"; then
        rm -f "${dest}"
        echo "❌ Error: Failed to download ${url}."
        return 1
    fi
    if ! echo "${sha256}  ${dest}" | sha256sum -c -; then
        rm -f "${dest}"
        echo "❌ Error: Download failed the checksum check."
        return 1
    fi
}
# --- end fetch_checked ---

# --- fetch_source_tree ---
fetch_source_tree() {
    local dest_dir="$1"
    local api="https://api.github.com/repos/xjmac/Visual-Novel-Patch-Manager/commits/main"
    local sha tar_file
    if ! sha=$(curl -fsSL \
        -H "Accept: application/vnd.github+json" \
        -H "User-Agent: vnpm-install" \
        "${api}" | "${BASE_PY}" -c 'import json,sys; print(json.load(sys.stdin)["sha"])'); then
        echo "❌ Error: Could not resolve the VNPM source commit."
        return 1
    fi
    if ! [[ "${sha}" =~ ^[0-9a-f]{40}$ ]]; then
        echo "❌ Error: Could not resolve the VNPM source commit."
        return 1
    fi
    tar_file="${dest_dir}/vnpm-source.tar.gz"
    if ! curl -fL -o "${tar_file}" "https://github.com/xjmac/Visual-Novel-Patch-Manager/archive/${sha}.tar.gz"; then
        rm -f "${tar_file}"
        echo "❌ Error: Failed to download VNPM source."
        return 1
    fi
    # --- verify_source_archive ---
    if ! "${BASE_PY}" - "${tar_file}" "${sha}" << 'VERIFY_SOURCE'
import sys
import tarfile
path, sha = sys.argv[1], sys.argv[2]
prefix = "Visual-Novel-Patch-Manager-" + sha
with tarfile.open(path, "r:gz") as archive:
    next(iter(archive))
    comment = archive.pax_headers.get("comment", "")
    names = archive.getnames()
if comment != sha:
    raise SystemExit(1)
if not names or not all(name == prefix or name.startswith(prefix + "/") for name in names):
    raise SystemExit(1)
VERIFY_SOURCE
    then
        rm -f "${tar_file}"
        echo "❌ Error: VNPM source archive failed the commit check."
        return 1
    fi
    # --- end verify_source_archive ---
    tar -xzf "${tar_file}" -C "${dest_dir}"
    rm -f "${tar_file}"
}
# --- end fetch_source_tree ---

copy_innoextract() {
    local src="$1"
    if [ ! -f "${src}/innoextract" ] || [ ! -f "${src}/LICENSE" ] || [ ! -f "${src}/version" ]; then
        echo "❌ Error: innoextract is not included in this VNPM source (${src})."
        return 1
    fi
    cp "${src}/innoextract" "${INSTALL_DIR}/bin/innoextract"
    cp "${src}/LICENSE" "${INSTALL_DIR}/bin/innoextract.LICENSE"
    cp "${src}/version" "${INSTALL_DIR}/bin/innoextract.version"
    if [ -d "${src}/license" ]; then
        mkdir -p "${INSTALL_DIR}/bin/innoextract-licenses"
        cp -a "${src}/license/." "${INSTALL_DIR}/bin/innoextract-licenses/"
    fi
    chmod 755 "${INSTALL_DIR}/bin/innoextract"
}

install_7zip() {
    local tmp sha_file
    tmp=$(mktemp -d)
    sha_file="${tmp}/7z.tar.xz"
    if ! curl -fL -o "${sha_file}" "${SEVEN_ZIP_URL}"; then
        echo "❌ Error: Failed to download 7-Zip ${SEVEN_ZIP_VERSION}."
        rm -rf "${tmp}"
        return 1
    fi
    if ! echo "${SEVEN_ZIP_SHA256}  ${sha_file}" | sha256sum -c -; then
        echo "❌ Error: 7-Zip download failed the checksum check."
        rm -rf "${tmp}"
        return 1
    fi
    tar -xJf "${sha_file}" -C "${tmp}"
    if [ ! -f "${tmp}/7zz" ] || [ ! -f "${tmp}/License.txt" ]; then
        echo "❌ Error: 7-Zip archive did not contain 7zz and License.txt."
        rm -rf "${tmp}"
        return 1
    fi
    cp "${tmp}/7zz" "${INSTALL_DIR}/bin/7z"
    cp "${tmp}/License.txt" "${INSTALL_DIR}/bin/7z.LICENSE"
    printf '%s\n' "${SEVEN_ZIP_VERSION}" > "${INSTALL_DIR}/bin/7z.version"
    chmod 755 "${INSTALL_DIR}/bin/7z"
    rm -rf "${tmp}"
}

echo ""
echo "========================================================"
echo "  🎮 Visual Novel Patch Manager (VNPM) Installer"
echo "========================================================"
echo "  Target: ${INSTALL_DIR}"
echo ""

# 1. Check Python and Tkinter availability
BASE_PY=""
if command -v python3 >/dev/null 2>&1 && python3 -c "import tkinter" &>/dev/null; then
    BASE_PY="python3"
    PYTHON_VERSION=$(python3 -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')")
    echo "✓ Found System Python ${PYTHON_VERSION} with Tkinter"
elif [ -x "${INSTALL_DIR}/python/bin/python3" ] && "${INSTALL_DIR}/python/bin/python3" -c "import tkinter" &>/dev/null; then
    BASE_PY="${INSTALL_DIR}/python/bin/python3"
    echo "✓ Found existing standalone Python runtime"
else
    echo "ℹ️  System Python lacks Tkinter (standard on SteamOS). Downloading user-space Python runtime..."
    mkdir -p "${INSTALL_DIR}"
    PY_TAR="${INSTALL_DIR}/python_runtime.tar.gz"
    if ! fetch_checked "${PY_URL}" "${PY_TAR}" "${PY_SHA256}"; then
        echo "❌ Error: Failed to download standalone Python runtime. Please check your internet connection."
        exit 1
    fi
    tar -xzf "${PY_TAR}" -C "${INSTALL_DIR}"
    rm -f "${PY_TAR}"
    BASE_PY="${INSTALL_DIR}/python/bin/python3"
    echo "✓ Provisioned standalone Python runtime"
fi

# 2. Create Directory Structure
mkdir -p "${INSTALL_DIR}/bin" "${BIN_DIR}" "${APPS_DIR}"

# 3. Create / Update Virtual Environment
echo "📦 Setting up isolated Python virtual environment..."
"${BASE_PY}" -m venv "${INSTALL_DIR}/venv"
"${INSTALL_DIR}/venv/bin/pip" install --upgrade pip --quiet
"${INSTALL_DIR}/venv/bin/pip" install customtkinter vdf smbprotocol pillow requests --quiet

# 4. Populate App Files
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" 2>/dev/null && pwd)"
if [ -d "${SCRIPT_DIR}/vnpatchmanager" ] && [ -d "${SCRIPT_DIR}/assets" ]; then
    echo "📂 Installing from local source..."
    cp -r "${SCRIPT_DIR}/vnpatchmanager" "${INSTALL_DIR}/"
    cp -r "${SCRIPT_DIR}/assets" "${INSTALL_DIR}/"
    [ -f "${SCRIPT_DIR}/vnpatchmanager.py" ] && cp "${SCRIPT_DIR}/vnpatchmanager.py" "${INSTALL_DIR}/"
    [ -f "${SCRIPT_DIR}/vndb_steam_database.json" ] && cp "${SCRIPT_DIR}/vndb_steam_database.json" "${INSTALL_DIR}/"
    mkdir -p "${INSTALL_DIR}/scripts"
    if [ -d "${SCRIPT_DIR}/scripts" ]; then
        cp -r "${SCRIPT_DIR}/scripts/"* "${INSTALL_DIR}/scripts/"
    fi
    if ! copy_innoextract "${SCRIPT_DIR}/tools/innoextract"; then
        exit 1
    fi
else
    echo "🌐 Downloading latest VNPM release from GitHub..."
    TMP_DIR=$(mktemp -d)
    if ! fetch_source_tree "${TMP_DIR}"; then
        rm -rf "${TMP_DIR}"
        exit 1
    fi
    SRC_EXTRACT=$(find "${TMP_DIR}" -maxdepth 1 -type d -name "Visual-Novel-Patch-Manager*" | head -n 1)
    if [ -z "${SRC_EXTRACT}" ]; then
        echo "❌ Error: Failed to download and extract VNPM archive."
        rm -rf "${TMP_DIR}"
        exit 1
    fi
    cp -r "${SRC_EXTRACT}/vnpatchmanager" "${INSTALL_DIR}/"
    cp -r "${SRC_EXTRACT}/assets" "${INSTALL_DIR}/"
    [ -f "${SRC_EXTRACT}/vnpatchmanager.py" ] && cp "${SRC_EXTRACT}/vnpatchmanager.py" "${INSTALL_DIR}/"
    [ -f "${SRC_EXTRACT}/vndb_steam_database.json" ] && cp "${SRC_EXTRACT}/vndb_steam_database.json" "${INSTALL_DIR}/"
    mkdir -p "${INSTALL_DIR}/scripts"
    if [ -d "${SRC_EXTRACT}/scripts" ]; then
        cp -r "${SRC_EXTRACT}/scripts/"* "${INSTALL_DIR}/scripts/"
    fi
    if ! copy_innoextract "${SRC_EXTRACT}/tools/innoextract"; then
        rm -rf "${TMP_DIR}"
        exit 1
    fi
    rm -rf "${TMP_DIR}"
fi

# 5. Create Executable Launch Wrapper
LAUNCHER="${INSTALL_DIR}/bin/vnpm"
cat > "${LAUNCHER}" << EOF
#!/usr/bin/env bash
PY_URL="${PY_URL}"
PY_SHA256="${PY_SHA256}"
EOF
cat >> "${LAUNCHER}" << 'EOF'
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
export PYTHONPATH="${SCRIPT_DIR}:${PYTHONPATH}"
cd "${SCRIPT_DIR}"

# Locate Python in virtual environment and actively verify import health
VENV_PYTHON="${SCRIPT_DIR}/venv/bin/python3"
if [ ! -x "${VENV_PYTHON}" ] && [ -x "${SCRIPT_DIR}/.venv/bin/python3" ]; then
    VENV_PYTHON="${SCRIPT_DIR}/.venv/bin/python3"
fi

if [ ! -x "${VENV_PYTHON}" ] || ! "${VENV_PYTHON}" -c "import customtkinter, vdf, smbprotocol, PIL, requests" &>/dev/null; then
    echo "Environment check failed or dependencies missing. Repairing virtual environment..."
    BASE_PY="python3"
    if [ -x "${SCRIPT_DIR}/python/bin/python3" ]; then
        BASE_PY="${SCRIPT_DIR}/python/bin/python3"
    elif ! python3 -c "import tkinter" &>/dev/null; then
        PY_TAR="${SCRIPT_DIR}/python_runtime.tar.gz"
        if curl -fL -o "${PY_TAR}" "${PY_URL}" 2>/dev/null \
            && echo "${PY_SHA256}  ${PY_TAR}" | sha256sum -c -; then
            tar -xzf "${PY_TAR}" -C "${SCRIPT_DIR}" 2>/dev/null
            rm -f "${PY_TAR}"
            [ -x "${SCRIPT_DIR}/python/bin/python3" ] && BASE_PY="${SCRIPT_DIR}/python/bin/python3"
        else
            rm -f "${PY_TAR}"
        fi
    fi

    rm -rf "${SCRIPT_DIR}/venv"
    "${BASE_PY}" -m venv "${SCRIPT_DIR}/venv"
    "${SCRIPT_DIR}/venv/bin/pip" install --upgrade pip --quiet
    "${SCRIPT_DIR}/venv/bin/pip" install customtkinter vdf smbprotocol pillow requests --quiet
    VENV_PYTHON="${SCRIPT_DIR}/venv/bin/python3"
fi

# --- rotate_vnpm_log ---
# A desktop launch has no terminal. Keep one previous log once it passes 1 MiB.
rotate_vnpm_log() {
    local log="$1"
    if [ -f "${log}" ]; then
        local size
        size="$(stat -c%s "${log}")"
        if [ "${size}" -gt 1048576 ]; then
            mv -f "${log}" "${log}.1"
        fi
    fi
}
# --- end rotate_vnpm_log ---
if [ -t 1 ]; then
    exec "${VENV_PYTHON}" -m vnpatchmanager "$@"
else
    rotate_vnpm_log "${SCRIPT_DIR}/vnpm.log"
    exec "${VENV_PYTHON}" -m vnpatchmanager "$@" >> "${SCRIPT_DIR}/vnpm.log" 2>&1
fi
EOF
chmod +x "${LAUNCHER}"

# Symlink into ~/.local/bin/vnpm for CLI access
ln -sf "${LAUNCHER}" "${BIN_DIR}/vnpm"

# 6. Create Desktop Shortcuts (.desktop)
ICON_PATH="${INSTALL_DIR}/assets/app_icon.png"
DESKTOP_FILE="${APPS_DIR}/vnpm.desktop"

cat << EOF > "${DESKTOP_FILE}"
[Desktop Entry]
Name=VN Patch Manager
GenericName=Visual Novel Patch Manager
Comment=Automated Visual Novel patch manager for Linux and Steam Deck
Exec=${LAUNCHER}
Icon=${ICON_PATH}
Terminal=false
Type=Application
Categories=Game;Utility;
Keywords=visual;novel;patch;steam;vndb;
StartupWMClass=VN Patch Manager
EOF
chmod +x "${DESKTOP_FILE}"

if [ -d "${DESKTOP_DIR}" ]; then
    cp "${DESKTOP_FILE}" "${DESKTOP_DIR}/vnpm.desktop"
    chmod +x "${DESKTOP_DIR}/vnpm.desktop"
fi

# 7. Add to Steam Game Mode with Custom Artwork
echo "🎮 Registering VN Patch Manager into Steam Game Mode..."
if [ -f "${INSTALL_DIR}/scripts/add_to_steam.py" ]; then
    PYTHONPATH="${INSTALL_DIR}${PYTHONPATH:+:$PYTHONPATH}" \
        "${INSTALL_DIR}/venv/bin/python3" "${INSTALL_DIR}/scripts/add_to_steam.py" "${LAUNCHER}" "${INSTALL_DIR}/assets" || true
fi

# 8. Archive tools. 7z is downloaded; innoextract was copied from the source tree.
echo "📦 Installing 7-Zip ${SEVEN_ZIP_VERSION}..."
if ! install_7zip; then
    exit 1
fi
echo "✓ Archive tools installed in ${INSTALL_DIR}/bin"

# 9. Success Banner
echo ""
echo "========================================================"
echo "  ✨ Installation Complete!"
echo "========================================================"
echo "  • Launch in Steam Game Mode under 'Non-Steam' games"
echo "  • Launch from Desktop icon or Application Menu"
echo "  • Command line: ~/.local/bin/vnpm"
echo "========================================================"
echo ""
