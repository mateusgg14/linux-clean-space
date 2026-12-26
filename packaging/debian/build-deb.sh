#!/usr/bin/env bash
# Build a Debian package without dpkg-deb (works on Arch and Debian hosts).
#
# The generated package is architecture-independent because the application is
# pure Python. It depends on the distribution pywebview package and on the
# GTK/WebKitGTK bindings supplied by Python 3.
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
VERSION="$(sed -n 's/^VERSAO = "\(.*\)"/\1/p' "$REPO/src/armazenamento.py" | head -n1)"
VERSION="${VERSION:-1.0.0}"
MAINTAINER="${MAINTAINER:-Mateus Bastos Santos <187395472+mateusgg14@users.noreply.github.com>}"
BUILD="$REPO/build/debian"
ROOT="$BUILD/root"
DOC="$ROOT/usr/share/doc/linux-clean-space"
OUT="$REPO/dist/linux-clean-space_${VERSION}_all.deb"

rm -rf "$BUILD"
mkdir -p "$ROOT/DEBIAN" "$DOC"
mkdir -p "$ROOT/usr/bin" \
         "$ROOT/usr/share/linux-clean-space" \
         "$ROOT/usr/share/applications" \
         "$ROOT/usr/share/metainfo" \
         "$ROOT/usr/share/icons/hicolor/scalable/apps" \
         "$ROOT/usr/share/icons/hicolor/256x256/apps"

# Application files
install -Dm755 "$REPO/src/main.py" "$ROOT/usr/share/linux-clean-space/main.py"
install -Dm755 "$REPO/src/armazenamento.py" "$ROOT/usr/share/linux-clean-space/armazenamento.py"
install -Dm644 "$REPO/src/celular.py" "$ROOT/usr/share/linux-clean-space/celular.py"
install -Dm755 "$REPO/src/helper.py" "$ROOT/usr/lib/linux-clean-space/helper"
cat > "$ROOT/usr/lib/linux-clean-space/helper-hd" <<'EOF'
#!/bin/sh
exec /usr/bin/python3 /usr/lib/linux-clean-space/helper hd "$@"
EOF
chmod 755 "$ROOT/usr/lib/linux-clean-space/helper-hd"
cat > "$ROOT/usr/lib/linux-clean-space/helper-iso" <<'EOF'
#!/bin/sh
exec /usr/bin/python3 /usr/lib/linux-clean-space/helper iso "$@"
EOF
chmod 755 "$ROOT/usr/lib/linux-clean-space/helper-iso"
install -Dm644 "$REPO/packaging/common/io.github.mateusgg14.linux-clean-space.policy" \
    "$ROOT/usr/share/polkit-1/actions/io.github.mateusgg14.linux-clean-space.policy"
install -Dm644 "$REPO/packaging/common/linux-clean-space.desktop" \
    "$ROOT/usr/share/applications/linux-clean-space.desktop"
install -Dm644 "$REPO/packaging/common/io.github.mateusgg14.linux-clean-space.metainfo.xml" \
    "$ROOT/usr/share/metainfo/io.github.mateusgg14.linux-clean-space.metainfo.xml"
install -Dm644 "$REPO/assets/icons/linux-clean-space.svg" \
    "$ROOT/usr/share/icons/hicolor/scalable/apps/linux-clean-space.svg"
install -Dm644 "$REPO/assets/icons/linux-clean-space-256.png" \
    "$ROOT/usr/share/icons/hicolor/256x256/apps/linux-clean-space.png"

cat > "$ROOT/usr/bin/linux-clean-space" <<'EOF'
#!/bin/sh
exec /usr/bin/python3 /usr/share/linux-clean-space/main.py "$@"
EOF
chmod 755 "$ROOT/usr/bin/linux-clean-space"

install -Dm644 "$REPO/README.md" "$DOC/README.md"
install -Dm644 "$REPO/CHANGELOG.md" "$DOC/CHANGELOG.md"
install -Dm644 "$REPO/LICENSE" "$DOC/LICENSE"
install -Dm644 "$REPO/docs/usage/manual.md" "$DOC/manual.md"
install -Dm644 "$REPO/packaging/THIRD_PARTY_NOTICES.md" "$DOC/THIRD_PARTY_NOTICES.md"

# Debian changelog and copyright
gzip -9 -n -c "$REPO/packaging/debian/changelog" > "$DOC/changelog.Debian.gz"
chmod 644 "$DOC/changelog.Debian.gz"
{
    echo "Format: https://www.debian.org/doc/packaging-manuals/copyright-format/1.0/"
    echo "Upstream-Name: linux-clean-space"
    echo "Source: https://github.com/mateusgg14/linux-clean-space"
    echo
    echo "Files: *"
    echo "Copyright: 2026 Mateus Bastos Santos"
    echo "License: MIT"
    sed -n '/^MIT License/,$p' "$REPO/LICENSE" | sed 's/^/ /'
} > "$DOC/copyright"
chmod 644 "$DOC/copyright"

# Control metadata
INSTALLED_SIZE="$(du -sk --exclude=DEBIAN "$ROOT" | awk '{print $1}')"
cat > "$ROOT/DEBIAN/control" <<EOF
Package: linux-clean-space
Version: $VERSION
Section: utils
Priority: optional
Architecture: all
Maintainer: $MAINTAINER
Installed-Size: $INSTALLED_SIZE
Depends: python3 (>= 3.10), python3-webview (>= 5.0), python3-gi, gir1.2-gtk-3.0, gir1.2-webkit2-4.1, util-linux
Recommends: flatpak, smartmontools, btrfs-progs, e2fsprogs, policykit-1 | polkitd
Homepage: https://github.com/mateusgg14/linux-clean-space
Description: storage manager and safe cleaner for Linux
 Linux Clean Space shows how much space each disk, folder and application
 uses, and helps remove regenerable data such as caches, temporary files,
 old package versions and journal logs.
 .
 It runs a local web interface inside a native PyWebView window, never sends
 data to the internet and protects essential system packages from accidental
 removal.
EOF

cat > "$ROOT/DEBIAN/postinst" <<'EOF'
#!/bin/sh
set -e
if command -v update-desktop-database >/dev/null 2>&1; then
    update-desktop-database -q /usr/share/applications || true
fi
if command -v gtk-update-icon-cache >/dev/null 2>&1; then
    gtk-update-icon-cache -q -t -f /usr/share/icons/hicolor || true
fi
exit 0
EOF
chmod 755 "$ROOT/DEBIAN/postinst"

cat > "$ROOT/DEBIAN/postrm" <<'EOF'
#!/bin/sh
set -e
if command -v update-desktop-database >/dev/null 2>&1; then
    update-desktop-database -q /usr/share/applications || true
fi
if command -v gtk-update-icon-cache >/dev/null 2>&1; then
    gtk-update-icon-cache -q -t -f /usr/share/icons/hicolor || true
fi
exit 0
EOF
chmod 755 "$ROOT/DEBIAN/postrm"

# Checksums of installed files (relative paths, no leading ./)
(
    cd "$ROOT"
    find . -type f ! -path './DEBIAN/*' -printf '%P\0' \
        | sort -z \
        | xargs -0 md5sum > DEBIAN/md5sums
)
chmod 644 "$ROOT/DEBIAN/md5sums"

# Build the ar archive exactly as dpkg-deb does: debian-binary, control.tar.gz, data.tar.gz
printf '2.0\n' > "$BUILD/debian-binary"
tar --owner=0 --group=0 --numeric-owner -C "$ROOT/DEBIAN" -czf "$BUILD/control.tar.gz" .
tar --owner=0 --group=0 --numeric-owner --exclude='./DEBIAN' -C "$ROOT" -czf "$BUILD/data.tar.gz" .
mkdir -p "$REPO/dist"
rm -f "$OUT"
ar rc "$OUT" "$BUILD/debian-binary" "$BUILD/control.tar.gz" "$BUILD/data.tar.gz"

echo "Pacote criado: $OUT"
ar t "$OUT"
ls -lh "$OUT"
