#!/usr/bin/env bash
# Install LightPress into ~/.local/opt/LightPress and register a desktop launcher.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DEST="${HOME}/.local/opt/LightPress"
APPS_DIR="${HOME}/.local/share/applications"

mkdir -p "${DEST}" "${APPS_DIR}"
cp -a "${HERE}/." "${DEST}/"
chmod 755 "${DEST}/LightPress" "${DEST}/_internal/zfuse-core" "${DEST}/_internal/zfuse-pack" 2>/dev/null || chmod 755 "${DEST}/LightPress"

# Also place engines next to the executable if GUI find_exe looks there; PyInstaller places them in _internal/.
cat > "${APPS_DIR}/lightpress.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=LightPress
Name[zh_CN]=轻压 LightPress
Comment=Lossless archiver with ZPG / ZIP / 7z support
Exec=${DEST}/LightPress %F
Icon=${DEST}/_internal/assets/lp/logo-rounded.png
Terminal=false
Categories=Utility;Archiving;Compression;
MimeType=application/zip;application/x-7z-compressed;application/octet-stream;
EOF
chmod 644 "${APPS_DIR}/lightpress.desktop"
command -v update-desktop-database >/dev/null 2>&1 && update-desktop-database "${APPS_DIR}" || true
mkdir -p "${HOME}/.local/bin"
ln -sf "${DEST}/LightPress" "${HOME}/.local/bin/LightPress"
echo "LightPress installed to ${DEST}"
echo "You can launch it from your application menu (LightPress / 轻压) or run ${DEST}/LightPress"
