#!/usr/bin/env bash
# Package the PyInstaller output (dist/KaTrain) into an AppImage.
#
# Usage: spec/build_appimage.sh <version> [appimagetool]
#   Run from the repository root after `pyinstaller spec/KaTrain.spec`.
#   appimagetool defaults to the one on PATH.
#
# The bundled KataGo (static, OpenCL) lives inside the read-only AppImage;
# KaTrain passes homeDataDir=~/.katrain, so tuning data and downloads go there.
# Users can still point the KataGo path setting (F8) at their own binary.
set -euo pipefail

VERSION="${1:?usage: $0 <version> [appimagetool]}"
APPIMAGETOOL="${2:-appimagetool}"
ARCH="${ARCH:-x86_64}"
DIST="dist/KaTrain"
APPDIR="dist/KaTrain.AppDir"
OUTPUT="dist/KaTrain-${VERSION}-${ARCH}.AppImage"

if [ ! -x "${DIST}/KaTrain" ]; then
    echo "error: ${DIST}/KaTrain not found; run pyinstaller spec/KaTrain.spec first" >&2
    exit 1
fi

rm -rf "${APPDIR}"
mkdir -p "${APPDIR}/usr/bin" "${APPDIR}/usr/share/applications" "${APPDIR}/usr/share/icons/hicolor/256x256/apps"
cp -a "${DIST}/." "${APPDIR}/usr/bin/"

# The KataGo binary must be executable inside the squashfs
KATAGO="$(find "${APPDIR}/usr/bin" -path '*katrain/KataGo/katago' -type f | head -n 1)"
if [ -z "${KATAGO}" ]; then
    echo "error: bundled KataGo not found in ${DIST}" >&2
    exit 1
fi
chmod +x "${KATAGO}"

cat > "${APPDIR}/AppRun" <<'EOF'
#!/bin/sh
HERE="$(dirname "$(readlink -f "$0")")"
exec "${HERE}/usr/bin/KaTrain" "$@"
EOF
chmod +x "${APPDIR}/AppRun"

cat > "${APPDIR}/usr/share/applications/katrain.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=KaTrain
Comment=Go/Baduk/Weiqi playing and teaching app with a variety of AIs
Exec=KaTrain %f
Icon=katrain
Terminal=false
Categories=Game;BoardGame;
Keywords=go;baduk;weiqi;katago;
X-AppImage-Version=${VERSION}
EOF
cp "${APPDIR}/usr/share/applications/katrain.desktop" "${APPDIR}/katrain.desktop"

cp katrain/img/icon.png "${APPDIR}/usr/share/icons/hicolor/256x256/apps/katrain.png"
cp katrain/img/icon.png "${APPDIR}/katrain.png"
ln -sf katrain.png "${APPDIR}/.DirIcon"

rm -f "${OUTPUT}"
# APPIMAGE_EXTRACT_AND_RUN lets an AppImage'd appimagetool run without FUSE, e.g. in CI
ARCH="${ARCH}" APPIMAGE_EXTRACT_AND_RUN=1 "${APPIMAGETOOL}" --no-appstream "${APPDIR}" "${OUTPUT}"
echo "Built ${OUTPUT}"
