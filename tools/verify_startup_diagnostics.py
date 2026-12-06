#!/usr/bin/env python3
"""Run real startup failures in a temporary home and verify private diagnostics."""
import copy
import hashlib
import json
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import time

SOURCE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SOURCE))
from device_agent import AGENT_VERSION
from tests._test_releases import SignedReleaseFixture
from device_manager import DeviceManager

FIELDS = {'agent_version', 'sampled_at', 'config_sha256', 'error', 'module', 'line', 'errno'}
MODULES = {'device_agent.py', 'device_manager.py', 'cloud.py', 'local_trash.py', 'bridge_client.py'}
SECRET = 'diagnostic-must-not-publish-this-private-marker'


def exercise(home, symlink=False):
    folder = home / SECRET / 'documents'
    folder.mkdir(parents=True)
    keep = folder / 'keep.txt'
    keep.write_text(SECRET + '\n')
    trash = folder.parent / 'trash'
    unrelated = home / 'unrelated'
    unrelated.mkdir()
    untouched = unrelated / 'keep.txt'
    untouched.write_text('unrelated data\n')
    if symlink:
        trash.symlink_to(unrelated, target_is_directory=True)
    else:
        trash.write_text('unrelated file blocks trash creation\n')
    config = home / 'config.json'
    config.write_text(json.dumps({'version': 1, 'device': 'phone', 'peer': 'laptop',
        'collections': {'documents': {'root': str(folder), 'mode': 'direct', 'exclude': []}}}))
    key = home / 'fixture-key'
    key.write_text('Not a real SSH key\n')
    key.chmod(0o600)
    work = home / 'private-work'
    argv = [sys.executable, str(SOURCE / 'device_agent.py'), '--config', str(config),
        '--work', str(work), '--host', '127.0.0.1', '--key', str(key), 'run']
    since = time.time()
    result = subprocess.run(argv, capture_output=True, text=True, timeout=10)
    assert result.returncode == 1, (result.returncode, result.stderr)
    record = work / 'worker-failure.json'
    raw = record.read_bytes()
    value = json.loads(raw)
    expected_kind, expected_errno = ('TrashError', None) if symlink else ('FileExistsError', 17)
    assert set(value) == FIELDS, value
    assert value['error'] == expected_kind and value['errno'] == expected_errno, value
    assert value['agent_version'] == AGENT_VERSION, value
    assert value['config_sha256'] == hashlib.sha256(config.read_bytes()).hexdigest(), value
    assert since - 1 <= value['sampled_at'] <= time.time(), value
    assert value['module'] in MODULES and 0 < value['line'] <= 100000, value
    assert SECRET not in raw.decode() and str(home) not in raw.decode(), raw
    assert stat.S_IMODE(record.stat().st_mode) == 0o600
    assert stat.S_IMODE(work.stat().st_mode) == 0o700
    assert not (work / 'worker-status.json').exists()
    assert keep.read_text() == SECRET + '\n'
    assert untouched.read_text() == 'unrelated data\n'
    if symlink:
        assert trash.is_symlink() and trash.resolve() == unrelated
    else:
        assert trash.read_text() == 'unrelated file blocks trash creation\n'
    manager = DeviceManager('phone', 'http://127.0.0.1:9', home)
    manager.state.update(bundle=str(SOURCE), config=str(config), argv=argv)
    diagnostic = manager.startup_diagnostic(since)
    assert diagnostic.startswith(expected_kind), diagnostic
    if expected_errno is not None:
        assert 'errno ' + str(expected_errno) in diagnostic, diagnostic
    assert ' in ' + value['module'] + ':' + str(value['line']) in diagnostic, diagnostic
    assert SECRET not in diagnostic and str(home) not in diagnostic, diagnostic
    return manager, record, value, since, diagnostic


def verify_rejections(manager, record, valid, since):
    changes = (
        ('stale_time', {'sampled_at': int(since) - 60}),
        ('future_time', {'sampled_at': int(time.time()) + 600}),
        ('wrong_config', {'config_sha256': '0' * 64}),
        ('wrong_version', {'agent_version': AGENT_VERSION + 1}),
        ('unapproved_error', {'error': SECRET}),
        ('invalid_time_type', {'sampled_at': True}),
    )
    passed = []
    for name, mutation in changes:
        value = copy.deepcopy(valid)
        value.update(mutation)
        record.write_text(json.dumps(value))
        assert manager.startup_diagnostic(since) == '', name
        passed.append(name)
    for name, content in (('oversize', ' ' * 4097), ('malformed_json', '{'),
            ('wrong_structure', '[]')):
        record.write_text(content)
        assert manager.startup_diagnostic(since) == '', name
        passed.append(name)
    # Identity-valid records with attacker-controlled formatting fields may
    # contribute only their approved category, never free text or arbitrary paths.
    value = copy.deepcopy(valid)
    value.update(module=SECRET, line=SECRET, errno=SECRET, private_note=SECRET)
    record.write_text(json.dumps(value))
    assert manager.startup_diagnostic(since) == valid['error']
    passed.append('unapproved_formatting_removed')
    saved = record.with_name('saved-private-record.json')
    saved.write_text(json.dumps(valid))
    record.unlink()
    record.symlink_to(saved)
    assert manager.startup_diagnostic(since) == ''
    assert json.loads(saved.read_bytes()) == valid
    passed.append('symlink')
    record.unlink()
    record.write_text(json.dumps(valid))
    record.chmod(0o600)
    assert manager.startup_diagnostic(since).startswith(valid['error'])
    return passed


def wait_for(predicate):
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(.05)
    raise AssertionError('Expected worker transition was not observed')


def exercise_slow_startup(home):
    folder = home / SECRET / 'documents'
    folder.mkdir(parents=True)
    (folder / 'keep.txt').write_text(SECRET)
    config = home / 'config.json'
    config.write_text(json.dumps({'version': 1, 'device': 'phone', 'peer': 'laptop',
        'collections': {'documents': {'root': str(folder), 'mode': 'direct', 'exclude': []}}}))
    key = home / 'fixture-key'
    key.write_text('Not a real SSH key')
    key.chmod(0o600)
    bundle = home / 'fixture-agent'
    bundle.mkdir()
    constructor_gate, health_gate = home / 'continue-constructor', home / 'continue-health'
    wrapper = ('AGENT_VERSION = ' + str(AGENT_VERSION) + '\nimport sys,time\nfrom pathlib import Path\n'
        + 'sys.path.insert(0,' + repr(str(SOURCE)) + ')\nimport device_agent\n'
        + 'from bridge_client import Client,ClientError\n'
        + 'def disconnected(*args,**kwargs): raise ClientError("Test network is disconnected")\n'
        + 'Client.sftp=disconnected\n'
        + '_rebuild=device_agent.ChangeWatcher.rebuild\n'
        + 'def delayed(self):\n'
        + ' while not Path(' + repr(str(constructor_gate)) + ').exists():time.sleep(.05)\n'
        + ' _rebuild(self)\n'
        + 'device_agent.ChangeWatcher.rebuild=delayed\n'
        + '_phase=device_agent.startup_phase\n'
        + 'def phased(work,config,phase):\n _phase(work,config,phase)\n'
        + ' if phase=="initialized":\n'
        + '  while not Path(' + repr(str(health_gate)) + ').exists():time.sleep(.05)\n'
        + 'device_agent.startup_phase=phased\ndevice_agent.main()\n')
    (bundle / 'device_agent.py').write_text(wrapper)
    work = home / 'private-work'
    argv = [sys.executable, str(bundle / 'device_agent.py'), '--config', str(config),
        '--work', str(work), '--host', '127.0.0.1', '--key', str(key), 'run']
    manager = DeviceManager('phone', 'http://127.0.0.1:9', home)
    manager.state.update(bundle=str(bundle), config=str(config), argv=argv, boot_ready=16)
    manager.save()
    since, started = time.time(), time.monotonic()
    try:
        try:
            manager.start()
        except ValueError as error:
            failure = str(error)
        else:
            raise AssertionError('A paused constructor was declared healthy')
        waited = time.monotonic() - started
        assert 29 <= waited <= 35, waited
        pid = manager.running()
        assert pid is not None
        assert 'worker pid ' + str(pid) + ' alive, phase watcher, health missing' in failure, failure
        assert SECRET not in failure and str(home) not in failure and len(failure) <= 240, failure
        assert not manager.probe()['running']
        phase_path, health_path = work / 'worker-startup.json', work / 'worker-status.json'
        phase = json.loads(phase_path.read_bytes())
        assert set(phase) == {'pid', 'start_ticks', 'agent_version', 'config_sha256', 'sampled_at', 'phase'}
        assert phase['pid'] == pid and phase['phase'] == 'watcher'
        assert stat.S_IMODE(phase_path.stat().st_mode) == 0o600
        assert stat.S_IMODE(work.stat().st_mode) == 0o700
        valid_health = {key: phase[key] for key in ('pid', 'start_ticks', 'agent_version', 'config_sha256')}
        reasons = []
        for mutation, expected in (
                ({'pid': pid + 1}, 'PID mismatch'),
                ({'start_ticks': phase['start_ticks'] + 1}, 'start ticks mismatch'),
                ({'config_sha256': '0' * 64}, 'config mismatch'),
                ({'agent_version': AGENT_VERSION + 1}, 'version mismatch')):
            value = dict(valid_health, **mutation)
            health_path.write_text(json.dumps(value))
            assert manager.health_rejection(pid, AGENT_VERSION, phase['config_sha256']) == expected
            assert ', health ' + expected in manager.startup_details(since)
            assert not manager.probe()['running']
            reasons.append(expected)
        for content in ('[]', '{}', '{', ' ' * 4097):
            health_path.write_text(content)
            assert manager.health_rejection(pid, AGENT_VERSION, phase['config_sha256']) == 'invalid'
            assert not manager.probe()['running']
        health_path.unlink()
        health_path.mkdir()
        assert manager.health_rejection(pid, AGENT_VERSION, phase['config_sha256']) == 'read errno 21'
        reasons.append('read errno 21')
        health_path.rmdir()
        private_record = home / SECRET / 'private-record'
        private_record.write_text(SECRET)
        health_path.symlink_to(private_record)
        assert manager.health_rejection(pid, AGENT_VERSION, phase['config_sha256']) == 'invalid'
        health_path.unlink()
        for mutation in ({'phase': SECRET}, {'sampled_at': int(since) - 60},
                {'agent_version': AGENT_VERSION + 1}, {'config_sha256': '0' * 64},
                {'pid': pid + 1}, {'start_ticks': phase['start_ticks'] + 1}):
            phase_path.write_text(json.dumps(dict(phase, **mutation)))
            detail = manager.startup_details(since)
            assert ', phase unknown, ' in detail and SECRET not in detail, detail
        for content in ('[]', '{}', '{', ' ' * 4097):
            phase_path.write_text(content)
            assert ', phase unknown, ' in manager.startup_details(since)
        phase_path.unlink()
        phase_path.symlink_to(private_record)
        assert ', phase unknown, ' in manager.startup_details(since)
        phase_path.unlink()
        phase_path.write_text(json.dumps(phase))
        constructor_gate.touch()
        wait_for(lambda: json.loads(phase_path.read_bytes()).get('phase') == 'initialized')
        assert ', phase initialized, health missing' in manager.startup_details(since)
        assert not manager.probe()['running']
        health_gate.touch()
        wait_for(lambda: manager.probe()['running'])
        wait_for(lambda: json.loads(phase_path.read_bytes()).get('phase') == 'ready')
        assert ', phase ready, health valid' in manager.startup_details(since)
        assert (folder / 'keep.txt').read_text() == SECRET
        manager.stop()
        detail = manager.startup_details(since)
        assert 'worker pid ' + str(pid) + ' dead, phase ready' in detail, detail
        assert SECRET not in detail and str(home) not in detail, detail
        return {'slow_constructor_timeout_seconds': round(waited, 2), 'timeout_diagnostic': failure,
            'health_rejection_reasons': reasons, 'constructor_before_health': 'passed',
            'ready_after_health': 'passed', 'dead_candidate_diagnostic': detail,
            'invalid_progress_records_ignored': True}
    finally:
        manager.stop()


def main():
    with SignedReleaseFixture(), tempfile.TemporaryDirectory(prefix='syncslop-startup-diagnostic-') as temporary:
        root = Path(temporary)
        manager, record, value, since, file_diagnostic = exercise(root / 'file')
        rejected = verify_rejections(manager, record, value, since)
        _, _, _, _, symlink_diagnostic = exercise(root / 'symlink', symlink=True)
        slow_startup = exercise_slow_startup(root / 'slow')
        print(json.dumps({'real_agent_prehealth_failures': 'passed',
            'file_exists_diagnostic': file_diagnostic, 'trash_symlink_diagnostic': symlink_diagnostic,
            'private_permissions': 'passed', 'raw_exception_text_absent': True,
            'rejected_or_sanitized_records': rejected, 'original_files_preserved': True,
            'production_sources_modified_by_check': False, **slow_startup}, sort_keys=True))


if __name__ == '__main__':
    main()
