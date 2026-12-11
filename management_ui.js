'use strict';
window.SyncslopManage = (() => {
  const byId = id => document.getElementById(id);
  let session = {authenticated: false}, snapshot = null, editor = null, initial = null;
  const element = (tag, text, className) => {
    const node = document.createElement(tag);
    if (text != null) node.textContent = text;
    if (className) node.className = className;
    return node;
  };
  function message(text) { byId('management-message').textContent = text; }
  async function post(path, value, authenticated = true) {
    const response = await fetch(path, {method: 'POST', headers: {'Content-Type': 'application/json',
      ...(authenticated ? {'X-Syncslop-CSRF': session.csrf || ''} : {})}, body: JSON.stringify(value)});
    const result = await response.json();
    if (!response.ok) {
      if (response.status === 401) {session = {authenticated: false}; render(snapshot);}
      throw Error(result.error || 'The operation could not be completed');
    }
    return result;
  }
  const ready = device => session.authenticated && snapshot?.management?.devices?.[device]?.report?.available &&
    !snapshot.management.devices[device].stale;
  function button(parent, label, action, disabled) {
    const node = element('button', label); node.type = 'button'; node.disabled = !!disabled;
    node.addEventListener('click', async () => {
      node.disabled = true;
      try {await action();} catch (error) {message(error.message);} finally {render(snapshot);}
    });
    parent.append(node); return node;
  }
  function render(value) {
    if (value) snapshot = value;
    if (session.authenticated && Date.now() >= session.expires_at * 1000) session = {authenticated: false};
    byId('session-status').textContent = session.authenticated ?
      'Signed in from your ' + session.device + '. Session expires at ' + new Date(session.expires_at * 1000).toLocaleTimeString() + '.' :
      'Open this dashboard from the phone app’s Open dashboard button or the laptop’s Syncslop shortcut to make changes.';
    byId('sign-out').hidden = !session.authenticated;
    byId('management-devices').replaceChildren();
    for (const device of ['laptop', 'phone']) {
      const entry = snapshot?.management?.devices?.[device], report = entry?.report;
      const section = element('div', null, 'control-device');
      section.append(element('h3', device === 'phone' ? 'Phone sync' : 'Laptop sync'));
      section.append(element('p', !report ? 'Upgrade the companion to connect management.' : entry.stale ?
        'Management connection is stale.' : !report.available ? report.error || 'Waiting for the existing sync worker.' :
        `${report.running ? 'Sync running' : 'Sync stopped'} · Agent ${report.agent_version}`, 'subtle'));
      if (report?.available && report.error) section.append(element('p', report.error, 'message'));
      const actions = element('div', null, 'actions');
      const pending = snapshot?.management?.commands?.some(command => command.device === device && command.status === 'pending');
      const changing = snapshot?.settings_change && !['completed', 'failed'].includes(snapshot.settings_change.phase);
      const disabled = !ready(device) || pending || changing;
      for (const [label, action] of [['Start sync', 'start'], ['Stop sync', 'stop'], ['Restart', 'restart'], ['Update sync agent', 'update']]) {
        button(actions, label, async () => {
          await post('/api/manage', {device, action, args: {}});
          message(label + ' requested for the ' + device + '. The companion receives it within a minute.');
          if (window.refresh) await window.refresh();
        }, disabled || action === 'start' && report?.running || action === 'stop' && !report?.running);
      }
      button(actions, 'Folders and rules', () => openEditor(device), disabled || (report?.agent_version || 0) < 15);
      section.append(actions);
      for (const [name, folder] of Object.entries(report?.collections || {})) {
        if (folder.mode !== 'direct') continue;
        const line = element('p', null, 'queue-foot');
        line.textContent = folder.trash ? `${name}: trash on this device · 30 days · ${folder.trash.entries} entries · ${folder.trash.root}` :
          `${name}: update the sync agent to enable local trash.`;
        section.append(line);
      }
      byId('management-devices').append(section);
    }
    const history = byId('management-history'); history.replaceChildren();
    const setups = byId('initial-sync-controls'); setups.replaceChildren();
    for (const [name, state] of Object.entries(snapshot?.first_sync || {})) {
      if (state.configured) continue;
      button(setups, 'Set up first sync: ' + name, () => {
        initial = {collection: name, expected_configs: {}};
        const lines = [name];
        for (const device of ['laptop', 'phone']) {
          const report = snapshot.management.devices[device].report, folder = report.collections[name];
          initial.expected_configs[device] = report.config_sha256;
          lines.push(`${device}: ${folder.root}`, 'Excluded: ' + (folder.exclude.join(', ') || 'none'));
        }
        byId('initial-sync-summary').textContent = lines.join('\n');
        byId('initial-sync-confirm').checked = false;
        byId('initial-sync-error').textContent = '';
        byId('initial-sync-dialog').showModal();
      }, !['laptop', 'phone'].every(device => ready(device) && snapshot.management.devices[device].report.running) ||
        snapshot?.settings_change && snapshot.settings_change.phase !== 'completed');
    }
    for (const command of snapshot?.management?.commands || []) {
      history.append(element('p', `${command.device} · ${command.action} · ${command.status}${command.error ? ' · ' + command.error : ''}`, 'queue-foot'));
    }
    const change = snapshot?.settings_change;
    const state = byId('settings-status'); state.replaceChildren();
    if (change && (change.phase !== 'completed' || change.first_sync)) {
      state.append(element('p', `${change.first_sync ? 'First sync' : 'Folder change'}: ${change.phase}. ${change.error ||
        (change.phase === 'completed' ? 'Both folders have verified copies. Initial deletions stayed disabled.' : 'Affected collections wait until both devices are ready.')}`, 'message'));
      if (change.phase === 'failed') {
        button(state, 'Retry initial sync', async () => {
          await post('/api/settings/retry', {id: change.id}); message('Initial sync checks requested again.');
        }, !session.authenticated);
        if (change.can_restore) button(state, 'Restore previous settings', async () => {
          await post('/api/settings/cancel', {id: change.id}); message('Restoring the previous folder paths and rules on both devices.');
        }, !session.authenticated);
      }
    }
    document.querySelectorAll('[data-approval]').forEach(node => {
      node.disabled = !session.authenticated || snapshot?.settings_change && snapshot.settings_change.phase !== 'completed';
    });
  }
  function attachApproval(parent, plan, collection) {
    const area = element('div', null, 'approval');
    area.append(element('p', 'You can approve now. Sync waits for both devices to verify the files and protect recoverable copies in local trash before applying deletions.', 'subtle'));
    const label = element('label');
    const checked = element('input'); checked.type = 'checkbox';
    label.append(checked, document.createTextNode(' I reviewed these ' + plan.deletions.length + ' paths and destination devices.'));
    area.append(label);
    const action = button(area, 'Approve this deletion plan', async () => {
      if (!checked.checked) throw Error('Review the paths and check the confirmation first.');
      if (!confirm(`Move the displayed ${plan.deletions.length} entries out of the synced folders and retain them in local trash for 30 days?`)) return;
      await post('/api/approve', {collection, plan_id: plan.plan_id, plan_sha256: plan.plan_sha256, confirm: plan.plan_id});
      message('This plan is approved. Sync will verify the files again before applying it.');
      checked.checked = false;
      if (window.refresh) await window.refresh();
    }, !session.authenticated);
    action.dataset.approval = 'yes'; action.dataset.collection = collection;
    parent.append(area); render(snapshot);
  }
  function openEditor(device) {
    const report = snapshot.management.devices[device].report;
    editor = {device, digest: report.config_sha256, folders: report.collections};
    byId('folder-choice').replaceChildren();
    for (const [name, folder] of Object.entries(editor.folders)) {
      if (folder.mode === 'direct') {const option = element('option', name); option.value = name; byId('folder-choice').append(option);}
    }
    byId('folder-device').textContent = device === 'phone' ? 'Phone folders and rules' : 'Laptop folders and rules';
    byId('settings-review').hidden = true; byId('settings-edit').hidden = false;
    fillEditor(); byId('folder-dialog').showModal();
  }
  function fillEditor() {
    const folder = editor.folders[byId('folder-choice').value];
    if (!folder) return;
    byId('folder-root').value = folder.root;
    byId('folder-rules').value = folder.exclude.join('\n');
    byId('folder-confirm').checked = false;
    byId('folder-error').textContent = '';
  }
  byId('folder-choice').addEventListener('change', fillEditor);
  byId('review-settings').addEventListener('click', () => {
    const name = byId('folder-choice').value, original = editor.folders[name];
    const root = byId('folder-root').value;
    const exclude = byId('folder-rules').value.split('\n').map(rule => rule.replace(/\r$/, '')).filter(rule => rule.length);
    if (root === original.root && JSON.stringify([...exclude].sort()) === JSON.stringify([...original.exclude].sort())) {
      byId('folder-error').textContent = 'There are no changes to apply.'; return;
    }
    editor.args = {expected_config: editor.digest, collections: {[name]: {root, exclude}}};
    byId('settings-review-summary').textContent = `${name} on ${editor.device}\nFolder: ${original.root} → ${root}\nExclusion rules: ${original.exclude.length} → ${exclude.length}. Rules apply to both devices.`;
    byId('settings-edit').hidden = true; byId('settings-review').hidden = false;
  });
  byId('edit-settings').addEventListener('click', () => {byId('settings-edit').hidden = false; byId('settings-review').hidden = true;});
  byId('apply-settings').addEventListener('click', async () => {
    if (!byId('folder-confirm').checked) {byId('folder-error').textContent = 'Confirm the initial sync before applying.'; return;}
    const action = byId('apply-settings'); action.disabled = true;
    try {
      await post('/api/settings', {device: editor.device, args: editor.args});
      byId('folder-dialog').close(); message('Folder change requested. Initial sync checks will run with the affected collection paused.');
      if (window.refresh) await window.refresh();
    } catch (error) {byId('folder-error').textContent = error.message;} finally {action.disabled = false;}
  });
  byId('close-folder').addEventListener('click', () => byId('folder-dialog').close());
  byId('close-initial-sync').addEventListener('click', () => byId('initial-sync-dialog').close());
  byId('apply-initial-sync').addEventListener('click', async () => {
    if (!byId('initial-sync-confirm').checked) {
      byId('initial-sync-error').textContent = 'Review both folders and confirm before starting.'; return;
    }
    const action = byId('apply-initial-sync'); action.disabled = true;
    try {
      await post('/api/initial-sync', {...initial, confirm: initial.collection});
      byId('initial-sync-dialog').close(); message('First sync started. Missing files are copied; initial deletions are disabled.');
      if (window.refresh) await window.refresh();
    } catch (error) {byId('initial-sync-error').textContent = error.message;} finally {action.disabled = false;}
  });
  byId('sign-out').addEventListener('click', async () => {
    try {await post('/api/logout', {}); session = {authenticated: false}; render(snapshot);} catch (error) {message(error.message);}
  });
  async function init() {
    try {
      const fragment = new URLSearchParams(location.hash.slice(1));
      const back = byId('back-to-device');
      if (fragment.has('login')) sessionStorage.removeItem('deviceAppReturn');
      const target = fragment.get('return') || sessionStorage.getItem('deviceAppReturn') || '';
      if (back && /^http:\/\/127\.0\.0\.1:[0-9]{1,5}\/$/.test(target)) {
        const port = Number(target.split(':').pop().slice(0, -1));
        if (port > 0 && port <= 65535) {
          sessionStorage.setItem('deviceAppReturn', target);
          back.href = target;
          back.hidden = false;
        }
      }
      if (fragment.has('login')) {
        const ticket = fragment.get('login'); history.replaceState({}, '', location.pathname + location.search);
        session = await post('/api/web-login', {ticket}, false);
      } else session = await (await fetch('/api/session', {cache: 'no-store'})).json();
      render(snapshot);
    } catch (error) {message(error.message); render(snapshot);}
  }
  window.addEventListener('hashchange', () => {
    if (new URLSearchParams(location.hash.slice(1)).has('login')) init();
  });
  init();
  return {render, attachApproval};
})();
