package dev.syncslop.reporter;

import android.app.Activity;
import android.app.AlertDialog;
import android.content.ClipData;
import android.content.ClipDescription;
import android.content.ClipboardManager;
import android.content.Context;
import android.content.SharedPreferences;
import android.widget.Toast;

/**
 * One send-clipboard flow for the dock button and the notification action.
 * Default: preview the text and the laptop's status, then confirm. Fast send skips the preview,
 * except for text Android marks as sensitive, which always asks first with the text hidden.
 */
final class QuickClipboard {
    static final String PREVIEW_KEY = "clipboard_preview";

    static boolean previews(Context context) {
        return ReportService.prefs(context).getBoolean(PREVIEW_KEY, true);
    }

    /**
     * Reads the clipboard; the activity must have window focus. {@code enableSharing} offers to turn
     * sharing on when it is off (null: only explain). {@code done} runs once, when no dialog remains.
     */
    static void start(Activity activity, boolean dark, Runnable enableSharing, Runnable done) {
        Runnable finish = once(done);
        SharedPreferences prefs = ReportService.prefs(activity);
        if (!prefs.getBoolean("enabled", false)) {
            toast(activity, activity.getString(R.string.connect_server_first));
            finish.run();
            return;
        }
        if (!ClipboardSync.enabled(activity)) {
            if (enableSharing == null) {
                toast(activity, activity.getString(R.string.enable_clipboard_first));
                finish.run();
                return;
            }
            dialog(activity, dark).setTitle(activity.getString(R.string.shared_clipboard))
                    .setMessage(activity.getString(R.string.send_copied_text))
                    .setPositiveButton(activity.getString(R.string.turn_on), (d, which) -> enableSharing.run())
                    .setNegativeButton(activity.getString(R.string.cancel), null)
                    .setOnDismissListener(d -> finish.run()).show();
            return;
        }
        ClipboardManager clipboard = (ClipboardManager) activity.getSystemService(Context.CLIPBOARD_SERVICE);
        ClipData clip = clipboard == null ? null : clipboard.getPrimaryClip();
        CharSequence content = clip == null || clip.getItemCount() == 0 ? null : clip.getItemAt(0).getText();
        if (content == null || content.length() == 0) {
            toast(activity, activity.getString(clip == null && !activity.hasWindowFocus()
                    ? R.string.open_app_for_clipboard : R.string.copy_some_text));
            finish.run();
            return;
        }
        String send = content.toString();
        ClipDescription description = clip.getDescription();
        boolean sensitive = description.getExtras() != null && description.getExtras().getBoolean("android.content.extra.IS_SENSITIVE");
        Context context = activity.getApplicationContext();
        if (!sensitive && !previews(activity)) {
            deliver(context, send);
            finish.run();
            return;
        }
        String preview = sensitive ? activity.getString(R.string.sensitive_text) : send.length() > 220 ? send.substring(0, 220) + "…" : send;
        dialog(activity, dark).setTitle(activity.getString(R.string.send_clipboard))
                .setMessage(destination(activity) + "\n\n" + preview)
                .setPositiveButton(activity.getString(R.string.send), (d, which) -> deliver(context, send))
                .setNegativeButton(activity.getString(R.string.cancel), null)
                .setOnDismissListener(d -> finish.run()).show();
    }

    /** The laptop line comes from the last status sample; it never guesses when no sample exists. */
    private static String destination(Context context) {
        SyncStatus status = ReportService.currentSyncStatus(context);
        boolean ready = status.hasSample && !"unknown".equals(status.state);
        return context.getString(!ready ? R.string.laptop_status_unavailable
                : status.laptopOnline ? R.string.laptop_online : R.string.laptop_offline);
    }

    /** Toasts what happened: sent, waiting for the laptop (queued up to two minutes), or failed. */
    private static void deliver(Context context, String text) {
        ClipboardSync.send(context, text, result -> {
            switch (result) {
                case SENT: toast(context, AppLanguage.localized(context).getString(R.string.clipboard_delivered)); break;
                case WAITING: toast(context, AppLanguage.localized(context).getString(R.string.waiting_for_laptop)); break;
                case FAILED: toast(context, AppLanguage.localized(context).getString(R.string.clipboard_failed)); break;
            }
        });
    }

    private static AlertDialog.Builder dialog(Activity activity, boolean dark) {
        int theme = activity.getResources().getIdentifier(dark ? "SyncslopDialogDark" : "SyncslopDialogLight", "style", activity.getPackageName());
        return new AlertDialog.Builder(activity, theme);
    }

    private static Runnable once(Runnable action) {
        boolean[] ran = {false};
        return () -> {
            if (ran[0] || action == null) return;
            ran[0] = true;
            action.run();
        };
    }

    private static void toast(Context context, String text) {
        Toast.makeText(context, text, Toast.LENGTH_SHORT).show();
    }
}
