"""The device worker the Android app installs, loaded beside the server modules."""
import importlib
from pathlib import Path
import sys

FOLDER = Path(__file__).resolve().parents[1] / 'worker'


def load(*names):
    """Import modules from worker/ without replacing same-named server modules."""
    owned = {path.stem for path in FOLDER.glob('*.py')}
    server = {name: sys.modules.pop(name) for name in owned if name in sys.modules}
    sys.path.insert(0, str(FOLDER))
    try:
        return [importlib.import_module(name) for name in names]
    finally:
        sys.path.remove(str(FOLDER))
        for name in owned:
            sys.modules.pop(name, None)
        sys.modules.update(server)


device_agent, bridge_client = load('device_agent', 'bridge_client')
