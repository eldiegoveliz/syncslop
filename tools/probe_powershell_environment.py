#!/usr/bin/env python3
"""Compare inbox module availability across the actual Windows launch paths.

Premise: a PowerShell child can load its own inbox modules regardless of the
parent's module search path. The inherited Windows PowerShell actor disproves
this when a pwsh parent reaches it through Python. No environment values or
credentials are printed.
"""
import json
import os
import shutil
import subprocess


def probe(executable, environment):
    script = """+$ErrorActionPreference='Stop'
$value=@{version=$PSVersionTable.PSVersion.ToString(); available=@{}}
foreach ($name in @('Get-FileHash','Expand-Archive','Set-Acl')) {
    $value.available[$name]=[bool](Get-Command -Name $name -ErrorAction SilentlyContinue)
}
$value | ConvertTo-Json -Depth 4 -Compress
"""
    result = subprocess.run([executable, '-NoProfile', '-NonInteractive', '-Command', script],
                            env=environment, capture_output=True, text=True, timeout=30)
    if result.returncode:
        return {'available': {}, 'failed': True}
    return json.loads(result.stdout)


def main():
    if os.name != 'nt':
        raise SystemExit('This census requires native Windows.')
    inherited = dict(os.environ)
    isolated = {key: value for key, value in inherited.items() if key.upper() != 'PSMODULEPATH'}
    actors = {'windows_inherited': probe('powershell.exe', inherited),
              'windows_isolated': probe('powershell.exe', isolated)}
    if shutil.which('pwsh'):
        actors['pwsh_inherited'] = probe('pwsh', inherited)
    for value in actors.values():
        value['available_count'] = sum(value['available'].values())
    print(json.dumps({'actors': actors}))
    return 0 if actors['windows_isolated']['available_count'] == 3 else 1


if __name__ == '__main__':
    raise SystemExit(main())
