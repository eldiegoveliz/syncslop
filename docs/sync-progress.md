# Sync recovery and progress

The scheduler keeps durable per-path retry records. A failed batch is retried one path at a time with increasing delays, while other eligible paths continue. Known changing files are retried separately. Permission and storage failures remain visible; they are never interpreted as deletions.

A directory deletion waits for queued descendants. If a directory still contains unexpected children, the worker returns a bounded list of direct children from the failed plan path. The coordinator validates that response against the deletion plan and schedules ordinary two-device reconciliation. It invalidates the old deletion approval before replanning. It does not recursively erase an unknown directory. Excluded files remain excluded, and deletion recovery still requires trash receipts.

Jobs expire after 60 seconds for pings, 180 seconds for targeted inspection, or 900 seconds for transfers and other operations, subject to a shorter configured timeout. Retries keep existing snapshot, destination-hash, root-identity, and trash safeguards.

The dashboard, Android app, and Linux reporter use the same status feed. Authenticated `POST /api/sync-status` accepts an empty JSON object and binds the bearer token to the enrolled device address. It reports current pending checks, retry counts, per-folder state, device availability, and the last verified batch. Pending checks are not a file count or a transfer percentage. Status does not include filenames or raw errors. An old server sample, an offline worker, or unavailable telemetry cannot produce an up-to-date result. No verified progress for 15 minutes while work remains is surfaced as needing attention.

Android 0.3.4 shows the status near the top of the app and updates its quiet foreground notification, preserving Send clipboard. It polls every 30 seconds and expires old status after 90 seconds. Linux also polls independently every 30 seconds, replaces its progress notification, and limits attention, recovery, and completion alerts. Notification text never contains private paths. `reporter.py --status` prints a fresh status without emitting a notification. Linux notifications need the desktop's notification service and `notify-send`; absence of that optional program does not interrupt syncing.

Verification: `python3 -m unittest test_engine_resilience test_laptop_status test_scheduler test_reporter_updates` exercises recovery, status freshness, authentication, safe notifications, and updater behavior. `android/tests/check_sync_status.py --sdk /path/to/sdk` runs host status checks and compiles Android sources to DEX. Physical notification appearance and Android installation permissions require testing on the actual devices.

Automatic deletion approval revalidates the same inspected batch before the
scheduler selects another one. Unchanged checks finish from their verified
inspection without submitting empty transfer/apply jobs. New paths also inspect
unknown ancestors so the plan explicitly creates required folders.

Connection timeouts do not label every path in a batch as a bad file. A successful
two-device check releases older connection-only isolation. When a device reports
an exact changed path, only that path receives backoff. An unknown failure gets a
bounded batch recheck before repeated failures are isolated individually.
