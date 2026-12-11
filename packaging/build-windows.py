"""Build the Windows setup executable and portable ZIP."""

import argparse
import re
import shutil
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--makensis", default="makensis")
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    version = re.search(r'APP_VERSION = "([^"]+)"', (root / "launch.py").read_text(encoding="utf-8"))[1]
    files = shutil.ignore_patterns("state.json", "state-recovery-*", "settings-*.tmp", "preparing-*", "seed-*")
    with TemporaryDirectory(prefix="rfl-windows-") as temporary:
        stage = Path(temporary)
        for name in ("launch.py", "package_kit.py", "README.md"):
            shutil.copyfile(root / name, stage / name)
        shutil.copytree(root / "ui", stage / "ui")
        shutil.copytree(root / "kits", stage / "kits", ignore=files)
        shutil.copyfile(root / "packaging/windows.nsi", stage / "windows.nsi")
        shutil.copyfile(root / "packaging/foundry.ico", stage / "app.ico")
        subprocess.run([sys.executable, "-m", "PyInstaller", "--noconfirm", "--onefile", "--noconsole",
                        "--name", "RadioFoundry Local", "--icon", "app.ico",
                        "--add-data", "ui:ui", "--add-data", "kits:kits", "launch.py"], cwd=stage, check=True)
        executable = stage / "RadioFoundry Local.exe"
        shutil.copyfile(stage / "dist" / executable.name, executable)
        subprocess.run([args.makensis, "/V2", "windows.nsi"], cwd=stage, check=True)
        installer = stage / f"RadioFoundry-Local-Setup-{version}-x64.exe"
        shutil.copyfile(installer, output / installer.name)
        portable = output / f"RadioFoundry-Local-Portable-{version}-x64.zip"
        with ZipFile(portable, "w", ZIP_DEFLATED) as archive:
            archive.write(executable, executable.name)
            archive.write(root / "README.md", "README.md")
            archive.writestr("portable.flag", "Keep this file beside the EXE to store your builds and preferences here.\n")
        with ZipFile(portable) as archive:
            if archive.testzip():
                raise ValueError("The portable archive failed its integrity check.")


if __name__ == "__main__":
    main()
