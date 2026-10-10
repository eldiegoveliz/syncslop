#!/usr/bin/env python3
"""Reproduce unsupported external locks and prove private writer exclusion."""
import errno
import fcntl
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

SOURCE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SOURCE))
from device_agent import Agent
from device_manager import DeviceManager, MANAGED_VERSION
from local_trash import LocalTrash


def external_unsupported(base):
    actual = fcntl.flock
    external = base / 'sd'
    def guarded(descriptor, operation):
        path = Path('/proc/self/fd/' + str(descriptor)).resolve()
        if path.is_relative_to(external):
            raise OSError(errno.ENOSYS, 'Injected unsupported external flock')
        return actual(descriptor, operation)
    fcntl.flock = guarded


def actor(kind, base):
    external_unsupported(base)
    folder, work = base / 'sd/documents', base / 'private/work'
    if kind == 'worker':
        agent = Agent('phone', 'laptop', 'documents', folder,
                      work / 'collections/documents', None, object(), mode='direct')
        try:
            with agent.trash.guard():
                (base / 'held.json').write_text(json.dumps({'lock': str(agent.trash.lock_path)}))
                deadline = time.monotonic() + 20
                while not (base / 'release').exists():
                    if time.monotonic() > deadline:
                        raise AssertionError('Manager did not release fixture worker')
                    time.sleep(.02)
        finally:
            agent.close()
    else:
        manager = DeviceManager('phone', 'http://127.0.0.1:9', base / 'manager-home')
        manager.state.update(argv=[sys.executable, 'device_agent.py', '--work', str(work)],
                             bundle=str(SOURCE), boot_ready=16, next_cleanup=0)
        # Disconnect only process discovery: exercise the actual management
        # maintenance method and its actual LocalTrash writer in this process.
        manager.probe = lambda: {'available': True, 'agent_version': MANAGED_VERSION,
            'running': True, 'collections': {'documents': {'root': str(folder), 'mode': 'direct'}}}
        locks = LocalTrash(folder.parent / 'trash', 'documents', folder,
                           lock_directory=manager.trash_locks('documents'))
        (base / 'manager-started.json').write_text(json.dumps({'lock': str(locks.lock_path)}))
        manager.ensure_ready()
        assert not manager.state.get('bootstrap_error'), manager.state
        (base / 'manager-done').write_text('done')


def wait_for(path):
    deadline = time.monotonic() + 10
    while not path.exists():
        if time.monotonic() > deadline:
            raise AssertionError('Fixture actor did not reach its expected boundary')
        time.sleep(.02)


def exercise(base):
    base = Path(base)
    folder = base / 'sd/documents'
    folder.mkdir(parents=True)
    original = folder / 'keep.txt'
    original.write_bytes(b'preserve original data')
    work = base / 'private/work'
    work.mkdir(parents=True)
    worker_home, manager_home = base / 'worker-home', base / 'different-manager-home'
    worker_home.mkdir()
    manager_home.mkdir()
    processes = []
    try:
        for kind, home in [('worker', worker_home), ('manager', manager_home)]:
            if kind == 'manager':
                wait_for(base / 'held.json')
            processes.append(subprocess.Popen([sys.executable, str(Path(__file__).resolve()), kind, str(base)],
                env={**os.environ, 'HOME': str(home)}, stdout=subprocess.PIPE, stderr=subprocess.PIPE))
        wait_for(base / 'manager-started.json')
        first = json.loads((base / 'held.json').read_text())['lock']
        second = json.loads((base / 'manager-started.json').read_text())['lock']
        assert first == second, 'Actors chose different locks'
        # The second process has entered ensure_ready while the first owns the
        # real flock. It cannot publish a cleanup summary until that lock opens.
        time.sleep(.3)
        assert not (base / 'manager-done').exists(), 'Manager bypassed worker lock'
        assert not (folder.parent / 'trash/.syncslop/documents/status.json').exists()
        (base / 'release').write_text('release')
        for process in processes:
            output, error = process.communicate(timeout=10)
            assert process.returncode == 0, error.decode()
        assert (base / 'manager-done').exists()
        assert original.read_bytes() == b'preserve original data'
        result = {'external_flock_errno': errno.ENOSYS, 'manager_waited_for_worker': True,
                  'different_home_contexts_share_lock': True, 'original_file_preserved': True}
        return result
    finally:
        (base / 'release').touch()
        for process in processes:
            if process.poll() is None:
                process.terminate()
                process.communicate(timeout=10)


def main():
    if len(sys.argv) == 3:
        actor(sys.argv[1], Path(sys.argv[2]))
        return
    with tempfile.TemporaryDirectory(prefix='syncslop-trash-locks-') as temporary:
        print(json.dumps(exercise(Path(temporary)), sort_keys=True))


if __name__ == '__main__':
    main()
