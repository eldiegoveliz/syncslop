"""Small, content-free sync status shared by dashboard and device apps."""
import datetime
import json
import re
import sqlite3
import time
from pathlib import Path

CONNECTION_TEXT = {
    'connection': 'Waiting for a device file transfer. Sync will retry automatically.',
    'connection-laptop': 'Waiting for the laptop to complete a file transfer. Sync will retry automatically.',
    'connection-phone': 'Waiting for the phone to complete a file transfer. Sync will retry automatically.',
}

# An idle worker sends nothing, so silence shorter than this is normal.
QUIET_WORKER_SECONDS = 86400

# Retries back off from 5 seconds to 15 minutes, reaching this after about 20.
PERSISTENT_ATTEMPTS = 8

ERROR_TEXT = {
    'directory': 'Reconciling folder contents before deletion',
    'changing': 'Waiting for a changing file to settle',
    'space': 'Storage is full; waiting for free space',
    'permission': 'A file needs access permission',
    **CONNECTION_TEXT,
    'blocked': 'Some changes need review',
    'retrying': 'Retrying changes that could not finish',
}


def review_detail(directory, hold, now):
    """Only a verified run can identify a completed batch. Never expose its paths."""
    plan = hold.get('plan_id', '')
    count = hold.get('guard', {}).get('delete_entries')
    if not isinstance(plan, str) or not re.fullmatch('[a-f0-9]{32}', plan):
        return 'Deletion approval is needed'
    label = f"batch {plan[:8]}"
    if type(count) is int:
        label += f" ({count} items)" if count != 1 else " (1 item)"
    message = 'Review ' + label
    latest = 0
    for path in (directory / 'runs').glob('*/report.json'):
        try:
            info = path.stat()
            if (path.is_symlink() or path.parent.is_symlink() or info.st_size > 2_000_000
                    or info.st_mtime <= latest or not 0 <= now - info.st_mtime <= 86400):
                continue
            run = json.loads(path.read_bytes())
            previous = run['approved_plan']['plan_id']
            if (run['status'] == 'converged' and run['verified'] and run['summary']['delete'] > 0
                    and re.fullmatch('[a-f0-9]{32}', previous) and previous != plan):
                latest = info.st_mtime
                message = f"Batch {previous[:8]} completed. Review new {label}."
        except (KeyError, OSError, TypeError, ValueError):
            continue
    return message


def sync_status(work, controls, snapshot, now=None):
    now = time.time() if now is None else now
    work = Path(work)
    devices, confirmed = {}, set()
    for name in ('phone', 'laptop'):
        item = snapshot.get('management', {}).get('devices', {}).get(name, {})
        report = item.get('report', {})
        last_transfer = ((snapshot.get('queue') or {}).get('worker_activity') or {}).get('agent-' + name)
        recent_transfer = last_transfer is not None and 0 <= now - last_transfer <= 180
        healthy_report = not item.get('stale', True) and report.get('running') and not report.get('error')
        transfer_is_newer = recent_transfer and last_transfer >= item.get('received_at', 0)
        # An authenticated app poll confirms connectivity, even when optional
        # diagnostics are disabled. Only the worker can confirm file activity.
        poll = snapshot.get('sync_status_clients', {}).get(name)
        app_recent = poll is not None and 0 <= now - poll <= 120
        worker_recent = bool(healthy_report or transfer_is_newer)
        if worker_recent or last_transfer is not None and 0 <= now - last_transfer <= QUIET_WORKER_SECONDS:
            confirmed.add(name)
        devices[name] = {'online': worker_recent or app_recent,
                         'app_recent': app_recent, 'worker_recent': worker_recent}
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
            pending, oldest_ready = {}, {}
            for name, count, ready_at in db.execute(
                    'SELECT collection,count(*),min(ready_at) FROM pending_paths GROUP BY collection'):
                pending[name], oldest_ready[name] = count, ready_at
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
            if count and row and row[3] in CONNECTION_TEXT:
                state, error = 'retrying', CONNECTION_TEXT[row[3]]
            if problems:
                worst = max(problems, key=lambda x:x[1])
                # Ordinary retries resolve themselves. Ask for help only when
                # the user can act, or when backoff has clearly not worked.
                stuck = [x for x in problems if x[2] in ('space','permission','blocked')
                         or x[1] >= PERSISTENT_ATTEMPTS and x[2] != 'changing']
                if stuck:
                    worst = max(stuck, key=lambda x:x[1])
                state = 'attention' if stuck else 'retrying'
                error = ERROR_TEXT.get(worst[2], ERROR_TEXT['retrying'])
            # A quiet folder has an old last success. Only work that has itself
            # been ready for 15 minutes shows that sync has stalled.
            if (count and last_success and now - last_success > 900
                    and now - oldest_ready[name] > 900 and not hold):
                state = 'attention'
                error = error or 'No verified sync progress in the last 15 minutes'
            if needs_approval:
                state, error = 'attention', review_detail(work / 'collections' / name, hold, now)
            elif hold and not error:
                state, error = 'syncing', 'Approval saved. Waiting for both devices to finish.'
            if name in paused:
                state, error = 'paused', 'This folder is paused'
            result['collections'].append({'name': name, 'state': state,
                'pending_checks': count, 'retrying_paths': retrying,
                'last_success_at': int(last_success) if last_success else None,
                'review': ('required' if needs_approval else 'approved') if hold else None,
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
                      'syncing':'Sync is catching up','up_to_date':'Devices connected and in sync'}
            detail = f"{result['pending_checks']:,} queued change checks"
            if state == 'up_to_date':detail = 'All your folders are up to date'
            if state in ('attention', 'paused', 'retrying'):
                detail = next((c['last_error'] for c in result['collections']
                               if c['state'] == state and c['last_error']), detail)
            review = next((c for c in result['collections']
                           if c['state'] == 'attention' and c['review'] == 'required'), None)
            if review:
                detail = review['name'] + ' · ' + review['last_error']
            if result['retrying_paths']:
                detail += f" · {result['retrying_paths']:,} paths awaiting retry"
            if ignored:detail += f' · {ignored} large files excluded'
            unconfirmed = [name for name in devices if name not in confirmed]
            if unconfirmed and state in ('up_to_date', 'syncing', 'retrying'):
                result.update(state='waiting', title='Devices connected',
                              detail='No files exchanged with ' + ' and '.join(unconfirmed)
                              + ' in the last day. New changes will sync automatically.')
            else:
                result.update(state=state,title=titles[state],detail=detail)
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error):
        result.update(state='unknown',title='Sync status unavailable',detail='Waiting for a fresh sync status')
    return result


def recent_deliveries(queue):
    """Return file deliveries only, excluding control messages and device reports."""
    uri = (Path(queue) / 'state/bridge.sqlite').resolve().as_uri() + '?mode=ro'
    db = sqlite3.connect(uri, uri=True, timeout=1)
    try:
        rows = db.execute("""
            SELECT path, source, destination, size, state, unixepoch(created_at),
                   unixepoch(acknowledged_at) FROM
            (SELECT * FROM transfers ORDER BY rowid DESC LIMIT 8192)
            WHERE path LIKE 'staging/%/%'
              AND (source,destination) IN (('agent-phone','agent-laptop'),('agent-laptop','agent-phone'))
            ORDER BY created_at DESC, id DESC LIMIT 12""")
        return [{'path': path.split('/', 2)[2][:256], 'source': source[6:], 'destination': dest[6:],
                 'size': size, 'state': state, 'started': start, 'ended': end}
                for path, source, dest, size, state, start, end in rows]
    finally:
        db.close()
