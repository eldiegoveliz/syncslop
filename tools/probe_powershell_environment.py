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


def probe(executable, environment, *, inbox_only=False):
    script = """$ErrorActionPreference='Stop'
[Console]::WriteLine('version'+[char]9+$PSVersionTable.PSVersion.ToString())
foreach ($name in @('Get-FileHash','Expand-Archive','Set-Acl')) {
    try {
        $command=Get-Command -Name $name -ErrorAction Stop
        [Console]::WriteLine($name+[char]9+'yes')
    } catch {
        [Console]::WriteLine($name+[char]9+'no')
    }
}
"""
    # The census cannot depend on ConvertTo-Json: its Utility module is one of
    # the modules being measured. Console output uses no optional module.
    if inbox_only:
        script = "$env:PSModulePath=[IO.Path]::Combine($PSHOME,'Modules');\n" + script
    result = subprocess.run([executable, '-NoProfile', '-NonInteractive', '-Command', script],
                            env=environment, capture_output=True, text=True, timeout=30)
    rows = dict(line.split('\t', 1) for line in result.stdout.splitlines() if '\t' in line)
    names = ('Get-FileHash', 'Expand-Archive', 'Set-Acl')
    return {'version': rows.get('version'), 'exit_code': result.returncode,
            'available': {name: rows.get(name) == 'yes' for name in names},
            'complete': all(name in rows for name in names)}


def main():
    if os.name != 'nt':
        raise SystemExit('This census requires native Windows.')
    inherited = dict(os.environ)
    isolated = {key: value for key, value in inherited.items() if key.upper() != 'PSMODULEPATH'}
    actors = {'windows_inherited': probe('powershell.exe', inherited),
              'windows_isolated': probe('powershell.exe', isolated),
              'windows_installer_inbox': probe('powershell.exe', inherited, inbox_only=True)}
    if shutil.which('pwsh'):
        actors['pwsh_inherited'] = probe('pwsh', inherited)
    for value in actors.values():
        value['available_count'] = sum(value['available'].values())
    print(json.dumps({'actors': actors}))
    # Gate the environment used by the real installer. Other actors are a
    # measurement, including a parent's deliberately incompatible defaults.
    installer = actors['windows_installer_inbox']
    return 0 if installer['complete'] and installer['exit_code'] == 0 and installer['available_count'] == 3 else 1


if __name__ == '__main__':
    raise SystemExit(main())
