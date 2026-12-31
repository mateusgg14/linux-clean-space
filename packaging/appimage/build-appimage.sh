#!/usr/bin/env bash
# Build a portable AppImage for Linux Clean Space.
#
# The AppImage bundles the application code and pywebview (pure Python). It
# still uses the system Python 3, PyGObject, GTK 3 and WebKitGTK 4.1, which are
# native components that cannot be reliably bundled in a generic AppImage.
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
VERSION="$(sed -n 's/^VERSAO = "\(.*\)"/\1/p' "$REPO/src/armazenamento.py" | head -n1)"
VERSION="${VERSION:-1.0.0}"
PYWEBVIEW_VERSION="${PYWEBVIEW_VERSION:-6.2.1}"
BUILD="$REPO/build/appimage"
APPDIR="$BUILD/Linux-Clean-Space.AppDir"
VENDOR="$APPDIR/usr/share/linux-clean-space/vendor"
TOOLS="$REPO/build/tools"
OUT="$REPO/dist/Linux-Clean-Space-${VERSION}-x86_64.AppImage"
APPIMAGETOOL="${APPIMAGETOOL:-$TOOLS/appimagetool-x86_64.AppImage}"

rm -rf "$BUILD"
mkdir -p "$APPDIR/usr/bin" \
         "$APPDIR/usr/share/linux-clean-space" \
         "$APPDIR/usr/share/applications" \
         "$APPDIR/usr/share/metainfo" \
         "$APPDIR/usr/share/icons/hicolor/scalable/apps" \
         "$APPDIR/usr/share/icons/hicolor/16x16/apps" \
         "$APPDIR/usr/share/icons/hicolor/32x32/apps" \
         "$APPDIR/usr/share/icons/hicolor/48x48/apps" \
         "$APPDIR/usr/share/icons/hicolor/64x64/apps" \
         "$APPDIR/usr/share/icons/hicolor/128x128/apps" \
         "$APPDIR/usr/share/icons/hicolor/256x256/apps" \
         "$APPDIR/usr/share/icons/hicolor/512x512/apps" \
         "$APPDIR/usr/share/doc/linux-clean-space"

# Application code
# Nota: o helper privilegiado e a policy Polkit exigem instalação no sistema
# (/usr/lib/linux-clean-space e /usr/share/polkit-1/actions), por isso não são
# embutidos no AppImage; os testes privilegiados de disco ficam desativados nele.
install -m755 "$REPO/src/main.py" "$APPDIR/usr/share/linux-clean-space/main.py"
install -m755 "$REPO/src/armazenamento.py" "$APPDIR/usr/share/linux-clean-space/armazenamento.py"
install -m644 "$REPO/src/celular.py" "$APPDIR/usr/share/linux-clean-space/celular.py"
if [ -x "$REPO/src/bin/lcs-scan" ]; then
    mkdir -p "$APPDIR/usr/share/linux-clean-space/bin"
    install -m755 "$REPO/src/bin/lcs-scan" "$APPDIR/usr/share/linux-clean-space/bin/lcs-scan"
fi

# Bundle pywebview and its pure-Python dependencies.
python3 -m venv "$BUILD/venv"
"$BUILD/venv/bin/python" -m pip install --disable-pip-version-check --no-cache-dir \
    --target "$VENDOR" "pywebview==${PYWEBVIEW_VERSION}"
rm -rf "$VENDOR"/*.dist-info/RECORD "$VENDOR"/*.dist-info/INSTALLER 2>/dev/null || true
mkdir -p "$VENDOR/licenses"
for d in "$VENDOR"/*.dist-info/licenses; do
    [ -d "$d" ] || continue
    name="$(basename "$(dirname "$d")" .dist-info)"
    mkdir -p "$VENDOR/licenses/$name"
    cp -a "$d"/. "$VENDOR/licenses/$name"/
done

# Metadata and artwork
install -m644 "$REPO/packaging/common/linux-clean-space.desktop" \
    "$APPDIR/usr/share/applications/linux-clean-space.desktop"
install -m644 "$REPO/packaging/common/io.github.mateusgg14.linux-clean-space.metainfo.xml" \
    "$APPDIR/usr/share/metainfo/io.github.mateusgg14.linux-clean-space.metainfo.xml"
install -m644 "$REPO/assets/icons/linux-clean-space.svg" \
    "$APPDIR/usr/share/icons/hicolor/scalable/apps/linux-clean-space.svg"
for sz in 16 32 48 64 128 256 512; do
    install -m644 "$REPO/assets/icons/linux-clean-space-${sz}.png" \
        "$APPDIR/usr/share/icons/hicolor/${sz}x${sz}/apps/linux-clean-space.png"
done
install -m644 "$REPO/assets/icons/linux-clean-space-256.png" "$APPDIR/linux-clean-space.png"
install -m644 "$REPO/packaging/common/linux-clean-space.desktop" "$APPDIR/linux-clean-space.desktop"
ln -sf linux-clean-space.png "$APPDIR/.DirIcon"

install -m644 "$REPO/README.md" "$APPDIR/usr/share/doc/linux-clean-space/README.md"
install -m644 "$REPO/CHANGELOG.md" "$APPDIR/usr/share/doc/linux-clean-space/CHANGELOG.md"
install -m644 "$REPO/LICENSE" "$APPDIR/usr/share/doc/linux-clean-space/LICENSE"
install -m644 "$REPO/docs/usage/manual.md" "$APPDIR/usr/share/doc/linux-clean-space/manual.md"
install -m644 "$REPO/packaging/THIRD_PARTY_NOTICES.md" \
    "$APPDIR/usr/share/doc/linux-clean-space/THIRD_PARTY_NOTICES.md"

cat > "$APPDIR/AppRun" <<'EOF'
#!/bin/sh
set -e
HERE="${APPDIR:-$(dirname "$(readlink -f "$0")")}"
export PYTHONPATH="$HERE/usr/share/linux-clean-space/vendor${PYTHONPATH:+:$PYTHONPATH}"
exec python3 "$HERE/usr/share/linux-clean-space/main.py" "$@"
EOF
chmod 755 "$APPDIR/AppRun"
# Nunca empacotar um AppRun vazio/truncado (o AppImage abriria e fecharia sem erro).
test -s "$APPDIR/AppRun"
grep -q 'usr/share/linux-clean-space/main.py' "$APPDIR/AppRun"

# Fetch appimagetool only when the caller did not provide one.
if [ ! -x "$APPIMAGETOOL" ]; then
    mkdir -p "$TOOLS"
    curl -fL --retry 3 -o "$APPIMAGETOOL" \
        "https://github.com/AppImage/appimagetool/releases/download/continuous/appimagetool-x86_64.AppImage"
    chmod +x "$APPIMAGETOOL"
fi

mkdir -p "$REPO/dist"
rm -f "$OUT"
export ARCH=x86_64
if "$APPIMAGETOOL" --no-appstream "$APPDIR" "$OUT" 2>"$BUILD/appimagetool.err"; then
    :
else
    # Some systems lack FUSE. The AppImage tool can be extracted and executed.
    rm -rf "$BUILD/tool-extract"
    mkdir -p "$BUILD/tool-extract"
    (cd "$BUILD/tool-extract" && "$APPIMAGETOOL" --appimage-extract >/dev/null)
    (cd "$BUILD/tool-extract/squashfs-root" && ./AppRun --no-appstream "$APPDIR" "$OUT")
fi

chmod +x "$OUT"
echo "AppImage criado: $OUT"
ls -lh "$OUT"
