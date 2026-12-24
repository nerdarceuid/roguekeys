#!/usr/bin/env bash
set -euo pipefail

# Build a standalone RogueKeys AppImage (requires PyQt6, evdev, and appimagetool).
# When distributed as an AppImage, RogueKeys reads user config from:
#   ~/.config/roguekeys/config.py

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BUILD_DIR="${ROOT_DIR}/build/appdir"
OUT_APPIMAGE="${ROOT_DIR}/dist/RogueKeys-x86_64.AppImage"

rm -rf "${BUILD_DIR}"
mkdir -p "${BUILD_DIR}/usr/bin" "${BUILD_DIR}/usr/lib/roguekeys/src" "${ROOT_DIR}/dist"

cp -r "${ROOT_DIR}/src/macro_daemon" "${BUILD_DIR}/usr/lib/roguekeys/src/"
cp "${ROOT_DIR}/config.py" "${BUILD_DIR}/usr/lib/roguekeys/config.py"
cp "${ROOT_DIR}/packaging/roguekeys.desktop" "${BUILD_DIR}/roguekeys.desktop"

cat > "${BUILD_DIR}/AppRun" <<'EOF'
#!/usr/bin/env bash
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
export PYTHONPATH="${HERE}/usr/lib/roguekeys/src:${PYTHONPATH:-}"
exec python3 -m macro_daemon.main --gui "$@"
EOF
chmod +x "${BUILD_DIR}/AppRun"

if ! command -v appimagetool >/dev/null 2>&1; then
    echo "AppDir staged at: ${BUILD_DIR}"
    echo "Install appimagetool and run: ARCH=x86_64 appimagetool ${BUILD_DIR} ${OUT_APPIMAGE}"
    exit 0
fi

ARCH=x86_64 appimagetool "${BUILD_DIR}" "${OUT_APPIMAGE}"
echo "Built AppImage: ${OUT_APPIMAGE}"
