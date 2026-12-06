#!/usr/bin/env bash
# Build a .deb for Debian/Ubuntu/Mint from the PyInstaller output.
#   python build.py && packaging/build-deb.sh        ->  dist/tekserve-local_<version>_amd64.deb
set -euo pipefail

cd "$(dirname "$0")/.."
[ -d dist/TekServeLocal ] || { echo "dist/TekServeLocal not found - run: python build.py" >&2; exit 1; }

VERSION=$(sed -n 's/^__version__ = "\(.*\)"/\1/p' tekserve_local/__init__.py)
ARCH=$(dpkg --print-architecture)
STAGE=$(mktemp -d)
trap 'rm -rf "$STAGE"' EXIT
PKG="$STAGE/tekserve-local_${VERSION}_${ARCH}"

mkdir -p "$PKG/DEBIAN" "$PKG/opt" "$PKG/usr/bin" "$PKG/usr/share/applications" \
         "$PKG/usr/share/icons/hicolor/256x256/apps"
cp -r dist/TekServeLocal "$PKG/opt/tekserve-local"
ln -s /opt/tekserve-local/TekServeLocal "$PKG/usr/bin/tekserve-local"
install -m 644 tekserve_local/assets/icon.png "$PKG/usr/share/icons/hicolor/256x256/apps/tekserve-local.png"

cat > "$PKG/DEBIAN/control" <<CONTROL
Package: tekserve-local
Version: ${VERSION}
Architecture: ${ARCH}
Maintainer: TekSquad
Description: Share a folder on your local network with two-way file transfer
CONTROL

cat > "$PKG/usr/share/applications/tekserve-local.desktop" <<DESKTOP
[Desktop Entry]
Name=TekServe Local
Comment=Share a folder on your local network
Exec=/opt/tekserve-local/TekServeLocal
Icon=tekserve-local
Type=Application
Categories=Network;FileTransfer;
Terminal=false
StartupWMClass=TekServeLocal
DESKTOP

dpkg-deb --build --root-owner-group "$PKG" "dist/tekserve-local_${VERSION}_${ARCH}.deb" >/dev/null
echo "Created dist/tekserve-local_${VERSION}_${ARCH}.deb"
