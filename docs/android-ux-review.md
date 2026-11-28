# Android experience review

Overview should answer “What’s happening now, and do I need to do anything?”
On first launch it points to phone setup. The choice of what happens to files
comes after pairing, when a destination is known.
Setup and status are the two primary experiences. Installation details, engine
updates, and older dashboard reporting belong in Settings.

## Where the old app put work on the user

| Finding | Effect | Direction |
| --- | --- | --- |
| **Install standalone sync** led immediately into Termux and storage decisions. | A person could grant access before seeing whether deletes travel both ways. | Explain the next Android prompt just before opening it. Ask what happens to files before configuring the folder. Use the established data location as the default. |
| The app handed users off to a general controls page. | They had to infer where to pair, whether the receiver needed to agree, which folder rules to use, and how to know they were done. | Open the relevant device controls directly. Offer matching setup guides for Full sync and Vault backup. Finish with a test file the user opens on the other device. |
| A status label below settings mixed local process output with older reporting. | A running process could look like a finished transfer. A setup error could look like a terminal log. | Put a short status at the top, with an action and a last-checked time. Place a readable next step on the main screen and retain diagnostics in Settings. |
| The dashboard gave waiting work, transfer storage, and trash similar visual weight. | A first-time user had to translate the counts into a decision. | Lead with one outcome or problem. Use counts as evidence below it and open the relevant folder, receipt, or review when someone needs details. |
| The native helper checked update state when returning to the app. | A user arriving to check files could be looking at update output and find the next action busy. | Make checks for transfer status explicit and timestamped. Keep opted-in update behavior and resumable update requests behind their existing controls. |

## How setup should feel

A choice with consequences deserves a real decision. Full sync says that
deletions travel both ways before the user continues. Vault backup says copies
stay on the other device, and the guide ties that promise to the receiving
device's receipt. Both paths start with one folder and one harmless test file.

The steps have recognizable destinations. Android owns permission and folder
pickers. The local browser owns pairing, folder configuration, and receipts.
The guide goes through those controls in order. Back returns to the previous
step. Closing the guide takes the user to their device status. On a reload
within the same browser tab, the guide returns to its last step.

The guided browser panels ship in the signed peer bundle alongside the APK.
For a first preview, use a clean installation of the matching bundle. An APK
installed over an older peer with the same release number can still open that
peer's existing local page. Its saved folder rules continue to apply.

The current pairing protocol requires sending an invitation and bringing back
a reply. The screen names both devices' actions and makes the codes easy to
copy. A future pairing improvement should be evaluated on whether two people
can finish without sending a code through another app. That would require a
separate change to the pairing interaction.

## How status should read

| State | Message and action |
| --- | --- |
| Phone is ready, no peer | **Connect another device.** Continue the chosen setup path. |
| Scanning or preparing | **Preparing your folders.** Use an indeterminate indicator while the total is unknown. |
| Work pending or peer unreachable | Show what is waiting and name the next check. For vault sending, remind the user to keep originals. |
| Permission, storage, or file issue | Show a clear reason when available. Take the user to the affected item or the permission action. Healthy files can continue independently. |
| Pause, conflict, or held deletion | Show the state explicitly. Open the relevant settings or review. |
| No ordinary sync work queued | **No sync changes waiting.** A queue snapshot only describes pending work at the time it was checked. |
| Vault receipts confirmed | Count only versions that have receipts from every selected vault. Use Archives for the file-level receipt and for a restore. |
| Status check fails | Keep the previous check time. Mark the view unavailable or out of date and offer a retry. |

Use a timestamp and an immediate response to each tap. A status check can keep
the previous result on screen while it runs. Form fields and selections should
survive dashboard refreshes. Reserve a progress fraction for measured work with
a known total. A spinner or a short label suits preparation and network waits.

## Visual direction

Use the launcher icon’s blue for actions with alternate accents in Settings.
Use one palette per appearance across the launcher and local browser controls.
Overview leads with status and a timestamp when available. Folders and Devices
use flat rows with secondary labels where the engine reports a meaningful state.
A tinted, glass-like navigation bar groups those three views. Native press states
give immediate feedback, and the brief tab selection transition respects
Android’s animation setting.

The references contributed interaction patterns. Android's data-transfer
setup asks what to copy before starting. Google Photos puts backup state at the
top and gives each item its own status. Android's permission guidance keeps
prompts close to the action that needs them. [Android data transfer](https://support.google.com/android/answer/13761358) · [Google Photos backup status](https://support.google.com/photos/answer/9343402) · [Android permission guidance](https://developer.android.com/privacy-and-security/minimize-permission-requests)

## How to judge the next iteration

Start with someone who has never used Termux or Syncslop. Observe whether they
can choose the right mode, connect another device, and tell when the first
file is safe to open or recover. Record where they leave the app, where they
need help, and whether their interpretation of the status matches the real
peer state.

Test Android permissions and folder picking on a real phone, then repeat with
large text, denied access, offline peers, and after a reboot. Measure first-tap
response separately from setup and transfer duration. Those durations depend on
the device, connection, and files.
