package dev.syncslop.reporter;

import android.content.SharedPreferences;
import android.content.res.ColorStateList;
import android.graphics.Canvas;
import android.graphics.Color;
import android.graphics.Paint;
import android.graphics.Path;
import android.graphics.RectF;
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
    private final MainActivity activity;
    private final AppAppearance colors;
    private final SharedPreferences prefs;
    private final String screen;
    private final LinearLayout content;
    private final ScrollView scroll;
    final FrameLayout root;
    final Dock dock;
    private TextView title, headline, detail, note;
    private LinearLayout hero;
    private ImageView statusIcon;
    private LinearLayout rows;
    private Button primary, setupOpen, setupHelp;
    private TextView setupSteps;
    private String renderedData;

    PeerScreen(MainActivity activity, String screen, Dock previousDock) {
        this.activity = activity;
        this.screen = screen;
        colors = activity.appearance;
        prefs = ReportService.prefs(activity);

        root = new FrameLayout(activity);
        root.setBackgroundColor(colors.paper);
        applyInsets(root);
        scroll = isStatusPage(screen) ? new RefreshScrollView(activity, activity::refreshStatusPage)
                : new ScrollView(activity);
        scroll.setFillViewport(true);
        scroll.setClipToPadding(false);
        scroll.setVerticalScrollBarEnabled(false);
        root.addView(scroll, new FrameLayout.LayoutParams(-1, -1));
        content = column(activity);
        content.setPadding(dp(20), dp(12), dp(20), dp(isRoot(screen) ? 116 : 32));
        scroll.addView(content, new FrameLayout.LayoutParams(contentWidth(), -2, Gravity.TOP | Gravity.CENTER_HORIZONTAL));

        LinearLayout navigation = new LinearLayout(activity);
        navigation.setGravity(Gravity.CENTER_VERTICAL);
        if (!isRoot(screen)) {
            Button back = actionRow(activity, activity.backLabel(), "", R.drawable.nav_back, activity::goBack);
            back.setTextColor(colors.accent);
            back.setCompoundDrawablesRelative(NativeUi.icon(activity, R.drawable.nav_back, colors.accent, 20), null, null, null);
            back.setPadding(0, dp(6), dp(12), dp(6));
            navigation.addView(back, new LinearLayout.LayoutParams(-2, -2));
        }
        if (navigation.getChildCount() != 0) add(content, navigation, 0);
        LinearLayout toolbar = new LinearLayout(activity);
        toolbar.setGravity(Gravity.CENTER_VERTICAL);
        title = text(activity.pageTitle(screen), 26, colors.ink, true);
        title.setLetterSpacing(-.025f);
        if (Build.VERSION.SDK_INT >= 28) title.setAccessibilityHeading(true);
        toolbar.addView(title, new LinearLayout.LayoutParams(0, -2, 1));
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
                LinearLayout statusLine = new LinearLayout(activity);
                statusLine.setGravity(Gravity.CENTER_VERTICAL);
                statusIcon = new ImageView(activity);
                statusIcon.setImportantForAccessibility(View.IMPORTANT_FOR_ACCESSIBILITY_NO);
                statusLine.addView(statusIcon, new LinearLayout.LayoutParams(dp(24), dp(24)));
                headline = text("", 22, colors.ink, true);
                headline.setLetterSpacing(-.02f);
                headline.setAccessibilityLiveRegion(View.ACCESSIBILITY_LIVE_REGION_POLITE);
                LinearLayout.LayoutParams statusText = new LinearLayout.LayoutParams(0, -2, 1);
                statusText.setMarginStart(dp(10));
                statusLine.addView(headline, statusText);
                hero.addView(statusLine);
                detail = text("", 14, colors.muted, false);
                detail.setLineSpacing(dp(2), 1);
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
                || "folder.detail".equals(screen) || "device.detail".equals(screen) || "analytics".equals(screen);
    }

    static int screenTitle(String screen) {
        if ("settings".equals(screen)) return R.string.settings;
        if ("folders".equals(screen)) return R.string.folders;
        if ("devices".equals(screen)) return R.string.devices;
        if ("analytics".equals(screen)) return R.string.file_activity;
        if ("install".equals(screen)) return R.string.this_phone;
        if ("choice".equals(screen)) return R.string.how_to_share;
        return R.string.overview;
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
        view.setTextSize(size <= 15 ? colors.smallSize() : size < 20 ? 16 : size < 26 ? 22 : 26);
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

    static Button actionRow(MainActivity activity, int label, String detail, Runnable action) {
        return actionRow(activity, activity.getString(label), detail, NativeUi.actionIcon(label), action);
    }

    private static Button actionRow(MainActivity activity, String label, String detail, int icon, Runnable action) {
        Button row = new Button(activity, null, android.R.attr.borderlessButtonStyle);
        row.setAllCaps(false);
        row.setTextSize(16);
        row.setTextColor(activity.appearance.ink);
        row.setGravity(Gravity.START | Gravity.CENTER_VERTICAL);
        row.setMinWidth(0);
        row.setMinimumWidth(0);
        row.setMinHeight(dp(activity, 56));
        row.setMinimumHeight(dp(activity, 56));
        row.setPadding(dp(activity, 4), dp(activity, 10), dp(activity, 4), dp(activity, 10));
        row.setCompoundDrawablePadding(dp(activity, 12));
        row.setCompoundDrawablesRelative(NativeUi.icon(activity, icon, activity.appearance.accent, 22),
                null, NativeUi.icon(activity, R.drawable.nav_forward, activity.appearance.muted, 16), null);
        row.setBackground(NativeUi.feedback(activity, null, 18));
        row.setStateListAnimator(null);
        row.setOnClickListener(v -> action.run());
        if (detail.isEmpty()) row.setText(label);
        else row.setText(twoLines(label, detail, activity.appearance.muted, activity.appearance.smallSize()));
        return row;
    }

    private static SpannableString twoLines(String label, String detail, int muted, int size) {
        SpannableString copy = new SpannableString(label + "\n" + detail);
        copy.setSpan(new StyleSpan(Typeface.BOLD), 0, label.length(), Spanned.SPAN_EXCLUSIVE_EXCLUSIVE);
        copy.setSpan(new ForegroundColorSpan(muted), label.length() + 1, copy.length(), Spanned.SPAN_EXCLUSIVE_EXCLUSIVE);
        copy.setSpan(new RelativeSizeSpan(size / 16f), label.length() + 1, copy.length(), Spanned.SPAN_EXCLUSIVE_EXCLUSIVE);
        return copy;
    }

    private static Drawable icon(MainActivity activity, int resource, int color) {
        Drawable drawable = activity.getDrawable(resource).mutate();
        drawable.setTint(color);
        return drawable;
    }

    private Dock addDock(Dock previousDock) {
        Dock next = previousDock == null ? new Dock(activity) : previousDock;
        if (next.getParent() instanceof ViewGroup) ((ViewGroup) next.getParent()).removeView(next);
        root.setClipChildren(false);
        root.setClipToPadding(false);
        FrameLayout.LayoutParams position = new FrameLayout.LayoutParams(contentWidth(), -2,
                Gravity.BOTTOM | Gravity.CENTER_HORIZONTAL);
        position.bottomMargin = dp(Dock.LIFT);
        root.addView(next, position);
        next.reserveSpace(content);
        next.setSource(scroll, colors.paper);
        next.select(screen);
        return next;
    }

    /** Floating glass pill with four tabs, plus the send-clipboard circle beside it. See DESIGN.md, Dock. */
    static final class Dock extends LinearLayout {
        static final int HEIGHT = 64, SIDE = 20, LIFT = 24, GAP = 8, ICON = 26;
        private final String[] destinations = {"home", "folders", "devices", "settings"};
        private final int[] outlineIcons = {R.drawable.dock_home, R.drawable.dock_folders, R.drawable.dock_devices, R.drawable.dock_settings};
        private final int[] solid = {R.drawable.dock_home_on, R.drawable.dock_folders_on, R.drawable.dock_devices_on, R.drawable.dock_settings_on};
        private final FrameLayout[] tabs = new FrameLayout[destinations.length];
        private final ImageView[] icons = new ImageView[destinations.length];
        private final MainActivity activity;
        private final GlassSurface pill;
        private final LinearLayout strip;
        private GlassSurface circle;
        private View source;
        private final Paint far = new Paint(Paint.ANTI_ALIAS_FLAG), near = new Paint(Paint.ANTI_ALIAS_FLAG);
        private final Path outline = new Path();
        private final RectF bounds = new RectF();
        private final android.view.ViewTreeObserver.OnPreDrawListener follow = () -> {
            if (source != null && source.isDirty()) refreshGlass();
            return true;
        };
        private int selected = -1;
        private LinearLayout scrollContent;

        Dock(MainActivity activity) {
            super(activity);
            this.activity = activity;
            setClipChildren(false);
            setClipToPadding(false);
            setGravity(Gravity.CENTER_VERTICAL);
            setPadding(dp(activity, SIDE), 0, dp(activity, SIDE), 0);
            float density = activity.getResources().getDisplayMetrics().density;
            far.setColor(0xff000000);
            near.setColor(0xff000000);
            if (activity.appearance.dark) {
                far.setShadowLayer(20 * density, 0, 8 * density, 0x4d000000);
            } else {
                far.setShadowLayer(17 * density, 0, 6 * density, 0x2418202a);
                near.setShadowLayer(3 * density, 0, 1 * density, 0x1418202a);
            }

            pill = new GlassSurface(activity);
            pill.setForeground(pill.edge);
            strip = new LinearLayout(activity);
            strip.setPadding(dp(activity, 6), 0, dp(activity, 6), 0);
            pill.addView(strip, new FrameLayout.LayoutParams(-1, -1));
            for (int i = 0; i < destinations.length; i++) addTab(i);
            addView(pill, new LinearLayout.LayoutParams(0, dp(activity, HEIGHT), 1));

            LinearLayout.LayoutParams circle = new LinearLayout.LayoutParams(dp(activity, HEIGHT), dp(activity, HEIGHT));
            circle.setMarginStart(dp(activity, GAP));
            addView(clipboardButton(), circle);
        }

        private View clipboardButton() {
            GlassSurface button = new GlassSurface(activity);
            button.setForeground(new android.graphics.drawable.LayerDrawable(new Drawable[]{button.edge, press(activity)}));
            circle = button;
            button.setFocusable(true);
            button.setClickable(true);
            button.setDefaultFocusHighlightEnabled(false);
            String label = activity.getString(R.string.send_clipboard);
            button.setContentDescription(label);
            button.setTooltipText(label);
            button.setAccessibilityDelegate(buttonRole(false));
            button.setOnClickListener(v -> QuickClipboard.start(activity, activity.appearance.dark, activity::enableClipboardSharing, null));
            ImageView image = new ImageView(activity);
            image.setImageDrawable(icon(activity, R.drawable.clipboard_send, activity.appearance.accent));
            image.setImportantForAccessibility(View.IMPORTANT_FOR_ACCESSIBILITY_NO);
            button.addView(image, new FrameLayout.LayoutParams(dp(activity, ICON), dp(activity, ICON), Gravity.CENTER));
            return button;
        }

        private static Drawable press(MainActivity activity) {
            GradientDrawable mask = new GradientDrawable();
            mask.setColor(0xffffffff);
            mask.setCornerRadius(dp(activity, HEIGHT / 2));
            int ink = activity.appearance.ink;
            return new RippleDrawable(ColorStateList.valueOf(ink & 0x00ffffff | 0x1f000000), null, mask);
        }

        private static View.AccessibilityDelegate buttonRole(boolean selectable) {
            return new View.AccessibilityDelegate() {
                @Override public void onInitializeAccessibilityNodeInfo(View host, AccessibilityNodeInfo info) {
                    super.onInitializeAccessibilityNodeInfo(host, info);
                    info.setClassName(Button.class.getName());
                    if (selectable) info.setSelected(host.isSelected());
                }
            };
        }

        void setSource(View view, int paper) {
            source = view;
            pill.setSource(view, paper);
            circle.setSource(view, paper);
        }

        private void refreshGlass() {
            pill.refresh();
            circle.refresh();
        }

        @Override protected void onAttachedToWindow() {
            super.onAttachedToWindow();
            getViewTreeObserver().addOnPreDrawListener(follow);
        }

        @Override protected void onDetachedFromWindow() {
            getViewTreeObserver().removeOnPreDrawListener(follow);
            super.onDetachedFromWindow();
        }

        /** Soft shadow outside each glass shape only, so it never darkens the glass itself. */
        @Override protected void dispatchDraw(Canvas canvas) {
            for (View glass : new View[]{pill, circle}) {
                bounds.set(glass.getLeft(), glass.getTop(), glass.getRight(), glass.getBottom());
                if (bounds.isEmpty()) continue;
                outline.reset();
                outline.addRoundRect(bounds, bounds.height() / 2, bounds.height() / 2, Path.Direction.CW);
                canvas.save();
                canvas.clipOutPath(outline);
                canvas.drawPath(outline, far);
                if (!activity.appearance.dark) canvas.drawPath(outline, near);
                canvas.restore();
            }
            super.dispatchDraw(canvas);
        }

        void reserveSpace(LinearLayout content) {
            scrollContent = content;
            updateContentSpace();
        }

        private void updateContentSpace() {
            if (scrollContent == null || getHeight() == 0) return;
            scrollContent.setPadding(scrollContent.getPaddingLeft(), scrollContent.getPaddingTop(),
                    scrollContent.getPaddingRight(), getHeight() + dp(activity, LIFT + 16));
        }

        @Override protected void onSizeChanged(int width, int height, int oldWidth, int oldHeight) {
            super.onSizeChanged(width, height, oldWidth, oldHeight);
            updateContentSpace();
        }

        private void addTab(int index) {
            String destination = destinations[index];
            FrameLayout tab = new FrameLayout(activity);
            tab.setForeground(press(activity));
            tab.setFocusable(true);
            tab.setClickable(true);
            tab.setDefaultFocusHighlightEnabled(false);
            tab.setContentDescription(index == 0 ? activity.getString(R.string.home) : activity.getString(screenTitle(destination)));
            tab.setTooltipText(tab.getContentDescription());
            tab.setAccessibilityDelegate(buttonRole(true));
            tab.setOnClickListener(v -> { if (selected != index) activity.showPeerScreen(destination); });
            ImageView image = new ImageView(activity);
            image.setScaleType(ImageView.ScaleType.FIT_CENTER);
            image.setImportantForAccessibility(View.IMPORTANT_FOR_ACCESSIBILITY_NO);
            tab.addView(image, new FrameLayout.LayoutParams(dp(activity, ICON), dp(activity, ICON), Gravity.CENTER));
            strip.addView(tab, new LinearLayout.LayoutParams(0, -1, 1));
            tabs[index] = tab;
            icons[index] = image;
        }

        /** Unselected icons sit a step below muted text: 5.3:1 on the glass over the page, 3.7:1 worst case (light glass over black content). */
        private static int quiet(AppAppearance colors) {
            if (colors.highContrast) return colors.muted;
            return colors.dark ? 0xff9aa2ab : 0xff5f6b77;
        }

        void select(String destination) {
            AppAppearance colors = activity.appearance;
            for (int i = 0; i < destinations.length; i++) {
                boolean active = destinations[i].equals(destination);
                if (active) selected = i;
                tabs[i].setSelected(active);
                icons[i].setImageDrawable(icon(activity, active ? solid[i] : outlineIcons[i], active ? colors.ink : quiet(colors)));
            }
        }
    }

    private void modeChoice() {
        add(content, text(activity.getString(R.string.choose_what_syncs), 17, colors.muted, false), 12);
        RadioGroup group = new RadioGroup(activity);
        group.setOrientation(LinearLayout.VERTICAL);
        RadioButton sync = option(group, activity.getString(R.string.full_sync), activity.getString(R.string.full_sync_description));
        RadioButton vault = option(group, activity.getString(R.string.vault_backup), activity.getString(R.string.vault_backup_description));
        add(content, group, 20);
        primary = actionRow(activity, R.string.continue_label, "", () ->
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
        option.setText(twoLines(label, detail, colors.muted, colors.smallSize()));
        option.setTextColor(colors.ink);
        option.setTextSize(16);
        option.setButtonTintList(ColorStateList.valueOf(colors.accent));
        option.setMinHeight(dp(72));
        option.setPadding(dp(12), dp(12), dp(12), dp(12));
        android.graphics.drawable.StateListDrawable states = new android.graphics.drawable.StateListDrawable();
        states.addState(new int[]{android.R.attr.state_checked},
                NativeUi.surface((colors.accent & 0xffffff) | 0x18000000, colors.accent, dp(10)));
        states.addState(new int[]{}, NativeUi.surface(colors.surface, 0, dp(8)));
        option.setBackground(NativeUi.feedback(activity, states, 10));
        RadioGroup.LayoutParams lp = new RadioGroup.LayoutParams(-1, -2);
        lp.topMargin = dp(12);
        group.addView(option, lp);
        return option;
    }

    private void install() {
        ImageView phone = new ImageView(activity);
        phone.setImageDrawable(icon(activity, R.drawable.phone_outline, colors.accent));
        phone.setPadding(0, 0, 0, 0);
        phone.setImportantForAccessibility(View.IMPORTANT_FOR_ACCESSIBILITY_NO);
        LinearLayout.LayoutParams phoneSize = new LinearLayout.LayoutParams(dp(36), dp(36));
        phoneSize.topMargin = dp(28);
        phoneSize.bottomMargin = dp(24);
        content.addView(phone, phoneSize);
        detail = text("", 17, colors.ink, false);
        add(content, detail, 8);
        note = text("", 14, colors.muted, false);
        note.setAccessibilityLiveRegion(View.ACCESSIBILITY_LIVE_REGION_POLITE);
        add(content, note, 8);
        primary = actionRow(activity, "", "", R.drawable.sync_mark, activity::beginSetup);
        NativeUi.primary(activity, primary);
        add(content, primary, 24);
        setupSteps = text(activity.getString(R.string.setupguide_steps), 14, colors.muted, false);
        add(content, setupSteps, 20);
        setupOpen = actionRow(activity, R.string.setupguide_open_termux, "", () -> SetupGuide.openTermux(activity));
        add(content, setupOpen, 12);
        setupHelp = actionRow(activity, R.string.setupguide_help, "", () -> SetupGuide.recovery(activity));
        add(content, setupHelp, 4);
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
                ? activity.getString(R.string.setupguide_ready)
                : activity.getString(R.string.setupguide_install));
        setupSteps.setVisibility(installed ? View.GONE : View.VISIBLE);
        setupOpen.setVisibility(termux && !installed ? View.VISIBLE : View.GONE);
        setupHelp.setVisibility(installed ? View.GONE : View.VISIBLE);
        enabled(setupHelp, !busy);
        String status = prefs.getString("peer_status", "");
        int diagnostic = status.indexOf(" (");
        if (diagnostic >= 0) status = status.substring(0, diagnostic);
        if (installed) status = activity.getString(R.string.phone_ready);
        else if ("prepare".equals(action)) status = activity.getString(R.string.getting_termux_ready);
        else if ("bootstrap".equals(action)) status = activity.getString(R.string.installing_syncslop);
        else if (busy) status = activity.getString(R.string.getting_phone_ready);
        label(note, AppText.status(activity, status));
        label(primary, installed ? activity.getString(R.string.continue_setup) : termux ? activity.getString(R.string.allow_and_setup) : activity.getString(R.string.get_termux));
        enabled(primary, !busy);
    }

    private void section(String title) {
        TextView heading = text(title, 16, colors.ink, true);
        if (Build.VERSION.SDK_INT >= 28) heading.setAccessibilityHeading(true);
        heading.setPadding(0, 0, 0, dp(6));
        add(rows, heading, 20);
    }

    private void fact(String label, String value) {
        if (value.isEmpty()) return;
        LinearLayout item = column(activity);
        item.setPadding(0, dp(10), 0, dp(10));
        item.addView(text(label, 13, colors.muted, false));
        TextView fact = text(value, 16, colors.ink, false);
        fact.setTextIsSelectable(true);
        add(item, fact, 2);
        add(rows, item, 0);
    }

    private void entry(String title, String subtitle, int iconId, Runnable action) {
        Button row = actionRow(activity, title, subtitle, iconId, action);
        row.setCompoundDrawablesRelative(NativeUi.icon(activity, iconId, colors.muted, 22), null,
                NativeUi.icon(activity, R.drawable.nav_forward, colors.muted, 16), null);
        add(rows, row, 0);
    }

    private void empty(String title, String explanation, int iconId) {
        LinearLayout empty = column(activity);
        empty.setPadding(0, dp(12), 0, dp(12));
        ImageView image = new ImageView(activity);
        image.setImageDrawable(icon(activity, iconId, colors.accent));
        image.setImportantForAccessibility(View.IMPORTANT_FOR_ACCESSIBILITY_NO);
        empty.addView(image, new LinearLayout.LayoutParams(dp(32), dp(32)));
        add(empty, text(title, 21, colors.ink, true), 20);
        add(empty, text(explanation, 15, colors.muted, false), 8);
        add(rows, empty, 16);
    }

    private String nameOf(JSONObject item, String fallback) {
        String name = item.optString("name", fallback);
        return "files".equals(name) && item.has("mode") ? activity.getString(R.string.syncslop_files) : name;
    }

    private void folderRows(JSONArray folders, boolean existing, boolean ready) {
        for (int i = 0; folders != null && i < folders.length() && (!"home".equals(screen) || i < 3); i++) {
            JSONObject folder = folders.optJSONObject(i);
            if (folder == null) continue;
            String name = nameOf(folder, activity.getString(R.string.folder));
            String state = ready ? AppText.status(activity, folder.optString("state")) : activity.getString(R.string.status_unavailable);
            String last = ready ? AppText.status(activity, folder.optString("last_sync")) : "";
            String subtitle = last.isEmpty() ? state : state.isEmpty() ? last : state + " · " + last;
            if (ready && !existing && folder.has("phase")) {
                subtitle += "\n" + activity.getString(R.string.scan_progress_counts,
                        folder.optLong("scanned"), folder.optLong("changed"));
                if (folder.has("issue")) subtitle += "\n" + folder.optString("issue");
                else if (folder.optInt("retries") > 0) subtitle += "\n" + activity.getString(R.string.scan_retry_count, folder.optInt("retries"));
            }
            entry(name, subtitle, R.drawable.tab_folders,
                    () -> activity.openDetail(true, folder.optString("id", folder.optString("name")), name, existing));
        }
    }

    private void deviceRows(JSONArray devices, boolean existing, boolean ready) {
        for (int i = 0; devices != null && i < devices.length(); i++) {
            JSONObject device = devices.optJSONObject(i);
            if (device == null) continue;
            String name = nameOf(device, activity.getString(R.string.device));
            entry(name, ready ? AppText.status(activity, device.optString("state")) : activity.getString(R.string.status_unavailable), R.drawable.tab_devices,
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
            empty(activity.getString(R.string.waiting_for_status), activity.getString(R.string.pull_to_check_phone), folderPage ? R.drawable.tab_folders : R.drawable.tab_devices);
            return;
        }
        title.setText(nameOf(item, activity.getString(folderPage ? R.string.folder : R.string.device)));
        String state = item.optString("state", "");
        if (!state.isEmpty()) add(rows, text(AppText.status(activity, state), 20, colors.status(item.optString("tone")), true), 4);
        if (folderPage) {
            fact(activity.getString(R.string.last_successful_sync), AppText.status(activity, item.optString("synced_at", item.optString("last_sync"))));
            if (item.has("pending")) fact(activity.getString(R.string.pending_checks), String.valueOf(item.optInt("pending")));
            if (item.optInt("retries") > 0) fact(activity.getString(R.string.retries), String.valueOf(item.optInt("retries")));
            if (item.has("phase")) {
                fact(activity.getString(R.string.scan_phase), AppText.scanPhase(activity, item.optString("phase")));
                fact(activity.getString(R.string.entries_checked), String.valueOf(item.optLong("scanned")));
                fact(activity.getString(R.string.scan_changes_found), String.valueOf(item.optLong("changed")));
                fact(activity.getString(R.string.scan_last_path), item.optString("scan_path"));
            } else if (item.optInt("scanned") > 0) fact(activity.getString(R.string.entries_checked), String.valueOf(item.optInt("scanned")));
            if (item.has("mode")) fact(activity.getString(R.string.mode), "vault".equals(item.optString("mode")) ? activity.getString(R.string.vault_backup) : activity.getString(R.string.full_sync));
            if (!activity.detailExisting && item.has("mode") && !"Waiting for storage".equals(state)) {
                boolean paused = "Paused".equals(state);
                primary = actionRow(activity, paused ? R.string.resume_folder : R.string.pause_folder, "",
                        () -> activity.nativeControls().run(paused ? "resume" : "pause",
                                NativePeerControls.fields("collection", activity.detailKey)));
                NativeUi.primary(activity, primary);
                add(rows, primary, 18);
            }
            if (item.has("issue")) {
                fact(activity.getString(R.string.scan_error), AppText.status(activity, item.optString("issue")));
                if (item.has("issue_path")) fact(activity.getString(R.string.scan_affected_path),
                        item.optString("issue_path").isEmpty() ? activity.getString(R.string.scan_folder_root) : item.optString("issue_path"));
                fact(activity.getString(R.string.scan_next_step), AppText.scanHint(activity, item.optString("issue")));
            }
            JSONArray scanIssues = item.optJSONArray("scan_issues");
            if (scanIssues != null && scanIssues.length() > 0) {
                section(activity.getString(R.string.current_file_issues));
                for (int i = 0; i < scanIssues.length(); i++) {
                    JSONObject issue = scanIssues.optJSONObject(i);
                    if (issue == null) continue;
                    fact(activity.getString(R.string.scan_affected_path), issue.optString("path").isEmpty()
                            ? activity.getString(R.string.scan_folder_root) : issue.optString("path"));
                    fact(activity.getString(R.string.scan_error), issue.optString("error"));
                    fact(activity.getString(R.string.scan_next_step), AppText.scanHint(activity, issue.optString("error")));
                    fact(activity.getString(R.string.scan_attempts), String.valueOf(issue.optInt("attempts")));
                    long readyAt = issue.optLong("ready_at");
                    fact(activity.getString(R.string.scan_automatic_retry), readyAt * 1000 <= System.currentTimeMillis()
                            ? activity.getString(R.string.scan_retry_next_pass) : timeOf(readyAt));
                }
                if (item.optInt("retries") > scanIssues.length())
                    add(rows, text(activity.getString(R.string.more_paths), 15, colors.muted, false), 7);
            }
            if (!activity.detailExisting && item.optBoolean("can_retry") && !"Paused".equals(state)) {
                Button retry = actionRow(activity, R.string.scan_retry_now, "", () -> activity.nativeControls().run("retry", new JSONObject()));
                enabled(retry, !activity.nativeControls().pending());
                add(rows, retry, 18);
            }
            JSONArray sourceIssues = item.optJSONArray("source_issues");
            if (sourceIssues != null && sourceIssues.length() > 0) {
                section(activity.getString(R.string.current_file_issues));
                for (int i = 0; i < sourceIssues.length(); i++) {
                    JSONObject issue = sourceIssues.optJSONObject(i);
                    if (issue == null) continue;
                    fact(activity.getString(R.string.scan_affected_path), issue.optString("path"));
                    fact(activity.getString(R.string.scan_error), issue.optString("error"));
                    fact(activity.getString(R.string.scan_next_step), activity.getString(R.string.scan_reconnect_path));
                }
                if (item.optInt("source_issue_count") > sourceIssues.length())
                    add(rows, text(activity.getString(R.string.more_paths), 15, colors.muted, false), 7);
            }
            JSONArray issues = item.optJSONArray("issues");
            if (issues != null && issues.length() != 0) {
                section(activity.getString(R.string.current_file_issues));
                for (int i = 0; i < issues.length(); i++) add(rows, text(issues.optString(i), 15, colors.ink, false), 7);
            }
        } else {
            fact(activity.getString(R.string.connection), AppText.status(activity, item.optString("connection")));
            if (item.has("pending")) fact(activity.getString(R.string.changes_waiting), String.valueOf(item.optInt("pending")));
            if (item.optInt("applied") > 0) fact(activity.getString(R.string.changes_applied), String.valueOf(item.optInt("applied")));
            JSONArray shared = item.optJSONArray("shared");
            if (shared != null && shared.length() != 0) {
                section(activity.getString(R.string.shared_folders));
                for (int i = 0; i < shared.length(); i++) add(rows, text(shared.optString(i), 16, colors.ink, false), 5);
            }
        }
    }

    private String amount(long bytes) {
        return android.text.format.Formatter.formatShortFileSize(activity, bytes);
    }

    private String timeOf(long epoch) {
        return java.text.DateFormat.getDateTimeInstance(java.text.DateFormat.SHORT, java.text.DateFormat.SHORT, AppLanguage.locale(activity))
                .format(new Date(epoch * 1000));
    }

    private void showActivity(JSONObject data, JSONObject existing, boolean installed) {
        if (existing != null) {
            section(activity.getString(R.string.private_deliveries));
            JSONArray deliveries = existing.optJSONArray("deliveries");
            if (deliveries == null || deliveries.length() == 0)
                fact(activity.getString(R.string.activity), deliveries == null ? activity.getString(R.string.delivery_history_unavailable) : activity.getString(R.string.no_recent_deliveries));
            for (int i = 0; deliveries != null && i < deliveries.length(); i++) {
                JSONObject file = deliveries.optJSONObject(i);
                if (file == null) continue;
                long size = file.optLong("size"), start = file.optLong("started"), end = file.optLong("ended");
                long seconds = end - start;
                String info = AppText.status(activity, file.optString("source")) + " → " + AppText.status(activity, file.optString("destination")) + " · " + amount(size);
                info += "\n" + activity.getString(end > 0 ? R.string.file_received_at : R.string.file_queued_at, timeOf(end > 0 ? end : start));
                if (end > 0 && seconds > 0) info += "\n" + activity.getString(R.string.delivery_rate, seconds, amount(size / seconds));
                if (end > 0 && seconds == 0) info += " · " + activity.getString(R.string.delivery_under_second);
                fact(file.optString("path"), info);
            }
        }
        JSONObject stats = data.optJSONObject("activity");
        if (installed || existing == null) {
            section(activity.getString(R.string.direct_sync));
            if (stats == null) { fact(activity.getString(R.string.activity), activity.getString(R.string.waiting_direct_sync)); return; }
            for (String direction : new String[]{"sent", "received"}) {
                JSONObject total = stats.optJSONObject(direction);
                if (total == null || total.optLong("last") == 0) continue;
                long size = total.optLong("bytes");
                double seconds = total.optDouble("seconds");
                String line = activity.getString(R.string.since_engine_start, amount(size));
                if (seconds > 0) line += " · " + activity.getString(R.string.direct_transfer_rate, amount((long)(size / seconds)), seconds);
                fact("sent".equals(direction) ? activity.getString(R.string.sent) : activity.getString(R.string.received), line + "\n" + activity.getString(R.string.last_payload_at, timeOf(total.optLong("last"))));
            }
            JSONArray files = stats.optJSONArray("files");
            if (files == null || files.length() == 0) fact(activity.getString(R.string.files), activity.getString(R.string.no_recorded_changes));
            for (int i = 0; files != null && i < files.length(); i++) {
                JSONObject f = files.optJSONObject(i);
                if (f != null) fact(f.optString("path"), f.optString("collection") + " · " + AppText.status(activity, f.optString("kind"))
                        + ("file".equals(f.optString("kind")) ? " · " + amount(f.optLong("size")) : ""));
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

        if ("analytics".equals(screen)) {
            showActivity(data, existing, installed);
            return;
        }
        if ("folder.detail".equals(screen) || "device.detail".equals(screen)) {
            boolean isFolder = "folder.detail".equals(screen);
            detailPage(activity.detailExisting ? (isFolder ? existingFolders : existingDevices)
                    : (isFolder ? folders : devices), activity.detailExisting ? existingReady : known, isFolder);
            return;
        }
        if ("home".equals(screen)) {
            if (installed && (data.optBoolean("review_changes") || "Review changes".equals(data.optString("title"))))
                entry(activity.getString(R.string.review_file_changes), "", R.drawable.tab_folders, activity::reviewPeerChanges);
            if (!prefs.getString("token", "").isEmpty())
                entry(activity.getString(R.string.deletion_review), "", R.drawable.tab_folders, activity::reviewServerChanges);
            if (known && data.has("issue")) {
                fact(activity.getString(R.string.scan_error), data.optString("issue"));
                fact(activity.getString(R.string.scan_next_step), AppText.scanHint(activity, data.optString("issue")));
            }
            JSONArray localIssues = known ? data.optJSONArray("local_issues") : null;
            for (int i = 0; localIssues != null && i < localIssues.length(); i++)
                fact(activity.getString(R.string.scan_error), localIssues.optString(i));
            if (existingReady && !existing.optBoolean("phone_online")) fact(activity.getString(R.string.phone_sync_worker), activity.getString(R.string.not_responding));
            if (existingReady && existing.optInt("pending") > 0) fact(activity.getString(R.string.pending_checks), String.valueOf(existing.optInt("pending")));
            int directCount = folders == null ? 0 : folders.length();
            int existingCount = existingFolders == null ? 0 : existingFolders.length();
            if (directCount + existingCount > 0) {
                section(activity.getString(R.string.folders));
                folderRows(existingFolders, true, existingReady);
                folderRows(folders, false, known);
                if (directCount > 3 || existingCount > 3)
                    entry(activity.getString(R.string.all_folders), "", R.drawable.tab_folders, () -> activity.showPeerScreen("folders"));
            } else if (existing != null || installed) {
                entry(activity.getString(R.string.folders), "", R.drawable.tab_folders, () -> activity.showPeerScreen("folders"));
            }
            boolean hasDevices = (existingDevices != null && existingDevices.length() != 0)
                    || (devices != null && devices.length() != 0);
            if (hasDevices) section(activity.getString(R.string.devices));
            if (existingDevices != null && existingDevices.length() != 0) deviceRows(existingDevices, true, existingReady);
            if (devices != null && devices.length() != 0) deviceRows(devices, false, known);
            entry(activity.getString(R.string.file_activity), "", R.drawable.activity_outline, () -> activity.showPeerScreen("analytics"));
            if (installed && (storage || stopped) && existing != null) section(activity.getString(R.string.sync_between_devices));
        } else if ("folders".equals(screen)) {
            if (existing != null) {
                if (existingFolders != null) folderRows(existingFolders, true, existingReady);
                else add(rows, text(activity.getString(R.string.checking_folders), 15, colors.muted, false), 0);
                if (installed && folders != null && folders.length() > 0) section(activity.getString(R.string.sync_between_devices));
            }
            folderRows(folders, false, known);
            if ((known || !installed) && (folders == null || folders.length() == 0)
                    && (existingFolders == null || existingFolders.length() == 0) && existing == null)
                empty(activity.getString(R.string.no_folders), installed ? activity.getString(R.string.choose_folder_to_share)
                        : activity.getString(R.string.setup_to_share_folders), R.drawable.tab_folders);
        } else if ("devices".equals(screen)) {
            if (existingDevices != null && existingDevices.length() != 0) deviceRows(existingDevices, true, existingReady);
            if (existing != null && devices != null && devices.length() > 0) section(activity.getString(R.string.sync_between_devices));
            deviceRows(devices, false, known);
            if ((known || !installed) && (devices == null || devices.length() == 0)
                    && (existingDevices == null || existingDevices.length() == 0))
                empty(activity.getString(R.string.no_devices), installed ? activity.getString(R.string.connect_to_share)
                        : activity.getString(R.string.setup_then_connect), R.drawable.tab_devices);
        }

        if (!installed) {
            if (existing == null || "devices".equals(screen)) {
                primary = actionRow(activity, existing == null ? R.string.setup_this_phone : R.string.setup_direct_sync,
                        "", () -> activity.showPeerScreen("choice"));
                NativeUi.primary(activity, primary);
                add(rows, primary, 20);
            }
            return;
        }
        if (storage || stopped) {
            primary = actionRow(activity, storage ? R.string.retry_storage : R.string.start_sync, "",
                    () -> controls.run("retry", new JSONObject()));
        } else if ("folders".equals(screen)) {
            if (known && data.optBoolean("can_add_folder")) {
                primary = actionRow(activity, R.string.choose_folder, "", controls::addFolder);
            } else if (known && existing == null) {
                primary = actionRow(activity, R.string.update_engine_for_folders, "", activity::showUpdates);
            }
        } else if ("devices".equals(screen)) {
            primary = actionRow(activity, R.string.connect_computer, "", () -> controls.pairing(data.optBoolean("needs_network")));
        } else if (existing == null || prefs.getBoolean("peer_guide_pending", false)) {
            boolean needsComputer = devices == null || devices.length() == 0;
            if (needsComputer && known) primary = actionRow(activity, R.string.connect_computer, "",
                    () -> controls.pairing(data.optBoolean("needs_network")));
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
            String status = data.optString("title", activity.getString(R.string.checking_phone));
            String explanation = data.optString("detail");
            String tone = data.optString("tone");
            if (!installed) {
                status = activity.getString(R.string.ready_to_start);
                explanation = "";
                tone = "";
            } else if (checked == 0 && !busy && !activity.canCheckPeerStatus()) {
                status = activity.getString(R.string.termux_attention);
                explanation = activity.getString(R.string.check_termux_access);
                tone = "attention";
            } else if (failed) {
                status = activity.getString(R.string.status_unavailable);
                explanation = activity.getString(R.string.pull_to_check_again);
                tone = "attention";
            } else if (stale) {
                status = activity.getString(R.string.waiting_fresh_check);
                explanation = activity.getString(R.string.last_known_pull);
                tone = "";
            }
            if (existing != null) {
                status = existing.optString("title", activity.getString(R.string.checking_sync));
                explanation = existing.optString("detail");
                tone = existing.optString("tone");
            }
            label(headline, AppText.status(activity, status));
            label(detail, AppText.status(activity, explanation));
            int symbol = "ready".equals(tone) ? R.drawable.status_check
                    : "attention".equals(tone) || "error".equals(tone) ? R.drawable.status_attention : R.drawable.sync_mark;
            statusIcon.setImageDrawable(icon(activity, symbol, colors.status(tone)));
        }
        String checkedAt = checked == 0 ? "" : activity.getString(R.string.checked_at, DateFormat.getTimeFormat(activity).format(new Date(checked)));
        String feedback = "";
        if (activity.manuallyRefreshing()) feedback = activity.getString(R.string.checking_now);
        else if (activity.nativeControls().pending()) feedback = activity.getString(R.string.working);
        else if ("status".equals(action) && existing == null) feedback = activity.getString(R.string.checking_status);
        else if (failed && existing == null) feedback = activity.getString(R.string.engine_unreachable);
        label(note, feedback.isEmpty() && existing == null ? checkedAt : feedback);
        snapshotRows(stored, data, installed, !failed && !stale && checked > 0, existing);
        if (primary != null) enabled(primary, !activity.nativeControls().pending());
    }
}
