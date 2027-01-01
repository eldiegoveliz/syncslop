package dev.syncslop.reporter;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.content.Context;
import android.content.Intent;

/** Says that sync did not start by itself, for example after a restart. Opening the app is the way to fix it. */
final class SyncNotice {
    static final int ID = 3;
    static final String CHANNEL = "sync_off";

    private SyncNotice() { }

    static void show(Context context) {
        NotificationManager manager = (NotificationManager) context.getSystemService(Context.NOTIFICATION_SERVICE);
        Context text = AppLanguage.localized(context);
        manager.createNotificationChannel(new NotificationChannel(CHANNEL,
                text.getString(R.string.sync_off_channel), NotificationManager.IMPORTANCE_DEFAULT));
        PendingIntent open = PendingIntent.getActivity(context, ID, new Intent(context, MainActivity.class), PendingIntent.FLAG_IMMUTABLE);
        try {
            manager.notify(ID, new Notification.Builder(context, CHANNEL).setSmallIcon(android.R.drawable.stat_notify_error)
                    .setContentTitle(text.getString(R.string.sync_off_title)).setContentText(text.getString(R.string.sync_off_detail))
                    .setContentIntent(open).setAutoCancel(true).build());
        } catch (SecurityException ignored) { } // Without permission, Home still shows it.
    }

    static void clear(Context context) {
        ((NotificationManager) context.getSystemService(Context.NOTIFICATION_SERVICE)).cancel(ID);
    }
}
