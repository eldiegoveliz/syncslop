"""Small, content-free sync status shared by dashboard and device apps."""
import datetime
import json
import sqlite3
import time
from pathlib import Path

ERROR_TEXT = {
    'directory': 'Reconciling folder contents before deletion',
    'changing': 'Waiting for a changing file to settle',
    'space': 'Storage is full; waiting for free space',
    'permission': 'A file needs access permission',
    'connection': 'Waiting for a device connection',
    'blocked': 'Some changes need review',
    'retrying': 'Retrying changes that could not finish',
}


def sync_status(work, controls, snapshot, now=None):
    now = time.time() if now is None else now
    work = Path(work)
    devices = {}
    for name in ('phone', 'laptop'):
        item = snapshot.get('management', {}).get('devices', {}).get(name, {})
        report = item.get('report', {})
        devices[name] = {'online': bool(not item.get('stale', True) and report.get('running')
                                       and not report.get('error'))}
    result = {'version': 1, 'state': 'unknown', 'title': 'Checking sync',
              'detail': 'Waiting for verified sync status', 'sampled_at': int(now),
              'last_success_at': None, 'pending_checks': 0, 'retrying_paths': 0,
              'collections': [], 'devices': devices}
    try:
        sampled = datetime.datetime.fromisoformat(snapshot['sampled_at']).timestamp()
        if now - sampled > 45 or sampled > now + 30:
            result.update(title='Sync status unavailable', detail='The server status is out of date')
            return result
        db = sqlite3.connect(f'file:{work / "scheduler.sqlite"}?mode=ro', uri=True, timeout=2)
        try:
            pending = dict(db.execute('SELECT collection,count(*) FROM pending_paths GROUP BY collection'))
            tables = {x[0] for x in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            progress = {r[0]:r[1:] for r in db.execute('SELECT * FROM sync_progress')} if 'sync_progress' in tables else {}
            failures = {}
            if 'path_failures' in tables:
                for name, count, attempts, kind in db.execute('''SELECT f.collection,count(*),max(f.attempts),f.kind
                        FROM path_failures f JOIN pending_paths p USING(collection,path)
                        GROUP BY f.collection,f.kind'''):
                    failures.setdefault(name, []).append((count, attempts, kind))
            ignored = sum(r[0] for r in db.execute('SELECT count(*) FROM ignored_large_files')) if 'ignored_large_files' in tables else 0
        finally:
            db.close()
        paused_path = Path(controls) / 'paused-collections.json'
        paused = json.loads(paused_path.read_bytes()) if paused_path.exists() else []
        for collection in snapshot.get('collections') or []:
            name = collection['name']
            if name == 'edge-test':
                continue
            row = progress.get(name)
            last_success = row[2] if row else None
            if last_success is None:
                # Existing installations have durable verified reports predating
                # progress instrumentation. Only completed convergence counts.
                for path in (work / 'collections' / name / 'runs').glob('*/report.json'):
                    if json.loads(path.read_bytes()).get('status') == 'converged':
                        last_success = max(last_success or 0, path.stat().st_mtime)
            problems = failures.get(name, [])
            count = pending.get(name, 0)
            retrying = sum(x[0] for x in problems)
            hold = collection.get('hold')
            needs_approval = bool(hold and not hold.get('approval_present'))
            state = 'syncing' if count else 'up_to_date' if last_success else 'unknown'
            error = None
            if problems:
                worst = max(problems, key=lambda x:x[1])
                state = 'attention' if worst[1] >= 3 or worst[2] in ('space','permission','blocked') else 'retrying'
                error = ERROR_TEXT.get(worst[2], ERROR_TEXT['retrying'])
            if count and last_success and now - last_success > 900:
                state, error = 'attention', 'No verified progress in the last 15 minutes; retries continue'
            if needs_approval:
                state, error = 'attention', 'Deletion approval is needed'
            if name in paused:
                state, error = 'paused', 'This folder is paused'
            result['collections'].append({'name': name, 'state': state,
                'pending_checks': count, 'retrying_paths': retrying,
                'last_success_at': int(last_success) if last_success else None,
                'last_error': error})
        result['pending_checks'] = sum(c['pending_checks'] for c in result['collections'])
        result['retrying_paths'] = sum(c['retrying_paths'] for c in result['collections'])
        successes = [c['last_success_at'] for c in result['collections'] if c['last_success_at']]
        result['last_success_at'] = max(successes) if successes else None
        services = {s['name']:s['state'] for s in snapshot.get('services') or []}
        if services.get('bridge-scheduler') != 'active' or services.get('bridge-queue') != 'active':
            result.update(state='attention', title='Sync service needs attention', detail='The server sync service is not running')
        elif not all(d['online'] for d in devices.values()):
            missing = ' and '.join(n for n,d in devices.items() if not d['online'])
            result.update(state='waiting', title='Waiting for ' + missing, detail='Sync will continue when both devices are connected')
        elif not result['collections']:
            pass
        else:
            order = ['attention','paused','retrying','unknown','syncing','up_to_date']
            state = min((c['state'] for c in result['collections']), key=order.index)
            titles = {'attention':'Some changes need attention','paused':'Sync is paused',
                      'retrying':'Sync is retrying some changes','unknown':'Checking sync',
                      'syncing':'Sync is catching up','up_to_date':'Sync is up to date'}
            detail = f"{result['pending_checks']:,} queued change checks"
            if state == 'up_to_date':detail = 'All synced folders have no pending changes'
            if result['retrying_paths']:detail += f" · {result['retrying_paths']:,} awaiting retry; other files continue"
            elif state in ('attention','paused'):detail = next((c['last_error'] for c in result['collections'] if c['last_error']), detail)
            if ignored:detail += f' · {ignored} large files excluded'
            result.update(state=state,title=titles[state],detail=detail)
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error):
        result.update(state='unknown',title='Sync status unavailable',detail='Waiting for a fresh sync status')
    return result
