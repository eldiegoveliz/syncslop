"""Disposable signing identity and release fixture; never reads deployed artifacts."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
from unittest.mock import patch

from tools.build_agent_release import build
from tools.generate_release_key import public_json


class SignedReleaseFixture:
    def __init__(self):
        self.temporary = tempfile.TemporaryDirectory(prefix='syncslop-synthetic-release-')
        self.root = Path(self.temporary.name)
        private = self.root / 'signing.pem'
        subprocess.run(['openssl', 'genpkey', '-algorithm', 'RSA', '-pkeyopt', 'rsa_keygen_bits:2048',
                        '-out', str(private)], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        private.chmod(0o600)
        self.key = public_json(private)
        public = self.root / 'public.json'
        public.write_text(json.dumps(self.key))
        build(self.root / 'syncslop-agent.zip', private, public)
        self.environment = patch.dict(os.environ, {'SYNCSLOP_RELEASE_PUBLIC_KEY': str(public)})
        self.environment.start()

    def cleanup(self):
        self.environment.stop()
        self.temporary.cleanup()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.cleanup()
