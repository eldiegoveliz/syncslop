"""Small resource snapshots that preserve usable metrics when Android denies others."""
import json
import os
from pathlib import Path
import shutil
import time


class Collector:
    def __init__(self, proc=Path('/proc')):
        self.proc = Path(proc)
        self.previous = {}
        self.previous_cpu = None
        self.previous_time = None

    def sample(self, storage, platform='linux'):
        now = time.monotonic()
        resources = {name: None for name in (
            'cpu_percent', 'memory_total_bytes', 'memory_used_bytes', 'swap_used_bytes',
            'disk_total_bytes', 'disk_free_bytes', 'battery_percent')}
        resources['logical_cpus'] = os.cpu_count() or 1
        unavailable = []
        try:
            ticks = list(map(int, (self.proc / 'stat').read_text().splitlines()[0].split()[1:9]))
            total, idle = sum(ticks), ticks[3] + ticks[4]
            if self.previous_cpu and total > self.previous_cpu[0]:
                resources['cpu_percent'] = max(0, min(100, round(
                    100 * (1 - (idle - self.previous_cpu[1]) / (total - self.previous_cpu[0])), 2)))
            self.previous_cpu = total, idle
        except (OSError, ValueError, IndexError):
            unavailable.append('system CPU')
        try:
            memory = {line.split(':')[0]: int(line.split(':')[1].split()[0]) * 1024
                      for line in (self.proc / 'meminfo').read_text().splitlines()}
            resources.update(memory_total_bytes=memory['MemTotal'],
                             memory_used_bytes=memory['MemTotal'] - memory['MemAvailable'],
                             swap_used_bytes=memory['SwapTotal'] - memory['SwapFree'])
        except (OSError, ValueError, KeyError):
            unavailable.append('system memory')
        try:
            disk = shutil.disk_usage(storage)
            resources.update(disk_total_bytes=disk.total, disk_free_bytes=disk.free)
        except OSError:
            unavailable.append('disk space')
        processes, current = [], {}
        for directory in self.proc.iterdir():
            if not directory.name.isdigit():
                continue
            try:
                data = (directory / 'stat').read_text()
                fields = data.rsplit(')', 1)[1].split()
                pid, ticks, started = int(directory.name), int(fields[11]) + int(fields[12]), int(fields[19])
                previous = self.previous.get(pid)
                cpu = None
                if previous and previous[1] == started and self.previous_time is not None:
                    cpu = round(100 * max(0, ticks - previous[0]) / os.sysconf('SC_CLK_TCK')
                                / max(.001, now - self.previous_time), 2)
                current[pid] = ticks, started
                name = data[data.index('(') + 1:data.rindex(')')][:64]
                role = 'process'
                # Inspect locally to identify the worker; never transmit arguments.
                try:
                    if any(argument.rsplit(b'/', 1)[-1] == b'device_agent.py'
                           for argument in (directory / 'cmdline').read_bytes().split(b'\0')):
                        role, name = 'sync-worker', 'Syncslop sync worker'
                except OSError:
                    pass
                processes.append({'pid': pid, 'name': name, 'cpu_percent_one_core': cpu,
                                  'rss_bytes': max(0, int(fields[21])) * os.sysconf('SC_PAGE_SIZE'),
                                  'role': role, 'sampled_at': int(time.time())})
            except (OSError, ValueError, IndexError):
                continue
        self.previous, self.previous_time = current, now
        processes.sort(key=lambda p: (p['role'] == 'sync-worker',
                                     p['cpu_percent_one_core'] or 0, p['rss_bytes']), reverse=True)
        return {'version': 1, 'platform': platform, 'sampled_at': int(time.time()),
                'scope': 'termux-processes' if platform == 'android' else 'readable-processes',
                'resources': resources, 'processes': processes[:24], 'unavailable': unavailable}


if __name__ == '__main__':
    collector = Collector()
    collector.sample(Path.home(), 'android')
    time.sleep(1)
    print(json.dumps(collector.sample(Path.home(), 'android')))
