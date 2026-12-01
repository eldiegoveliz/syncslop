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
import android.text.style.RelativeSizeSpan;
import android.text.style.ForegroundColorSpan;
import android.text.style.StyleSpan;
import android.view.Gravity;
import android.view.View;
import android.view.ViewGroup;
import android.view.WindowInsets;
import android.view.animation.PathInterpolator;
import android.view.accessibility.AccessibilityNodeInfo;
import android.widget.Button;
import android.widget.FrameLayout;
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
    private LinearLayout hero;
    private ImageView statusIcon;
    private LinearLayout rows;
    private Button primary;
    private String renderedData;

    PeerScreen(MainActivity activity, String screen, Dock previousDock) {
        this.activity = activity;
        this.screen = screen;
        colors = activity.appearance;
        prefs = ReportService.prefs(activity);

        root = new FrameLayout(activity);
        root.setBackgroundColor(colors.paper);
        applyInsets(root);
        ScrollView scroll = isStatusPage(screen) ? new RefreshScrollView(activity, activity::refreshStatusPage)
                : new ScrollView(activity);
        scroll.setFillViewport(true);
        scroll.setClipToPadding(false);
        scroll.setVerticalScrollBarEnabled(false);
        root.addView(scroll, new FrameLayout.LayoutParams(-1, -1));
        content = column(activity);
        content.setPadding(dp(24), dp(16), dp(24), dp(isRoot(screen) ? 116 : 32));
        scroll.addView(content, new FrameLayout.LayoutParams(contentWidth(), -2, Gravity.TOP | Gravity.CENTER_HORIZONTAL));

        LinearLayout navigation = new LinearLayout(activity);
        navigation.setGravity(Gravity.CENTER_VERTICAL);
        if (!isRoot(screen)) {
            Button back = actionRow(activity, activity.backLabel(), "", activity::goBack);
            back.setTextColor(colors.accent);
            back.setCompoundDrawablesRelative(NativeUi.icon(activity, "nav_back", colors.accent, 20), null, null, null);
            back.setPadding(0, dp(6), dp(12), dp(6));
            navigation.addView(back, new LinearLayout.LayoutParams(-2, -2));
        }
        if (navigation.getChildCount() != 0) add(content, navigation, 0);
        LinearLayout toolbar = new LinearLayout(activity);
        toolbar.setGravity(Gravity.CENTER_VERTICAL);
        TextView title = text(activity.pageTitle(screen), 34, colors.ink, true);
        title.setLetterSpacing(-.04f);
        if (Build.VERSION.SDK_INT >= 28) title.setAccessibilityHeading(true);
        toolbar.addView(title, new LinearLayout.LayoutParams(0, -2, 1));
        View toolbarAction = "home".equals(screen) ? activity.overviewAction() : null;
        if (toolbarAction != null) toolbar.addView(toolbarAction, new LinearLayout.LayoutParams(dp(48), dp(48)));
        add(content, toolbar, 8);

        if (isSettings(screen)) {
            View settings = activity.settingsPage(screen);
            if (settings.getParent() instanceof ViewGroup) ((ViewGroup) settings.getParent()).removeView(settings);
            add(content, settings, 10);
        } else if ("choice".equals(screen)) {
            modeChoice();
        } else if ("install".equals(screen)) {
            install();
        } else {
            if ("home".equals(screen)) {
                hero = column(activity);
                hero.setPadding(dp(24), dp(22), dp(24), dp(24));
                GradientDrawable fill = new GradientDrawable(GradientDrawable.Orientation.TL_BR,
                        new int[]{colors.petrol, colors.dark ? 0xff1d515e : 0xff205260});
                fill.setCornerRadius(dp(30));
                fill.setStroke(1, colors.dark ? 0xff47747b : 0xff41636c);
                hero.setBackground(fill);
                LinearLayout heroTop = new LinearLayout(activity);
                heroTop.setGravity(Gravity.CENTER_VERTICAL);
                TextView phone = text("This phone", 14, colors.glacier, false);
                heroTop.addView(phone, new LinearLayout.LayoutParams(0, -2, 1));
                statusIcon = new ImageView(activity);
                statusIcon.setImportantForAccessibility(View.IMPORTANT_FOR_ACCESSIBILITY_NO);
                heroTop.addView(statusIcon, new LinearLayout.LayoutParams(dp(26), dp(26)));
                hero.addView(heroTop);
                headline = text("", 28, 0xffeff6f7, true);
                headline.setLetterSpacing(-.025f);
                headline.setAccessibilityLiveRegion(View.ACCESSIBILITY_LIVE_REGION_POLITE);
                add(hero, headline, 24);
                detail = text("", 15, 0xffcee5e8, false);
                detail.setLineSpacing(dp(3), 1);
                add(hero, detail, 8);
                add(content, hero, 22);
            }
            note = text("", 13, colors.muted, false);
            note.setAccessibilityLiveRegion(View.ACCESSIBILITY_LIVE_REGION_POLITE);
            add(content, note, 14);
            rows = column(activity);
            add(content, rows, 10);
        }
        dock = isRoot(screen) ? addDock(previousDock) : null;
        refresh();
    }

    static boolean isRoot(String screen) {
        return "home".equals(screen) || "folders".equals(screen) || "devices".equals(screen) || "settings".equals(screen);
    }

    static boolean isSettings(String screen) {
        return "settings".equals(screen) || screen.startsWith("settings.");
    }

    static boolean isStatusPage(String screen) {
        return "home".equals(screen) || "folders".equals(screen) || "devices".equals(screen)
                || "folder.detail".equals(screen) || "device.detail".equals(screen);
    }

    static String screenTitle(String screen) {
        if ("settings".equals(screen)) return "Settings";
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
        view.setIncludeFontPadding(false);
        view.setLineSpacing(dp(3), 1);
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
        row.setMinHeight(dp(activity, 64));
        row.setMinimumHeight(dp(activity, 64));
        row.setPadding(dp(activity, 14), dp(activity, 14), dp(activity, 14), dp(activity, 14));
        row.setCompoundDrawablePadding(dp(activity, 12));
        row.setCompoundDrawablesRelative(NativeUi.icon(activity, NativeUi.actionIcon(label), activity.appearance.accent, 22),
                null, NativeUi.icon(activity, "nav_forward", activity.appearance.muted, 16), null);
        row.setBackground(ripple(activity, null, 18));
        row.setStateListAnimator(null);
        row.setOnClickListener(v -> action.run());
        if (detail.isEmpty()) row.setText(label);
        else row.setText(twoLines(label, detail, activity.appearance.muted, 13));
        return row;
    }

    private static SpannableString twoLines(String label, String detail, int muted, int size) {
        SpannableString copy = new SpannableString(label + "\n" + detail);
        copy.setSpan(new StyleSpan(Typeface.BOLD), 0, label.length(), Spanned.SPAN_EXCLUSIVE_EXCLUSIVE);
        copy.setSpan(new ForegroundColorSpan(muted), label.length() + 1, copy.length(), Spanned.SPAN_EXCLUSIVE_EXCLUSIVE);
        copy.setSpan(new RelativeSizeSpan(size / 16f), label.length() + 1, copy.length(), Spanned.SPAN_EXCLUSIVE_EXCLUSIVE);
        return copy;
    }

    private static Drawable icon(MainActivity activity, String name, int color) {
        int resource = activity.getResources().getIdentifier(name, "drawable", activity.getPackageName());
        Drawable drawable = activity.getDrawable(resource).mutate();
        drawable.setTint(color);
        return drawable;
    }

    static void reveal(View view, int offsetDp) {
        view.animate().cancel();
        if (!ValueAnimator.areAnimatorsEnabled() || !view.isInTouchMode()) {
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
        if (next.getParent() instanceof ViewGroup) ((ViewGroup) next.getParent()).removeView(next);
        FrameLayout.LayoutParams position = new FrameLayout.LayoutParams(Math.min(dp(392), contentWidth() - dp(32)), -2,
                Gravity.BOTTOM | Gravity.CENTER_HORIZONTAL);
        position.bottomMargin = dp(12);
        root.addView(next, position);
        next.reserveSpace(content);
        next.select(screen);
        return next;
    }

    static final class Dock extends FrameLayout {
        private final String[] destinations = {"home", "folders", "devices", "settings"};
        private final LinearLayout[] tabs = new LinearLayout[destinations.length];
        private final ImageView[] icons = new ImageView[destinations.length];
        private final TextView[] labels = new TextView[destinations.length];
        private final MainActivity activity;
        private final LinearLayout strip;
        private final GradientDrawable selection;
        private ValueAnimator transition;
        private float left, right;
        private int selected = -1;
        private LinearLayout scrollContent;

        Dock(MainActivity activity) {
            super(activity);
            this.activity = activity;
            AppAppearance colors = activity.appearance;
            setBackground(NativeUi.glass(activity, 38));
            setPadding(dp(activity, 5), dp(activity, 5), dp(activity, 5), dp(activity, 5));
            setElevation(dp(activity, 12));
            if (Build.VERSION.SDK_INT >= 28) {
                setOutlineAmbientShadowColor(colors.petrol);
                setOutlineSpotShadowColor(colors.petrol);
            }
            selection = NativeUi.glass(activity, 31);
            selection.setColors(new int[]{colors.dark ? 0xff466a71 : 0xffffffff,
                    colors.dark ? 0xff30535c : 0xffbfe3e3});
            strip = new LinearLayout(activity);
            addView(strip, new FrameLayout.LayoutParams(-1, -2));
            addTab(0, "tab_overview");
            addTab(1, "tab_folders");
            addTab(2, "tab_devices");
            addTab(3, "settings_gear");
        }

        void reserveSpace(LinearLayout content) {
            scrollContent = content;
            updateContentSpace();
        }

        private void updateContentSpace() {
            if (scrollContent == null || getHeight() == 0) return;
            scrollContent.setPadding(scrollContent.getPaddingLeft(), scrollContent.getPaddingTop(),
                    scrollContent.getPaddingRight(), getHeight() + dp(activity, 36));
        }

        @Override protected void onSizeChanged(int width, int height, int oldWidth, int oldHeight) {
            super.onSizeChanged(width, height, oldWidth, oldHeight);
            updateContentSpace();
        }

        private void addTab(int index, String iconName) {
            String destination = destinations[index];
            String title = screenTitle(destination);
            LinearLayout tab = column(activity);
            tab.setMinimumHeight(dp(activity, 62));
            tab.setPadding(dp(activity, 3), dp(activity, 4), dp(activity, 3), dp(activity, 4));
            tab.setGravity(Gravity.CENTER);
            tab.setBackground(ripple(activity, null, 29));
            tab.setFocusable(true);
            tab.setContentDescription(title);
            tab.setAccessibilityDelegate(new View.AccessibilityDelegate() {
                @Override public void onInitializeAccessibilityNodeInfo(View host, AccessibilityNodeInfo info) {
                    super.onInitializeAccessibilityNodeInfo(host, info);
                    info.setClassName(Button.class.getName());
                    info.setSelected(host.isSelected());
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
            label.setTextSize(12);
            label.setTextColor(activity.appearance.accent);
            label.setPadding(0, dp(activity, 3), 0, 0);
            label.setIncludeFontPadding(false);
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
                labels[i].setTextColor(active ? activity.appearance.ink : activity.appearance.muted);
                labels[i].setTypeface(Typeface.DEFAULT, active ? Typeface.BOLD : Typeface.NORMAL);
            }
            if (previous == selected) return;
            if (transition != null) transition.cancel();
            float destinationLeft = selected / (float) destinations.length;
            float destinationRight = (selected + 1) / (float) destinations.length;
            boolean animate = previous >= 0 && ValueAnimator.areAnimatorsEnabled() && isInTouchMode();
            if (!animate) {
                left = destinationLeft;
                right = destinationRight;
                invalidate();
                return;
            }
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
        add(content, text("Choose what stays in sync.", 17, colors.muted, false), 12);
        RadioGroup group = new RadioGroup(activity);
        group.setOrientation(LinearLayout.VERTICAL);
        RadioButton sync = option(group, "Full sync", "Edits and deletions travel both ways.");
        RadioButton vault = option(group, "Vault backup", "Keep received copies after originals are deleted.");
        add(content, group, 20);
        primary = actionRow(activity, "Continue", "", () ->
                activity.chooseMode(group.getCheckedRadioButtonId() == vault.getId() ? "vault" : "sync"));
        NativeUi.primary(activity, primary);
        add(content, primary, 24);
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
        option.setMinHeight(dp(96));
        option.setPadding(dp(16), dp(18), dp(18), dp(18));
        android.graphics.drawable.StateListDrawable states = new android.graphics.drawable.StateListDrawable();
        states.addState(new int[]{android.R.attr.state_checked},
                NativeUi.surface(colors.dark ? 0xff254b54 : 0xffdeefef, colors.accent, dp(22)));
        states.addState(new int[]{}, NativeUi.surface(colors.surface, colors.glassEdge, dp(22)));
        option.setBackground(ripple(activity, states, 22));
        RadioGroup.LayoutParams lp = new RadioGroup.LayoutParams(-1, -2);
        lp.topMargin = dp(12);
        group.addView(option, lp);
        return option;
    }

    private void install() {
        ImageView phone = new ImageView(activity);
        phone.setImageDrawable(icon(activity, "phone_outline", colors.accent));
        phone.setPadding(dp(28), dp(28), dp(28), dp(28));
        phone.setBackground(NativeUi.glass(activity, 30));
        phone.setImportantForAccessibility(View.IMPORTANT_FOR_ACCESSIBILITY_NO);
        LinearLayout.LayoutParams phoneSize = new LinearLayout.LayoutParams(dp(104), dp(104));
        phoneSize.topMargin = dp(28);
        phoneSize.bottomMargin = dp(24);
        content.addView(phone, phoneSize);
        detail = text("", 17, colors.ink, false);
        add(content, detail, 8);
        note = text("", 14, colors.muted, false);
        note.setAccessibilityLiveRegion(View.ACCESSIBILITY_LIVE_REGION_POLITE);
        add(content, note, 8);
        primary = actionRow(activity, "", "", activity::beginSetup);
        NativeUi.primary(activity, primary);
        add(content, primary, 24);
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

    private void section(String title) {
        TextView heading = text(title, 18, colors.ink, true);
        if (Build.VERSION.SDK_INT >= 28) heading.setAccessibilityHeading(true);
        add(rows, heading, 24);
    }

    private void fact(String label, String value) {
        if (value.isEmpty()) return;
        LinearLayout item = column(activity);
        item.setPadding(dp(16), dp(14), dp(16), dp(14));
        item.setBackground(NativeUi.surface(colors.surface, colors.glassEdge, dp(18)));
        item.addView(text(label, 13, colors.muted, false));
        TextView fact = text(value, 17, colors.ink, false);
        fact.setTextIsSelectable(true);
        add(item, fact, 5);
        add(rows, item, 8);
    }

    private void entry(String title, String subtitle, String iconName, Runnable action) {
        Button row = actionRow(activity, title, subtitle, action);
        row.setCompoundDrawablesRelative(NativeUi.icon(activity, iconName, colors.accent, 24), null,
                NativeUi.icon(activity, "nav_forward", colors.muted, 16), null);
        row.setBackground(ripple(activity, NativeUi.surface(colors.surface, colors.glassEdge, dp(22)), 22));
        add(rows, row, 8);
    }

    private void empty(String title, String explanation, String iconName) {
        LinearLayout empty = column(activity);
        empty.setPadding(dp(22), dp(28), dp(22), dp(28));
        empty.setBackground(NativeUi.glass(activity, 26));
        ImageView image = new ImageView(activity);
        image.setImageDrawable(icon(activity, iconName, colors.accent));
        image.setImportantForAccessibility(View.IMPORTANT_FOR_ACCESSIBILITY_NO);
        empty.addView(image, new LinearLayout.LayoutParams(dp(32), dp(32)));
        add(empty, text(title, 21, colors.ink, true), 20);
        add(empty, text(explanation, 15, colors.muted, false), 8);
        add(rows, empty, 16);
    }

    private static String nameOf(JSONObject item, String fallback) {
        String name = item.optString("name", fallback);
        return "files".equals(name) && item.has("mode") ? "Syncslop files" : name;
    }

    private void folderRows(JSONArray folders, boolean existing, boolean ready) {
        for (int i = 0; folders != null && i < folders.length(); i++) {
            JSONObject folder = folders.optJSONObject(i);
            if (folder == null) continue;
            String name = nameOf(folder, "Folder");
            String state = ready ? folder.optString("state") : "Status unavailable";
            String last = ready ? folder.optString("last_sync") : "";
            String subtitle = last.isEmpty() ? state : state.isEmpty() ? last : state + " · " + last;
            entry(name, subtitle, "tab_folders",
                    () -> activity.openDetail(true, folder.optString("id", folder.optString("name")), name, existing));
        }
    }

    private void deviceRows(JSONArray devices, boolean existing, boolean ready) {
        for (int i = 0; devices != null && i < devices.length(); i++) {
            JSONObject device = devices.optJSONObject(i);
            if (device == null) continue;
            String name = nameOf(device, "Device");
            entry(name, ready ? device.optString("state") : "Status unavailable", "tab_devices",
                    () -> activity.openDetail(false, device.optString("id", device.optString("name")), name, existing));
        }
    }

    private JSONObject detailRow(JSONArray list) {
        for (int i = 0; list != null && i < list.length(); i++) {
            JSONObject item = list.optJSONObject(i);
            if (item != null && activity.detailKey.equals(item.optString("id", item.optString("name")))) return item;
        }
        return null;
    }

    private void detailPage(JSONArray list, boolean known, boolean folderPage) {
        JSONObject item = detailRow(list);
        if (item == null || !known) {
            empty("Waiting for status", "Pull down to check this phone again.", folderPage ? "tab_folders" : "tab_devices");
            return;
        }
        String state = item.optString("state", "");
        if (!state.isEmpty()) add(rows, text(state, 20, colors.status(item.optString("tone")), true), 4);
        if (folderPage) {
            fact("Last successful sync", item.optString("synced_at", item.optString("last_sync")));
            if (item.has("pending")) fact("Pending checks", String.valueOf(item.optInt("pending")));
            if (item.optInt("retries") > 0) fact("Retries", String.valueOf(item.optInt("retries")));
            if (item.optInt("scanned") > 0) fact("Entries checked", String.valueOf(item.optInt("scanned")));
            if (item.has("mode")) fact("Mode", "vault".equals(item.optString("mode")) ? "Vault backup" : "Full sync");
            if (!activity.detailExisting && item.has("mode") && !"Waiting for storage".equals(state)) {
                boolean paused = "Paused".equals(state);
                primary = actionRow(activity, paused ? "Resume this folder" : "Pause this folder", "",
                        () -> activity.nativeControls().run(paused ? "resume" : "pause",
                                NativePeerControls.fields("collection", activity.detailKey)));
                NativeUi.primary(activity, primary);
                add(rows, primary, 18);
            }
            if (item.has("issue")) fact("Needs attention", item.optString("issue"));
            JSONArray issues = item.optJSONArray("issues");
            if (issues != null && issues.length() != 0) {
                section("Current file issues");
                for (int i = 0; i < issues.length(); i++) add(rows, text(issues.optString(i), 15, colors.ink, false), 7);
            }
        } else {
            fact("Connection", item.optString("connection"));
            if (item.has("pending")) fact("Changes waiting", String.valueOf(item.optInt("pending")));
            if (item.optInt("applied") > 0) fact("Changes applied on this phone", String.valueOf(item.optInt("applied")));
            JSONArray shared = item.optJSONArray("shared");
            if (shared != null && shared.length() != 0) {
                section("Shared folders");
                for (int i = 0; i < shared.length(); i++) add(rows, text(shared.optString(i), 16, colors.ink, false), 5);
            }
        }
    }

    private void snapshotRows(String stored, JSONObject data, boolean installed, boolean known, JSONObject existing) {
        String signature = stored + "|" + installed + known + prefs.getBoolean("peer_guide_pending", false) + existing;
        if (signature.equals(renderedData)) return;
        renderedData = signature;
        rows.removeAllViews();
        primary = null;
        JSONArray existingFolders = existing == null ? null : existing.optJSONArray("folders");
        boolean existingReady = existing != null && existing.optBoolean("ready");
        JSONArray existingDevices = existing == null ? null : existing.optJSONArray("devices");
        JSONArray folders = data.optJSONArray("folders"), devices = data.optJSONArray("devices");
        boolean storage = data.optBoolean("storage_blocked"), stopped = data.optBoolean("stopped");
        NativePeerControls controls = activity.nativeControls();

        if ("folder.detail".equals(screen) || "device.detail".equals(screen)) {
            boolean isFolder = "folder.detail".equals(screen);
            detailPage(activity.detailExisting ? (isFolder ? existingFolders : existingDevices)
                    : (isFolder ? folders : devices), activity.detailExisting ? existingReady : known, isFolder);
            return;
        }
        if ("home".equals(screen)) {
            int count = existingFolders == null ? data.optInt("folder_count", -1) : existingFolders.length();
            if (existing != null && existingReady) {
                fact("Phone sync worker", existing.optBoolean("phone_online") ? "Running" : "Not responding");
                if (existing.optInt("pending") != 0) fact("Pending checks", String.valueOf(existing.optInt("pending")));
            } else if (installed && known) {
                fact("Sync engine", storage ? "Waiting for storage" : stopped ? "Stopped" : "Running");
            }
            entry(count < 0 ? "Folders" : count + (count == 1 ? " folder" : " folders"),
                    "View shared files", "tab_folders", () -> activity.showPeerScreen("folders"));
            boolean hasDevices = (existingDevices != null && existingDevices.length() != 0)
                    || (devices != null && devices.length() != 0);
            if (hasDevices) section("Your devices");
            if (existingDevices != null && existingDevices.length() != 0) deviceRows(existingDevices, true, existingReady);
            if (devices != null && devices.length() != 0) deviceRows(devices, false, known);
            if (installed && (storage || stopped) && existing != null) section("Sync between devices");
        } else if ("folders".equals(screen)) {
            if (existing != null) {
                if (existingFolders != null) folderRows(existingFolders, true, existingReady);
                else add(rows, text("Checking your folders…", 15, colors.muted, false), 0);
                if (installed && folders != null && folders.length() > 0) section("Sync between devices");
            }
            folderRows(folders, false, known);
            if ((known || !installed) && (folders == null || folders.length() == 0)
                    && (existingFolders == null || existingFolders.length() == 0) && existing == null)
                empty("Your files, together", installed ? "Choose a folder to share with your devices."
                        : "Set up this phone to start sharing folders.", "tab_folders");
        } else if ("devices".equals(screen)) {
            if (existingDevices != null && existingDevices.length() != 0) deviceRows(existingDevices, true, existingReady);
            if (existing != null && devices != null && devices.length() > 0) section("Sync between devices");
            deviceRows(devices, false, known);
            if ((known || !installed) && (devices == null || devices.length() == 0)
                    && (existingDevices == null || existingDevices.length() == 0))
                empty("Keep your devices close", installed ? "Connect a computer to share files securely."
                        : "Set up this phone, then connect your computer.", "tab_devices");
        }

        if (!installed) {
            if (existing == null || "devices".equals(screen)) {
                primary = actionRow(activity, existing == null ? "Set up this phone" : "Set up direct device sync",
                        "", () -> activity.showPeerScreen("choice"));
                NativeUi.primary(activity, primary);
                add(rows, primary, 20);
            }
            return;
        }
        if (storage || stopped) {
            primary = actionRow(activity, storage ? "Retry storage" : "Start sync", "",
                    () -> controls.run("retry", new JSONObject()));
        } else if ("folders".equals(screen)) {
            if (known && data.optBoolean("can_add_folder")) {
                primary = actionRow(activity, "Choose a folder", "", controls::addFolder);
            } else if (known && existing == null) {
                primary = actionRow(activity, "Update sync engine to add folders", "", activity::showUpdates);
            }
        } else if ("devices".equals(screen)) {
            primary = actionRow(activity, "Connect a computer", "", () -> controls.pairing(data.optBoolean("needs_network")));
        } else if (existing == null || prefs.getBoolean("peer_guide_pending", false)) {
            boolean needsComputer = devices == null || devices.length() == 0;
            primary = actionRow(activity, needsComputer ? "Connect a computer" : "See your folders", "",
                    () -> activity.showPeerScreen(needsComputer ? "devices" : "folders"));
        }
        if (primary != null) {
            NativeUi.primary(activity, primary);
            add(rows, primary, 20);
        }
    }

    void refresh() {
        if ("choice".equals(screen) || isSettings(screen)) return;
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
        JSONObject existing = activity.existingSync();
        if (headline != null) {
            String status = data.optString("title", "Checking this phone…");
            String explanation = data.optString("detail");
            String tone = data.optString("tone");
            if (!installed) {
                status = "Ready to get started";
                explanation = "";
                tone = "";
            } else if (checked == 0 && !busy && !activity.canCheckPeerStatus()) {
                status = "Termux needs attention";
                explanation = "Check Termux access in Settings.";
                tone = "attention";
            } else if (failed) {
                status = "Status unavailable";
                explanation = "Pull down to check again.";
                tone = "attention";
            } else if (stale) {
                explanation = "Last known status. Pull down to check again.";
                tone = "";
            }
            if (existing != null) {
                status = existing.optString("title", "Checking sync…");
                explanation = existing.optString("detail");
                tone = existing.optString("tone");
            }
            label(headline, status);
            label(detail, explanation);
            headline.setTextColor(0xffeff6f7);
            String symbol = "ready".equals(tone) ? "status_check"
                    : "attention".equals(tone) || "error".equals(tone) ? "status_attention" : "sync_mark";
            statusIcon.setImageDrawable(icon(activity, symbol, "attention".equals(tone) || "error".equals(tone)
                    ? 0xffffcf9b : colors.glacier));
        }
        String checkedAt = checked == 0 ? "" : "Checked " + DateFormat.getTimeFormat(activity).format(new Date(checked));
        String feedback = "";
        if (activity.manuallyRefreshing()) feedback = "Checking now…";
        else if (activity.nativeControls().pending()) feedback = "Working…";
        else if ("status".equals(action) && existing == null) feedback = "Checking status…";
        else if (failed && existing == null) feedback = "Can’t reach the sync engine.";
        label(note, feedback.isEmpty() && existing == null ? checkedAt : feedback);
        snapshotRows(stored, data, installed, !failed && !stale && checked > 0, existing);
        if (primary != null) enabled(primary, !activity.nativeControls().pending());
    }
}
