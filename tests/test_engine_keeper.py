"""The small Termux command that keeps Android from pausing the engine after a restart."""
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
import unittest

SOURCE = Path(__file__).resolve().parents[1]


def keeper_program():
    java = (SOURCE / 'android/src/dev/syncslop/reporter/PeerTermuxAccess.java').read_text()
    body = java[java.index('static final String KEEPER='):]
    body = body[:body.index(';\n')]
    escapes = {'n': '\n', '"': '"', '\\': '\\'}
    program = ''.join(re.sub(r'\\(.)', lambda m: escapes[m[1]], literal)
                      for literal in re.findall(r'"((?:[^"\\]|\\.)*)"', body))
    assert program.count('time.sleep(30)') == 1
    return program.replace('time.sleep(30)', 'time.sleep(.3)')


@unittest.skipIf(os.name == 'nt', 'Termux only')
class EngineKeeperTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name)
        self.state = self.home / '.local/share/syncslop-peer'
        (self.state / 'peer').mkdir(parents=True)
        (self.state / 'device.json').write_text(json.dumps({'private_dir': str(self.state / 'peer')}))
        (self.state / 'installation.json').write_text(json.dumps({'config_file': str(self.state / 'device.json')}))

    def start(self, *command):
        child = subprocess.Popen(command, env={**os.environ, 'HOME': str(self.home)}, stdin=subprocess.DEVNULL,
                                 stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        def close():
            if child.poll() is None:
                child.kill()
            child.communicate()
        self.addCleanup(close)
        return child

    def engine(self):
        child = self.start(sys.executable, '-c', 'import time; time.sleep(60)')
        (self.state / 'peer/runtime.json').write_text(json.dumps({'identity': {'pid': child.pid}}))
        return child

    def keeper(self):
        return self.start(sys.executable, '-B', '-c', keeper_program())

    def end(self, child):
        child.kill()
        child.wait()

    def test_it_stays_with_the_engine_through_an_update_and_then_leaves(self):
        engine, keeper = self.engine(), self.keeper()
        time.sleep(2)
        self.assertIsNone(keeper.poll())
        second = self.keeper()
        self.assertEqual(('', 0), (second.communicate(timeout=10)[0], second.returncode), 'one keeper is enough')
        self.end(engine)
        engine = self.engine()
        time.sleep(2)
        self.assertIsNone(keeper.poll(), 'a restarted engine is kept too')
        self.end(engine)
        (self.state / 'peer/runtime.json').unlink()
        self.assertEqual(('', 0), (keeper.communicate(timeout=10)[0], keeper.returncode))

    def test_it_leaves_quietly_without_an_engine(self):
        keeper = self.keeper()
        self.assertEqual(('', 0), (keeper.communicate(timeout=10)[0], keeper.returncode))
