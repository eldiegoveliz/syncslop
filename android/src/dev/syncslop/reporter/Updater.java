package dev.syncslop.reporter;

import android.app.PendingIntent;
import android.content.Context;
import android.content.Intent;
import android.content.pm.PackageInfo;
import android.content.pm.PackageInstaller;
import android.content.pm.PackageManager;
import android.content.pm.Signature;
import android.os.Build;
import org.json.JSONObject;
import java.io.*;
import java.net.HttpURLConnection;
import java.net.URL;
import java.util.concurrent.atomic.AtomicBoolean;

final class Updater {
    private static final AtomicBoolean busy = new AtomicBoolean();

    static long version(PackageInfo info) {
        return Build.VERSION.SDK_INT >= 28 ? info.getLongVersionCode() : info.versionCode;
    }

    static void status(Context context, String text) {
        ReportService.prefs(context).edit().putString("update_status", text).apply();
    }

    static void check(Context context, boolean manual) {
        if (!allowed(context, manual)) return;
        long last = ReportService.prefs(context).getLong("update_check_at", 0);
        if (!manual && System.currentTimeMillis() - last < 3600000) return;
        if (!busy.compareAndSet(false, true)) return;
        Context app = context.getApplicationContext();
        new Thread(() -> {
            File staged = null;
            try {
                ReportService.prefs(app).edit().putLong("update_check_at", System.currentTimeMillis()).apply();
                PackageManager manager = app.getPackageManager();
                PackageInstaller installer = manager.getPackageInstaller();
                int pending = ReportService.prefs(app).getInt("update_session", -1);
                if (pending != -1 && installer.getSessionInfo(pending) != null) return;
                status(app, "Checking signed app updates…");
                String server = Net.server(ReportService.prefs(app).getString("server", ""));
                JSONObject release = new JSONObject(new String(fetch(server + "/api/app-update", 16384), "UTF-8"));
                PackageInfo installed = manager.getPackageInfo(app.getPackageName(), 0);
                long current = version(installed), next = release.getLong("version_code");
                if (next <= current) {
                    status(app, "App " + installed.versionName + " is up to date");
                    return;
                }
                long size = release.getLong("bytes");
                String path = release.getString("download_path"), hash = release.getString("sha256");
                UpdatePolicy.validate(release.getString("package"), app.getPackageName(), next, current, path, hash, size);
                if (!manager.canRequestPackageInstalls()) {
                    status(app, "Update available. Allow installs from Syncslop in Android settings, then retry.");
                    return;
                }
                status(app, "Downloading signed app " + release.getString("version_name") + "…");
                staged = new File(app.getCacheDir(), "reporter-update.apk");
                try (FileOutputStream output = new FileOutputStream(staged)) {
                    output.write(fetch(server + path, size));
                    output.getFD().sync();
                }
                UpdatePolicy.verify(staged, size, hash);
                int flags = Build.VERSION.SDK_INT >= 28 ? PackageManager.GET_SIGNING_CERTIFICATES : PackageManager.GET_SIGNATURES;
                PackageInfo archive = manager.getPackageArchiveInfo(staged.getAbsolutePath(), flags);
                PackageInfo own = manager.getPackageInfo(app.getPackageName(), flags);
                if (archive == null || !app.getPackageName().equals(archive.packageName) || version(archive) != next)
                    throw new IOException("APK identity or version differs");
                Signature[] oldSigners = signers(own), newSigners = signers(archive);
                if (oldSigners == null || newSigners == null || oldSigners.length != 1 || newSigners.length != 1)
                    throw new IOException("APK signing identity differs");
                UpdatePolicy.verifySigner(oldSigners[0].toByteArray(), newSigners[0].toByteArray());
                // Recheck ownership after download. Switching to Obtainium or
                // disabling automatic updates revokes an in-flight check.
                if (!allowed(app, manual)) return;
                PackageInstaller.SessionParams params = new PackageInstaller.SessionParams(PackageInstaller.SessionParams.MODE_FULL_INSTALL);
                params.setAppPackageName(app.getPackageName());
                params.setSize(size);
                if (Build.VERSION.SDK_INT >= 31)
                    params.setRequireUserAction(PackageInstaller.SessionParams.USER_ACTION_REQUIRED);
                int id = installer.createSession(params);
                boolean committed = false;
                try (PackageInstaller.Session session = installer.openSession(id)) {
                    try (InputStream input = new FileInputStream(staged);
                         OutputStream output = session.openWrite("base.apk", 0, size)) {
                        byte[] buffer = new byte[8192];
                        int count;
                        while ((count = input.read(buffer)) != -1) output.write(buffer, 0, count);
                        session.fsync(output);
                    }
                    ReportService.prefs(app).edit().putInt("update_session", id)
                        .putString("update_status", "Installing verified app update…").commit();
                    PendingIntent result = PendingIntent.getBroadcast(app, id,
                        new Intent(app, UpdateResult.class), PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_MUTABLE);
                    if (!allowed(app, manual)) return;
                    session.commit(result.getIntentSender());
                    committed = true;
                } finally {
                    if (!committed) {
                        installer.abandonSession(id);
                        ReportService.prefs(app).edit().remove("update_session").apply();
                    }
                }
            } catch (Exception error) {
                status(app, "App update deferred: " + error.getMessage());
            } finally {
                if (staged != null) staged.delete();
                busy.set(false);
            }
        }, "syncslop-updater").start();
    }

    static boolean allowed(Context context, boolean manual) {
        android.content.SharedPreferences prefs = ReportService.prefs(context);
        return UpdateChoice.allow(prefs.getString("update_mode", prefs.getBoolean("auto_updates", false) ? UpdateChoice.BUILTIN : UpdateChoice.MANUAL),
                                  manual, prefs.getBoolean("auto_updates", false));
    }

    static void cancel(Context context) {
        android.content.SharedPreferences prefs = ReportService.prefs(context);
        int id = prefs.getInt("update_session", -1);
        if (id != -1) {
            try { context.getPackageManager().getPackageInstaller().abandonSession(id); } catch (Exception ignored) { }
            prefs.edit().remove("update_session").apply();
        }
        android.app.NotificationManager manager = (android.app.NotificationManager) context.getSystemService(Context.NOTIFICATION_SERVICE);
        if (manager != null) manager.cancel(2);
    }

    private static Signature[] signers(PackageInfo info) {
        if (Build.VERSION.SDK_INT >= 28) return info.signingInfo == null ? null : info.signingInfo.getApkContentsSigners();
        return info.signatures;
    }

    private static byte[] fetch(String address, long limit) throws Exception {
        HttpURLConnection connection = (HttpURLConnection) new URL(address).openConnection();
        connection.setConnectTimeout(10000);
        connection.setReadTimeout(10000);
        connection.setInstanceFollowRedirects(false);
        try {
            if (connection.getResponseCode() != 200) throw new IOException("Dashboard returned " + connection.getResponseCode());
            ByteArrayOutputStream output = new ByteArrayOutputStream();
            try (InputStream input = connection.getInputStream()) {
                byte[] buffer = new byte[8192];
                int count;
                while ((count = input.read(buffer)) != -1) {
                    if (output.size() + count > limit) throw new IOException("App update response too large");
                    output.write(buffer, 0, count);
                }
            }
            return output.toByteArray();
        } finally {
            connection.disconnect();
        }
    }
}
