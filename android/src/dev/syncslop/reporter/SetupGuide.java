package dev.syncslop.reporter;

import android.app.AlertDialog;
import android.content.ClipData;
import android.content.ClipboardManager;
import android.content.Context;
import android.content.Intent;
import android.net.Uri;
import android.provider.Settings;
import android.widget.Toast;

/** Recovery actions are fixed, visible commands; no downloaded shell scripts. */
final class SetupGuide {
    static final String PACKAGES = "dpkg --force-confold --configure -a && pkg update && pkg install -o Dpkg::Options::=--force-confold python openssl-tool";

    static void openTermux(MainActivity activity) {
        Intent open = activity.getPackageManager().getLaunchIntentForPackage("com.termux");
        if (open == null) activity.beginSetup();
        else {
            try { activity.startActivity(open); }
            catch (android.content.ActivityNotFoundException error) {
                Toast.makeText(activity, R.string.setupguide_open_first, Toast.LENGTH_LONG).show();
            }
        }
    }

    static void recovery(MainActivity activity) {
        new AlertDialog.Builder(activity).setTitle(R.string.setupguide_help)
                .setItems(new String[]{activity.getString(R.string.setupguide_packages),
                        activity.getString(R.string.setupguide_access), activity.getString(R.string.setupguide_permissions)}, (dialog, which) -> {
                    if (which == 0) packages(activity);
                    else if (which == 1) {
                        activity.repairTermux();
                    } else activity.startActivity(new Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS,
                            Uri.parse("package:" + activity.getPackageName())));
                }).setNegativeButton(R.string.close, null).show();
    }

    private static void packages(MainActivity activity) {
        new AlertDialog.Builder(activity).setTitle(R.string.setupguide_packages)
                .setMessage(activity.getString(R.string.setupguide_package_help, PACKAGES))
                .setPositiveButton(R.string.setupguide_copy_open, (dialog, which) -> {
                    ((ClipboardManager) activity.getSystemService(Context.CLIPBOARD_SERVICE))
                            .setPrimaryClip(ClipData.newPlainText("Termux", PACKAGES));
                    openTermux(activity);
                }).setNeutralButton(R.string.setupguide_open_termux, (dialog, which) -> openTermux(activity))
                .setNegativeButton(R.string.close, null).show();
    }
}
