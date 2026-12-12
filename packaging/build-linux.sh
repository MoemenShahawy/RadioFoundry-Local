#!/bin/sh
set -eu

package=radiofoundry-offline
app_id=org.radiofoundry.Offline
src=$(cd "${1:?source path}" && pwd)
version=$(sed -n 's/^APP_VERSION = "\([^"]*\)"[[:space:]]*$/\1/p' "$src/launch.py")
: "${version:?App version missing from launch.py}"
out=$(mkdir -p "${2:?output path}" && cd "$2" && pwd)
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
cd "$work"

mkdir seed
cp "$src/launch.py" "$src/package_kit.py" "$src/README.md" seed/
cp -R "$src/ui" "$src/kits" seed/
rm -f seed/kits/state.json
newest=$(find seed/kits -mindepth 1 -maxdepth 1 -type d | head -n 1)
cp "$newest/LICENSE" seed/LICENSE

cat > "$app_id.desktop" <<EOF
[Desktop Entry]
Version=1.0
Type=Application
Name=RadioFoundry Local
Comment=Offline firmware workspace for the Baofeng DM-32UV
Exec=radiofoundry-offline
Icon=$app_id
Categories=Utility;
Terminal=false
EOF

layout() {
    prefix=$1
    mkdir -p "$prefix/bin" "$prefix/share/applications" "$prefix/share/icons/hicolor/scalable/apps"
    cp "$app_id.desktop" "$prefix/share/applications/"
    cp seed/ui/foundry.svg "$prefix/share/icons/hicolor/scalable/apps/$app_id.svg"
}

layout deb/usr
mkdir -p deb/usr/share/$package deb/DEBIAN
cp -R seed/. deb/usr/share/$package/
cat > deb/usr/bin/$package <<'EOF'
#!/bin/sh
export RADIOFOUNDRY_INSTALLED=1
exec /usr/bin/python3 -B /usr/share/radiofoundry-offline/launch.py "$@"
EOF
chmod 755 deb/usr/bin/$package
cat > deb/DEBIAN/control <<EOF
Package: $package
Version: $version
Section: utils
Priority: optional
Architecture: all
Depends: python3 (>= 3.10), xdg-utils
Maintainer: RadioFoundry Local contributors
Description: Offline firmware workspace for the Baofeng DM-32UV
 Launches a local browser flasher with a verified firmware library, firmware
 changelogs and on-demand refresh from upstream RadioFoundry.
EOF
dpkg-deb --root-owner-group --build deb "$out/RadioFoundry-Local-$version.deb"

mkdir -p rpmbuild/BUILD rpmbuild/RPMS rpmbuild/SOURCES rpmbuild/SPECS rpmbuild/SRPMS
tar -C deb -czf "rpmbuild/SOURCES/payload.tar.gz" usr
cat > rpmbuild/SPECS/app.spec <<EOF
Name: $package
Version: $version
Release: 1
Summary: Offline firmware workspace for the Baofeng DM-32UV
License: MIT
BuildArch: noarch
Requires: python3 >= 3.10, xdg-utils
Source0: payload.tar.gz
%description
Local browser flasher with a verified firmware library for the Baofeng DM-32UV.
%install
mkdir -p %{buildroot}
tar -xzf %{SOURCE0} -C %{buildroot}
%files
/usr/bin/$package
/usr/share/$package
/usr/share/applications/$app_id.desktop
/usr/share/icons/hicolor/scalable/apps/$app_id.svg
EOF
rpmbuild --define "_topdir $work/rpmbuild" --define '_build_id_links none' --define '__os_install_post %{nil}' -bb rpmbuild/SPECS/app.spec
cp "rpmbuild/RPMS/noarch/$package-$version-1.noarch.rpm" "$out/RadioFoundry-Local-$version.rpm"

python3 -m venv bundle-python
bundle-python/bin/pip --disable-pip-version-check install 'pyinstaller==6.22.3'
bundle-python/bin/python -m PyInstaller --noconfirm --name "$package" --onedir \
    --add-data "seed/ui:ui" --add-data "seed/kits:kits" seed/launch.py

layout AppDir/usr
mkdir -p AppDir/usr/lib
cp -R "dist/$package" AppDir/usr/lib/
cp "$app_id.desktop" AppDir/
cp seed/ui/foundry.svg "AppDir/$app_id.svg"
cp seed/ui/foundry.svg AppDir/.DirIcon
cat > AppDir/AppRun <<'EOF'
#!/bin/sh
appdir=$(cd "$(dirname "$0")" && pwd)
exec "$appdir/usr/lib/radiofoundry-offline/radiofoundry-offline" "$@"
EOF
chmod 755 AppDir/AppRun
curl -fsSL --retry 3 'https://github.com/AppImage/type2-runtime/releases/download/continuous/runtime-x86_64' -o appimage-runtime
mksquashfs AppDir appimage.squashfs -noappend -comp gzip -processors 2
cat appimage-runtime appimage.squashfs > "$out/RadioFoundry-Local-$version-x86_64.AppImage"
chmod 755 "$out/RadioFoundry-Local-$version-x86_64.AppImage"

layout flatpak/files
mkdir -p flatpak/files/lib
cp -R "dist/$package" flatpak/files/lib/
rm -f "flatpak/files/share/icons/hicolor/scalable/apps/$app_id.svg"
mkdir -p flatpak/files/share/icons/hicolor/128x128/apps
cp "$src/packaging/foundry-128.png" "flatpak/files/share/icons/hicolor/128x128/apps/$app_id.png"
cat > flatpak/files/bin/$package <<'EOF'
#!/bin/sh
exec /app/lib/radiofoundry-offline/radiofoundry-offline "$@"
EOF
chmod 755 flatpak/files/bin/$package
cat > flatpak/metadata <<EOF
[Application]
name=$app_id
runtime=org.freedesktop.Platform/x86_64/25.08
sdk=org.freedesktop.Sdk/x86_64/25.08
command=$package

[Context]
shared=network;
sockets=wayland;fallback-x11;

[Session Bus Policy]
org.freedesktop.Flatpak=talk
EOF
flatpak build-finish --command="$package" flatpak
flatpak build-export --arch=x86_64 flatpak-repo flatpak stable
flatpak build-bundle --arch=x86_64 --runtime-repo=https://flathub.org/repo/flathub.flatpakrepo \
    flatpak-repo "$out/RadioFoundry-Local-$version-x86_64.flatpak" "$app_id" stable
