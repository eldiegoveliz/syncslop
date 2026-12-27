#!/usr/bin/env python3
"""Package reviewed coordinator/dashboard source with fixed archive timestamps."""
import argparse
import hashlib
import json
from pathlib import Path
import zipfile

FILES = ('automation.py', 'bridge_client.py', 'bridge_conflicts.py', 'cloud.py', 'device_reports.py',
         'device_manager.py', 'local_trash.py', 'device_agent.py', 'management.py',
         'monitor.py', 'queue_worker.py', 'reporter.py', 'resource_report.py',
         'scheduler.py', 'sync_status.py', 'settings_changes.py', 'web_sessions.py',
         'monitor.html', 'management_ui.js', 'LICENSE', 'NOTICE')


def main():
    source = Path(__file__).resolve().parents[1]
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, default=source / 'dist/syncslop-web.zip')
    args = parser.parse_args()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(args.output, 'w') as bundle:
        for name in sorted(FILES):
            info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            info.external_attr = 0o100644 << 16
            bundle.writestr(info, (source / name).read_bytes(), compress_type=zipfile.ZIP_DEFLATED)
    print(json.dumps({'artifact': str(args.output), 'files': len(FILES),
                      'sha256': hashlib.sha256(args.output.read_bytes()).hexdigest()}))


if __name__ == '__main__':
    main()
