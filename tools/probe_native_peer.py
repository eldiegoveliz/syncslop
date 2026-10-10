#!/usr/bin/env python3
"""Expose native filesystem differences using disposable, credential-free files."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

SOURCE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SOURCE))


def describe(value):
    return {name: getattr(value, name, None) for name in
            ('st_dev', 'st_ino', 'st_mode', 'st_size', 'st_mtime_ns', 'st_ctime_ns', 'st_birthtime_ns')}


def main():
    import peer_platform as platform
    import network_setup as network
    result = {'platform': sys.platform, 'python': sys.version.split()[0]}
    with tempfile.TemporaryDirectory(prefix='syncslop-native-probe-') as temporary:
        root = Path(temporary)
        file = root / 'plain.txt'
        file.write_bytes(b'native stat identity')
        with platform.SecureRoot(root).open_read(file.name) as stream:
            result['path_lstat'] = describe(file.lstat())
            result['open_fstat'] = describe(os.fstat(stream.fileno()))
        if os.name == 'nt':
            private = platform.make_private_directory(root / 'private')
            code = ("$ErrorActionPreference='Stop'; $x=Get-Acl -LiteralPath '" +
                    str(private).replace("'", "''") + "'; " +
                    "[pscustomobject]@{Type=$x.GetType().FullName;Protected=$x.AreAccessRulesProtected;" +
                    "Rules=@($x.Access | ForEach-Object {$_.IdentityReference.Value})}|ConvertTo-Json -Compress")
            native = subprocess.run(network._powershell_argv(code), capture_output=True, text=True)
            result['native_acl_probe'] = {'exit': native.returncode, 'output': native.stdout.strip(),
                                          'diagnostic': native.stderr[-1800:]}
            class DiagnosticRunner(network.CommandRunner):
                def run(self, argv, **kwargs):
                    value = super().run(argv, **kwargs)
                    if value['code']:
                        result['network_acl_failure'] = value['stderr'][-2500:]
                    return value
            try:
                network._private_dir(root / 'network', DiagnosticRunner())
                result['network_private_acl'] = True
            except network.NetworkSetupError as error:
                result['network_private_acl'] = str(error)
    print(json.dumps(result, indent=2))


if __name__ == '__main__':
    main()
