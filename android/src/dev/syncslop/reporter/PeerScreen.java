package dev.syncslop.reporter;

import android.content.SharedPreferences;
import android.content.res.ColorStateList;
import android.graphics.Color;
import android.graphics.Typeface;
import android.graphics.drawable.GradientDrawable;
import android.graphics.drawable.RippleDrawable;
import android.os.Build;
import android.text.SpannableString;
import android.text.Spanned;
import android.text.style.AbsoluteSizeSpan;
import android.text.style.StyleSpan;
import android.text.format.DateFormat;
import android.view.Gravity;
import android.view.View;
import android.view.WindowInsets;
import android.widget.Button;
import android.widget.ImageView;
import android.widget.LinearLayout;
import android.widget.RadioButton;
import android.widget.RadioGroup;
import android.widget.ScrollView;
import android.widget.TextView;
import org.json.JSONObject;

import java.util.Date;

final class PeerScreen {
    private static final int PAPER = 0xfff7f8f3;
    private static final int INK = 0xff182d23;
    private static final int MUTED = 0xff4a6054;
    private static final int GREEN = 0xff245c46;
    private static final int MINT = 0xffe5efe6;
    private static final int LINE = 0xffc7d0c7;
    private static final int AMBER = 0xffffefdc;
    private static final int CONTENT_WIDTH = 560;
    private final MainActivity activity;
    private final SharedPreferences prefs;
    private final LinearLayout content;
    final ScrollView scroll;
    private TextView title, detail, info, checked, working;
    private LinearLayout statusCard;
    private Button primary, secondary, guide;

    PeerScreen(MainActivity activity, String screen) {
        this.activity = activity;
        prefs = ReportService.prefs(activity);
        scroll = createScroll(activity);
        content = column(activity);
        content.setPadding(dp(24), dp(16), dp(24), dp(24));
        scroll.addView(content);
        content.setLayoutParams(new android.widget.FrameLayout.LayoutParams(
                Math.min(activity.getResources().getDisplayMetrics().widthPixels, dp(CONTENT_WIDTH)),
                -2, Gravity.TOP | Gravity.CENTER_HORIZONTAL));
        header();
        switch (screen) {
            case "choice": choice(); break;
            case "install": install(); break;
            default: home();
        }
    }

    static LinearLayout column(MainActivity activity) {
        LinearLayout view = new LinearLayout(activity);
        view.setOrientation(LinearLayout.VERTICAL);
        return view;
    }

    static ScrollView createScroll(MainActivity activity) {
        ScrollView view = new ScrollView(activity);
        view.setBackgroundColor(PAPER);
        view.setFillViewport(true);
        view.setOnApplyWindowInsetsListener((v, insets) -> {
            if (Build.VERSION.SDK_INT >= 30) {
                android.graphics.Insets safe = insets.getInsets(WindowInsets.Type.systemBars()
                        | WindowInsets.Type.displayCutout() | WindowInsets.Type.ime());
                v.setPadding(safe.left, safe.top, safe.right, safe.bottom);
            } else {
                v.setPadding(insets.getSystemWindowInsetLeft(), insets.getSystemWindowInsetTop(),
                        insets.getSystemWindowInsetRight(), insets.getSystemWindowInsetBottom());
            }
            return insets;
        });
        return view;
    }

    private int dp(float value) {
        return Math.round(value * activity.getResources().getDisplayMetrics().density);
    }

    private TextView text(String copy, int size, int color, boolean bold) {
        TextView view = new TextView(activity);
        view.setText(copy);
        view.setTextSize(size);
        view.setTextColor(color);
        view.setTypeface(Typeface.create("sans-serif", bold ? Typeface.BOLD : Typeface.NORMAL));
        return view;
    }

    private void add(LinearLayout target, View view, int top) {
        LinearLayout.LayoutParams params = new LinearLayout.LayoutParams(-1, -2);
        params.topMargin = dp(top);
        target.addView(view, params);
    }

    private GradientDrawable shape(int color, int radius, int border) {
        GradientDrawable drawable = new GradientDrawable();
        drawable.setColor(color);
        drawable.setCornerRadius(dp(radius));
        if (border != Color.TRANSPARENT) drawable.setStroke(dp(1), border);
        return drawable;
    }

    private Button button(String label, boolean filled, Runnable action) {
        Button button = new Button(activity, null, android.R.attr.borderlessButtonStyle);
        button.setAllCaps(false);
        button.setTextSize(16);
        button.setText(label);
        button.setTextColor(filled ? Color.WHITE : GREEN);
        button.setMinimumHeight(dp(filled ? 52 : 48));
        button.setPadding(dp(14), dp(10), dp(14), dp(10));
        button.setBackground(new RippleDrawable(ColorStateList.valueOf(0x24245c46),
                shape(filled ? GREEN : Color.TRANSPARENT, 12, Color.TRANSPARENT),
                shape(Color.WHITE, 12, Color.TRANSPARENT)));
        button.setOnClickListener(v -> action.run());
        return button;
    }

    private void header() {
        LinearLayout header = new LinearLayout(activity);
        header.setGravity(Gravity.CENTER_VERTICAL);
        ImageView mark = new ImageView(activity);
        mark.setImageResource(activity.getResources().getIdentifier("sync_mark", "drawable", activity.getPackageName()));
        mark.setImportantForAccessibility(View.IMPORTANT_FOR_ACCESSIBILITY_NO);
        header.addView(mark, new LinearLayout.LayoutParams(dp(34), dp(34)));
        TextView brand = text("Syncslop", 22, INK, true);
        LinearLayout.LayoutParams name = new LinearLayout.LayoutParams(0, -2, 1);
        name.setMarginStart(dp(10));
        header.addView(brand, name);
        Button settings = button("Settings", false, activity::showSettings);
        settings.setPadding(dp(8), dp(10), 0, dp(10));
        header.addView(settings);
        add(content, header, 0);
    }

    private TextView heading(LinearLayout parent, String copy, int size, int top) {
        TextView view = text(copy, size, INK, true);
        if (Build.VERSION.SDK_INT >= 28) view.setAccessibilityHeading(true);
        add(parent, view, top);
        return view;
    }

    private RadioButton option(RadioGroup group, String label, String body) {
        RadioButton option = new RadioButton(activity);
        option.setId(View.generateViewId());
        SpannableString copy = new SpannableString(label + "\n" + body);
        copy.setSpan(new AbsoluteSizeSpan(20, true), 0, label.length(), Spanned.SPAN_EXCLUSIVE_EXCLUSIVE);
        copy.setSpan(new StyleSpan(Typeface.BOLD), 0, label.length(), Spanned.SPAN_EXCLUSIVE_EXCLUSIVE);
        option.setText(copy);
        option.setTextSize(16);
        option.setTextColor(INK);
        option.setButtonTintList(ColorStateList.valueOf(GREEN));
        option.setGravity(Gravity.CENTER_VERTICAL);
        // The framework positions the button before CompoundButton's text padding.
        option.setPadding(dp(16), dp(16), dp(14), dp(16));
        option.setMinHeight(dp(96));
        option.setBackground(shape(Color.WHITE, 16, LINE));
        RadioGroup.LayoutParams params = new RadioGroup.LayoutParams(-1, -2);
        params.topMargin = dp(12);
        group.addView(option, params);
        return option;
    }

    private void choice() {
        heading(content, "What should this phone do?", 34, 40);
        add(content, text("Choose what happens to files in the folders you add.", 16, MUTED, false), 12);
        RadioGroup options = new RadioGroup(activity);
        options.setOrientation(LinearLayout.VERTICAL);
        RadioButton sync = option(options, "Full sync",
                "Keep matching folders on both devices. Changes and deletions travel both ways.");
        RadioButton vault = option(options, "Vault backup",
                "Keep copies on another device, even after you delete the originals.");
        add(content, options, 14);
        primary = button("Continue", true, () -> activity.chooseMode(options.getCheckedRadioButtonId() == vault.getId() ? "vault" : "sync"));
        add(content, primary, 24);
        RadioGroup.OnCheckedChangeListener changed = (group, id) -> {
            sync.setBackground(shape(id == sync.getId() ? MINT : Color.WHITE, 16, id == sync.getId() ? GREEN : LINE));
            vault.setBackground(shape(id == vault.getId() ? MINT : Color.WHITE, 16, id == vault.getId() ? GREEN : LINE));
            enabled(primary, id != -1);
        };
        options.setOnCheckedChangeListener(changed);
        String saved = prefs.getString("peer_setup_mode", "");
        if ("vault".equals(saved)) options.check(vault.getId());
        else if ("sync".equals(saved)) options.check(sync.getId());
        changed.onCheckedChanged(options, options.getCheckedRadioButtonId());
    }

    private void install() {
        heading(content, "Get this phone ready", 34, 40);
        add(content, text("Syncslop uses Termux to find your files and send them while you use your phone.", 16, MUTED, false), 12);
        heading(content, "Allow Syncslop to use Termux", 19, 28);
        detail = text("", 16, MUTED, false);
        add(content, detail, 6);

        info = text("", 14, MUTED, false);
        info.setAccessibilityLiveRegion(View.ACCESSIBILITY_LIVE_REGION_POLITE);
        add(content, info, 16);
        primary = button("", true, activity::beginSetup);
        add(content, primary, 18);
        add(content, button("Change setup choice", false, () -> activity.showPeerScreen("choice")), 6);
        refresh();
    }

    private void home() {
        heading(content, "This phone", 34, 32);
        statusCard = column(activity);
        statusCard.setPadding(dp(20), dp(18), dp(20), dp(18));
        title = heading(statusCard, "", 23, 0);
        title.setAccessibilityLiveRegion(View.ACCESSIBILITY_LIVE_REGION_POLITE);
        detail = text("", 16, MUTED, false);
        add(statusCard, detail, 6);
        checked = text("", 13, MUTED, false);
        add(statusCard, checked, 12);
        add(content, statusCard, 20);

        primary = button("", true, activity::openFromHome);
        add(content, primary, 20);
        working = text("", 14, MUTED, false);
        working.setAccessibilityLiveRegion(View.ACCESSIBILITY_LIVE_REGION_POLITE);
        add(content, working, 4);
        secondary = button("Refresh status", false, () -> activity.checkPeerStatus(true));
        add(content, secondary, 4);
        guide = button("Setup guide", false, () -> activity.showPeerScreen("choice"));
        add(content, guide, 0);
        refresh();
    }

    private static void label(TextView view, String value) {
        if (!value.contentEquals(view.getText())) view.setText(value);
    }

    private static void enabled(Button button, boolean enabled) {
        button.setEnabled(enabled);
        button.setAlpha(enabled ? 1f : .55f);
    }

    private String readableStatus(String status) {
        // The full diagnostic remains visible in Settings for troubleshooting.
        int diagnostic = status.indexOf(" (");
        return diagnostic < 0 ? status : status.substring(0, diagnostic);
    }

    void refresh() {
        boolean busy = activity.peerBusy();
        String action = activity.activePeerAction();
        if (info != null) {
            boolean installed = prefs.getBoolean("peer_enabled", false);
            boolean termux = activity.hasTermux();
            label(detail, termux
                    ? "Tap below and choose Allow if Android asks. If a folder picker opens, select Termux and tap Use this folder. When Termux opens, return to Syncslop."
                    : "Install or update Termux from its official site. Open Termux once, then return here.");
            detail.setVisibility(installed ? View.GONE : View.VISIBLE);
            String status = prefs.getString("peer_status", "");
            String next = installed ? "Phone ready. Next, connect the other device and choose what to share."
                    : busy ? "Getting your phone ready…" : readableStatus(status);
            if ("prepare".equals(action)) {
                next = "Getting Termux ready. This can take a few minutes.";
            } else if ("bootstrap".equals(action)) {
                next = "Installing Syncslop. You can return here to check progress.";
            } else if ("open".equals(action)) {
                next = "Opening the setup guide in your browser…";
            } else if (prefs.getBoolean("peer_open_failed", false)) {
                next = "Could not open the device controls. Try again. If it still fails, open Settings for details.";
            }
            label(info, next);
            info.setVisibility(info.getText().length() == 0 ? View.GONE : View.VISIBLE);
            label(primary, installed ? "Continue setup" : termux ? "Allow and set up" : "Get Termux");
            enabled(primary, !busy);
            return;
        }
        if (statusCard == null) return;

        long time = prefs.getLong("peer_overview_at", 0);
        JSONObject state;
        try { state = new JSONObject(prefs.getString("peer_overview", "{}")); }
        catch (org.json.JSONException error) { state = new JSONObject(); }
        String headline = state.optString("title", "Checking this phone");
        String copy = state.optString("detail", "You can open your device controls while Syncslop checks its status.");
        if (prefs.getBoolean("peer_overview_failed", false)) {
            headline = "Status unavailable";
            copy = "Refresh to try again, or open the device controls for details.";
        } else if (time == 0 && !busy && !activity.hasTermux()) {
            headline = "Termux needs attention";
            copy = "Install or update Termux to check this phone.";
        } else if (time > 0 && System.currentTimeMillis() - time > 90000) {
            copy = "Last known status. Refresh to check what is happening now.";
        }
        label(title, headline);
        label(detail, copy);
        label(checked, time == 0 ? "" : "Last checked " + DateFormat.getTimeFormat(activity).format(new Date(time)));
        checked.setVisibility(time == 0 ? View.GONE : View.VISIBLE);
        String tone = !headline.equals(state.optString("title")) ? "neutral" : state.optString("tone");
        int color = "ready".equals(tone) ? MINT : "attention".equals(tone) ? AMBER : Color.WHITE;
        if (!Integer.valueOf(color).equals(statusCard.getTag())) {
            statusCard.setTag(color);
            statusCard.setBackground(shape(color, 18, LINE));
        }
        boolean resume = prefs.getBoolean("peer_guide_pending", false);
        label(primary, resume ? "Continue setup" : "Open device controls");
        enabled(primary, (!busy || "status".equals(action)) && !activity.openQueued());
        enabled(secondary, !busy && !activity.openQueued());
        String feedback = busy ? "Working…" : "";
        if ("status".equals(action)) feedback = "Checking status…";
        if ("open".equals(action) || activity.openQueued()) feedback = "Opening device controls…";
        if (!busy && !activity.openQueued() && prefs.getBoolean("peer_open_failed", false)) {
            feedback = "Could not open device controls. Try again or open Settings for details.";
        }
        label(working, feedback);
        working.setVisibility(feedback.isEmpty() ? View.GONE : View.VISIBLE);
        guide.setVisibility(resume ? View.GONE : View.VISIBLE);
    }
}
