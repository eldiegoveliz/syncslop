# Set up Syncslop on Android

## Review file changes in Syncslop

On Home, tap **Review server deletions** to see pending private-server folders.
Choose one, check the destination devices and paths on each page, then tap
**Approve listed deletions** and confirm. Approval authorizes the next sync
to recheck the files and protect recoverable copies. Refresh after a connection
problem to see whether approval was recorded.

For standalone sync, tap **Review file changes** on Home when changes are held.
Review the exact paths under **Deletions on this device**. These controls stay
inside Syncslop. Use **Back to Syncslop** to return to Home.


Start with your phone and one other device, such as your laptop. Keep both
awake and on the same home Wi-Fi for your first test.

## Choose what you want

| Choose | What happens |
| --- | --- |
| **Full sync** | The same folder is available on both devices. New files, changes, and deletions travel both ways. Start with a small test folder. |
| **Vault backup** | Another device keeps copies and earlier versions of files from a folder on your phone. Deleting an original leaves copies the vault has already received. Check for a receipt before removing anything from your phone. |

You can choose the mode for each new folder later. The setup choice opens the
matching guide. It leaves any existing folder rules in place.

## Get your phone ready

1. Install Syncslop on your [other device](device-peer-setup.md). Open Syncslop there.
2. Install and open the signed [Syncslop Android app](updates.md).
3. In **Overview**, tap **Set up this phone**.
4. If Syncslop shows **Get Termux**, use that button to find the official
   Termux install. Open Termux once after installing, then return to Syncslop.
5. Tap **Allow and set up**. Choose **Allow** if Android asks about Termux.
6. If you see the folder picker, open its menu, choose **Termux**, then tap
   **Use this folder** and **Allow**. If Termux opens, return to Syncslop.
7. Wait for **Phone ready**, then tap **Continue setup**. Pair inside Syncslop.
   Allow notifications if you want to know when sync could not start after a restart.

If package setup stops, tap **Setup help and recovery**. Choose **Python or OpenSSL did not install** to copy the package command and open Termux. Run it there, wait for the prompt, then return to **Allow and set up**.

The default setup creates its own storage folder. Use a fresh test folder if
an older sync app already manages your files.

## Connect the two devices

1. On both devices, open **Connect devices**. Select **I already have a
   network**, then **Use this Wi-Fi or Ethernet network directly**. Tap
   **Review setup**, then **Apply this setup**.
2. On your phone, tap **Create invitation**, then **Copy invitation**. Pass the
   code privately to yourself, or use **Share code**. Paste it on the other device under
   **Connect devices → Join a device** and tap **Join device**.
3. Wait until both devices show **Connected**. If they cannot reach each other,
   the joining device keeps trying until the invitation expires. Check the network, or copy the reply code back to the
   phone under **The other device shows a reply code**. Older versions always
   use the reply code.
4. Return to the Android app. In **Overview**, tap **Setup guide**. Choose
   **Full sync** or **Vault backup**, then tap **Continue** to configure a
   folder and check your first transfer.

If you already use a private network to connect the devices, you can use it
instead of direct Wi-Fi. Keep invitations private. They expire after ten minutes.

## Full sync

1. Start with the **files** folder listed under **Folders** on both devices.
   On the phone, find it in the Android file manager under
   **Termux → Syncslop-peer → files** if you used the default setup location.
   If you chose a different storage location, open the folder shown under
   **Folders**. On your laptop, use the path shown under **Folders** there.
2. Put a small test file in the folder on one device.
3. Open the file on the other device. If it is still waiting, open Syncslop on
   both devices and check that they can reach each other.
4. Tap **I checked the test file** to leave the guide.

For a different folder, choose **Add an existing folder** on both devices.
Enter the same **Folder name** on both and choose **Full sync (two-way)**.
Each device can use a different folder location. Use a test folder before
sharing a folder whose deletions you want to mirror.

## Vault backup

1. On the receiving device, open **Archives**. Select your phone under **Allow
   archives on this device**, then tap **Save receiving permissions**.
2. On your phone, tap **Use Camera folder** to fill in the usual Android camera
   location. For a different folder, tap **Add an existing folder**. If the
   folder is already listed, edit its settings under **Folders**.
3. Confirm **Vault backup only**, select the receiving device, and save. For
   direct sending from your phone, leave **Keep a sender bridge copy** off.
   This uses less phone space. Keep the original file until its backup is
   confirmed.
4. Tap **Continue** in the guide. Take a test photo. Find it under
   **Archives → Versions sent from this device** and look for **Received by vault**.
5. On the receiving device, find that photo under **Archives**. Choose
   **Restore a copy**, give the test copy a new filename, and open it.
6. Tap **I checked the test file** on the phone to leave the guide.

If the Camera folder is unreadable, open Android **Settings → Apps → Termux →
Permissions** and allow files or storage access if offered. Return to Syncslop
and check the folder again. Camera locations can vary by phone or app.

## Check what is happening

Open **Overview** for the latest status check and your folder and device counts.
Tap **Refresh status** to check again. Use **Folders** and **Devices** to see
their latest states. Tap a folder to open its settings. Home shows changes that need approval.

- **Preparing your folders** means Syncslop is checking files before sending.
- **Waiting for a device** means the devices need a working connection. Keep
  the original files and check that Syncslop is running on both devices.
- **Review file changes** on Home opens this device’s private review. Expand **Review exact paths** to approve a deletion batch, or select which file version to keep. On a laptop, use **Review file changes** on Overview or open **Recovery**. Review the batch on the device where it is held.
- For a sync managed by the private dashboard, tap **Review private dashboard changes** on the phone, or open the private dashboard shortcut on the laptop. Expand **Review pending deletions**, check the paths and destination devices, and confirm. Diagnostic sharing can stay off. Both workers must verify the files and recovery storage before applying the deletions.
- **Backups confirmed** refers to the versions that have receipts. Check the
  specific file and each destination before deleting an original.


## If the file count stops moving

Open **Folders** and tap the affected folder. Its details show the scan phase and the path and reason when a read fails. For a permission error, restore Termux access to that folder. If two names differ only by letter case, give one a distinct name. Tap **Retry scan now** after correcting the problem. Other readable files can continue through the vault queue.

A checked file can still be waiting to reach the laptop. Look for **Received by vault** for that file before removing the phone original. These checks work with diagnostic sharing off. If you upgraded from an older release, [update the bundled Termux engine](updates.md#update-the-separate-termux-engine) to get the new scan behavior.

## Change the appearance

In the Android app, open **Settings → Appearance**. Choose **System**,
**Light**, or **Dark** under **Theme**. Under **Accent color**, choose
**App icon blue**, **Plum**, or **Copper**. Syncslop remembers both choices and
uses them in the app.
