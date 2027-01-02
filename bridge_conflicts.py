"""Conflicts the bridge stopped on, and the one resolution a paired device may request.

A conflict is a path both devices changed since the last verified sync. The
bridge never picks a winner by itself. A paired device can list open conflicts,
compare the two live versions, and ask to keep both: the version that gives up
the original name is first copied, byte for byte, to a new sibling name on its
own device. Only after that copy is confirmed does the baseline record that
version as agreed, so the next cycle replaces it at the original name with the
other device's version and copies the preserved file to the other device.
Nothing is deleted, and every step re-checks both versions.

Git metadata never appears here. The bridge ignores every .git path, including
conflicts that older releases recorded, because picking one device's copy of a
repository's internal files can corrupt it. The checks below stay as a guard.
"""
import datetime
import hashlib
import json
import re
import sqlite3
import time
from pathlib import Path, PurePosixPath

from automation import AutomationError, advance_baseline, atomic_json
from cloud import CloudError, is_excluded_path, is_git_path, validate_snapshot, valid_name, valid_path

DEVICES = ('laptop', 'phone')
UNSTABLE = 'source changed while hashing:'
LIST_LIMIT = 200
MAX_PLAN_BYTES = 64 * 1024 * 1024
MAX_NAME_BYTES = 255
ISSUE_ID = re.compile('[0-9a-f]{32}')
SHA256 = re.compile('[0-9a-f]{64}')


class ConflictError(AutomationError):
    """The request cannot be done now. The message is safe to show the device owner."""


class ConflictUnsupported(ConflictError):
    """A device agent is too old for this operation."""


def git_repository(path):
    parts = PurePosixPath(path).parts
    for index, part in enumerate(parts):
        if part.casefold() == '.git':
            return '/'.join(parts[:index]) or '.'
    return ''


def lock_document(path):
    """The document an editor lock file stands for, '' if the path is not a known lock file.

    Lock files exist only while a document is open; restoring or copying one
    would tell the editor on the other device that the document is in use.
    """
    name = PurePosixPath(path).name
    if name.startswith('.~lock.') and name.endswith('#') and len(name) > 8:
        return name[7:-1]                      # LibreOffice
    if name.startswith('~$') and len(name) > 2:
        return name[2:]                        # Microsoft Office owner file
    if name.startswith('.#') and len(name) > 2:
        return name[2:]                        # Emacs
    if re.fullmatch(r'\..+\.sw[po]', name):
        return name[1:-4]                      # Vim swap file
    return ''


def classify(path, versions, baseline_sha256):
    """Why the bridge stopped, and the only safe action for that case."""
    kinds = {device: versions[device]['kind'] for device in DEVICES}
    if is_git_path(path):
        return 'git', None
    if lock_document(path):
        # A lock left on one device only is a leftover once the other device closed the document.
        for device in DEVICES:
            other = 'phone' if device == 'laptop' else 'laptop'
            if kinds[device] is None and kinds[other] == 'file':
                return 'lock_file', 'remove_lock'
        return 'lock_file', None
    if kinds['laptop'] == kinds['phone'] == 'file':
        return ('created_on_both' if baseline_sha256 is None else 'both_changed'), 'both'
    for device in DEVICES:
        other = 'phone' if device == 'laptop' else 'laptop'
        if kinds[device] is None and kinds[other] == 'file':
            return f'deleted_on_{device}', 'restore'
    return 'types_differ', None


def _versions(operation):
    """Map a plan operation's source/destination sides to laptop and phone versions."""
    sides = {
        operation['source_device']: (operation['source_kind'], operation['source_sha256']),
        operation['destination_device']: (operation['destination_kind'], operation['destination_sha256']),
    }
    if set(sides) != set(DEVICES):
        raise ConflictError('Conflict devices are invalid')
    return {device: {'kind': sides[device][0], 'sha256': sides[device][1]} for device in DEVICES}


def issue_id(collection, path, versions, baseline_sha256):
    """Opaque, stable identity bound to the exact path and both conflicting versions."""
    value = json.dumps([collection, path, versions['laptop'], versions['phone'], baseline_sha256],
                       sort_keys=True, separators=(',', ':'))
    return hashlib.sha256(value.encode()).hexdigest()[:32]


def _scheduler_blocked(work, collection):
    """Paths the scheduler still holds as blocked. Resolved paths leave this set."""
    path = Path(work) / 'scheduler.sqlite'
    if not path.is_file():
        return {}
    db = sqlite3.connect(f'file:{path}?mode=ro', uri=True, timeout=2)
    try:
        return {row[0]: {'attempts': row[1], 'updated_at': row[2]} for row in db.execute(
            '''SELECT f.path,f.attempts,f.updated_at FROM path_failures f
               JOIN pending_paths p USING(collection,path)
               WHERE f.collection=? AND f.kind='blocked' ''', (collection,))}
    finally:
        db.close()


def _legacy_conflicts(work, collection):
    """The newest conflict operation per path from verified plan files."""
    runs = Path(work) / 'collections' / collection / 'runs'
    reports = []
    for report in runs.glob('*/report.json') if runs.is_dir() else ():
        try:
            if report.is_symlink() or report.parent.is_symlink():
                continue
            reports.append((report.stat().st_mtime, report))
        except OSError:
            continue
    found = {}
    for detected, report in sorted(reports, reverse=True):
        try:
            value = json.loads(report.read_bytes())
            if value.get('status') != 'conflict' or value.get('collection') != collection:
                continue
            plan_path = report.parent / 'plan.json'
            if plan_path.is_symlink() or plan_path.stat().st_size > MAX_PLAN_BYTES:
                continue
            plan = json.loads(plan_path.read_bytes())
            if plan.get('id') != value.get('plan_id') or plan.get('collection') != collection:
                continue
            for operation in plan.get('operations', []):
                if operation.get('action') != 'conflict':
                    continue
                path = valid_path(operation['path'])
                if path not in found:
                    found[path] = (operation, int(detected), plan['id'])
        except (OSError, ValueError, KeyError, TypeError, CloudError):
            continue
    return found


def _open_index(work, collection):
    path = Path(work) / 'collections' / collection / 'open-conflicts.json'
    try:
        index = json.loads(path.read_bytes())
    except FileNotFoundError:
        # Preserve ids issued by the previous server until these conflicts end.
        index = {name: [op, detected, plan, None]
                 for name, (op, detected, plan) in _legacy_conflicts(work, collection).items()}
    return {name: row for name, row in index.items() if not is_git_path(name)}


def track_conflicts(coordinator, plan, requested):
    """Called under the collection guard. Incremental scans know nothing about
    paths outside their scope. Preserve those records across run pruning.
    """
    destination = coordinator.collection_work / 'open-conflicts.json'
    prior = _open_index(coordinator.work, coordinator.collection)
    scope = None if requested is None else set(requested)
    current = {path: row for path, row in prior.items() if scope is not None and path not in scope}
    conflicts = []
    for op in plan['operations']:
        if op['action'] != 'conflict':
            continue
        path = op['path']
        conflicts.append(path)
        old = prior.get(path)
        if old and _versions(old[0]) == _versions(op) and old[0].get('baseline_sha256') == op.get('baseline_sha256'):
            current[path] = old
        else:
            current[path] = [op, int(time.time()), plan['id'], plan['id']]
    if current != prior or not destination.exists():
        atomic_json(destination, current)
    return conflicts


def _resolved_ids(work, collection):
    """Ids already resolved. The scheduler may hold them as blocked until its next retry."""
    history = Path(work) / 'collections' / collection / 'conflict-resolutions'
    found = set()
    for record in history.glob('*.json') if history.is_dir() else ():
        value = record.stem.rpartition('-')[2]
        if ISSUE_ID.fullmatch(value) and not record.is_symlink():
            found.add(value)
    return found


def _record_resolution(coordinator, item, record, now):
    history = coordinator.collection_work / 'conflict-resolutions'
    history.mkdir(mode=0o700, exist_ok=True)
    atomic_json(history / f"{int(now)}-{item['id']}.json", record)


def open_conflicts(work, collection):
    """Every conflict the scheduler is still blocked on, with an opaque id per version pair."""
    valid_name(collection, 'collection')
    blocked = _scheduler_blocked(work, collection)
    resolved = _resolved_ids(work, collection)
    items = []
    for path, (operation, detected, plan_id, occurrence) in sorted(_open_index(work, collection).items()):
        if path not in blocked:
            continue
        try:
            versions = _versions(operation)
        except (ConflictError, KeyError):
            continue
        value = issue_id(collection, path, versions, operation.get('baseline_sha256'))
        if occurrence:
            value = hashlib.sha256((occurrence + value).encode()).hexdigest()[:32]
        if value in resolved:
            continue
        reason, action = classify(path, versions, operation.get('baseline_sha256'))
        items.append({
            'id': value,
            'path': path,
            'laptop': versions['laptop'],
            'phone': versions['phone'],
            'reason': reason,
            'action': action,
            'git_repository': git_repository(path),
            'lock_for': lock_document(path),
            'resolvable': action is not None,
            'detected_at': detected,
            'attempts': blocked[path]['attempts'],
            'plan_id': plan_id,
        })
    return items


def list_conflicts(work, collection, limit=LIST_LIMIT):
    items = open_conflicts(work, collection)
    return {'collection': collection, 'items': items[:limit], 'total': len(items),
            'more': len(items) > limit}


def _find(work, collection, value):
    if not isinstance(value, str) or not ISSUE_ID.fullmatch(value):
        raise ConflictError('Choose a conflict from the current list')
    for item in open_conflicts(work, collection):
        if item['id'] == value:
            return item
    raise ConflictError('This conflict is no longer open. Refresh the list.')


def _inspect(coordinator, paths):
    results = coordinator.request_both('inspect-paths', {'paths': sorted(paths)})
    current, excludes = {}, {}
    for device in DEVICES:
        value = results.get(device)
        if not isinstance(value, dict) or not isinstance(value.get('entries'), list):
            raise ConflictError('A device returned an invalid inspection')
        current[device] = {item['path']: item for item in value['entries']}
        policy = value.get('policy') or {}
        excludes[device] = tuple(policy.get('exclude', ())) if isinstance(policy, dict) else ()
    return current, excludes


def _settled(coordinator, path, device, name):
    """The entry of a file just saved on `device`, once its storage stops adjusting its times."""
    for delay in (0, 1, 2):
        time.sleep(delay)
        try:
            entry = _inspect(coordinator, [path, name])[0][device].get(name)
        except AutomationError as error:
            if UNSTABLE not in str(error):
                raise
            continue
        if entry is not None:
            return entry
    return {}


def _version(entry):
    if entry is None:
        return {'kind': None, 'size': None, 'modified_at': None, 'sha256': None}
    return {'kind': entry['kind'], 'size': entry['size'] if entry['kind'] == 'file' else None,
            'modified_at': entry['mtime_ns'] // 1_000_000_000, 'sha256': entry['sha256']}


def compare(coordinator, work, collection, value):
    """Read both live versions. Changes nothing."""
    item = _find(work, collection, value)
    current, _ = _inspect(coordinator, [item['path']])
    live = {device: _version(current[device].get(item['path'])) for device in DEVICES}
    unchanged = all(live[device]['sha256'] == item[device]['sha256']
                    and live[device]['kind'] == item[device]['kind'] for device in DEVICES)
    return {'id': item['id'], 'path': item['path'], 'reason': item['reason'], 'action': item['action'],
            'git_repository': item['git_repository'], 'lock_for': item['lock_for'],
            'laptop': live['laptop'], 'phone': live['phone'],
            'current': unchanged, 'resolvable': item['resolvable'] and unchanged,
            'copy_names': {device: copy_name(item['path'], device, time.time()) for device in DEVICES}}


def copy_name(path, device, now, number=1):
    """A sibling name that says which device's version it holds and when it was kept."""
    pure = PurePosixPath(path)
    day = datetime.datetime.fromtimestamp(now).strftime('%Y-%m-%d')
    label = f' ({device} copy {day}' + (f' {number}' if number > 1 else '') + ')'
    stem, suffix = (pure.stem, pure.suffix) if pure.suffix and pure.stem else (pure.name, '')
    while len((stem + label + suffix).encode()) > MAX_NAME_BYTES and stem:
        stem = stem[:-1]
    name = stem + label + suffix
    return name if str(pure.parent) == '.' else f'{pure.parent}/{name}'


def _scheduler_wake(work, collection, paths):
    """Let the scheduler revisit the resolved path now. Failure only delays the next attempt."""
    path = Path(work) / 'scheduler.sqlite'
    if not path.is_file():
        return False
    now = time.time()
    try:
        db = sqlite3.connect(path, timeout=5)
        try:
            with db:
                for value in paths:
                    db.execute('DELETE FROM path_failures WHERE collection=? AND path=?', (collection, value))
                    db.execute('''INSERT INTO pending_paths (collection,path,action,ready_at) VALUES (?,?,'upsert',?)
                                  ON CONFLICT(collection,path) DO UPDATE SET ready_at=MIN(ready_at,excluded.ready_at)''',
                               (collection, value, now))
        finally:
            db.close()
    except sqlite3.Error:
        return False
    return True


def keep_both(coordinator, work, collection, value, original, expected, now=None):
    """Keep both versions: `original` keeps the path; the other version gets a new name.

    The copy is made and confirmed on the device that gives up the original
    name before the baseline changes. A failure before the copy changes
    nothing; a failure after it leaves an extra file and the conflict open.
    """
    now = time.time() if now is None else now
    if original not in DEVICES:
        raise ConflictError('Choose which device keeps the original name')
    if (not isinstance(expected, dict) or set(expected) != set(DEVICES)
            or not all(expected[d] is None or isinstance(expected[d], str) and SHA256.fullmatch(expected[d])
                       for d in DEVICES)):
        raise ConflictError('Compare both versions before choosing')
    other = 'phone' if original == 'laptop' else 'laptop'
    with coordinator.guard():
        if coordinator.load_pending_deletion() is not None:
            raise ConflictError('Finish the pending deletion review for this folder first')
        item = _find(work, collection, value)
        if item['git_repository']:
            raise ConflictError('Git repository data is never resolved by keeping one copy')
        if item['action'] != 'both':
            raise ConflictError('Only two changed files can be kept side by side')
        if any(item[d]['sha256'] != expected[d] for d in DEVICES):
            raise ConflictError('A version changed since you compared them. Compare again.')
        capability = coordinator.request(other, 'ping', {}, timeout=60)
        if not isinstance(capability, dict) or capability.get('conflict_copy') is not True:
            raise ConflictUnsupported(f'Update Syncslop on the {other} to keep both versions')
        path = item['path']
        current, excludes = _inspect(coordinator, [path])
        for device in DEVICES:
            entry = current[device].get(path)
            if entry is None or entry['kind'] != 'file' or entry['sha256'] != expected[device]:
                raise ConflictError('A version changed since you compared them. Compare again.')
        baseline = json.loads(coordinator.baseline_path.read_bytes())
        known = {entry['path'] for entry in baseline['entries']}
        # Excluded names would never sync, and agents refuse to inspect them.
        candidates = [name for name in (copy_name(path, other, now, number) for number in range(1, 21))
                      if name not in known and not any(is_excluded_path(name, excludes[d]) for d in DEVICES)]
        taken, _ = _inspect(coordinator, candidates) if candidates else ({d: {} for d in DEVICES}, None)
        free = [name for name in candidates if all(name not in taken[d] for d in DEVICES)]
        kept = current[other][path]
        # An earlier try can have saved this exact version before it failed.
        target = next((name for name in candidates if taken[other].get(name, {}).get('sha256') == kept['sha256']
                       and taken[original].get(name, {}).get('sha256') in (None, kept['sha256'])
                       and (name not in taken[original] or taken[original][name]['kind'] == 'file')), None)
        if target is None and not free:
            raise ConflictError('No free name was found for the copy. Rename one version by hand.')
        for name in free[:3] if target is None else ():
            try:
                copied = coordinator.request(other, 'preserve-conflict-copy', {
                    'path': path, 'sha256': kept['sha256'], 'size': kept['size'], 'target': name})
            except AutomationError as error:
                if 'copy name already exists' in str(error):
                    continue  # Created meanwhile on that device; the agent never replaces it.
                # Android can adjust a file's times just after it is saved on an SD card,
                # and the device takes that for an edit. Its copy may be exact, so look.
                saved = _settled(coordinator, path, other, name) if UNSTABLE in str(error) else {}
                if saved.get('kind') != 'file' or saved.get('sha256') != kept['sha256']:
                    raise ConflictError(f'The {other} could not save a copy: {error}. '
                                        'Both versions are unchanged.') from error
                target = name
                break
            if not isinstance(copied, dict) or copied.get('target') != name or copied.get('sha256') != kept['sha256']:
                raise ConflictError(f'The {other} did not confirm the copy. The conflict is still open.')
            target = name
            break
        if target is None:
            raise ConflictError('Every copy name was taken while saving. Nothing was changed. Try again.')
        # Both exact versions must still be in place before the baseline changes.
        after, _ = _inspect(coordinator, [path, target])
        copy_entry = after[other].get(target)
        if (any(after[d].get(path) is None or after[d][path]['sha256'] != expected[d] for d in DEVICES)
                or copy_entry is None or copy_entry['sha256'] != kept['sha256']):
            raise ConflictError(f'A version changed while the copy was saved. The {other} version is kept as '
                                f'{target}; the conflict is still open. Compare again.')
        record = {'version': 1, 'id': item['id'], 'collection': collection, 'path': path,
                  'original': original, 'copy': {'device': other, 'path': target, 'sha256': kept['sha256']},
                  'versions': {d: current[d][path]['sha256'] for d in DEVICES}, 'at': int(now)}
        try:
            baseline = json.loads(coordinator.baseline_path.read_bytes())
            # The version that gave up the name is now the agreed one, so the
            # next cycle carries the other version to it, hash-checked.
            agreed = {key: kept[key] for key in ('path', 'kind', 'size', 'mtime_ns', 'sha256')}
            baseline = advance_baseline(baseline, {'laptop': {'entries': [agreed]}}, [path])
            validate_snapshot(baseline)
            atomic_json(coordinator.baseline_path, baseline)
        except (OSError, ValueError, KeyError, CloudError) as error:
            raise ConflictError(f'The {other} version was saved as {target}, '
                                'but the conflict is still open. Try again.') from error
        _record_resolution(coordinator, item, record, now)
    scheduled = _scheduler_wake(work, collection, [path, target])
    return {'resolved': 'keep_both', 'path': path, 'original': original,
            'copy': {'device': other, 'path': target}, 'scheduled': scheduled}


def restore(coordinator, work, collection, value, expected, now=None):
    """One device deleted a file the other edited: copy the edited file back. Deletes nothing.

    Removing the path from the baseline makes the edited file new to the
    bridge, so the next cycle copies it to the device that deleted it, and only
    while that device still has nothing at the path.
    """
    now = time.time() if now is None else now
    if (not isinstance(expected, dict) or set(expected) != set(DEVICES)
            or not all(expected[d] is None or isinstance(expected[d], str) and SHA256.fullmatch(expected[d])
                       for d in DEVICES)):
        raise ConflictError('Compare both versions before choosing')
    with coordinator.guard():
        if coordinator.load_pending_deletion() is not None:
            raise ConflictError('Finish the pending deletion review for this folder first')
        item = _find(work, collection, value)
        if item['git_repository']:
            raise ConflictError('Git repository data is never resolved by keeping one copy')
        if item['action'] != 'restore':
            raise ConflictError('Only a file deleted on one device can be restored')
        missing = item['reason'][len('deleted_on_'):]
        holder = 'phone' if missing == 'laptop' else 'laptop'
        if any(item[d]['sha256'] != expected[d] for d in DEVICES):
            raise ConflictError('A version changed since you compared them. Compare again.')
        path = item['path']
        current, _ = _inspect(coordinator, [path])
        entry = current[holder].get(path)
        if (path in current[missing] or entry is None or entry['kind'] != 'file'
                or entry['sha256'] != expected[holder]):
            raise ConflictError('A version changed since you compared them. Compare again.')
        record = {'version': 1, 'id': item['id'], 'collection': collection, 'path': path,
                  'restore': {'from': holder, 'to': missing, 'sha256': entry['sha256']}, 'at': int(now)}
        baseline = json.loads(coordinator.baseline_path.read_bytes())
        baseline = advance_baseline(baseline, {'laptop': {'entries': []}}, [path])
        validate_snapshot(baseline)
        atomic_json(coordinator.baseline_path, baseline)
        _record_resolution(coordinator, item, record, now)
    scheduled = _scheduler_wake(work, collection, [path])
    return {'resolved': 'restore', 'path': path, 'from': holder, 'to': missing, 'scheduled': scheduled}


def remove_lock(coordinator, work, collection, value, expected, now=None):
    """Let a leftover editor lock file follow the device that already removed it.

    The lock exists on one device only. Recording that copy as agreed makes
    the other device's removal an ordinary deletion, which reaches the holder's
    trash through the usual deletion safeguards.
    """
    now = time.time() if now is None else now
    if (not isinstance(expected, dict) or set(expected) != set(DEVICES)
            or not all(expected[d] is None or isinstance(expected[d], str) and SHA256.fullmatch(expected[d])
                       for d in DEVICES)):
        raise ConflictError('Compare both versions before choosing')
    with coordinator.guard():
        if coordinator.load_pending_deletion() is not None:
            raise ConflictError('Finish the pending deletion review for this folder first')
        item = _find(work, collection, value)
        if item['git_repository'] or item['action'] != 'remove_lock':
            raise ConflictError('Only a lock file left on one device can be removed this way')
        holder = next(d for d in DEVICES if item[d]['kind'] == 'file')
        missing = 'phone' if holder == 'laptop' else 'laptop'
        if any(item[d]['sha256'] != expected[d] for d in DEVICES):
            raise ConflictError('A version changed since you compared them. Compare again.')
        path = item['path']
        current, _ = _inspect(coordinator, [path])
        entry = current[holder].get(path)
        if (path in current[missing] or entry is None or entry['kind'] != 'file'
                or entry['sha256'] != expected[holder]):
            raise ConflictError('A version changed since you compared them. Compare again.')
        record = {'version': 1, 'id': item['id'], 'collection': collection, 'path': path,
                  'remove_lock': {'from': holder, 'sha256': entry['sha256']}, 'at': int(now)}
        agreed = {key: entry[key] for key in ('path', 'kind', 'size', 'mtime_ns', 'sha256')}
        baseline = json.loads(coordinator.baseline_path.read_bytes())
        baseline = advance_baseline(baseline, {'laptop': {'entries': [agreed]}}, [path])
        validate_snapshot(baseline)
        atomic_json(coordinator.baseline_path, baseline)
        _record_resolution(coordinator, item, record, now)
    scheduled = _scheduler_wake(work, collection, [path])
    return {'resolved': 'remove_lock', 'path': path, 'from': holder, 'scheduled': scheduled}
