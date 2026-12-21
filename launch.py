#!/usr/bin/env python3
"""Serve the offline workspace on a loopback-only HTTP origin."""

import argparse
import ctypes
import hmac
import json
import mimetypes
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import threading
import urllib.error
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory, gettempdir
from urllib.parse import urlsplit
from urllib.request import urlopen

import package_kit as kit

APP = Path(__file__).resolve().parent
APP_VERSION = "0.3.4"
DEFAULT_PORTS = (8793, 8794, 8795, 8796)
HARDWARE = {"classic", "rf-b"}
THEMES = {"foundry", "vintage"}
LINUX_BROWSERS = ("google-chrome-stable", "google-chrome", "microsoft-edge-stable", "microsoft-edge", "chromium", "chromium-browser")
LINUX_FLATPAK_BROWSERS = ("com.google.Chrome", "com.microsoft.Edge", "org.chromium.Chromium")
APP_ICON_LINKS = b'''<link rel="icon" href="/ui/foundry.ico" sizes="16x16 24x24 32x32 48x48 64x64 128x128 256x256" type="image/x-icon">
<link rel="icon" href="/ui/foundry.svg" sizes="any" type="image/svg+xml">
<link rel="icon" href="/ui/foundry-192.png" sizes="192x192" type="image/png">
<link rel="icon" href="/ui/foundry-512.png" sizes="512x512" type="image/png">
<link rel="apple-touch-icon" href="/ui/foundry-192.png">
<link rel="manifest" href="/ui/radiofoundry.webmanifest">
'''
KIT_ICON_LINKS = re.compile(rb'''<link\b[^>]*\brel=["'](?:shortcut icon|icon|apple-touch-icon|manifest)["'][^>]*>\s*''', re.I)


def default_workspace():
    if getattr(sys, "frozen", False):
        portable = Path(sys.executable).resolve().parent
        if not portable.is_relative_to(Path(gettempdir()).resolve()) and (portable / "portable.flag").is_file():
            return portable / "kits"
    elif not os.environ.get("RADIOFOUNDRY_INSTALLED"):
        return APP / "kits"
    local = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData/Local")) if os.name == "nt" else Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share"))
    return local / "RadioFoundryOffline/kits"


class Workspace:
    def __init__(self, folder):
        self.folder = folder
        self.folder.mkdir(parents=True, exist_ok=True)
        self.state_file = folder / "state.json"
        self.lock = threading.Lock()
        self.job = None
        self.recovered_state = False

    def recover_state(self):
        try:
            state = self.state()
            if not isinstance(state, dict):
                raise ValueError("Settings were not an object")
            if any(field in state and not isinstance(state[field], dict) for field in ("preferences", "verified_by_hardware")):
                raise ValueError("A settings field was damaged")
        except ValueError:
            archived = self.folder / f"state-recovery-{secrets.token_hex(6)}.json"
            if self.state_file.exists():
                self.state_file.replace(archived)
                self.recovered_state = True

    def seed(self):
        source = APP / "kits"
        if self.folder.resolve() == source or self.builds() or not source.is_dir():
            return
        for prepared in source.iterdir():
            if not kit.SHA.fullmatch(prepared.name) or (self.folder / prepared.name).is_dir():
                continue
            with TemporaryDirectory(prefix="seed-", dir=self.folder) as temporary:
                copied = Path(temporary) / "kit"
                shutil.copytree(prepared, copied)
                kit.verify(copied, prepared.name)
                try:
                    copied.rename(self.folder / prepared.name)
                except FileExistsError:
                    pass

    def state(self):
        try:
            return kit.read(self.state_file)
        except FileNotFoundError:
            return {}

    def save(self, state):
        self.folder.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(prefix="settings-", suffix=".tmp", dir=self.folder, delete=False) as file:
            pending = Path(file.name)
        try:
            kit.json_write(pending, state)
            pending.replace(self.state_file)
        finally:
            pending.unlink(missing_ok=True)

    def builds(self):
        records = []
        self.folder.mkdir(parents=True, exist_ok=True)
        for folder in self.folder.iterdir():
            if not kit.SHA.fullmatch(folder.name):
                continue
            try:
                record = kit.read(folder / "build.json")
            except (FileNotFoundError, ValueError):
                continue
            if record.get("sha") == folder.name:
                record["has_changes"] = (folder / "changes.json").is_file()
                records.append(record)
        return sorted(records, key=lambda record: record["prepared"], reverse=True)

    def status(self):
        with self.lock:
            state = self.state()
            builds = self.builds()
            preferences = self.preferences(state)
            verified = state.get("verified_by_hardware", {}).get(preferences["hardware"])
            if not verified and preferences["hardware"] == "rf-b":
                verified = state.get("last_verified")
            checked = state.get("last_check")
            summary = {key: value for key, value in checked.items() if key != "changelog"} if checked else None
            if checked and checked.get("changelog"):
                summary["has_changes"] = True
            return {**identity(), "builds": builds, "last_prepared": self.prepared(state, builds),
                    "last_verified": verified, "last_check": summary, "preferences": preferences,
                    "job": dict(self.job) if self.job else None,
                    "recovered_state": self.recovered_state}

    @staticmethod
    def prepared(state, builds):
        preferred = state.get("last_prepared")
        return preferred if any(build["sha"] == preferred for build in builds) else (builds[0]["sha"] if builds else None)

    @staticmethod
    def preferences(state):
        settings = state.get("preferences", {})
        hardware = settings.get("hardware")
        theme = settings.get("theme")
        return {"hardware": hardware if isinstance(hardware, str) and hardware in HARDWARE else "rf-b",
                "theme": theme if isinstance(theme, str) and theme in THEMES else "foundry"}

    def change_preferences(self, payload):
        with self.lock:
            state = self.state()
            prefs = self.preferences(state)
            if "hardware" in payload:
                hardware = payload["hardware"]
                if not isinstance(hardware, str) or hardware not in HARDWARE or payload.get("confirm_from") != prefs["hardware"]:
                    raise ValueError("Confirm the hardware change from the current radio profile.")
                prefs["hardware"] = hardware
            if "theme" in payload:
                if not isinstance(payload["theme"], str) or payload["theme"] not in THEMES:
                    raise ValueError("Choose a supported theme.")
                prefs["theme"] = payload["theme"]
            state["preferences"] = prefs
            self.save(state)

    def changes(self, sha):
        if not kit.SHA.fullmatch(sha):
            raise ValueError("The build ID is invalid.")
        with self.lock:
            checked = self.state().get("last_check")
            if checked and checked["sha"] == sha and checked.get("changelog"):
                changes = checked["changelog"]
            else:
                saved = self.folder / sha / "changes.json"
                changes = kit.read(saved) if saved.is_file() else None
        if not changes or changes.get("scope") == kit.CHANGE_SCOPE:
            return changes
        try:
            filtered = kit.compare_dm32(changes["base"], sha)
        except (OSError, ValueError, KeyError) as error:
            raise ValueError("This older changelog needs an online refresh to identify DM-32UV changes.") from error
        with self.lock:
            state = self.state()
            checked = state.get("last_check")
            if checked and checked["sha"] == sha and checked.get("changelog") == changes:
                checked["changelog"] = filtered
                self.save(state)
            saved = self.folder / sha / "changes.json"
            if saved.is_file() and kit.read(saved) == changes:
                with NamedTemporaryFile(prefix="changes-", suffix=".tmp", dir=saved.parent, delete=False) as file:
                    pending = Path(file.name)
                try:
                    kit.json_write(pending, filtered)
                    pending.replace(saved)
                finally:
                    pending.unlink(missing_ok=True)
        return filtered

    def start(self, action, commit=None):
        with self.lock:
            if self.job and self.job["running"]:
                raise ValueError("A check or build is already running.")
            checked = self.state().get("last_check")
            if action == "prepare" and (not commit or not checked or checked["sha"] != commit):
                published = (self.job or {}).get("published")
                if not commit or not published or published["sha"] != commit:
                    raise ValueError("Check GitHub before preparing that commit.")
                checked = published
            self.job = {"action": action, "running": True, "stage": "Checking GitHub" if action == "check" else "Preparing the saved build"}
        threading.Thread(target=self.run, args=(action, checked), daemon=True).start()

    def progress(self, value):
        with self.lock:
            self.job["stage"] = value

    def run(self, action, head):
        try:
            if action == "check":
                head = {**kit.git_head(), "checked": kit.timestamp()}
                with self.lock:
                    base = self.prepared(self.state(), self.builds())
                if base and head["sha"] != base:
                    self.progress("Comparing commits with your last prepared build")
                    try:
                        head["changelog"] = kit.compare_dm32(base, head["sha"])
                    except (OSError, ValueError, KeyError) as error:
                        head["comparison_error"] = str(error)[:240]
                with self.lock:
                    state = self.state()
                    state["last_check"] = head
                    self.save(state)
                result = "GitHub check complete"
            else:
                target = self.folder / head["sha"]
                if target.is_dir():
                    kit.verify(target, head["sha"])
                else:
                    with TemporaryDirectory(prefix="preparing-", dir=self.folder) as temporary:
                        staging = Path(temporary) / "kit"
                        staging.mkdir()
                        build = {key: head[key] for key in ("sha", "title", "date")}
                        kit.prepare(staging, build, self.progress)
                        if head.get("changelog"):
                            kit.json_write(staging / "changes.json", head["changelog"])
                        staging.rename(target)
                with self.lock:
                    state = self.state()
                    state["last_prepared"] = head["sha"]
                    self.save(state)
                result = "Firmware is ready for offline use"
            with self.lock:
                self.job.update(running=False, stage=result)
        except kit.SiteCompatibilityError as error:
            with self.lock:
                self.job.update(running=False, error=str(error), published=error.published)
        except Exception as error:
            message = str(error)[:460] or type(error).__name__
            if isinstance(error, (urllib.error.URLError, TimeoutError)):
                message = "Could not reach GitHub or RadioFoundry. " + message
            with self.lock:
                self.job.update(running=False, error=message)

    def verified(self, payload):
        sha = payload.get("sha", "")
        if not isinstance(sha, str) or not kit.SHA.fullmatch(sha):
            raise ValueError("The reported build ID is invalid.")
        manifest = kit.verify(self.folder / sha, sha)
        if payload.get("reported") != manifest["git"]:
            raise ValueError("The radio reported a different build.")
        hardware = payload.get("hardware", "rf-b")
        if hardware not in HARDWARE:
            raise ValueError("The radio profile is invalid.")
        with self.lock:
            state = self.state()
            state.setdefault("verified_by_hardware", {})[hardware] = {"sha": sha, "date": kit.timestamp(), "codec": payload.get("codec")}
            self.save(state)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, _format, *_args):
        pass

    def send_data(self, data, content_type, status=HTTPStatus.OK, attachment=None):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self' 'unsafe-inline'; "
                         "style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; connect-src 'self'; "
                         "object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
        if attachment:
            self.send_header("Content-Disposition", f'attachment; filename="{attachment}"')
        self.end_headers()
        self.wfile.write(data)

    def send_json(self, data, status=HTTPStatus.OK):
        self.send_data(json.dumps(data).encode(), "application/json", status)

    def valid_host(self):
        return self.headers.get("Host") in {self.server.host, f"localhost:{self.server.server_port}"}

    def path_parts(self):
        path = urlsplit(self.path).path
        parts = path.strip("/").split("/") if path != "/" else []
        if any(not item or not all(c.isascii() and (c.isalnum() or c in "-_.") for c in item)
               or item in {".", ".."} for item in parts):
            raise ValueError("Invalid workspace path.")
        return parts

    def do_GET(self):
        if not self.valid_host():
            return self.send_json({"error": "Use the loopback address shown by the launcher."}, HTTPStatus.FORBIDDEN)
        parts = []
        try:
            parts = self.path_parts()
            if parts == ["offline", "identity"]:
                return self.send_json({**identity(), "workspace": self.server.workspace_key})
            if parts == ["offline", "status"]:
                return self.send_json(self.server.workspace.status())
            if len(parts) == 3 and parts[:2] == ["offline", "changes"]:
                changes = self.server.workspace.changes(parts[2])
                return self.send_json(changes or {"error": "No saved comparison for this build."}, HTTPStatus.OK if changes else HTTPStatus.NOT_FOUND)
            attachment = None
            if not parts:
                file = APP / "ui/index.html"
            elif parts == ["favicon.ico"]:
                file = APP / "ui/foundry.ico"
            elif parts[0] == "ui" and len(parts) == 2:
                file = APP.joinpath(*parts)
            elif len(parts) >= 3 and parts[0] == "kit" and kit.SHA.fullmatch(parts[1]):
                sha, section = parts[1:3]
                folder = self.server.workspace.folder / sha
                if section not in {"flash", "static", "data", "firmware", "downloads"}:
                    raise FileNotFoundError
                file = folder.joinpath(*parts[2:])
                if section == "flash" and len(parts) == 3:
                    if not urlsplit(self.path).path.endswith("/"):
                        self.send_response(HTTPStatus.TEMPORARY_REDIRECT)
                        self.send_header("Location", f"/kit/{sha}/flash/")
                        self.end_headers()
                        return
                    file /= "index.html"
                if section == "firmware" and urlsplit(self.path).query == "download":
                    if file.name not in {"image.bin", "manifest.json"}:
                        raise FileNotFoundError
                    manifest = kit.verify(folder, sha)
                    suffix = ".bin" if file.name == "image.bin" else ".json"
                    base = manifest["image"]["file"]
                    if not base.startswith("rfoundry-dm32-") or any(not (c.isascii() and (c.isalnum() or c in "-_.")) for c in base):
                        raise ValueError("The manifest has an invalid download filename.")
                    attachment = Path(base).stem + suffix
            else:
                raise FileNotFoundError
            content_type = {".js": "text/javascript", ".svg": "image/svg+xml", ".ico": "image/x-icon",
                            ".webmanifest": "application/manifest+json"}.get(file.suffix)
            data = file.read_bytes()
            if file.name == "index.html" and (not parts or (parts[0] == "kit" and parts[2] == "flash")):
                token = f'<meta name="rf-workspace-token" content="{self.server.token}">'.encode("ascii")
                data = data.replace(b"<head>", b"<head>\n" + token, 1)
                if parts:
                    data = KIT_ICON_LINKS.sub(b"", data)
                data = data.replace(b"</head>", APP_ICON_LINKS + b"</head>", 1)
            if parts and parts[0] == "kit" and file.name == "index.html" and parts[2] == "flash":
                prefs = self.server.workspace.preferences(self.server.workspace.state())
                attrs = f'data-kit-hardware="{prefs["hardware"]}" data-kit-theme="{prefs["theme"]}" '
                data = data.replace(b"<html ", b"<html " + attrs.encode("ascii"), 1)
            self.send_data(data, content_type or mimetypes.guess_type(file.name)[0] or "application/octet-stream",
                           attachment=attachment)
        except (FileNotFoundError, IsADirectoryError):
            if parts == ["offline", "status"]:
                return self.send_json({"error": "The workspace data folder is unavailable. Close the old launcher and open this app from an extracted folder."}, HTTPStatus.SERVICE_UNAVAILABLE)
            self.send_json({"error": "This file is unavailable in the local kit."}, HTTPStatus.NOT_FOUND)
        except (ValueError, KeyError) as error:
            self.send_json({"error": str(error)}, HTTPStatus.BAD_REQUEST)
        except OSError as error:
            self.send_json({"error": f"The workspace could not read its files. {error.strerror or 'Check the workspace folder permissions.'}"}, HTTPStatus.SERVICE_UNAVAILABLE)

    def do_POST(self):
        origin = self.headers.get("Origin")
        local_origin = "http://" + self.headers.get("Host", "")
        token = self.headers.get("X-RadioFoundry-Workspace", "")
        if (not self.valid_host() or origin not in {None, "null", local_origin}
                or self.headers.get_content_type() != "application/json"
                or not hmac.compare_digest(token.encode("utf-8"), self.server.token.encode("ascii"))):
            return self.send_json({"error": "This page is no longer connected to the workspace. Reload the window and retry."}, HTTPStatus.FORBIDDEN)
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 4096:
                raise ValueError("Invalid request size.")
            payload = json.loads(self.rfile.read(length))
            if not isinstance(payload, dict):
                raise ValueError("Invalid request data.")
            action = self.path_parts()
            if action == ["offline", "check"]:
                self.server.workspace.start("check")
            elif action == ["offline", "prepare"]:
                self.server.workspace.start("prepare", payload.get("sha"))
            elif action == ["offline", "verified"]:
                self.server.workspace.verified(payload)
            elif action == ["offline", "preferences"]:
                self.server.workspace.change_preferences(payload)
            elif action == ["offline", "quit"]:
                if self.server.workspace.status()["job"] and self.server.workspace.status()["job"]["running"]:
                    raise ValueError("Wait for the current preparation to finish.")
                threading.Thread(target=self.server.shutdown, daemon=True).start()
            else:
                return self.send_json({"error": "Unknown workspace action."}, HTTPStatus.NOT_FOUND)
            self.send_json({"ok": True})
        except (ValueError, KeyError, OSError) as error:
            self.send_json({"error": str(error)}, HTTPStatus.BAD_REQUEST)


class WorkspaceServer(ThreadingHTTPServer):
    allow_reuse_address = os.name != "nt"

    def server_bind(self):
        if os.name == "nt" and hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


def identity():
    return {"application": "radiofoundry-offline", "version": APP_VERSION}


def windows_registry_browsers():
    import winreg

    for name in ("msedge.exe", "chrome.exe", "chromium.exe"):
        key = fr"Software\Microsoft\Windows\CurrentVersion\App Paths\{name}"
        for root in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
                try:
                    with winreg.OpenKey(root, key, access=winreg.KEY_READ | view) as entry:
                        found = winreg.QueryValueEx(entry, "")[0]
                except OSError:
                    continue
                path = Path(os.path.expandvars(found)) if isinstance(found, str) else None
                if path and path.is_file():
                    yield [str(path)]


def app_browser_commands(env):
    if os.name == "nt":
        for binary in ("Microsoft/Edge/Application/msedge.exe", "Google/Chrome/Application/chrome.exe", "Chromium/Application/chrome.exe"):
            for location in ("ProgramFiles(x86)", "ProgramFiles", "ProgramW6432", "LocalAppData"):
                if env.get(location):
                    executable = Path(env[location]) / binary
                    if executable.is_file():
                        yield [str(executable)]
        yield from windows_registry_browsers()
        for name in ("msedge.exe", "chrome.exe", "chromium.exe"):
            if executable := shutil.which(name):
                yield [executable]
    elif sys.platform == "darwin":
        for name in ("Google Chrome", "Microsoft Edge", "Chromium", "Google Chrome Beta", "Microsoft Edge Beta"):
            for directory in (Path("/Applications"), Path.home() / "Applications"):
                executable = directory / f"{name}.app" / "Contents" / "MacOS" / name
                if executable.is_file():
                    yield [str(executable)]
    elif sys.platform.startswith("linux"):
        if not env.get("FLATPAK_ID"):
            for name in LINUX_BROWSERS:
                executable = shutil.which(name)
                if executable:
                    yield [executable]
            flatpak = shutil.which("flatpak")
            if flatpak:
                for name in LINUX_FLATPAK_BROWSERS:
                    try:
                        subprocess.run([flatpak, "info", name], env=env, timeout=4, check=True,
                                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                    except (OSError, subprocess.SubprocessError):
                        continue
                    yield [flatpak, "run", name]
            return

        spawn = shutil.which("flatpak-spawn")
        if spawn:
            lookup = ('for name; do case "$name" in *.*) flatpak info "$name" >/dev/null 2>&1;; '
                      '*) command -v "$name" >/dev/null 2>&1;; esac && printf "%s\\n" "$name"; done')
            try:
                result = subprocess.run([spawn, "--host", "sh", "-c", lookup, "radiofoundry-browser",
                                         *LINUX_BROWSERS, *LINUX_FLATPAK_BROWSERS],
                                        env=env, capture_output=True, text=True, timeout=10, check=True)
            except (OSError, subprocess.SubprocessError):
                return
            for name in result.stdout.splitlines():
                if name in LINUX_BROWSERS:
                    yield [spawn, "--host", name]
                elif name in LINUX_FLATPAK_BROWSERS:
                    yield [spawn, "--host", "flatpak", "run", name]


def spawn_browser(command, env):
    dll_directory = None
    if os.name == "nt" and getattr(sys, "frozen", False):
        dll_directory = ctypes.windll.kernel32.SetDllDirectoryW
        dll_directory(None)
    try:
        return subprocess.Popen(command, env=env)
    finally:
        if dll_directory:
            dll_directory(str(APP))


def open_browser(url):
    env = os.environ.copy()
    if sys.platform.startswith("linux") and getattr(sys, "frozen", False):
        if "LD_LIBRARY_PATH_ORIG" in env:
            env["LD_LIBRARY_PATH"] = env["LD_LIBRARY_PATH_ORIG"]
        else:
            env.pop("LD_LIBRARY_PATH", None)

    tried = set()
    for command in app_browser_commands(env):
        if tuple(command) in tried:
            continue
        tried.add(tuple(command))
        try:
            process = spawn_browser([*command, f"--app={url}"], env)
            if process.wait(timeout=0.75) == 0:
                return True
        except subprocess.TimeoutExpired:
            return True
        except OSError:
            continue
    return False


def show_launch_error(message):
    if os.name == "nt":
        ctypes.windll.user32.MessageBoxW(None, message, "RadioFoundry Local", 0x10)
    elif sys.platform == "darwin" and shutil.which("osascript"):
        subprocess.run(["osascript", "-e", 'on run argv\ndisplay alert "RadioFoundry Local" message (item 1 of argv)\nend run', message], check=False)
    elif notifier := shutil.which("notify-send"):
        subprocess.run([notifier, "RadioFoundry Local", message], check=False)
    print(message, file=sys.stderr, flush=True)


def bind_workspace(ports, folder, reuse):
    workspace_key = kit.digest(os.path.normcase(str(folder.resolve())).encode("utf-8"))
    if reuse:
        for port in ports:
            if not port:
                continue
            url = f"http://127.0.0.1:{port}/"
            try:
                with urlopen(url + "offline/identity", timeout=0.7) as response:
                    if json.load(response) == {**identity(), "workspace": workspace_key}:
                        return None, url
            except (OSError, ValueError):
                continue
    for port in ports:
        try:
            server = WorkspaceServer(("127.0.0.1", port), Handler)
        except OSError:
            if len(ports) == 1:
                raise
            continue
        server.host = f"127.0.0.1:{server.server_port}"
        server.token = secrets.token_urlsafe(32)
        server.workspace_key = workspace_key
        return server, "http://" + server.host + "/"
    raise OSError("No local workspace port is available.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int)
    parser.add_argument("--workspace", type=Path, default=None)
    parser.add_argument("--empty-workspace", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()
    ports = (args.port,) if args.port is not None else (*DEFAULT_PORTS, 0)
    try:
        folder = args.workspace or default_workspace()
        server, url = bind_workspace(ports, folder, not args.no_browser and args.workspace is None)
        if server is None:
            if not open_browser(url):
                show_launch_error("Install Chrome, Edge, or Chromium to open this workspace in app mode.")
            return
        with server:
            workspace = Workspace(folder)
            workspace.recover_state()
            if not args.empty_workspace:
                workspace.seed()
            server.workspace = workspace
            print(f"RadioFoundry Local is running at {url}\nKeep this window open while using the flasher.\n", flush=True)
            if not args.no_browser and not open_browser(url):
                show_launch_error("Could not start Chrome, Edge, or Chromium in app mode. Install a supported browser and run RadioFoundry Local again.")
                return
            server.serve_forever()
    except KeyboardInterrupt:
        pass
    except (OSError, ValueError) as error:
        show_launch_error(f"The workspace could not start. {error}")


if __name__ == "__main__":
    main()
