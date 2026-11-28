package dev.syncslop.reporter;

import android.animation.ValueAnimator;
import android.content.SharedPreferences;
import android.content.res.ColorStateList;
import android.graphics.Color;
import android.graphics.Typeface;
import android.graphics.drawable.Drawable;
import android.graphics.drawable.GradientDrawable;
import android.graphics.drawable.RippleDrawable;
import android.os.Build;
import android.text.SpannableString;
import android.text.Spanned;
import android.text.format.DateFormat;
import android.text.style.AbsoluteSizeSpan;
import android.text.style.ForegroundColorSpan;
import android.text.style.StyleSpan;
import android.view.Gravity;
import android.view.View;
import android.view.WindowInsets;
import android.view.animation.PathInterpolator;
import android.view.accessibility.AccessibilityNodeInfo;
import android.widget.Button;
import android.widget.FrameLayout;
import android.widget.ImageButton;
import android.widget.ImageView;
import android.widget.LinearLayout;
import android.widget.RadioButton;
import android.widget.RadioGroup;
import android.widget.ScrollView;
import android.widget.TextView;
import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

import java.util.Date;

final class PeerScreen {
    private static final int CONTENT_WIDTH = 544;
    private static final PathInterpolator EASE_OUT = new PathInterpolator(.23f, 1f, .32f, 1f);
    private final MainActivity activity;
    private final AppAppearance colors;
    private final SharedPreferences prefs;
    private final String screen;
    private final LinearLayout content;
    final FrameLayout root;
    final Dock dock;
    private TextView headline, detail, note;
    private LinearLayout rows;
    private Button primary, refresh;
    private String renderedData;

    PeerScreen(MainActivity activity, String screen, Dock previousDock) {
        this.activity = activity;
        this.screen = screen;
        colors = activity.appearance;
        prefs = ReportService.prefs(activity);

        root = new FrameLayout(activity);
        root.setBackgroundColor(colors.paper);
        applyInsets(root);
        ScrollView scroll = new ScrollView(activity);
        scroll.setFillViewport(true);
        root.addView(scroll, new FrameLayout.LayoutParams(-1, -1));
        content = column(activity);
        content.setPadding(dp(22), dp(8), dp(22), dp(isRoot(screen) ? 112 : 18));
        scroll.addView(content, new FrameLayout.LayoutParams(contentWidth(), -2, Gravity.TOP | Gravity.CENTER_HORIZONTAL));

        LinearLayout navigation = new LinearLayout(activity);
        navigation.setGravity(Gravity.CENTER_VERTICAL);
        if (!isRoot(screen)) {
            Button back = actionRow(activity, "‹  Overview", "", () -> activity.showPeerScreen("home"));
            navigation.addView(back, new LinearLayout.LayoutParams(-2, -2));
        }
        navigation.addView(new View(activity), new LinearLayout.LayoutParams(0, 1, 1));
        navigation.addView(settingsIcon(), new LinearLayout.LayoutParams(dp(48), dp(48)));
        add(content, navigation, 0);
        TextView title = text(screenTitle(screen), 37, colors.ink, true);
        title.setLetterSpacing(-.035f);
        if (Build.VERSION.SDK_INT >= 28) title.setAccessibilityHeading(true);
        add(content, title, 13);

        if ("choice".equals(screen)) {
            modeChoice();
        } else if ("install".equals(screen)) {
            install();
        } else {
            if ("home".equals(screen)) {
                headline = text("", 23, colors.ink, true);
                headline.setAccessibilityLiveRegion(View.ACCESSIBILITY_LIVE_REGION_POLITE);
                add(content, headline, 20);
                detail = text("", 15, colors.muted, false);
                add(content, detail, 5);
            }
            note = text("", 13, colors.muted, false);
            add(content, note, 9);
            rows = column(activity);
            add(content, rows, 10);
        }
        dock = isRoot(screen) ? addDock(previousDock) : null;
        refresh();
    }

    static boolean isRoot(String screen) {
        return "home".equals(screen) || "folders".equals(screen) || "devices".equals(screen);
    }

    static String screenTitle(String screen) {
        if ("folders".equals(screen)) return "Folders";
        if ("devices".equals(screen)) return "Devices";
        if ("install".equals(screen)) return "This phone";
        if ("choice".equals(screen)) return "How to share";
        return "Overview";
    }

    static LinearLayout column(MainActivity activity) {
        LinearLayout view = new LinearLayout(activity);
        view.setOrientation(LinearLayout.VERTICAL);
        return view;
    }

    static ScrollView createScroll(MainActivity activity) {
        ScrollView view = new ScrollView(activity);
        view.setBackgroundColor(activity.appearance.paper);
        view.setFillViewport(true);
        applyInsets(view);
        return view;
    }

    private static void applyInsets(View view) {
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
    }

    private int contentWidth() {
        return Math.min(dp(CONTENT_WIDTH), dp(activity.getResources().getConfiguration().screenWidthDp));
    }

    private int dp(int value) { return dp(activity, value); }

    private static int dp(MainActivity activity, int value) {
        return Math.round(value * activity.getResources().getDisplayMetrics().density);
    }

    private TextView text(String copy, int size, int color, boolean bold) {
        TextView view = new TextView(activity);
        view.setText(copy);
        view.setTextSize(size);
        view.setTextColor(color);
        if (bold) view.setTypeface(Typeface.DEFAULT, Typeface.BOLD);
        return view;
    }

    private void add(LinearLayout target, View view, int top) {
        LinearLayout.LayoutParams params = new LinearLayout.LayoutParams(-1, -2);
        params.topMargin = dp(top);
        target.addView(view, params);
    }

    private static GradientDrawable shape(int color, float radius) {
        GradientDrawable drawable = new GradientDrawable();
        drawable.setColor(color);
        drawable.setCornerRadius(radius);
        return drawable;
    }

    private static RippleDrawable ripple(MainActivity activity, Drawable fill, int radius) {
        int tint = activity.appearance.accent & 0x00ffffff;
        return new RippleDrawable(ColorStateList.valueOf(0x24000000 | tint), fill,
                shape(Color.WHITE, dp(activity, radius)));
    }

    static Button actionRow(MainActivity activity, String label, String detail, Runnable action) {
        Button row = new Button(activity, null, android.R.attr.borderlessButtonStyle);
        row.setAllCaps(false);
        row.setTextSize(16);
        row.setTextColor(activity.appearance.ink);
        row.setGravity(Gravity.START | Gravity.CENTER_VERTICAL);
        row.setMinWidth(0);
        row.setMinimumWidth(0);
        row.setMinHeight(dp(activity, 48));
        row.setPadding(dp(activity, 3), dp(activity, 6), dp(activity, 8), dp(activity, 6));
        row.setBackground(ripple(activity, null, 8));
        row.setOnClickListener(v -> action.run());
        if (detail.isEmpty()) row.setText(label);
        else row.setText(twoLines(label, detail, activity.appearance.muted, 13));
        return row;
    }

    private static SpannableString twoLines(String label, String detail, int muted, int size) {
        SpannableString copy = new SpannableString(label + "\n" + detail);
        copy.setSpan(new StyleSpan(Typeface.BOLD), 0, label.length(), Spanned.SPAN_EXCLUSIVE_EXCLUSIVE);
        copy.setSpan(new ForegroundColorSpan(muted), label.length() + 1, copy.length(), Spanned.SPAN_EXCLUSIVE_EXCLUSIVE);
        copy.setSpan(new AbsoluteSizeSpan(size, true), label.length() + 1, copy.length(), Spanned.SPAN_EXCLUSIVE_EXCLUSIVE);
        return copy;
    }

    private ImageButton settingsIcon() {
        ImageButton settings = new ImageButton(activity);
        settings.setImageDrawable(icon(activity, "settings_gear", colors.accent));
        settings.setContentDescription("Settings");
        settings.setTooltipText("Settings");
        settings.setBackground(ripple(activity, null, 24));
        settings.setOnClickListener(v -> activity.showSettings());
        return settings;
    }

    private static Drawable icon(MainActivity activity, String name, int color) {
        int resource = activity.getResources().getIdentifier(name, "drawable", activity.getPackageName());
        Drawable drawable = activity.getDrawable(resource).mutate();
        drawable.setTint(color);
        return drawable;
    }

    static void reveal(View view, int offsetDp) {
        view.animate().cancel();
        if (!ValueAnimator.areAnimatorsEnabled()) {
            view.setAlpha(1f);
            view.setTranslationY(0f);
            return;
        }
        view.setAlpha(.72f);
        view.setTranslationY(offsetDp * view.getResources().getDisplayMetrics().density);
        view.animate().alpha(1f).translationY(0f).setDuration(180).setInterpolator(EASE_OUT).start();
    }

    void revealContent() {
        reveal(content, 6);
    }

    private Dock addDock(Dock previousDock) {
        Dock next = previousDock == null ? new Dock(activity) : previousDock;
        if (next.getParent() instanceof FrameLayout) ((FrameLayout) next.getParent()).removeView(next);
        FrameLayout.LayoutParams position = new FrameLayout.LayoutParams(
                Math.min(dp(310), contentWidth() - dp(34)), -2, Gravity.BOTTOM | Gravity.CENTER_HORIZONTAL);
        position.bottomMargin = dp(12);
        root.addView(next, position);
        next.select(screen);
        return next;
    }

    static final class Dock extends FrameLayout {
        private final String[] destinations = {"home", "folders", "devices"};
        private final LinearLayout[] tabs = new LinearLayout[destinations.length];
        private final ImageView[] icons = new ImageView[destinations.length];
        private final TextView[] labels = new TextView[destinations.length];
        private final MainActivity activity;
        private final LinearLayout strip;
        private final GradientDrawable selection;
        private ValueAnimator transition;
        private float left, right;
        private int selected = -1;

        Dock(MainActivity activity) {
            super(activity);
            this.activity = activity;
            AppAppearance colors = activity.appearance;
            GradientDrawable glass = new GradientDrawable(GradientDrawable.Orientation.TOP_BOTTOM,
                    new int[]{0xf0000000 | (colors.glassTop & 0x00ffffff),
                              0xe0000000 | (colors.glassBottom & 0x00ffffff)});
            glass.setCornerRadius(dp(activity, 40));
            glass.setStroke(dp(activity, 1), colors.glassEdge);
            setBackground(glass);
            setPadding(dp(activity, 5), dp(activity, 5), dp(activity, 5), dp(activity, 5));
            setElevation(dp(activity, 6));
            selection = shape(0x28000000 | (colors.accent & 0x00ffffff), dp(activity, 29));
            strip = new LinearLayout(activity);
            addView(strip, new FrameLayout.LayoutParams(-1, -2));
            addTab(0, "tab_overview");
            addTab(1, "tab_folders");
            addTab(2, "tab_devices");
        }

        private void addTab(int index, String iconName) {
            String destination = destinations[index];
            String title = screenTitle(destination);
            LinearLayout tab = column(activity);
            tab.setMinimumHeight(dp(activity, 52));
            tab.setPadding(dp(activity, 3), dp(activity, 4), dp(activity, 3), dp(activity, 4));
            tab.setGravity(Gravity.CENTER);
            tab.setBackground(ripple(activity, null, 29));
            tab.setFocusable(true);
            tab.setContentDescription(title);
            tab.setAccessibilityDelegate(new View.AccessibilityDelegate() {
                @Override public void onInitializeAccessibilityNodeInfo(View host, AccessibilityNodeInfo info) {
                    super.onInitializeAccessibilityNodeInfo(host, info);
                    info.setClassName(Button.class.getName());
                }
            });
            tab.setOnClickListener(v -> { if (selected != index) activity.showPeerScreen(destination); });
            strip.addView(tab, new LinearLayout.LayoutParams(0, -1, 1));
            tabs[index] = tab;

            ImageView image = new ImageView(activity);
            image.setImageDrawable(icon(activity, iconName, activity.appearance.muted));
            image.setScaleType(ImageView.ScaleType.CENTER_INSIDE);
            image.setImportantForAccessibility(View.IMPORTANT_FOR_ACCESSIBILITY_NO);
            tab.addView(image, new LinearLayout.LayoutParams(dp(activity, 24), dp(activity, 24)));
            icons[index] = image;

            TextView label = new TextView(activity);
            label.setText(title);
            label.setTextSize(11);
            label.setTextColor(activity.appearance.accent);
            label.setGravity(Gravity.CENTER);
            label.setImportantForAccessibility(View.IMPORTANT_FOR_ACCESSIBILITY_NO);
            tab.addView(label, new LinearLayout.LayoutParams(-2, -2));
            labels[index] = label;
        }

        void select(String destination) {
            int previous = selected;
            for (int i = 0; i < destinations.length; i++) {
                boolean active = destinations[i].equals(destination);
                if (active) selected = i;
                tabs[i].setSelected(active);
                icons[i].getDrawable().setTint(active ? activity.appearance.accent : activity.appearance.muted);
                labels[i].setVisibility(active ? View.VISIBLE : View.GONE);
            }
            if (previous == selected) return;
            if (transition != null) transition.cancel();
            float destinationLeft = selected / (float) destinations.length;
            float destinationRight = (selected + 1) / (float) destinations.length;
            boolean animate = previous >= 0 && ValueAnimator.areAnimatorsEnabled();
            if (!animate) {
                left = destinationLeft;
                right = destinationRight;
                invalidate();
                return;
            }
            reveal(labels[selected], 3);
            float startLeft = left, startRight = right;
            float direction = Math.signum(destinationLeft - startLeft);
            transition = ValueAnimator.ofFloat(0f, 1f);
            transition.setInterpolator(EASE_OUT);
            transition.setDuration(230);
            transition.addUpdateListener(frame -> {
                float t = (float) frame.getAnimatedValue();
                float stretch = t * (1f - t) * .6f * direction;
                left = startLeft + (destinationLeft - startLeft) * (t - stretch);
                right = startRight + (destinationRight - startRight) * (t + stretch);
                invalidate();
            });
            transition.start();
        }

        @Override protected void dispatchDraw(android.graphics.Canvas canvas) {
            float width = strip.getWidth();
            boolean rtl = strip.getLayoutDirection() == View.LAYOUT_DIRECTION_RTL;
            selection.setBounds(strip.getLeft() + Math.round((rtl ? 1f - right : left) * width), strip.getTop(),
                    strip.getLeft() + Math.round((rtl ? 1f - left : right) * width), strip.getBottom());
            selection.draw(canvas);
            super.dispatchDraw(canvas);
        }
    }

    private void modeChoice() {
        RadioGroup group = new RadioGroup(activity);
        group.setOrientation(LinearLayout.VERTICAL);
        RadioButton sync = option(group, "Full sync", "Edits and deletions travel both ways.");
        RadioButton vault = option(group, "Vault backup", "Keep received copies after originals are deleted.");
        add(content, group, 20);
        primary = actionRow(activity, "Continue", "", () ->
                activity.chooseMode(group.getCheckedRadioButtonId() == vault.getId() ? "vault" : "sync"));
        primary.setTextColor(colors.accent);
        add(content, primary, 12);
        group.setOnCheckedChangeListener((choices, id) -> enabled(primary, id != -1));
        String saved = prefs.getString("peer_setup_mode", "");
        if ("vault".equals(saved)) group.check(vault.getId());
        if ("sync".equals(saved)) group.check(sync.getId());
        enabled(primary, group.getCheckedRadioButtonId() != -1);
    }

    private RadioButton option(RadioGroup group, String label, String detail) {
        RadioButton option = new RadioButton(activity);
        option.setId(View.generateViewId());
        option.setText(twoLines(label, detail, colors.muted, 14));
        option.setTextColor(colors.ink);
        option.setTextSize(16);
        option.setButtonTintList(ColorStateList.valueOf(colors.accent));
        option.setMinHeight(dp(64));
        option.setPadding(0, dp(8), dp(8), dp(8));
        option.setBackground(ripple(activity, null, 8));
        group.addView(option, new RadioGroup.LayoutParams(-1, -2));
        return option;
    }

    private void install() {
        detail = text("", 15, colors.muted, false);
        add(content, detail, 8);
        note = text("", 14, colors.muted, false);
        note.setAccessibilityLiveRegion(View.ACCESSIBILITY_LIVE_REGION_POLITE);
        add(content, note, 8);
        primary = actionRow(activity, "", "", activity::beginSetup);
        primary.setTextColor(colors.accent);
        add(content, primary, 10);
    }

    private static void enabled(Button button, boolean enabled) {
        button.setEnabled(enabled);
        button.setAlpha(enabled ? 1f : .6f);
    }

    private static void label(TextView view, String value) {
        if (!value.contentEquals(view.getText())) view.setText(value);
        view.setVisibility(value.isEmpty() ? View.GONE : View.VISIBLE);
    }

    private void refreshInstall(boolean installed, boolean busy, String action) {
        boolean termux = activity.hasTermux();
        label(detail, installed ? "" : termux
                ? "Tap Allow if Android asks. In the folder picker, choose Termux and tap Use this folder."
                : "Install Termux. Open it once, then return to Syncslop.");
        String status = prefs.getString("peer_status", "");
        int diagnostic = status.indexOf(" (");
        if (diagnostic >= 0) status = status.substring(0, diagnostic);
        if (installed) status = "Phone ready.";
        else if ("prepare".equals(action)) status = "Getting Termux ready…";
        else if ("bootstrap".equals(action)) status = "Installing Syncslop…";
        else if (busy) status = "Getting this phone ready…";
        label(note, status);
        label(primary, installed ? "Continue setup" : termux ? "Allow and set up" : "Get Termux");
        enabled(primary, !busy);
    }

    private void snapshotRows(String stored, JSONObject data, boolean installed, boolean known) {
        String signature = stored + "|" + installed + known + prefs.getBoolean("peer_guide_pending", false);
        if (signature.equals(renderedData)) return;
        renderedData = signature;
        rows.removeAllViews();
        primary = refresh = null;
        if (!installed) {
            rows.addView(actionRow(activity, "Set up this phone", "", () -> activity.showPeerScreen("install")));
            return;
        }
        if (known && data.optBoolean("storage_blocked")) {
            primary = actionRow(activity, "Storage controls", "", () -> activity.openDevicePage(""));
            primary.setTextColor(colors.accent);
            rows.addView(primary);
            return;
        }

        JSONArray folders = known ? data.optJSONArray("folders") : null;
        JSONArray devices = known ? data.optJSONArray("devices") : null;
        if ("home".equals(screen)) {
            rows.addView(actionRow(activity, "Folders", folders == null ? "" : String.valueOf(data.optInt("folder_count")),
                    () -> activity.showPeerScreen("folders")));
            rows.addView(actionRow(activity, "Devices", devices == null ? "" : data.optInt("device_count") + " paired",
                    () -> activity.showPeerScreen("devices")));
            boolean guide = prefs.getBoolean("peer_guide_pending", false);
            boolean connect = devices != null && devices.length() == 0;
            primary = actionRow(activity, guide ? "Continue setup" : connect ? "Connect a computer" : "Open device controls", "",
                    guide || !connect ? activity::openFromHome : () -> activity.openDevicePage("devices"));
            rows.addView(primary);
        } else if ("folders".equals(screen)) {
            for (int i = 0; folders != null && i < folders.length(); i++) {
                JSONObject folder = folders.optJSONObject(i);
                if (folder == null) continue;
                String name = folder.optString("name", "Folder");
                rows.addView(actionRow(activity, name, folder.optString("state"), () -> activity.openFolder(name)));
            }
            primary = actionRow(activity, "Manage folders", "", () -> activity.openDevicePage("folders"));
            rows.addView(primary);
        } else {
            for (int i = 0; devices != null && i < devices.length(); i++) {
                JSONObject device = devices.optJSONObject(i);
                if (device == null) continue;
                rows.addView(actionRow(activity, device.optString("name", "Device"), device.optString("state"),
                        () -> activity.openDevicePage("devices")));
            }
            primary = actionRow(activity, devices != null && devices.length() == 0 ? "Connect a computer" : "Manage devices",
                    "", () -> activity.openDevicePage("devices"));
            rows.addView(primary);
        }
        refresh = actionRow(activity, "Refresh status", "", () -> activity.checkPeerStatus(true));
        refresh.setTextColor(colors.accent);
        rows.addView(refresh);
        if ("home".equals(screen) && !prefs.getBoolean("peer_guide_pending", false)) {
            rows.addView(actionRow(activity, "Setup guide", "", () -> activity.showPeerScreen("choice")));
        }
    }

    void refresh() {
        if ("choice".equals(screen)) return;
        boolean installed = prefs.getBoolean("peer_enabled", false);
        boolean busy = activity.peerBusy();
        String action = activity.activePeerAction();
        if ("install".equals(screen)) {
            refreshInstall(installed, busy, action);
            return;
        }

        String stored = prefs.getString("peer_overview", "{}");
        JSONObject data;
        try { data = new JSONObject(stored); }
        catch (JSONException error) { data = new JSONObject(); }
        long checked = prefs.getLong("peer_overview_at", 0);
        boolean failed = prefs.getBoolean("peer_overview_failed", false);
        boolean stale = checked > 0 && System.currentTimeMillis() - checked > 90000;
        if (headline != null) {
            String status = data.optString("title", "Checking this phone…");
            String explanation = data.optString("detail");
            boolean attention = data.optString("tone").equals("attention");
            if (!installed) {
                status = "Ready to get started";
                explanation = "";
                attention = false;
            } else if (checked == 0 && !busy && !activity.canCheckPeerStatus()) {
                status = "Termux needs attention";
                explanation = "Check Termux access in Settings.";
                attention = true;
            } else if (failed) {
                status = "Status unavailable";
                explanation = "Refresh to check again.";
                attention = true;
            } else if (stale) {
                explanation = "Last known status. Refresh for an update.";
            }
            label(headline, status);
            label(detail, explanation);
            headline.setTextColor(attention ? colors.attention : colors.ink);
        }
        String checkedAt = checked == 0 ? "" : "Checked " + DateFormat.getTimeFormat(activity).format(new Date(checked));
        String feedback = "";
        if ("open".equals(action) || activity.openQueued()) feedback = "Opening device controls…";
        else if ("status".equals(action)) feedback = "Checking status…";
        else if (prefs.getBoolean("peer_open_failed", false)) feedback = "Couldn’t open device controls. Try again.";
        else if (failed && headline == null) feedback = "Status unavailable. Refresh to check again.";
        label(note, feedback.isEmpty() ? checkedAt : feedback);
        snapshotRows(stored, data, installed, !failed && checked > 0);
        if (primary != null) enabled(primary, !activity.openQueued() && (!busy || "status".equals(action)));
        if (refresh != null) enabled(refresh, !busy && !activity.openQueued());
    }
}
