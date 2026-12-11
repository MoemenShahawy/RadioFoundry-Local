const profile = document.getElementById('offline-radio-profile');
if (profile) {
  const active = document.documentElement.dataset.kitHardware === 'classic' ? 'Standard RF' : 'RF-B · NRFB 050';
  profile.textContent = `DM-32UV / ${active}`;
}
