package dev.syncslop.reporter;

import android.app.AlertDialog;
import android.content.ClipData;
import android.content.ClipDescription;
import android.content.ClipboardManager;
import android.content.Context;
import android.content.res.ColorStateList;
import android.widget.ImageButton;
import android.widget.ImageView;
import android.widget.Toast;
import org.json.JSONObject;

final class QuickClipboard {
    static ImageButton action(MainActivity activity) {
        ImageButton button = new ImageButton(activity);
        button.setImageResource(activity.getResources().getIdentifier("clipboard_toolbar", "drawable", activity.getPackageName()));
        button.setScaleType(ImageView.ScaleType.CENTER);
        button.setImageTintList(ColorStateList.valueOf(activity.appearance.accent));
        button.setBackground(NativeUi.feedback(activity, null, 10));
        button.setPadding(0, 0, 0, 0);
        button.setContentDescription(activity.getString(R.string.send_clipboard));
        button.setTooltipText(activity.getString(R.string.send_clipboard));
        button.setOnClickListener(v -> preview(activity));
        return button;
    }

    private static void preview(MainActivity activity) {
        if (!ReportService.prefs(activity).getBoolean("enabled", false)) {
            toast(activity, activity.getString(R.string.connect_server_first));
            return;
        }
        if (!ClipboardSync.enabled(activity)) {
            new AlertDialog.Builder(activity).setTitle(activity.getString(R.string.shared_clipboard))
                    .setMessage(activity.getString(R.string.send_copied_text))
                    .setPositiveButton(activity.getString(R.string.turn_on), (dialog, which) -> activity.enableClipboardSharing())
                    .setNegativeButton(activity.getString(R.string.cancel), null).show();
            return;
        }
        ClipboardManager clipboard = (ClipboardManager) activity.getSystemService(Context.CLIPBOARD_SERVICE);
        ClipData clip = clipboard == null ? null : clipboard.getPrimaryClip();
        CharSequence content = clip == null || clip.getItemCount() == 0 ? null : clip.getItemAt(0).getText();
        if (content == null || content.length() == 0) {
            toast(activity, activity.getString(R.string.copy_some_text));
            return;
        }
        String send = content.toString();
        ClipDescription description = clip.getDescription();
        boolean sensitive = description.getExtras() != null && description.getExtras().getBoolean("android.content.extra.IS_SENSITIVE");
        String preview = sensitive ? activity.getString(R.string.sensitive_text) : send.length() > 220 ? send.substring(0, 220) + "…" : send;
        JSONObject status = activity.existingSync();
        String device = status == null || !status.optBoolean("ready") ? activity.getString(R.string.laptop_status_unavailable)
                : status.optBoolean("laptop") ? activity.getString(R.string.laptop_online) : activity.getString(R.string.laptop_offline);
        Context context = activity.getApplicationContext();
        new AlertDialog.Builder(activity).setTitle(activity.getString(R.string.send_clipboard))
                .setMessage(device + "\n\n" + preview)
                .setPositiveButton(activity.getString(R.string.send), (dialog, which) -> ClipboardSync.send(context, send, result -> {
                    switch (result) {
                        case SENT: toast(context, AppLanguage.localized(context).getString(R.string.clipboard_delivered)); break;
                        case WAITING: toast(context, AppLanguage.localized(context).getString(R.string.waiting_for_laptop)); break;
                        case FAILED: toast(context, AppLanguage.localized(context).getString(R.string.clipboard_failed)); break;
                    }
                }))
                .setNegativeButton(activity.getString(R.string.cancel), null).show();
    }

    private static void toast(Context context, String text) {
        Toast.makeText(context, text, Toast.LENGTH_SHORT).show();
    }
}
