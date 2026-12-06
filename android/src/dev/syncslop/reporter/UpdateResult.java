package dev.syncslop.reporter;

import android.app.*;
import android.content.*;
import android.content.pm.PackageInstaller;

public class UpdateResult extends BroadcastReceiver {
    @Override public void onReceive(Context context, Intent intent) {
        int session = intent.getIntExtra(PackageInstaller.EXTRA_SESSION_ID, -1);
        if (session == -1 || session != ReportService.prefs(context).getInt("update_session", -1)) return;
        int status = intent.getIntExtra(PackageInstaller.EXTRA_STATUS, PackageInstaller.STATUS_FAILURE);
        if (status == PackageInstaller.STATUS_PENDING_USER_ACTION) {
            if (!Updater.allowed(context, true)) {
                context.getPackageManager().getPackageInstaller().abandonSession(session);
                ReportService.prefs(context).edit().remove("update_session").apply();
                return;
            }
            Intent confirm = intent.getParcelableExtra(Intent.EXTRA_INTENT);
            if (confirm == null) {
                Updater.status(context, "Android needs update confirmation. Check app updates again.");
                return;
            }
            Context text = AppLanguage.localized(context);
            NotificationManager manager = (NotificationManager) context.getSystemService(Context.NOTIFICATION_SERVICE);
            manager.createNotificationChannel(new NotificationChannel("updates", text.getString(R.string.app_updates), NotificationManager.IMPORTANCE_DEFAULT));
            PendingIntent open = PendingIntent.getActivity(context, 2, confirm, PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE);
            manager.notify(2, new Notification.Builder(context, "updates")
                .setSmallIcon(android.R.drawable.stat_sys_download_done)
                .setContentTitle(text.getString(R.string.confirm_app_update))
                .setContentText(text.getString(R.string.tap_to_complete_install))
                .setContentIntent(open).setAutoCancel(true).build());
            Updater.status(context, "Android requires confirmation. Tap the Syncslop update notification.");
            return;
        }
        ReportService.prefs(context).edit().remove("update_session").apply();
        if (status == PackageInstaller.STATUS_SUCCESS) {
            Updater.status(context, "App update installed");
        } else if (status == PackageInstaller.STATUS_FAILURE_ABORTED) {
            ReportService.prefs(context).edit().putBoolean("auto_updates", false).apply();
            Updater.status(context, "Update canceled. Automatic updates are off.");
        } else {
            Updater.status(context, "Android did not install the update (status " + status + ").");
        }
    }
}
