#!/usr/bin/env bash
# Package the PyInstaller output (dist/KaTrain) into an AppImage.
#
# Usage: spec/build_appimage.sh <version> [appimagetool]
#   Run from the repository root after `pyinstaller spec/KaTrain.spec`.
#   appimagetool defaults to the one on PATH.
#
# Unpack the bundled KataGo AppImage so the engine can start without a second FUSE mount.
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

KATAGO_SOURCE="$PWD/katrain/KataGo/katago"
KATAGO_DIR="${APPDIR}/usr/bin/_internal/katrain/KataGo"
test -f "${KATAGO_DIR}/analysis_config.cfg"

# Type 2 AppImages have the bytes AI\x02 at offset 8 in their ELF header.
if [ "$(od -An -tx1 -j8 -N3 "${KATAGO_SOURCE}" | tr -d '[:space:]')" = 414902 ]; then
    KATAGO_TMP="$(mktemp -d)"
    trap 'rm -rf "${KATAGO_TMP}"' EXIT
    (cd "${KATAGO_TMP}" && "${KATAGO_SOURCE}" --appimage-extract > /dev/null)
    test -x "${KATAGO_TMP}/squashfs-root/AppRun"
    mv "${KATAGO_TMP}/squashfs-root" "${KATAGO_DIR}/katago-appdir"

    cat > "${KATAGO_DIR}/katago" <<'EOF'
#!/bin/sh
HERE="$(dirname "$(readlink -f "$0")")"
# Use the original host library search path before KataGo adds its own libraries.
if [ -n "${LD_LIBRARY_PATH_ORIG:-}" ]; then
    export LD_LIBRARY_PATH="${LD_LIBRARY_PATH_ORIG}"
else
    unset LD_LIBRARY_PATH
fi
exec "${HERE}/katago-appdir/AppRun" "$@"
EOF
    chmod 755 "${KATAGO_DIR}/katago"
else
    install -m 755 "${KATAGO_SOURCE}" "${KATAGO_DIR}/katago"
fi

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
