#!/usr/bin/env python3
"""Prepare and verify a commit-pinned DM-32UV offline kit."""

import hashlib
import io
import json
import re
import shlex
import shutil
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlencode, urljoin, urlsplit
from urllib.request import Request, urlopen

REPO = "RadioFoundry/RadioFoundry"
SITE = "https://radiofoundry.org/"
BUILD_API = "https://api.radiofoundry.org/v1/"
GITHUB = f"https://api.github.com/repos/{REPO}/"
SHA = re.compile(r"[0-9a-f]{40}\Z")
DATA_FILES = (
    "site.json", "radios.json", "features.json", "variants.json",
    "flash-boards.json", "c7000-stub.json", "f4-stub.json", "releases.json",
)
CHANGE_SCOPE = "dm32"
DM32 = re.compile(r"(?<![a-z0-9])dm[-_\s]?32(?:[-_\s]?uv)?(?![a-z0-9])", re.I)
OTHER_RADIO = re.compile(
    r"(?<![a-z0-9])(?:dm[-_\s]?(?:1701|1801|36)|db[-_\s]?25|gd[-_\s]?(?:77|88b?)|"
    r"md[-_\s]?(?:(?:uv)?380|390|9600)|rt[-_\s]?(?:10(?:00)?|950)|(?:at[-_\s]?)?d(?:168|578|878)|"
    r"uv[-_\s]?(?:390|380|17|k5)|uv[-_\s]?pro)(?:[-_\s]?(?:uv[a]?|pro|d))?(?![a-z0-9])", re.I)
OTHER_PLATFORMS = ("platform/at32f43x/", "platform/cortexm/", "platform/gd32f30x/", "platform/stm32f4/",
                   "drivers/flash/spi_nand/")
PATCH_HEADER = re.compile(r"^From ([a-f0-9]{40}) Mon Sep 17 00:00:00 2001\r?$", re.M)


class SiteCompatibilityError(ValueError):
    def __init__(self, target, published):
        self.published = published
        super().__init__(f"GitHub commit {target[:8]} needs a different flasher snapshot. "
                         f"You can prepare the currently deployed build ({published['sha'][:8]}) or retry after the site updates.")


def timestamp():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def fetch(url, body=None, limit=8_000_000):
    headers = {"User-Agent": "RadioFoundry-Local-DM32", "Accept": "application/json"}
    payload = None
    if body is not None:
        headers["Content-Type"] = "application/json"
        payload = json.dumps(body).encode()
    with urlopen(Request(url, data=payload, headers=headers), timeout=35) as response:
        result = response.read(limit + 1)
    if len(result) > limit:
        raise ValueError("An upstream file exceeded the expected size limit.")
    return result


def git_head():
    try:
        info = json.loads(fetch(GITHUB + "commits/main"))
        sha = info["sha"]
        if not SHA.fullmatch(sha):
            raise ValueError("GitHub returned an invalid commit ID.")
        return {"sha": sha, "title": info["commit"]["message"].splitlines()[0],
                "date": info["commit"]["committer"]["date"]}
    except (OSError, ValueError, KeyError):
        sha = git_advertised_head()
        return {"sha": sha, "title": f"RadioFoundry main · {sha[:8]}", "date": None}


def git_advertised_head():
    advertised = fetch(f"https://github.com/{REPO}.git/info/refs?service=git-upload-pack")
    index = 0
    while index + 4 <= len(advertised):
        size = int(advertised[index:index + 4], 16)
        next_index = index + max(size, 4)
        if next_index > len(advertised):
            break
        packet = advertised[index + 4:next_index].split(b"\0", 1)[0].strip()
        match = re.fullmatch(rb"([a-f0-9]{40}) refs/heads/main", packet)
        if match:
            return match[1].decode("ascii")
        index = next_index
    raise ValueError("GitHub did not advertise a valid main branch commit.")


def compare(base, head):
    if not (SHA.fullmatch(base) and SHA.fullmatch(head)):
        raise ValueError("A comparison needs two complete Git commit IDs.")
    endpoint = GITHUB + f"compare/{base}...{head}?"
    commits, files = [], []
    for page in range(1, 11):
        result = json.loads(fetch(endpoint + urlencode({"per_page": 100, "page": page}), limit=32_000_000))
        if page == 1:
            relation = result["status"]
            total = result["total_commits"]
            files = [{key: f[key] for key in ("filename", "status", "additions", "deletions", "previous_filename") if key in f}
                     for f in result.get("files", [])]
        batch = result["commits"]
        commits.extend({"sha": c["sha"], "message": c["commit"]["message"],
                        "date": c["commit"]["committer"]["date"]} for c in batch)
        if not batch or len(commits) >= total:
            break
    complete_files = len(files) < 300
    paths = {path for f in files for path in (f["filename"], f.get("previous_filename")) if path}
    docs_only = bool(paths) and complete_files and all(p.startswith("docs/") or p in {"README.md", "README.zh.md"} for p in paths)
    return {"base": base, "head": head, "relation": relation, "commit_count": total,
            "commits": commits, "files": files, "complete_files": complete_files, "docs_only": docs_only}


def dm32_path(path):
    if DM32.search(path):
        return True
    if OTHER_RADIO.search(path) or path.startswith(OTHER_PLATFORMS):
        return False
    if path.startswith(("boards/", "targets/", "LICENSE", ".github/", ".git", "results/")):
        return False
    return True  # Shared UI, drivers, protocols, configuration and documentation.


def dm32_files(files):
    relevant = []
    for file in files:
        current = file["filename"]
        previous = file.get("previous_filename")
        if not (dm32_path(current) or (previous and dm32_path(previous))):
            continue
        record = dict(file)
        if previous and not dm32_path(current):
            record.update(filename=previous, status="removed")
            record.pop("previous_filename", None)
        elif previous and not dm32_path(previous):
            record.pop("previous_filename", None)
            record["status"] = "added"
        relevant.append(record)
    return relevant


def diff_paths(diff):
    paths = set()
    for line in diff.splitlines():
        if not line.startswith("diff --git "):
            continue
        names = line[len("diff --git "):]
        if names.startswith('"'):
            old, new = shlex.split(names)
        else:
            old, new = names.rsplit(" b/", 1)
            new = "b/" + new
        if not old.startswith("a/") or not new.startswith("b/"):
            raise ValueError("Unsupported Git diff path")
        paths.update((old[2:], new[2:]))
    return paths


def patch_files(base, head):
    url = f"https://github.com/{REPO}/compare/{base}...{head}.patch"
    try:
        patch = fetch(url, limit=64_000_000).decode("utf-8", errors="replace")
        headers = list(PATCH_HEADER.finditer(patch))
        results = {}
        for index, header in enumerate(headers):
            end = headers[index + 1].start() if index + 1 < len(headers) else len(patch)
            try:
                results[header[1]] = diff_paths(patch[header.end():end])
            except ValueError:
                continue
        return results
    except (OSError, ValueError):
        return {}


def commit_paths(sha):
    url = f"https://github.com/{REPO}/commit/{sha}.diff"
    try:
        return diff_paths(fetch(url, limit=32_000_000).decode("utf-8", errors="replace"))
    except (OSError, ValueError):
        return None


def dm32_commit(commit, paths):
    relevant = sorted(path for path in paths if dm32_path(path))
    if not relevant:
        return None
    subject = commit["message"].split("\n", 1)[0]
    if OTHER_RADIO.search(subject) and not DM32.search(subject):
        if all(not DM32.search(path) and (path.startswith(("README", "docs/", "tests/"))
               or path == "tools/rfoundry/rfoundry/registry.json") for path in relevant):
            return None
    message = "\n".join(line for line in commit["message"].splitlines()
                         if not OTHER_RADIO.search(line) or DM32.search(line)).strip()
    return {**commit, "message": message or "Shared DM-32UV firmware changes", "files": relevant}


def compare_dm32(base, head):
    # Keep the unfiltered comparison available to flasher_commit's layout checks.
    history = compare(base, head)
    commits = history["commits"]
    paths = patch_files(base, head)
    missing = [commit["sha"] for commit in commits if commit["sha"] not in paths]
    if missing:
        with ThreadPoolExecutor(max_workers=4) as workers:
            paths.update(zip(missing, workers.map(commit_paths, missing)))
    relevant = []
    complete = len(commits) == history["commit_count"]
    for commit in commits:
        changed = paths.get(commit["sha"])
        if changed is None:
            complete = False
            continue
        result = dm32_commit(commit, changed)
        if result:
            relevant.append(result)
    changed_paths = {path for commit in relevant for path in commit["files"]}
    files = [file for file in dm32_files(history["files"]) if file["filename"] in changed_paths
             or file.get("previous_filename") in changed_paths]
    return {"base": base, "head": head, "relation": history["relation"], "scope": CHANGE_SCOPE,
            "commits": relevant, "files": files, "commit_count": len(relevant),
            "complete_commits": complete, "complete_files": complete and history["complete_files"]}


def json_write(path, value):
    path.write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def digest(data):
    return hashlib.sha256(data).hexdigest()


def board_for(root):
    return next(radio for radio in read(root / "data/radios.json")["radios"] if radio["id"] == "dm32")


def snapshot_matches(site, commit):
    stamp = site["git"]
    return isinstance(stamp, str) and len(stamp) >= 7 and commit.startswith(stamp)


def flasher_commit(site, target):
    if snapshot_matches(site, target):
        return target
    stamp = site.get("git", "")
    if not isinstance(stamp, str) or not re.fullmatch(r"[0-9a-f]{7,40}", stamp):
        raise ValueError("The published flasher has an invalid commit ID.")
    info = json.loads(fetch(GITHUB + "commits/" + stamp))
    published = info["sha"]
    if not SHA.fullmatch(published) or not snapshot_matches(site, published):
        raise ValueError("The published flasher commit could not be resolved.")
    history = compare(published, target)
    compatibility_paths = ("boards/dm32/", "config/", "site/", "stub/", "platform/hrc7000/", "tools/rfoundry/",
                           "tools/boards.py", "tools/release", "tools/hrc7000_codec.py", "Makefile", ".gitmodules")
    paths = [change.get(key, "") for change in history["files"] for key in ("filename", "previous_filename")]
    if (history["relation"] != "ahead" or not history["complete_files"] or not history["files"]
            or any(path.startswith(compatibility_paths) for path in paths)):
        raise SiteCompatibilityError(target, {"sha": published, "title": info["commit"]["message"].splitlines()[0],
                                               "date": info["commit"]["committer"]["date"]})
    return published


def save_radio_art(root, radio):
    paths = [radio["image"], radio["frame_image"], radio["flash"].get("stock_screen"), radio["flash"].get("update_screen")]
    if radio.get("gallery"):
        paths.extend(f"static/img/screens/{radio['gallery']}/{screen}.png" for screen in ("boot", "stub_entry"))
    for name in filter(None, paths):
        if not re.fullmatch(r"static/img/(?:[a-z0-9_-]+/)+[a-z0-9_-]+\.(?:svg|png)", name):
            raise ValueError("A DM-32UV installation illustration has moved upstream.")
        destination = root / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(fetch(SITE + name))


def download_site(root, commit):
    data = root / "data"
    data.mkdir()
    for name in DATA_FILES:
        (data / name).write_bytes(fetch(SITE + "data/" + name))
        if name == "site.json":
            snapshot_commit = flasher_commit(read(data / name), commit)
    (root / "flash").mkdir()
    (root / "flash/index.html").write_bytes(fetch(SITE + "flash/"))
    save_radio_art(root, board_for(root))
    end = json.loads(fetch(SITE + "data/site.json"))
    if end != read(data / "site.json"):
        raise ValueError("RadioFoundry deployed a new site during the download. Check GitHub again and retry.")
    site = read(data / "site.json")
    if site.get("tool", {}).get("zip") == "downloads/rfoundry-tool.zip":
        tool = fetch(SITE + site["tool"]["zip"])
        if digest(tool) != site["tool"]["sha256"]:
            raise ValueError("The upstream command-line tool ZIP failed verification.")
        (root / "downloads").mkdir()
        (root / site["tool"]["zip"]).write_bytes(tool)
    return snapshot_commit


def copy_source(root, commit, source=None):
    if source:
        shutil.copytree(source / "site/static", root / "static", dirs_exist_ok=True)
        for name in ("LICENSE", "AUTHORS", "FORKING.md"):
            shutil.copyfile(source / name, root / name)
        return
    archive = f"https://codeload.github.com/{REPO}/zip/{commit}"
    with zipfile.ZipFile(io.BytesIO(fetch(archive, limit=100_000_000))) as source_zip:
        for item in source_zip.infolist():
            name = item.filename.partition("/")[2]
            if item.is_dir() or not (name.startswith("site/static/") or name in {"LICENSE", "AUTHORS", "FORKING.md"}):
                continue
            if ".." in name.split("/") or "\\" in name or ":" in name:
                raise ValueError("The source archive has an invalid asset path.")
            destination = root / name.removeprefix("site/")
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(source_zip.read(item))


def replace_once(source, old, new):
    if source.count(old) != 1:
        raise ValueError("The upstream flasher changed. The previous offline kit is still available.")
    return source.replace(old, new, 1)


def adapt_site(root, commit):
    page_path = root / "flash/index.html"
    page = page_path.read_text(encoding="utf-8-sig")
    generator = re.search(r'content="site/build\.py ([0-9a-f]{7,40})"', page)
    if not generator:
        raise ValueError("Could not identify the upstream flasher build.")
    if not commit.startswith(generator[1]):
        raise ValueError("The flasher page belongs to another commit. Retry after deployment.")
    page = re.sub(r'<script\b[^>]*src=[\'\"]https?://.*?</script>', '', page, flags=re.S)
    page = re.sub(r'<link\b[^>]*rel="alternate"[^>]*>', '', page)
    header = '<header class="offline-top"><div><a href="/"><img src="/ui/foundry.svg" alt="">RadioFoundry Local</a><span id="offline-radio-profile">DM-32UV</span></div></header>'
    page, headers = re.subn(r'<header class="site-header">.*?</header>', header, page, count=1, flags=re.S)
    if headers != 1:
        raise ValueError("The upstream flasher header changed.")
    page = re.sub(r'<footer class="site-footer">.*?</footer>', '', page, count=1, flags=re.S)
    page = replace_once(page, '</head>', '<link rel="stylesheet" href="/ui/flasher.css">\n<script type="module" src="/ui/flasher-shell.js"></script>\n</head>')
    page = replace_once(page, '<h1>Install and Back Up</h1>', '<h1>DM-32UV flasher</h1>')
    page, leads = re.subn(r'<p class="lead">.*?</p>', '<p class="lead">Install, update, back up, or restore your radio offline over its programming cable.</p>', page, count=1, flags=re.S)
    if leads != 1:
        raise ValueError("The upstream flasher introduction changed.")
    catalog = re.search(r'(<script type="application/json" id="i18n">)(.*?)(</script>)', page, flags=re.S)
    if not catalog:
        raise ValueError("The flasher is missing its English text catalog.")
    strings = json.loads(catalog[2])
    strings.update({
        "flash.task.update.text": "Update RadioFoundry to this kit’s saved Full build.",
        "flash.update.lead": "Connect to confirm which build is running before installing the saved Full build.",
        "flash.start.privacy": "Firmware files and backups stay on this computer. Your browser may retain a verified codec for later use. This workspace records the last build verified on your radio.",
    })
    page = page[:catalog.start(2)] + json.dumps(strings, ensure_ascii=False).replace("<", "\\u003c") + page[catalog.end(2):]
    page_path.write_text(page, encoding="utf-8")

    site_path = root / "data/site.json"
    site = read(site_path)
    site.pop("reports", None)
    site.update(release="", beta="", languages=[lang for lang in site["languages"] if lang["code"] == "en"])
    json_write(site_path, site)
    json_write(root / "data/releases.json", {"releases": []})
    radios_path = root / "data/radios.json"
    radios = read(radios_path)
    radios["radios"] = [board_for(root)]
    json_write(radios_path, radios)

    app = root / "static/js/flasher/app.js"
    js = app.read_text(encoding="utf-8")
    js = replace_once(js, 'const API = "https://api.radiofoundry.org/v1/";',
                      'const API = new URL("/offline/", location.origin).href;')
    js = replace_once(js, 'const FLASH_LOG = new URLSearchParams(location.search).get("reporting") !== "0";',
                      'const FLASH_LOG = false;')
    start = js.index('function analysisOffer(cand, boardId, problem = null) {')
    end = js.index('\n}', start) + 2
    js = js[:start] + 'function analysisOffer() { return null; }' + js[end:]
    js = replace_once(js, 'function buildView() {', 'function buildView() {\n\tif (!S.sim) return offlineBuildView();')
    js = replace_once(js, 'const p = S.now.probe, cur = S.current;',
                      'if (!S.sim) { out.replaceChildren(offlineBuildView(S.now.probe)); return; }\n\t\tconst p = S.now.probe, cur = S.current;')
    js = replace_once(js, 'const record = await buildRecord(p, r);',
                      'if (!S.sim) return;\n\tconst record = await buildRecord(p, r);')
    js = replace_once(js, 'async function main() {', OFFLINE_VIEW + '\nasync function main() {')
    js = replace_once(js, '\tconst m = location.hash.match(/radio=(\\w+)/);', '''\tconst offlineTask = new URLSearchParams(location.search).get("task");
	if (!S.sim && ["install", "backup", "restore"].includes(offlineTask)) S.task = offlineTask;
	const m = location.hash.match(/radio=(\\w+)/);''')
    app.write_text(js, encoding="utf-8")

    c7 = root / "static/js/flasher/c7000ui.js"
    js = c7.read_text(encoding="utf-8")
    js = replace_once(js, 'const store = (what, board = boardId()) => `c7000-${what}-${board}`;',
                      '''const store = (what, board = boardId()) =>
	`c7000-${what}-${board}${globalThis.document?.documentElement.dataset.kitHardware === "classic" ? "-classic" : ""}`;''')
    js = replace_once(js, 'diag.note(...crumbs.verify(p, good));', '''diag.note(...crumbs.verify(p, good));
		const installed = S().firmware?.manifest;
		if (!S().sim && ["install", "update"].includes(S().task) && good && installed?.git === p.git) {
			fetch("/offline/verified", { method: "POST", keepalive: true, headers: { "Content-Type": "application/json",
				"X-RadioFoundry-Workspace": document.querySelector('meta[name="rf-workspace-token"]')?.content || "" },
				body: JSON.stringify({ sha: installed.git_full, reported: p.git, codec: p.codec || null,
					hardware: document.documentElement.dataset.kitHardware }) }).catch(() => {});
		}''')
    start = js.index('\t\tif (["install", "update"].includes(S().task) && !S().fakeC7) {', js.index('const installed ='))
    end = js.index('\n\t\tif (good) await bringChannels', start)
    js = js[:start] + js[end:]
    js = replace_once(js, 'const dump = file.match.kind === "progmem";', '''const dump = file.match.kind === "progmem";
	const tag = Number(file.match.codec?.profile?.tag);
	if (radio.id === "dm32" && document.documentElement.dataset.kitHardware === "rf-b" && Number.isFinite(tag) && tag < 50)
		throw new c7.CodecError("This older stock firmware may disable reception on NRFB 050 hardware. Use this radio’s own backup or its matching stock firmware.", "unmapped");''')
    js = replace_once(js, '''h("p", {}, t("flash.c7.check.skip_text")), button(t("flash.c7.check.skip_button"), () => go({ skipFirmware: true }))) : null;''', '''
		h("p", {}, "Use a verified manufacturer's file for the codec to skip reading the radio’s program memory. The selected calibration and data backup options still apply."),
		filePicker("Use manufacturer firmware (.bin or .zip)", ".bin,.zip", preflightVendor),
		h("div", { class: "small", role: "status", id: "offline-vendor-status" })) : null;
	let pickingVendor = false;
	async function preflightVendor(file) {
		if (pickingVendor || c.reading) return;
		pickingVendor = true;
		const message = skip.querySelector("#offline-vendor-status");
		const picker = skip.querySelector("input[type=file]");
		message.textContent = "Checking codec data…";
		run.disabled = true;
		if (picker) picker.disabled = true;
		try {
			const opened = await openVendorFile(file.name, file.data, ctx.fb(), boardId());
			const chosen = opened.best?.match;
			if (chosen?.kind !== "codec" || !chosen.codec) {
				const detail = describeVendorFile(opened, ctx.fb(), boardId()).join(" ");
				throw new Error(detail || "This file does not contain a codec recognized for the DM-32UV.");
			}
			if (!out.isConnected) return;
			c.fileCodec = chosen.codec;
			message.textContent = "Codec verified. Reading only the selected backup data.";
			await go({ skipFirmware: true });
		} catch (error) {
			message.textContent = error.message;
			c.fileCodec = null;
			if (picker) picker.value = "";
		} finally {
			pickingVendor = false;
			if (!c.reading) run.disabled = false;
			if (picker) picker.disabled = false;
		}
	}''')
    js = replace_once(js, 'fileCodec: c.fileCodec, allowNone: S().c7none });', '''fileCodec: c.fileCodec, allowNone: S().c7none });
		if (c.skippedFirmware && c.fileCodec) c.decision = await c7.decide(C(), boardId(), { fileCodec: c.fileCodec });''')
    js = replace_once(js, 't(firstInstall ? "flash.c7.check.lead_first" : "flash.c7.check.lead_update")',
                      'firstInstall ? "Back up the original program memory, or use a manufacturer file to supply the voice codec." : t("flash.c7.check.lead_update")')
    js = replace_once(js, 't("flash.c7.check.only_copy")', '"Keep a stock recovery copy"')
    js = replace_once(js, 't("flash.c7.check.only_copy_text")',
                      '"Stock recovery needs a complete backup or the matching original firmware for this radio."')
    c7.write_text(js, encoding="utf-8")


OFFLINE_VIEW = '''/* Local workspace integration. Upstream flash and verification remain in the backend. */
function offlineBuildView(probe = null) {
	const out = h("div", { class: "flasher" });
	const status = h("div", { role: "status" });
	const commit = location.pathname.split("/")[2];
	const hardware = document.documentElement.dataset.kitHardware === "classic" ? "Standard RF" : "RF-B (NRFB 050)";
	const backup = probe ? h("label", { class: "toggle" },
		h("input", { type: "checkbox", checked: S.updateBackup !== false,
			onchange: (e) => { S.updateBackup = e.target.checked; S.c7want = null; } }),
		h("span", {}, h("b", {}, "Back up before updating"), h("span", { class: "why" }, "Save your firmware and radio data."))) : null;
	if (probe && S.updateBackup === undefined) S.updateBackup = true;
	const go = async () => {
		S.forward(null);
		status.textContent = "Verifying the saved image…";
		try {
			const local = (name) => fetch(`${ROOT}firmware/${name}`, { cache: "no-store" }).then((r) => {
				if (!r.ok) throw new Error("The saved firmware pair could not be read.");
				return r;
			});
			const [manifest, bytes] = await Promise.all([local("manifest.json").then((r) => r.json()), local("image.bin").then((r) => r.arrayBuffer())]);
			const image = new Uint8Array(bytes);
			if (manifest.git_full !== commit || manifest.codec?.included !== false) throw new Error("The saved image does not match this offline kit.");
			await verify(manifest, image, fb(), "dm32");
			if (!out.isConnected) return;
			S.firmware = { manifest, image, source: `Offline Full · ${manifest.git}`, origin: "offline", variant: "full" };
			next();
		} catch (error) {
			if (!out.isConnected) return;
			status.replaceChildren(notice(error.message, "bad"));
			S.forward(button("Retry", go, { primary: true }));
		}
	};
	S.forward(button("Continue", go, { primary: true }));
	out.append(panel(probe ? "Update RadioFoundry" : "Firmware for this install",
		h("dl", { class: "kv-list" },
			h("dt", {}, "Radio"), h("dd", {}, "Baofeng DM-32UV"),
			h("dt", {}, "Active radio profile"), h("dd", {}, hardware),
			probe ? [h("dt", {}, "Running build"), h("dd", {}, probe.git)] : null,
			h("dt", {}, "Saved build"), h("dd", {}, `Full · ${commit.slice(0, 8)}`)),
		h("p", {}, "This session uses the saved Full build. The DM-32UV selects RF setup A or B when it boots."), backup, status));
	return out;
}
'''


def artifact_url(job, key):
    value = urljoin(BUILD_API, job[key])
    url = urlsplit(value)
    if url.scheme != "https" or url.netloc != "api.radiofoundry.org" or not url.path.startswith("/v1/builds/"):
        raise ValueError("The build service returned an unexpected artifact address.")
    return value


def download_firmware(root, commit, progress):
    site = read(root / "data/site.json")
    features = sorted(board_for(root)["config"]["full"])
    result = json.loads(fetch(BUILD_API + "builds", {
        "board": "dm32", "ref": commit, "features": features, "options": {},
        "tool": "web", "tool_version": site["version"], "task": "install",
    }))
    deadline = time.monotonic() + 600
    while result["status"] in {"queued", "running"}:
        if time.monotonic() >= deadline:
            raise TimeoutError("The build service took too long. You can retry later.")
        job_id = result["id"]
        if not re.fullmatch(r"[a-zA-Z0-9-]+", job_id):
            raise ValueError("The build service returned an invalid job ID.")
        progress("Queued with RadioFoundry" if result["status"] == "queued" else "Compiling DM-32UV firmware")
        time.sleep(3)
        result = json.loads(fetch(BUILD_API + "builds/" + job_id))
    if result["status"] != "done":
        raise ValueError("RadioFoundry build failed. " + str(result.get("error", result["status"]))[:350])
    if result["commit"] != commit:
        raise ValueError("RadioFoundry returned a build for a different commit.")
    progress("Downloading the compiled image")
    firmware = root / "firmware"
    firmware.mkdir()
    (firmware / "manifest.json").write_bytes(fetch(artifact_url(result, "manifest")))
    (firmware / "image.bin").write_bytes(fetch(artifact_url(result, "image"), limit=2_000_000))


def verify(root, commit):
    manifest = read(root / "firmware/manifest.json")
    image = (root / "firmware/image.bin").read_bytes()
    board_info = read(root / "data/flash-boards.json")
    board = board_info["boards"]["dm32"]
    if (manifest["board"] != "dm32" or manifest["git_full"] != commit or not commit.startswith(manifest["git"])
            or manifest["variant"] != "full" or manifest["format"] != board_info["manifest_format"]):
        raise ValueError("The firmware manifest does not match this DM-32UV Full build.")
    if manifest["image"]["size"] != len(image) or manifest["image"]["sha256"] != digest(image):
        raise ValueError("The firmware failed its size or SHA-256 check.")
    ranges = manifest["ranges"]
    if len(ranges) != 1 or int(str(ranges[0]["addr"]), 0) != board["app_base"] or ranges[0]["size"] != len(image):
        raise ValueError("The manifest has an invalid DM-32UV flash range.")
    start = board["app_base"]
    if (not 0 < len(image) <= board["flash_end"] - start or manifest["codec"]["included"] is not False
            or manifest["codec"]["profile"] != board["codec"]["id"]
            or any(start < addr + size and start + len(image) > addr for addr, size in board["codec"]["windows"])):
        raise ValueError("The image would overlap the codec slot or uses an incompatible profile.")
    maps = board_info["c7000"]["codec_maps"]
    if "dm32-nrfb-050" not in maps:
        raise ValueError("The flasher snapshot has no codec map for NRFB 050.")
    site = read(root / "data/site.json")
    provenance = root / "flasher.json"
    if provenance.is_file():
        pinned = read(provenance)
        source = pinned.get("source")
        if (pinned.get("firmware") != commit or not isinstance(source, str) or not SHA.fullmatch(source)
                or not snapshot_matches(site, source)):
            raise ValueError("The flasher's recorded provenance does not match the firmware.")
    elif not snapshot_matches(site, commit):
        raise ValueError("The flasher snapshot and firmware have different commits.")
    return manifest


def write_sums(root, manifest):
    firmware = root / "firmware"
    manifest_hash = digest((firmware / "manifest.json").read_bytes())
    sums = f"{manifest['image']['sha256']}  image.bin\n{manifest_hash}  manifest.json\n"
    (firmware / "SHA256SUMS").write_text(sums, encoding="ascii")


def prepare(root, head, progress, source=None, seed=None):
    commit = head["sha"]
    progress("Saving the matching browser flasher")
    snapshot = download_site(root, commit)
    if source and snapshot != commit:
        raise ValueError("The source checkout does not match the published site.")
    progress("Downloading flasher scripts for " + snapshot[:8])
    copy_source(root, snapshot, source=source)
    if seed:
        (root / "firmware").mkdir()
        for name in ("image.bin", "manifest.json"):
            shutil.copyfile(seed / name, root / "firmware" / name)
    else:
        download_firmware(root, commit, progress)
    progress("Verifying firmware and locking the flasher to local files")
    adapt_site(root, snapshot)
    json_write(root / "flasher.json", {"source": snapshot, "firmware": commit})
    manifest = verify(root, commit)
    write_sums(root, manifest)
    json_write(root / "build.json", {**head, "prepared": timestamp(), "version": manifest["version"],
                                     "bytes": manifest["image"]["size"], "checksum": manifest["image"]["sha256"],
                                     "toolchain": manifest["toolchain"], "flasher_sha": snapshot})
