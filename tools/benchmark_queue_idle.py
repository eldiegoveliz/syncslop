#!/usr/bin/env python3
"""Measure idle reads against disposable acknowledged history, never live data."""
import argparse
import json
import os
import sys
import tempfile
import time
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--history", type=int, default=8606)
    parser.add_argument("--polls", type=int, default=20)
    args = parser.parse_args()
    sys.path.insert(0, str(args.source.resolve()))
    from automation import LocalTransport
    from queue_worker import Queue

    with tempfile.TemporaryDirectory(prefix="bridge-idle-benchmark-") as temporary:
        queue = Queue(Path(temporary) / "queue", shared_gid=os.getgid())
        transport = LocalTransport(queue)
        db = queue.connect()
        with db:
            db.executemany(
                """INSERT INTO transfers
                   (id,source,destination,path,size,sha256,state,acknowledged_at)
                   VALUES (?,'laptop','phone','fixture.txt',0,?,'acknowledged',CURRENT_TIMESTAMP)""",
                ((f"{n:032x}", "0" * 64) for n in range(args.history)),
            )
        db.close()
        transport.manifests("coordinator")
        indexes = list(queue.outgoing.glob("*/index.json"))
        before = {path: (path.stat().st_ino, path.stat().st_mtime_ns) for path in indexes}
        cleanup_calls = 0
        original = queue.cleanup_transfer

        def count_cleanup(*values):
            nonlocal cleanup_calls
            cleanup_calls += 1
            return original(*values)

        queue.cleanup_transfer = count_cleanup
        wall_start, cpu_start = time.monotonic(), time.process_time()
        for _ in range(args.polls):
            assert transport.manifests("coordinator") == []
        cpu_seconds = time.process_time() - cpu_start
        elapsed = time.monotonic() - wall_start
        changed = sum(
            before[path] != (path.stat().st_ino, path.stat().st_mtime_ns)
            for path in indexes
        )
        print(json.dumps({
            "history_rows": args.history, "polls": args.polls,
            "cpu_seconds": round(cpu_seconds, 6),
            "wall_seconds": round(elapsed, 6),
            "historical_cleanup_calls_during_idle_reads": cleanup_calls,
            "rewritten_destination_indexes": changed,
        }, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
