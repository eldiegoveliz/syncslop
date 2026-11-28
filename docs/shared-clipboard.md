# Share text between your phone and laptop

1. Connect both devices to your private network.
2. Update the phone app to 0.3.3 and the laptop companion to version 23.
3. On Wayland, install `wl-clipboard` on the laptop. On X11, install `xclip`.
4. Open Syncslop on the phone and turn on **Share clipboard with laptop**.
5. Wait for **Clipboard connected**.
6. Copy new text on the laptop, then paste on the phone.
7. Copy text on the phone and tap **Send clipboard** in Syncslop or its notification. Paste on the laptop.

You can also select text on the phone and choose **Share → Syncslop**.

To stop sharing, turn off **Share clipboard with laptop**. Stopping phone reporting also stops clipboard delivery.

If the phone shows **Waiting for laptop clipboard connection**, wake the laptop and check its private connection. Confirm that its companion update has installed. The laptop service log reports missing clipboard tools or an unavailable desktop session without recording clipboard text.

Only text up to 8 KiB is supported. Pending text expires after two minutes. The server keeps one clipboard item in memory and writes no clipboard history. Clipboard traffic uses your existing paired credentials and private network.

Phone-to-laptop sending requires a user action. This release does not request Android log-reading permissions or implement automatic background clipboard reading. Screen-off delivery depends on Android allowing the reporting service to run.
