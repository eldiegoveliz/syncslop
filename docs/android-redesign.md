# Android redesign proposal

Keep the typography, plain lists, accessible targets, theme tokens and four-tab dock in [DESIGN.md](../DESIGN.md). The current patch addresses setup and recovery. The following changes are proposed for separate releases.

## First run

1. Home explains what will move. Choose two-way sync or backup to a vault. Show a concrete example of edits and deletions for each choice. Existing installations open their current status and can add direct sync separately.
2. Prepare this phone. Show one current task, remaining steps and Back. Explain why Termux runs the engine, identify the external download and provide a return instruction before leaving. Detect an installed compatible app. Explain command access and the home picker separately from file sharing. Disclose the variable package download before consent. Never request reporting or clipboard access as a setup prerequisite.
3. Connect. Offer scan, paste or share an invitation. Review device name, expiry and network choice before accepting. Distinguish reply required, reply saved, waiting for first authenticated contact and connected. Give the sender and recipient their respective next action. Allow cancellation and replacement of expired codes.
4. Choose files. Show the actual phone location, destination, sync direction and deletion behavior. Confirm the folder and peer before starting. Existing files require a separate migration review. Finish on Home with the first scan, transfer progress or a specific reason for waiting.

## Navigation and states

| Screen | Visible first | Detail and recovery |
| --- | --- | --- |
| Home | Current state, timestamp and one action | Show blocked items above recent transfers. Keep local engine, remote peer and server health distinct. Show stale data as last known. |
| Folders | Name, local location, direction and state | Location, destination, progress, pause, retry, conflicts and deletion review. Keep history below active work. |
| Devices | This phone, pending invitations, saved devices and last confirmed contact | Review identity, resend reply or troubleshoot network. Explain what disconnecting retains before confirmation. |
| Settings | Engine, updates, appearance and language | Keep opt-in reporting, clipboard, server and advanced repair separate. Show installed and bundled versions. |

Persist completed setup milestones. On return from Android settings, a picker or Termux, recheck the prerequisite. Preserve the selected mode after cancellation or rotation. On denied access offer settings, on unavailable storage offer reconnection, on download failure offer retry or visible manual help. Expire stalled operations and ignore old results. Never infer permission or a successful transfer from an elapsed timer.

## Rollout and acceptance

1. Validate the current fixes on a clean and upgraded signed preview in VAIO Waydroid. Test edited openssl.cnf, offline and slow repositories, lost callbacks, double taps and reboot. Require one install, preserved configuration, bounded failure and Home recovery without reinstalling.
2. Prototype first run and navigation with synthetic data. Walk both modes in English and Latin American Spanish at 320 dp, 200% font, light and dark, with TalkBack, keyboard and gesture navigation. Require reachable review actions, readable paths, logical focus and no clipped progress.
3. Ship setup and connection screens to preview first, then Home and details. Test two devices with an expired invitation, offline peer, paused folder, revoked storage and conflict. Require authenticated contact before a connected claim, matching file contents at the displayed path and explicit deletion confirmation.
4. Before stable rollout repeat on physical Android with screen off and after reboot. Verify existing identity, folder roots, held changes and reporting consent survive upgrade. Keep the previous navigation available during preview. Roll back the UI if state is lost or recovery fails, leaving engine data in place.
