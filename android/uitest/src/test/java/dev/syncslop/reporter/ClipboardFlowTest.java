package dev.syncslop.reporter;

import android.app.AlertDialog;
import android.content.ClipData;
import android.content.ClipDescription;
import android.content.ClipboardManager;
import android.content.Context;
import android.content.SharedPreferences;
import android.os.Looper;
import android.os.PersistableBundle;
import android.view.View;
import org.junit.Before;
import org.junit.Test;
import org.junit.runner.RunWith;
import org.robolectric.Robolectric;
import org.robolectric.RobolectricTestRunner;
import org.robolectric.RuntimeEnvironment;
import org.robolectric.android.controller.ActivityController;
import org.robolectric.annotation.Config;
import org.robolectric.annotation.LooperMode;
import org.robolectric.shadows.ShadowAlertDialog;
import org.robolectric.shadows.ShadowToast;
import static org.junit.Assert.*;
import static org.robolectric.Shadows.shadowOf;

/** Both Send clipboard entry points: the dock button and the notification action. Simulated, not a phone. */
@RunWith(RobolectricTestRunner.class)
@Config(sdk = 34, qualifiers = "w393dp-h852dp-xxhdpi")
@LooperMode(LooperMode.Mode.PAUSED)
public class ClipboardFlowTest {
    private Context app;
    private SharedPreferences prefs;

    @Before public void connected() {
        app = RuntimeEnvironment.getApplication();
        prefs = ReportService.prefs(app);
        prefs.edit().clear().putString("token", "fixture").putBoolean("enabled", true)
                .putBoolean("clipboard_enabled", true).commit();
        copy("meeting at 5", false);
    }

    private void copy(String text, boolean sensitive) {
        ClipData clip = ClipData.newPlainText("test", text);
        if (sensitive) {
            PersistableBundle extras = new PersistableBundle();
            extras.putBoolean(ClipDescription.EXTRA_IS_SENSITIVE, true);
            clip.getDescription().setExtras(extras);
        }
        ((ClipboardManager) app.getSystemService(Context.CLIPBOARD_SERVICE)).setPrimaryClip(clip);
    }

    private static void idle() { shadowOf(Looper.getMainLooper()).idle(); }

    /** Lets the clipboard worker try the (unreachable) server, then delivers its result to the main thread. */
    private static void flushDelivery() throws Exception {
        ClipboardSync.executor.submit(() -> { }).get();
        ClipboardSync.executor.submit(() -> { }).get();
        idle();
    }

    private static String message(AlertDialog dialog) {
        return String.valueOf(shadowOf(dialog).getMessage());
    }

    private void tapDock() {
        MainActivity activity = Robolectric.buildActivity(MainActivity.class).setup().visible().get();
        idle();
        View button = DockRenderTest.find(activity.getWindow().getDecorView(), activity.getString(R.string.send_clipboard));
        assertNotNull("dock clipboard button", button);
        button.performClick();
        idle();
    }

    private ClipboardSendActivity tapNotification() {
        ActivityController<ClipboardSendActivity> controller = Robolectric.buildActivity(ClipboardSendActivity.class).setup();
        controller.get().onWindowFocusChanged(true);
        idle();
        return controller.get();
    }

    @Test public void dockPreviewsByDefault() {
        tapDock();
        AlertDialog dialog = (AlertDialog) ShadowAlertDialog.getLatestDialog();
        assertNotNull(dialog);
        assertTrue(dialog.isShowing());
        assertTrue(message(dialog).contains("meeting at 5"));
        assertTrue(message(dialog).contains(app.getString(R.string.laptop_status_unavailable)));
    }

    @Test public void notificationPreviewsByDefaultAndClosesAfter() {
        ClipboardSendActivity activity = tapNotification();
        AlertDialog dialog = (AlertDialog) ShadowAlertDialog.getLatestDialog();
        assertNotNull(dialog);
        assertTrue(message(dialog).contains("meeting at 5"));
        assertFalse(activity.isFinishing());
        dialog.getButton(AlertDialog.BUTTON_NEGATIVE).performClick();
        idle();
        assertTrue(activity.isFinishing());
    }

    @Test public void dockFastSendReportsWaitingHonestly() throws Exception {
        prefs.edit().putBoolean(QuickClipboard.PREVIEW_KEY, false).commit();
        tapDock();
        assertNull(ShadowAlertDialog.getLatestDialog());
        flushDelivery();
        assertEquals(app.getString(R.string.waiting_for_laptop), ShadowToast.getTextOfLatestToast());
    }

    @Test public void notificationFastSendSkipsPreviewAndCloses() throws Exception {
        prefs.edit().putBoolean(QuickClipboard.PREVIEW_KEY, false).commit();
        ClipboardSendActivity activity = tapNotification();
        assertNull(ShadowAlertDialog.getLatestDialog());
        assertTrue(activity.isFinishing());
        flushDelivery();
        assertEquals(app.getString(R.string.waiting_for_laptop), ShadowToast.getTextOfLatestToast());
    }

    @Test public void sensitiveTextAlwaysAsksWithTextHidden() {
        prefs.edit().putBoolean(QuickClipboard.PREVIEW_KEY, false).commit();
        copy("hunter2-password", true);
        for (int entry = 0; entry < 2; entry++) {
            if (entry == 0) tapDock(); else tapNotification();
            AlertDialog dialog = (AlertDialog) ShadowAlertDialog.getLatestDialog();
            assertNotNull(dialog);
            assertTrue(message(dialog).contains(app.getString(R.string.sensitive_text)));
            assertFalse(message(dialog).contains("hunter2"));
            dialog.dismiss();
            idle();
        }
    }

    @Test public void sharingOffDockOffersTurnOnNotificationExplains() {
        prefs.edit().putBoolean("clipboard_enabled", false).commit();
        tapDock();
        AlertDialog dialog = (AlertDialog) ShadowAlertDialog.getLatestDialog();
        assertNotNull(dialog);
        assertEquals(app.getString(R.string.turn_on), String.valueOf(dialog.getButton(AlertDialog.BUTTON_POSITIVE).getText()));
        dialog.dismiss();
        idle();
        ClipboardSendActivity activity = tapNotification();
        assertSame("notification opened no dialog", dialog, ShadowAlertDialog.getLatestDialog());
        assertEquals(app.getString(R.string.enable_clipboard_first), ShadowToast.getTextOfLatestToast());
        assertTrue(activity.isFinishing());
    }

    @Test public void notConnectedSaysSo() {
        prefs.edit().putBoolean("enabled", false).commit();
        ClipboardSendActivity activity = tapNotification();
        assertEquals(app.getString(R.string.connect_server_first), ShadowToast.getTextOfLatestToast());
        assertTrue(activity.isFinishing());
    }

    @Test public void oversizedTextIsRefusedNotSent() throws Exception {
        prefs.edit().putBoolean(QuickClipboard.PREVIEW_KEY, false).commit();
        StringBuilder big = new StringBuilder();
        while (big.length() <= 8192) big.append("0123456789");
        copy(big.toString(), false);
        tapNotification();
        assertEquals(app.getString(R.string.clipboard_size_limit), ShadowToast.getTextOfLatestToast());
    }
}
