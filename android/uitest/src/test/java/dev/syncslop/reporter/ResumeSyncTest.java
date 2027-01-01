package dev.syncslop.reporter;

import android.app.AlertDialog;
import android.app.Application;
import android.app.Notification;
import android.app.NotificationManager;
import android.content.Context;
import android.content.ContextWrapper;
import android.content.ComponentName;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.PackageInfo;
import android.os.Bundle;
import android.os.Looper;
import android.os.SystemClock;
import android.view.View;
import android.view.ViewGroup;
import android.widget.Button;
import android.widget.TextView;
import org.junit.Before;
import org.junit.Test;
import org.junit.runner.RunWith;
import org.robolectric.Robolectric;
import org.robolectric.RobolectricTestRunner;
import org.robolectric.RuntimeEnvironment;
import org.robolectric.annotation.Config;
import org.robolectric.annotation.LooperMode;
import org.robolectric.shadows.ShadowDialog;
import java.io.IOException;
import java.time.Duration;
import java.util.ArrayList;
import java.util.List;
import static org.junit.Assert.*;
import static org.robolectric.Shadows.shadowOf;

/** Starting sync after a restart, the one resume dialog, and a setup page that does not move under a tap. */
@RunWith(RobolectricTestRunner.class)
@Config(sdk = 35, qualifiers = "w384dp-h683dp-xhdpi")
@LooperMode(LooperMode.Mode.PAUSED)
public class ResumeSyncTest {
    private Application app;
    private SharedPreferences prefs;

    @Before public void reset() {
        app = RuntimeEnvironment.getApplication();
        prefs = ReportService.prefs(app);
        prefs.edit().clear().commit();
        PeerTermuxResult.foreground.clear();
        PackageInfo termux = new PackageInfo();
        termux.packageName = "com.termux";
        termux.versionName = "0.118.3";
        shadowOf(app.getPackageManager()).installPackage(termux);
        shadowOf(app).grantPermissions(WorkerTermuxInstall.PERMISSION);
    }

    private static void idle() { shadowOf(Looper.getMainLooper()).idle(); }

    private Notification notice() {
        return shadowOf((NotificationManager) app.getSystemService(Context.NOTIFICATION_SERVICE)).getNotification(SyncNotice.ID);
    }

    private static void find(View view, List<TextView> out) {
        if (view.getVisibility() != View.VISIBLE) return;
        if (view instanceof TextView) out.add((TextView) view);
        if (view instanceof ViewGroup) for (int i = 0; i < ((ViewGroup) view).getChildCount(); i++) find(((ViewGroup) view).getChildAt(i), out);
    }

    private static Button button(MainActivity activity, int label) {
        List<TextView> views = new ArrayList<>();
        find(activity.findViewById(android.R.id.content), views);
        for (TextView view : views)
            if (view instanceof Button && view.getText().toString().startsWith(activity.getString(label))) return (Button) view;
        throw new AssertionError("no button " + activity.getString(label));
    }

    private static int top(View view) {
        int[] at = new int[2];
        view.getLocationInWindow(at);
        return at[1];
    }

    private Intent command() {
        Intent intent = shadowOf(app).getNextStartedService();
        while (intent != null && !"com.termux.RUN_COMMAND".equals(intent.getAction())) intent = shadowOf(app).getNextStartedService();
        return intent;
    }

    private void finish(String output) { finish("start", output); }

    private void finish(String action, String output) {
        prefs.edit().putString("peer_active_action", action).putString("peer_attempt", "fixture")
                .putLong("peer_elapsed_until", SystemClock.elapsedRealtime() + 60000).commit();
        Bundle value = new Bundle();
        value.putInt("exitCode", 0);
        value.putInt("err", -1);
        value.putString("stdout", output);
        new PeerTermuxResult().onReceive(app, new Intent(app, PeerTermuxResult.class).putExtra("peer_action", action)
                .putExtra("peer_attempt", "fixture").putExtra("result", value));
    }

    @Test public void termuxIsStartedTheWayAndroidAllowsFromTheBackground() throws Exception {
        Intent[] sent = new Intent[1];
        Context closed = new ContextWrapper(app) {
            @Override public ComponentName startService(Intent intent) { throw new IllegalStateException("app is in background"); }
            @Override public ComponentName startForegroundService(Intent intent) { sent[0] = intent; return intent.getComponent(); }
        };
        Intent command = new Intent("com.termux.RUN_COMMAND").setClassName("com.termux", "com.termux.app.RunCommandService");
        TermuxAccess.start(closed, command);
        assertSame(command, sent[0]);
        Context restricted = new ContextWrapper(app) {
            @Override public ComponentName startForegroundService(Intent intent) { return null; }
        };
        try { TermuxAccess.start(restricted, command); fail("a start Android dropped is a failure"); }
        catch (IOException expected) { }
    }

    @Test public void aFailedStartAfterARestartIsAnnouncedUntilSyncIsBack() {
        prefs.edit().putBoolean("peer_enabled", true).commit();
        // This test APK has no engine assets, so the start fails.
        new BootReceiver().onReceive(app, new Intent(Intent.ACTION_BOOT_COMPLETED));
        assertNotNull(notice());
        assertEquals(app.getString(R.string.sync_off_title), notice().extras.getString(Notification.EXTRA_TITLE));
        finish("{\"action\":\"start\",\"peer_result\":{\"running\":true}}");
        assertNull(notice());
        assertEquals(PeerTermuxAccess.KEEPER, command().getStringArrayExtra("com.termux.RUN_COMMAND_ARGUMENTS")[2]);
        assertNull("one keeper", command());
        finish("{\"action\":\"start\",\"peer_error\":\"OSError\"}");
        assertNotNull(notice());
        assertNull("nothing to keep", command());
        Robolectric.buildActivity(MainActivity.class).setup();
        assertNull("the app itself shows it now", notice());
    }

    @Test public void firstSetupKeepsTermuxActiveToo() {
        finish("bootstrap", "{\"action\":\"bootstrap\",\"peer_result\":{\"running\":true}}");
        assertTrue(prefs.getBoolean("peer_enabled", false));
        assertEquals(PeerTermuxAccess.KEEPER, command().getStringArrayExtra("com.termux.RUN_COMMAND_ARGUMENTS")[2]);
    }

    @Test public void aPhoneWithoutDirectSyncIsNotToldThatSyncIsOff() {
        new BootReceiver().onReceive(app, new Intent(Intent.ACTION_BOOT_COMPLETED));
        assertNull(notice());
    }

    @Test public void twoQuickTapsOpenOneResumeDialogAndItLeavesWhenSyncIsBack() {
        prefs.edit().putBoolean("peer_enabled", true).putBoolean("peer_overview_failed", true).commit();
        MainActivity activity = Robolectric.buildActivity(MainActivity.class).setup().visible().get();
        idle();
        Button resume = button(activity, R.string.recover_engine);
        int before = ShadowDialog.getShownDialogs().size();
        resume.performClick();
        resume.performClick();
        assertEquals(before + 1, ShadowDialog.getShownDialogs().size());
        AlertDialog dialog = (AlertDialog) ShadowDialog.getLatestDialog();
        assertTrue(dialog.isShowing());
        dialog.getButton(AlertDialog.BUTTON_NEGATIVE).performClick();
        idle();
        assertFalse(dialog.isShowing());
        resume.performClick();
        AlertDialog again = (AlertDialog) ShadowDialog.getLatestDialog();
        assertNotSame("cancel does not disable the button", dialog, again);
        assertTrue(again.isShowing());
        prefs.edit().putBoolean("peer_overview_failed", false).putString("peer_overview", "{\"title\":\"In sync\"}")
                .putLong("peer_overview_at", System.currentTimeMillis() + 1000).commit();
        shadowOf(Looper.getMainLooper()).idleFor(Duration.ofSeconds(3));
        assertFalse(again.isShowing());
    }

    private void setupButtonStays() {
        prefs.edit().putString("peer_status", "Allow Termux commands to continue. Tap the button again and choose Allow.").commit();
        MainActivity activity = Robolectric.buildActivity(MainActivity.class).setup().visible().get();
        activity.showPeerScreen("install");
        idle();
        Button primary = button(activity, R.string.allow_and_setup);
        int at = top(primary);
        int screen = activity.getResources().getDisplayMetrics().heightPixels;
        assertTrue("main action ends at " + (at + primary.getHeight()) + " of " + screen, at + primary.getHeight() < screen * 0.85);
        prefs.edit().putString("peer_status", "").commit();
        shadowOf(Looper.getMainLooper()).idleFor(Duration.ofSeconds(3));
        assertEquals("the button stays under the finger", at, top(primary));
        assertTrue(top(button(activity, R.string.setupguide_open_termux)) > at + primary.getHeight());
    }

    @Test public void setupButtonDoesNotMoveWhenTheMessageGoes() { setupButtonStays(); }

    @Test @Config(qualifiers = "b+es+419-w384dp-h683dp-xhdpi") public void setupButtonDoesNotMoveInSpanish() { setupButtonStays(); }

    @Test public void notificationsAreAskedForOnceAfterSetup() {
        prefs.edit().putBoolean("peer_enabled", true).commit();
        MainActivity activity = Robolectric.buildActivity(MainActivity.class).setup().visible().get();
        activity.beginSetup();
        assertArrayEquals(new String[]{"android.permission.POST_NOTIFICATIONS"}, shadowOf(activity).getLastRequestedPermission().requestedPermissions);
        assertTrue(prefs.getBoolean("sync_notice_asked", false));
    }
}
