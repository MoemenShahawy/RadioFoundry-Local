const byId = (id) => document.getElementById(id);
const short = (sha) => sha?.slice(0, 8) || '—';
const moment = (iso) => iso ? new Intl.DateTimeFormat(undefined, { dateStyle: 'medium', timeStyle: 'short' }).format(new Date(iso)) : '';
const kitPath = (sha) => `/kit/${sha}`;
let view;
let timer;
let inventoryKey;
let activeChanges;
let settingsBusy = false;
const profiles = { classic: 'Standard RF', 'rf-b': 'RF-B · NRFB 050' };
const token = document.querySelector('meta[name="rf-workspace-token"]')?.content;

async function request(path, body) {
  const response = await fetch(`/offline/${path}`, body === undefined ? {} : {
    method: 'POST', headers: { 'Content-Type': 'application/json', 'X-RadioFoundry-Workspace': token || '' }, body: JSON.stringify(body),
  });
  const result = await response.json().catch(() => null);
  if (!response.ok || !result) throw new Error(result?.error || `The local launcher returned HTTP ${response.status}. Reopen RadioFoundry Local and retry.`);
  return result;
}

function workspaceMessage(message, tone = 'info') {
  const panel = byId('workspace-message');
  panel.hidden = !message;
  panel.textContent = message;
  panel.dataset.tone = tone;
}

function status(title, detail, tone) {
  byId('status-title').textContent = title;
  byId('status-detail').textContent = detail;
  byId('update-status').dataset.tone = tone || 'idle';
}

function link(label, href, className) {
  const element = document.createElement('a');
  element.textContent = label;
  element.href = href;
  if (className) element.className = className;
  return element;
}

function button(label, action) {
  const control = document.createElement('button');
  control.type = 'button';
  control.className = 'button outline';
  control.textContent = label;
  control.onclick = action;
  return control;
}

function detail(tag, text) {
  const el = document.createElement(tag);
  el.textContent = text;
  return el;
}

async function showChanges(sha) {
  activeChanges = sha;
  const dialog = byId('changes-dialog');
  const body = byId('changes-body');
  byId('changes-summary').textContent = 'Loading DM-32UV changes…';
  body.replaceChildren();
  if (!dialog.open) dialog.showModal();
  try {
    const changes = await request(`changes/${sha}`);
    if (activeChanges !== sha) return;
    const { base, head, relation, commit_count: count, commits, files } = changes;
    byId('changes-summary').textContent = `${short(base)} → ${short(head)} · ${count} DM-32UV ${count === 1 ? 'commit' : 'commits'}`;
    const note = relation !== 'ahead' ? `GitHub reports this comparison as ${relation}. Review the branch history before replacing the saved build.`
      : 'Includes DM-32UV changes and shared code that may affect this radio.';
    const compare = link('Open full diff on GitHub ↗', `https://github.com/RadioFoundry/RadioFoundry/compare/${base}...${head}`);
    compare.target = '_blank';
    compare.rel = 'noreferrer';
    body.append(detail('p', note), compare, detail('h3', 'Commits'));
    const entries = document.createElement('ul');
    entries.className = 'commit-list';
    for (const commit of commits) {
      const row = document.createElement('li');
      const [title, ...message] = commit.message.split('\n');
      const summary = link(`${short(commit.sha)} · ${title}`, `https://github.com/RadioFoundry/RadioFoundry/commit/${commit.sha}`);
      summary.target = '_blank';
      summary.rel = 'noreferrer';
      row.append(summary);
      if (message.join('').trim()) row.append(detail('p', message.join('\n').trim()));
      if (commit.files?.length) {
        const fileDetails = document.createElement('details');
        fileDetails.append(detail('summary', `Relevant files (${commit.files.length})`));
        const fileList = document.createElement('ul');
        fileList.className = 'file-list';
        for (const path of commit.files) fileList.append(detail('li', path));
        fileDetails.append(fileList);
        row.append(fileDetails);
      }
      entries.append(row);
    }
    body.append(entries);
    if (!commits.length && changes.complete_commits) body.append(detail('p', 'No DM-32UV changes were found.'));
    if (!changes.complete_commits) body.append(detail('p', 'GitHub did not provide file details for every commit. The list may be incomplete.'));
    else if (!changes.complete_files) body.append(detail('p', 'GitHub limited the combined file list. Each commit shows its relevant files.'));
    const changed = document.createElement('details');
    changed.append(detail('summary', `Changed files (${files.length}${changes.complete_files ? '' : '+'})`));
    const paths = document.createElement('ul');
    paths.className = 'file-list';
    for (const file of files) {
      const path = file.previous_filename ? `${file.previous_filename} → ${file.filename}` : file.filename;
      paths.append(detail('li', `${file.status} · ${path} · +${file.additions} −${file.deletions}`));
    }
    changed.append(paths);
    body.append(changed);
  } catch (error) {
    byId('changes-summary').textContent = error.message;
  }
}

function library(builds) {
  const rows = builds.map((build) => {
    const base = kitPath(build.sha);
    const row = document.createElement('div');
    row.className = 'build-row';
    const identity = document.createElement('div');
    const commit = document.createElement('strong');
    commit.textContent = `${short(build.sha)} · Full`;
    const title = document.createElement('p');
    title.textContent = build.title;
    identity.append(commit, title);
    const actions = document.createElement('div');
    actions.className = 'build-actions';
    actions.append(link('Firmware .bin', `${base}/firmware/image.bin?download`),
      link('Manifest .json', `${base}/firmware/manifest.json?download`),
      link('Open flasher', `${base}/flash/`, 'button outline'));
    if (build.has_changes) actions.prepend(button('Changelog', () => showChanges(build.sha)));
    row.append(identity, actions);
    return row;
  });
  if (!rows.length) {
    const empty = document.createElement('p');
    empty.textContent = 'No local builds yet. Check GitHub to prepare a build.';
    rows.push(empty);
  }
  byId('builds').replaceChildren(...rows);
}

function render(state) {
  const { builds, last_prepared: prepared, last_verified: verified, last_check: upstream, preferences, job } = state;
  const current = builds.find((build) => build.sha === prepared);
  const cached = builds.some((build) => build.sha === upstream?.sha);
  const running = Boolean(job?.running);
  if (!settingsBusy) {
    document.documentElement.dataset.theme = preferences.theme;
    byId('theme').value = preferences.theme;
  }
  byId('theme').disabled = settingsBusy;
  byId('change-hardware').disabled = settingsBusy;
  byId('quit').disabled = running;
  byId('app-version').textContent = state.version ? `· App ${state.version}` : '';
  byId('hardware-name').textContent = profiles[preferences.hardware];
  byId('recovery-note').textContent = preferences.hardware === 'rf-b'
    ? 'Keep this radio’s own backup or exact NRFB 050 firmware for stock recovery. Older 046–049 stock images can leave the RF-B receiver inoperative.'
    : 'Keep a backup and matching manufacturer firmware for this Standard RF radio. Store backups from different radios separately.';
  byId('prepared').textContent = short(current?.sha);
  byId('prepared-detail').textContent = current ? `Full · ${moment(current.prepared)}` : 'No offline build prepared.';
  byId('verified').textContent = short(verified?.sha);
  byId('verified-detail').textContent = verified ? `${moment(verified.date)}${verified.codec ? ` · ${verified.codec}` : ''}` : 'Recorded after a successful flash check.';
  byId('upstream').textContent = short(upstream?.sha);
  byId('upstream-detail').textContent = upstream ? `Checked ${moment(upstream.checked)}` : 'Check for a newer commit when online.';

  const open = byId('open-flasher');
  const practice = byId('open-practice');
  const backup = byId('open-backup');
  const radio = byId('radio-image');
  open.hidden = practice.hidden = backup.hidden = radio.hidden = !current;
  if (current) {
    open.href = `${kitPath(current.sha)}/flash/`;
    practice.href = `${open.href}#sim=dm32-stock`;
    backup.href = `${open.href}?task=backup`;
    const photo = `${kitPath(current.sha)}/static/img/radios/dm32.svg`;
    if (radio.getAttribute('src') !== photo) radio.src = photo;
  }

  byId('check').disabled = running;
  byId('prepare').hidden = running || !upstream || cached;
  const published = byId('prepare-published');
  published.hidden = running || !job?.published;
  if (!published.hidden) published.textContent = `Prepare published build · ${short(job.published.sha)}`;
  byId('view-changes').hidden = !upstream?.has_changes;
  if (running) status(job.stage, job.action === 'check' ? 'Reading the latest commit on main.' : 'Your saved builds are available while this runs.', 'working');
  else if (job?.published) status('The flasher site has a different build', job.error, 'error');
  else if (job?.error) status('Could not complete the request', job.error, 'error');
  else if (!upstream) status('Ready to check', 'Check GitHub when you have an internet connection. The saved flasher works offline.');
  else if (!cached) status('New upstream commit found', upstream.comparison_error ? `${upstream.title} · GitHub comparison was unavailable.` : upstream.title);
  else if (upstream.sha === verified?.sha) status('Latest build verified on your radio', upstream.title);
  else if (verified) status('Latest build is saved offline', `Your last verified radio build is ${short(verified.sha)}.`);
  else status('Latest build is saved offline', upstream.title);

  const key = builds.map(({ sha }) => sha).join(',');
  if (key !== inventoryKey) {
    library(builds);
    inventoryKey = key;
  }
}

async function sync() {
  clearTimeout(timer);
  try {
    view = await request('status');
    render(view);
    if (view.recovered_state && byId('workspace-message').hidden) {
      workspaceMessage('Damaged settings were saved in a recovery file. Your firmware library is available.');
    }
    if (view.job?.running) timer = setTimeout(sync, 850);
  } catch (error) {
    status('Workspace unavailable', error.message, 'error');
    workspaceMessage(error.message, 'error');
  }
}

async function act(action, body) {
  byId('check').disabled = byId('prepare').disabled = byId('prepare-published').disabled = true;
  try {
    await request(action, body);
    await sync();
  } catch (error) {
    status('Could not start the request', error.message, 'error');
    byId('check').disabled = false;
  } finally {
    byId('prepare').disabled = byId('prepare-published').disabled = false;
  }
}

async function saveSettings(values, successText) {
  if (!view || settingsBusy) return;
  settingsBusy = true;
  workspaceMessage('');
  byId('theme').disabled = byId('change-hardware').disabled = true;
  if (values.theme) document.documentElement.dataset.theme = values.theme;
  try {
    await request('preferences', values);
    workspaceMessage(successText);
  } catch (error) {
    workspaceMessage(error.message, 'error');
  } finally {
    settingsBusy = false;
    render(view);
    await sync();
  }
}

byId('check').addEventListener('click', () => act('check', {}));
byId('prepare').addEventListener('click', () => act('prepare', { sha: view.last_check.sha }));
byId('prepare-published').addEventListener('click', () => act('prepare', { sha: view.job.published.sha }));
byId('view-changes').addEventListener('click', () => showChanges(view.last_check.sha));
byId('theme').addEventListener('change', (event) => saveSettings({ theme: event.target.value }, 'Theme saved.'));
byId('change-hardware').addEventListener('click', () => {
  if (!view) return;
  const dialog = byId('hardware-dialog');
  const current = view.preferences.hardware;
  dialog.querySelector(`input[value="${current}"]`).checked = true;
  dialog.dataset.previous = current;
  dialog.showModal();
});
byId('cancel-hardware').addEventListener('click', () => byId('hardware-dialog').close());
byId('confirm-hardware').addEventListener('click', () => {
  const dialog = byId('hardware-dialog');
  const hw = dialog.querySelector('input:checked').value;
  dialog.close();
  if (hw !== dialog.dataset.previous) {
    saveSettings({ hardware: hw, confirm_from: dialog.dataset.previous }, `Radio profile set to ${profiles[hw]}.`);
  }
});
byId('close-changes').addEventListener('click', () => byId('changes-dialog').close());
byId('quit').addEventListener('click', async () => {
  if (!window.confirm('Quit the workspace? Finish any active radio operation before closing.')) return;
  try {
    await request('quit', {});
    document.querySelector('main').replaceChildren(detail('h1', 'Workspace closed'), detail('p', 'Launch RadioFoundry Local to open it again.'));
  } catch (error) {
    status('Could not quit', error.message, 'error');
  }
});
window.addEventListener('pageshow', sync);
window.addEventListener('focus', sync);
