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
        button.setBackground(NativeUi.feedback(activity, NativeUi.glass(activity, 24), 24));
        button.setPadding(0, 0, 0, 0);
        button.setContentDescription("Send clipboard");
        button.setTooltipText("Send clipboard");
        button.setOnClickListener(v -> preview(activity));
        return button;
    }

    private static void preview(MainActivity activity) {
        if (!ReportService.prefs(activity).getBoolean("enabled", false)) {
            toast(activity, "Connect to your private server first.");
            return;
        }
        if (!ClipboardSync.enabled(activity)) {
            new AlertDialog.Builder(activity).setTitle("Shared clipboard")
                    .setMessage("Send copied text to your laptop.")
                    .setPositiveButton("Turn on", (dialog, which) -> activity.enableClipboardSharing())
                    .setNegativeButton("Cancel", null).show();
            return;
        }
        ClipboardManager clipboard = (ClipboardManager) activity.getSystemService(Context.CLIPBOARD_SERVICE);
        ClipData clip = clipboard == null ? null : clipboard.getPrimaryClip();
        CharSequence content = clip == null || clip.getItemCount() == 0 ? null : clip.getItemAt(0).getText();
        if (content == null || content.length() == 0) {
            toast(activity, "Copy some text first.");
            return;
        }
        String send = content.toString();
        ClipDescription description = clip.getDescription();
        boolean sensitive = description.getExtras() != null && description.getExtras().getBoolean("android.content.extra.IS_SENSITIVE");
        String preview = sensitive ? "Sensitive text" : send.length() > 220 ? send.substring(0, 220) + "…" : send;
        JSONObject status = activity.existingSync();
        String device = status == null || !status.optBoolean("ready") ? "Laptop · status unavailable"
                : status.optBoolean("laptop") ? "Laptop · online" : "Laptop · offline";
        Context context = activity.getApplicationContext();
        new AlertDialog.Builder(activity).setTitle("Send clipboard")
                .setMessage(device + "\n\n" + preview)
                .setPositiveButton("Send", (dialog, which) -> ClipboardSync.send(context, send, result -> {
                    switch (result) {
                        case SENT: toast(context, "Clipboard sent to laptop."); break;
                        case WAITING: toast(context, "Waiting for the laptop."); break;
                        case FAILED: toast(context, "Clipboard wasn’t sent."); break;
                    }
                }))
                .setNegativeButton("Cancel", null).show();
    }

    private static void toast(Context context, String text) {
        Toast.makeText(context, text, Toast.LENGTH_SHORT).show();
    }
}
