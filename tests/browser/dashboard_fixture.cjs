#!/usr/bin/env node
'use strict';
// Disposable dashboard API. No engine starts and no family files are read or changed.
const http = require('node:http');
const fs = require('node:fs');
const path = require('node:path');
const source = path.resolve(__dirname, '..', '..');
const scenarios = ['unconfigured', 'offline-vault', 'confirmed', 'preparing', 'collection-error', 'unshared', 'recovery', 'missing-storage', 'new-receiver', 'ready-receiver'];
function statusFor(scenario) {
  const status = {
    device_id: 'phone', device_name: 'Practice phone', engine_ready: true,
    syncslop_root: '/disposable/syncslop', runtime_error: null,
    collections: [{id: 'photos', root: '/disposable/camera', mode: 'vault', sender_bridge: false, excludes: [], archive_targets: ['laptop']}],
    peers: {laptop: {name: 'Family laptop', pending: 0, received: 0, applied: 0, waiting: false, error: null, unshared_collections: []}},
    progress: {photos: {phase: 'idle', scanned: 1, changed: 1}}, paused: {photos: false},
    pending_apply: 0, archive_pending_count: 0, archive_discovery_pending_count: 0, archive_discovery_unavailable_count: 0,
    archive_captured_count: 1, archive_archived_count: 1, archive_targets_pending: {}, archive_count: 0,
    bridge_bytes: 0, trash: [], trash_count: 0, conflicts: [], conflict_count: 0,
    held_deletions: [], held_deletion_count: 0, errors: {}, local_errors: {}, vault_sources: []
  };
  if (scenario === 'unconfigured') {
    status.collections[0].archive_targets = [];
    status.collections[0].sender_bridge = true;
    status.archive_archived_count = 0;
  } else if (scenario === 'offline-vault') {
    Object.assign(status.peers.laptop, {error: 'ConnectionRefusedError', failures: 1, pending: 2, waiting: true});
    status.pending_apply = 1;
    status.errors.laptop = 'ConnectionRefusedError';
    status.archive_pending_count = 3;
    status.archive_discovery_pending_count = 2;
    status.archive_archived_count = 0;
    status.archive_targets_pending = {laptop: 3};
  } else if (scenario === 'preparing') {
    status.progress.photos.phase = 'scanning';
    status.archive_captured_count = status.archive_archived_count = 0;
  } else if (scenario === 'collection-error') {
    status.archive_pending_count = 1;
    status.archive_archived_count = 0;
    status.archive_targets_pending = {laptop: 1};
    status.local_errors['archive-scan:photos'] = 'Camera/private: Permission denied. Retrying automatically.';
  } else if (scenario === 'unshared') {
    status.collections[0].mode = 'sync';
    status.collections[0].archive_targets = [];
    status.archive_captured_count = status.archive_archived_count = 0;
    status.peers.laptop.unshared_collections = ['photos'];
  } else if (scenario === 'recovery') {
    status.collections[0].mode = 'sync';
    status.conflicts = [{collection: 'photos', path: 'holiday.jpg', versions: [
      {id: 'phone-version', origin: 'phone', kind: 'file', size: 100, here: true, saved_at: 1795650000},
      {id: 'laptop-version', origin: 'laptop', kind: 'file', size: 200, here: false, saved_at: 1795659000}]}];
    status.conflict_count = 1;
    status.held_deletions = [{id: 'batch', collection: 'photos', deletions: [{path: 'review-this.jpg'}]}];
    status.trash = [{id: 'trash-photo', collection: 'photos', path: 'occupied.jpg', size: 100, deleted_at: 1795659000, expires_at: 1798251000}];
    status.trash_count = 1;
  } else if (scenario === 'missing-storage') {
    status.engine_ready = false;
    status.runtime_error = 'Reconnect the camera storage card.';
  } else if (scenario.endsWith('receiver')) {
    status.collections = [];
    status.progress = status.paused = {};
    status.archive_captured_count = status.archive_archived_count = 0;
    if (scenario === 'ready-receiver') status.vault_sources = ['laptop'];
  }
  return status;
}
function startFixture(port = 0) {
  let current = statusFor('unconfigured'), currentScenario = 'unconfigured', nextJob = 0;
  const actions = [], jobs = new Map();
  const server = http.createServer(async (request, response) => {
    const url = new URL(request.url, 'http://localhost');
    function json(value, code = 200) {response.writeHead(code, {'Content-Type': 'application/json', 'Cache-Control': 'no-store'}); response.end(JSON.stringify(value));}
    let body = '';
    for await (const chunk of request) body += chunk;
    const data = body ? JSON.parse(body) : {};
    if (url.pathname === '/fixture/scenario') {
      if (request.method === 'POST') {
        if (!scenarios.includes(data.scenario)) return json({error: 'Unknown fixture scenario'}, 400);
        currentScenario = data.scenario; current = statusFor(currentScenario); actions.length = 0;
      }
      return json({scenario: currentScenario, scenarios});
    }
    if (url.pathname === '/fixture/actions') return json(actions);
    if (url.pathname === '/api/status') return json(current);
    if (url.pathname === '/api/actions') {
      actions.push(data); const id = String(++nextJob);
      let result = {}, state = 'done';
      if (data.action === 'settings.save') Object.assign(current, data.args);
      if (data.action === 'trash.restore') {
        if (!data.args.target) {state = 'failed'; result = {message: 'Restore target already exists; choose a new path'};}
        else result = {restored: data.args.target};
      }
      if (data.action === 'conflict.resolve') {current.conflicts = []; current.conflict_count = 0;}
      if (data.action === 'sync.pause' || data.action === 'sync.resume') {
        const ids = data.args.collection ? [data.args.collection] : current.collections.map(folder => folder.id);
        for (const id of ids) current.paused[id] = data.action === 'sync.pause';
      }
      jobs.set(id, {state, result}); return json({id});
    }
    if (url.pathname.startsWith('/api/jobs/')) return json(jobs.get(url.pathname.split('/').pop()));
    if (url.pathname === '/api/archive-outbox') {
      const pending = current.archive_pending_count;
      return json({total: current.archive_captured_count, captured_count: current.archive_captured_count, discovery_total: current.archive_discovery_pending_count,
        discovery_records: current.archive_discovery_pending_count ? [{path: 'camera/new-photo.jpg', size: 512, state: 'pending'}] : [],
        records: current.archive_captured_count ? [{id: 'archive-one', path: 'holiday.jpg', size: 100, captured_at: 1795659000, source: 'phone', collection: 'photos', version_id: 'version-one', digest: 'a'.repeat(64), sender_bridge: current.collections[0]?.sender_bridge, targets: current.collections[0]?.archive_targets.length ? {laptop: {state: pending ? 'pending' : 'archived', received_at: pending ? null : 1795659020}} : {}}] : []});
    }
    if (url.pathname === '/api/archives') return currentScenario === 'offline-vault' && url.searchParams.get('peer') ? json({message: 'Family laptop is offline'}, 503) : json({records: [], total: 0});
    if (url.pathname === '/' || url.pathname === '/peer_dashboard.html') {
      const toolbar = `<aside style="padding:12px 6%;background:#fff0cc;border-bottom:1px solid #c9b881"><label style="margin:0">Practice dashboard — generated data only <select id="fixture-scenario" style="max-width:320px">${scenarios.map(name => `<option${name === currentScenario ? ' selected' : ''}>${name}</option>`).join('')}</select></label></aside><script>document.querySelector('#fixture-scenario').addEventListener('change',async event=>{await fetch('/fixture/scenario',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({scenario:event.target.value})});location.reload();});</script>`;
      response.writeHead(200, {'Content-Type': 'text/html', 'Cache-Control': 'no-store'});
      return response.end(fs.readFileSync(path.join(source, 'peer_dashboard.html'), 'utf8').replace('</body>', toolbar + '</body>'));
    }
    const types = {'/peer_dashboard.js': 'application/javascript', '/peer_dashboard.css': 'text/css'};
    if (types[url.pathname]) {response.writeHead(200, {'Content-Type': types[url.pathname]}); return response.end(fs.readFileSync(path.join(source, url.pathname)));}
    json({error: 'Fixture route not found'}, 404);
  });
  return new Promise(resolve => server.listen(port, '127.0.0.1', () => resolve({server, url: 'http://127.0.0.1:' + server.address().port, actions,
    setScenario(name) {if (!scenarios.includes(name)) throw Error(name); currentScenario = name; current = statusFor(name); actions.length = 0;},
    status() {return current;}})));
}
module.exports = {startFixture};
if (require.main === module) startFixture(Number(process.argv[2]) || 18791).then(fixture => console.log('Disposable dashboard fixture: ' + fixture.url));
