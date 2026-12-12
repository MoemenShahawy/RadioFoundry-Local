#!/bin/bash
set -euo pipefail

source_dir=$(cd "${2:-$(dirname "$0")/..}" && pwd)
output=$(mkdir -p "${1:?output path}" && cd "$1" && pwd)
python_bin=${RFL_PYTHON:-python3}
version=$(sed -n 's/^APP_VERSION = "\([^"]*\)"/\1/p' "$source_dir/launch.py")
work=$(mktemp -d "${TMPDIR:-/tmp}/rfl-macos.XXXXXX")
trap 'rm -rf "$work"' EXIT
cd "$work"

mkdir -p seed foundry.iconset disk
cp "$source_dir"/{launch.py,package_kit.py,README.md} seed/
cp -R "$source_dir"/{kits,ui} seed/
rm -f seed/kits/state.json
for size in 16 32 128 256 512; do
    sips -z "$size" "$size" "$source_dir/packaging/foundry-1024.png" --out "foundry.iconset/icon_${size}x${size}.png" >/dev/null
    double=$((size * 2))
    sips -z "$double" "$double" "$source_dir/packaging/foundry-1024.png" --out "foundry.iconset/icon_${size}x${size}@2x.png" >/dev/null
done
iconutil -c icns foundry.iconset

"$python_bin" -m venv build-python
build-python/bin/python -m pip --disable-pip-version-check install 'pyinstaller==6.22.3'
build-python/bin/python -m PyInstaller --noconfirm --onedir --windowed \
    --target-architecture universal2 --name 'RadioFoundry Local' --icon foundry.icns \
    --osx-bundle-identifier org.radiofoundry.Local --add-data 'seed/ui:ui' --add-data 'seed/kits:kits' seed/launch.py

app='dist/RadioFoundry Local.app'
lipo "$app/Contents/MacOS/RadioFoundry Local" -verify_arch x86_64 arm64
plutil -replace CFBundleShortVersionString -string "$version" "$app/Contents/Info.plist"
codesign --force --deep --sign - "$app"
codesign --verify --deep --strict "$app"
ditto "$app" "disk/RadioFoundry Local.app"
ln -s /Applications disk/Applications
hdiutil create -ov -volname 'RadioFoundry Local' -srcfolder disk -format UDZO \
    "$output/RadioFoundry-Local-$version-macOS-universal.dmg"
