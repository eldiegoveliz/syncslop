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
    private final MainActivity activity;
    private final AppAppearance colors;
    private final SharedPreferences prefs;
    private final String screen;
    private final LinearLayout content;
    private final ScrollView scroll;
    final FrameLayout root;
    final Dock dock;
    private TextView title, headline, detail, note, eyebrow, lede;
    private FrameLayout trailing;
    private LinearLayout actions;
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
        content.setPadding(dp(24), dp(24), dp(24), dp(hasDock(screen) ? Dock.HEIGHT + Dock.LIFT + 16 : 32));
        scroll.addView(content, new FrameLayout.LayoutParams(contentWidth(), -2, Gravity.TOP | Gravity.CENTER_HORIZONTAL));

        if (!isRoot(screen)) {
            ImageButton back = new ImageButton(activity);
            back.setImageDrawable(icon(activity, R.drawable.nav_back, colors.ink));
            back.setScaleType(ImageView.ScaleType.CENTER);
            back.setBackground(NativeUi.pressable(activity, NativeUi.surface(Color.TRANSPARENT, Color.TRANSPARENT, dp(24))));
            back.setContentDescription(activity.getString(R.string.back_to, activity.backLabel()));
            back.setTooltipText(back.getContentDescription());
            LinearLayout.LayoutParams backSize = new LinearLayout.LayoutParams(dp(48), dp(48));
            backSize.setMarginStart(-dp(12));
            backSize.bottomMargin = dp(8);
            back.setOnClickListener(v -> activity.goBack());
            content.addView(back, backSize);
        }
        eyebrow = text("", 15, colors.accent, true);
        eyebrow.setVisibility(View.GONE);
        add(content, eyebrow, 0);
        LinearLayout toolbar = new LinearLayout(activity);
        toolbar.setGravity(Gravity.TOP);
        title = text(activity.pageTitle(screen), 56, colors.ink, true);
        heading(title, 4);
        if (Build.VERSION.SDK_INT >= 28) title.setAccessibilityHeading(true);
        toolbar.addView(title, new LinearLayout.LayoutParams(0, -2, 1));
        trailing = new FrameLayout(activity);
        LinearLayout.LayoutParams trailingSize = new LinearLayout.LayoutParams(-2, -2);
        trailingSize.setMarginStart(dp(16));
        trailingSize.topMargin = dp(4);
        toolbar.addView(trailing, trailingSize);
        add(content, toolbar, eyebrow.getVisibility() == View.VISIBLE ? 8 : 0);
        lede = text("", 17, colors.muted, false);
        lede.setVisibility(View.GONE);
        add(content, lede, 8);

        if (isSettings(screen)) {
            View settings = activity.settingsPage(screen);
            if (settings.getParent() instanceof ViewGroup) ((ViewGroup) settings.getParent()).removeView(settings);
            add(content, settings, 16);
        } else if ("choice".equals(screen)) {
            modeChoice();
        } else if ("install".equals(screen)) {
            install();
        } else {
            if ("home".equals(screen)) {
                // Status leads Home: the state is the headline, so the page title is not shown.
                toolbar.setVisibility(View.GONE);
                headline = text("", 56, colors.ink, true);
                heading(headline, 4);
                headline.setAccessibilityLiveRegion(View.ACCESSIBILITY_LIVE_REGION_POLITE);
                if (Build.VERSION.SDK_INT >= 28) headline.setAccessibilityHeading(true);
                add(content, headline, 8);
                detail = text("", 17, colors.muted, false);
                add(content, detail, 12);
            }
            note = text("", 15, colors.muted, false);
            note.setAccessibilityLiveRegion(View.ACCESSIBILITY_LIVE_REGION_POLITE);
            add(content, note, 8);
            actions = new LinearLayout(activity);
            actions.setGravity(Gravity.CENTER_VERTICAL);
            add(content, actions, 16);
            rows = column(activity);
            add(content, rows, 0);
        }
        dock = hasDock(screen) ? addDock(previousDock) : null;
        refresh();
    }

    private static boolean hasDock(String screen) {
        return isRoot(screen) || "folder.detail".equals(screen) || "device.detail".equals(screen);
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
        view.setTextSize(type(activity, size));
        view.setTextColor(color);
        view.setIncludeFontPadding(false);
        view.setLineSpacing(dp(size >= 28 ? 2 : 4), 1);
        if (bold) view.setTypeface(Typeface.DEFAULT, Typeface.BOLD);
        return view;
    }

    /** Snaps to the type scale 13, 15, 17, 20, 28, 56, 72; larger small text maps 13→15 and 15→17. */
    static int type(MainActivity activity, int size) {
        int snapped = size <= 13 ? 13 : size <= 15 ? 15 : size <= 17 ? 17 : size <= 22 ? 20 : size <= 28 ? 28 : size <= 56 ? 56 : 72;
        if (activity.appearance.largeText && snapped <= 15) snapped += 2;
        return snapped;
    }

    /** Big titles: tight tracking, shrink to fit long names and translations instead of breaking words. */
    private static void heading(TextView view, int lines) {
        view.setLetterSpacing(-.03f);
        fit(view, 56, 20, lines);
    }

    /**
     * Largest size from max to min sp (step 2) at which no word is split and the text fits in the
     * given lines. Words break only at spaces, slashes and hyphens, so long titles get smaller
     * instead of "Dispositiv/os".
     */
    static void fit(TextView view, int max, int min, int lines) {
        view.setHyphenationFrequency(android.text.Layout.HYPHENATION_FREQUENCY_NONE);
        view.setMaxLines(lines);
        Runnable apply = () -> {
            int width = view.getWidth() - view.getTotalPaddingLeft() - view.getTotalPaddingRight();
            CharSequence text = view.getText();
            if (width <= 0 || text.length() == 0) return;
            android.util.DisplayMetrics metrics = view.getResources().getDisplayMetrics();
            android.text.TextPaint paint = new android.text.TextPaint(view.getPaint());
            float chosen = 0;
            for (int size = max; size >= min && chosen == 0; size -= 2) {
                float px = android.util.TypedValue.applyDimension(android.util.TypedValue.COMPLEX_UNIT_SP, size, metrics);
                paint.setTextSize(px);
                boolean words = true;
                for (String word : text.toString().split("[\\s/\\-]+")) words &= paint.measureText(word) <= width;
                if (!words) continue;
                android.text.StaticLayout layout = android.text.StaticLayout.Builder.obtain(text, 0, text.length(), paint, width)
                        .setHyphenationFrequency(android.text.Layout.HYPHENATION_FREQUENCY_NONE).build();
                if (layout.getLineCount() <= lines) chosen = px;
            }
            if (chosen == 0) chosen = android.util.TypedValue.applyDimension(android.util.TypedValue.COMPLEX_UNIT_SP, min, metrics);
            if (Math.abs(chosen - view.getTextSize()) > .5f) view.setTextSize(android.util.TypedValue.COMPLEX_UNIT_PX, chosen);
        };
        view.addOnLayoutChangeListener((v, l, t, r, b, ol, ot, or, ob) -> v.post(apply));
        view.addTextChangedListener(new android.text.TextWatcher() {
            @Override public void beforeTextChanged(CharSequence c, int a, int b, int d) {}
            @Override public void onTextChanged(CharSequence c, int a, int b, int d) {}
            @Override public void afterTextChanged(android.text.Editable e) { view.post(apply); }
        });
    }

    /** Large text: put row states under the name so neither is squeezed into broken words. */
    private boolean roomy() {
        return colors.largeText || activity.getResources().getConfiguration().fontScale >= 1.3f;
    }

    private void add(LinearLayout target, View view, int top) {
        LinearLayout.LayoutParams params = new LinearLayout.LayoutParams(-1, -2);
        params.topMargin = dp(top);
        target.addView(view, params);
    }

    /** Compact pill: sized to its label, never full width. */
    private void addAction(LinearLayout target, Button button, int top) {
        LinearLayout.LayoutParams params = new LinearLayout.LayoutParams(-2, -2);
        params.topMargin = dp(top);
        if (target.getOrientation() == LinearLayout.HORIZONTAL && target.getChildCount() > 0) params.setMarginStart(dp(12));
        target.addView(button, params);
    }

    static Button actionRow(MainActivity activity, int label, String detail, Runnable action) {
        return actionRow(activity, activity.getString(label), detail, NativeUi.actionIcon(label), action);
    }

    /** List row: name 20 sp semibold, optional detail 15 sp muted, chevron, divider. No leading icon. */
    private static Button actionRow(MainActivity activity, String label, String detail, int icon, Runnable action) {
        Button row = new Button(activity, null, android.R.attr.borderlessButtonStyle);
        row.setAllCaps(false);
        row.setTextSize(20);
        row.setTypeface(Typeface.DEFAULT);
        row.setTextColor(activity.appearance.ink);
        row.setGravity(Gravity.START | Gravity.CENTER_VERTICAL);
        row.setMinWidth(0);
        row.setMinimumWidth(0);
        row.setMinHeight(dp(activity, 56));
        row.setMinimumHeight(dp(activity, 56));
        row.setPadding(0, dp(activity, 16), 0, dp(activity, 16));
        row.setLineSpacing(dp(activity, 4), 1);
        row.setCompoundDrawablePadding(dp(activity, 12));
        row.setCompoundDrawablesRelative(null, null, NativeUi.icon(activity, R.drawable.nav_forward, activity.appearance.muted, 16), null);
        row.setBackground(NativeUi.row(activity));
        row.setStateListAnimator(null);
        row.setOnClickListener(v -> action.run());
        row.setText(twoLines(label, detail, activity.appearance.muted, activity.appearance.largeText ? 17 : 15));
        return row;
    }

    private static SpannableString twoLines(String label, String detail, int muted, int size) {
        SpannableString copy = new SpannableString(detail.isEmpty() ? label : label + "\n" + detail);
        copy.setSpan(new StyleSpan(Typeface.BOLD), 0, label.length(), Spanned.SPAN_EXCLUSIVE_EXCLUSIVE);
        if (detail.isEmpty()) return copy;
        copy.setSpan(new ForegroundColorSpan(muted), label.length() + 1, copy.length(), Spanned.SPAN_EXCLUSIVE_EXCLUSIVE);
        copy.setSpan(new RelativeSizeSpan(size / 20f), label.length() + 1, copy.length(), Spanned.SPAN_EXCLUSIVE_EXCLUSIVE);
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
        FrameLayout.LayoutParams position = new FrameLayout.LayoutParams(-1, -2,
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
        static final int HEIGHT = 52, MAX_WIDTH = 304, LIFT = 16, GAP = 8, ICON = 24;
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
        private boolean fromDetail;
        private LinearLayout scrollContent;

        Dock(MainActivity activity) {
            super(activity);
            this.activity = activity;
            setClipChildren(false);
            setClipToPadding(false);
            setGravity(Gravity.CENTER);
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

        @Override protected void onMeasure(int widthSpec, int heightSpec) {
            int available = MeasureSpec.getSize(widthSpec);
            int minimum = 4 * dp(activity, 48) + dp(activity, HEIGHT) + dp(activity, GAP) + 2 * dp(activity, 6);
            int width = Math.min(dp(activity, MAX_WIDTH), Math.max(minimum, available - 2 * dp(activity, 16)));
            int inset = Math.max(0, (available - width) / 2);
            if (getPaddingLeft() != inset) setPadding(inset, 0, inset, 0);
            super.onMeasure(widthSpec, heightSpec);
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
            tab.setOnClickListener(v -> { if (!tabs[index].isSelected() || fromDetail) activity.showPeerScreen(destination); });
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
            fromDetail = !isRoot(destination);
            if ("folder.detail".equals(destination)) destination = "folders";
            if ("device.detail".equals(destination)) destination = "devices";
            for (int i = 0; i < destinations.length; i++) {
                boolean active = destinations[i].equals(destination);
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
        add(content, group, 24);
        primary = actionRow(activity, R.string.continue_label, "", () ->
                activity.chooseMode(group.getCheckedRadioButtonId() == vault.getId() ? "vault" : "sync"));
        NativeUi.primary(activity, primary);
        addAction(content, primary, 24);
        group.setOnCheckedChangeListener((choices, id) -> enabled(primary, id != -1));
        String saved = prefs.getString("peer_setup_mode", "");
        if ("vault".equals(saved)) group.check(vault.getId());
        if ("sync".equals(saved)) group.check(sync.getId());
        enabled(primary, group.getCheckedRadioButtonId() != -1);
    }

    private RadioButton option(RadioGroup group, String label, String detail) {
        RadioButton option = new RadioButton(activity);
        option.setId(View.generateViewId());
        option.setText(twoLines(label, detail, colors.muted, colors.largeText ? 17 : 15));
        option.setTextColor(colors.ink);
        option.setTextSize(20);
        option.setLineSpacing(dp(4), 1);
        option.setButtonTintList(ColorStateList.valueOf(colors.accent));
        option.setMinHeight(dp(72));
        option.setPadding(dp(12), dp(16), 0, dp(16));
        option.setBackground(NativeUi.row(activity));
        group.addView(option, new RadioGroup.LayoutParams(-1, -2));
        return option;
    }

    private void install() {
        detail = text("", 17, colors.ink, false);
        add(content, detail, 16);
        primary = actionRow(activity, "", "", R.drawable.sync_mark, activity::beginSetup);
        NativeUi.primary(activity, primary);
        addAction(content, primary, 24);
        // Status text comes and goes. Below the button, it cannot put another action under a second tap.
        note = text("", 15, colors.muted, false);
        note.setAccessibilityLiveRegion(View.ACCESSIBILITY_LIVE_REGION_POLITE);
        add(content, note, 16);
        setupSteps = text(activity.getString(R.string.setupguide_ready) + "\n\n" + activity.getString(R.string.setupguide_steps), 15, colors.muted, false);
        add(content, setupSteps, 24);
        setupOpen = actionRow(activity, R.string.setupguide_open_termux, "", () -> SetupGuide.openTermux(activity));
        add(content, setupOpen, 16);
        setupHelp = actionRow(activity, R.string.setupguide_help, "", () -> SetupGuide.recovery(activity));
        add(content, setupHelp, 0);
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
        label(detail, installed ? "" : activity.getString(termux ? R.string.termux_installed_step : R.string.setupguide_install));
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

    /** Section label with 40 dp above it, the gap between sections. */
    private void section(String title) {
        add(rows, NativeUi.sectionLabel(activity, title), rows.getChildCount() == 0 ? 24 : 40);
    }

    /** Read-only detail: label 15 sp muted over a selectable value 17 sp semibold. */
    private void fact(String label, String value) {
        if (value.isEmpty()) return;
        LinearLayout item = column(activity);
        item.setPadding(0, dp(12), 0, dp(12));
        item.setBackground(NativeUi.row(activity));
        item.addView(text(label, 15, colors.muted, false));
        TextView fact = text(value, 17, colors.ink, true);
        fact.setTextIsSelectable(true);
        add(item, fact, 4);
        add(rows, item, 0);
    }

    private void entry(String title, String subtitle, int iconId, Runnable action) {
        add(rows, actionRow(activity, title, subtitle, iconId, action), 0);
    }

    /**
     * Status row: name on the left, state on the right, optional detail below, divider.
     * The whole row is one button for TalkBack.
     */
    private boolean workerRunning() {
        return System.currentTimeMillis() < prefs.getLong("worker_install_running_until", 0);
    }

    private String workerSignature() {
        return prefs.getString("worker_install_state", "") + prefs.getString("worker_install_reason", "")
                + prefs.getLong("worker_install_at", 0) + workerRunning();
    }

    /**
     * A failed update needs the person. Missing Termux access or a busy Termux only shows on the
     * Devices screen: a phone that reports without Termux has nothing to fix.
     */
    private boolean workerAttention() {
        return !workerRunning() && "failed".equals(prefs.getString("worker_install_state", ""));
    }

    /** The private-server worker this APK carries: its version, or why it is not installed, with a retry. */
    private void workerRow() {
        String state = prefs.getString("worker_install_state", ""), reason = prefs.getString("worker_install_reason", "");
        int version = prefs.getInt("worker_install_version", 0), previous = prefs.getInt("worker_install_previous", 0);
        String value, meta = "";
        Runnable retry = activity::retryWorkerInstall;
        if (state.equals("installed") || state.equals("current")) {
            boolean paused = !prefs.getBoolean("worker_install_desired", true);
            value = activity.getString(paused ? R.string.worker_paused : R.string.worker_version, version);
            if (paused) meta = activity.getString(R.string.worker_paused_hint);
            else if (state.equals("installed") && previous > 0) meta = activity.getString(R.string.worker_updated, previous);
            else meta = activity.getString(R.string.worker_check_hint);
            retry = workerRunning() ? null : activity::startWorker;
        } else if (workerRunning()) {
            value = activity.getString(state.equals("starting") ? R.string.worker_starting : R.string.worker_installing);
            retry = null;
        } else if (state.equals("absent")) {
            value = activity.getString(R.string.worker_not_set_up);
            meta = activity.getString(R.string.worker_absent);
        } else if (state.equals("busy")) {
            value = activity.getString(R.string.worker_waiting);
            meta = activity.getString(R.string.worker_busy);
        } else if (state.equals("permission")) {
            value = activity.getString(R.string.worker_access_needed);
            meta = activity.getString(R.string.worker_permission);
        } else if (state.equals("termux_missing") || state.equals("termux_old")) {
            value = activity.getString(R.string.worker_access_needed);
            meta = activity.getString(state.equals("termux_old") ? R.string.worker_termux_old : R.string.worker_termux_missing);
        } else if (state.equals("failed")) {
            value = activity.getString(R.string.worker_failed);
            switch (reason) {
                case "start": meta = activity.getString(R.string.worker_reason_start); break;
                case "stopped": value = activity.getString(R.string.worker_stopped); meta = activity.getString(R.string.worker_reason_stopped); retry = activity::startWorker; break;
                case "check": value = activity.getString(R.string.worker_check_failed); meta = activity.getString(R.string.worker_reason_check); break;
                case "restart": meta = activity.getString(R.string.worker_reason_restart); break;
                case "stop": meta = activity.getString(R.string.worker_reason_stop); break;
                case "trash": meta = activity.getString(R.string.worker_reason_trash); break;
                case "signed_release": meta = activity.getString(R.string.worker_reason_signed_release); break;
                case "verify": meta = activity.getString(R.string.worker_reason_verify); break;
                case "launch": meta = activity.getString(R.string.worker_reason_launch); break;
                default: meta = activity.getString(R.string.worker_reason_other);
            }
        } else {
            value = activity.getString(R.string.worker_not_checked);
        }
        statusRow(activity.getString(R.string.phone_sync_worker), value, workerAttention() ? "attention" : "", meta, retry);
    }

    private void statusRow(String name, String state, String tone, String meta, Runnable action) {
        LinearLayout row = column(activity);
        row.setPadding(0, dp(16), 0, dp(16));
        row.setMinimumHeight(dp(56));
        row.setBackground(NativeUi.row(activity));
        LinearLayout line = new LinearLayout(activity);
        line.setBaselineAligned(true);
        TextView label = text(name, 20, colors.ink, true);
        label.setLetterSpacing(-.015f);
        line.addView(label, new LinearLayout.LayoutParams(0, -2, 1));
        boolean marked = "attention".equals(tone) || "error".equals(tone) || "active".equals(tone);
        boolean stacked = roomy();
        fit(label, 20, 15, 3);
        row.addView(line);
        if (!state.isEmpty()) {
            TextView value = text(state, 15, marked ? colors.accent : colors.muted, marked);
            if (stacked) {
                add(row, value, 4);
            } else {
                value.setGravity(Gravity.END);
                value.setMaxWidth(Math.round(contentWidth() * .45f));
                LinearLayout.LayoutParams valueSize = new LinearLayout.LayoutParams(-2, -2);
                valueSize.setMarginStart(dp(16));
                line.addView(value, valueSize);
            }
        }
        if (!meta.isEmpty()) add(row, text(meta, 15, colors.muted, false), 4);
        if (action != null) {
            row.setClickable(true);
            row.setFocusable(true);
            row.setOnClickListener(v -> action.run());
            row.setAccessibilityDelegate(new View.AccessibilityDelegate() {
                @Override public void onInitializeAccessibilityNodeInfo(View host, AccessibilityNodeInfo info) {
                    super.onInitializeAccessibilityNodeInfo(host, info);
                    info.setClassName(Button.class.getName());
                }
            });
        }
        row.setContentDescription(String.join(", ", nonEmpty(name, state, meta)));
        add(rows, row, 0);
    }

    private static java.util.List<String> nonEmpty(String... values) {
        java.util.List<String> kept = new java.util.ArrayList<>();
        for (String value : values) if (value != null && !value.isEmpty()) kept.add(value.replace('\n', ' '));
        return kept;
    }

    /** Accent text link with a leading icon, for the add action when a list is empty. */
    private void linkRow(String label, int iconId, Runnable action) {
        Button link = actionRow(activity, label, "", iconId, action);
        link.setTextColor(colors.accent);
        link.setTextSize(17);
        link.setCompoundDrawablesRelative(NativeUi.icon(activity, iconId, colors.accent, 24), null, null, null);
        add(rows, link, 0);
    }

    private void empty(String title, String explanation) {
        add(rows, text(title, 20, colors.ink, true), 24);
        add(rows, text(explanation, 15, colors.muted, false), 8);
    }

    /** 48 dp outlined circle in the title row: the page's add action. */
    private void titleAction(int iconId, int description, Runnable action) {
        trailing.removeAllViews();
        if (action == null) return;
        ImageButton button = new ImageButton(activity);
        button.setImageDrawable(icon(activity, iconId, colors.ink));
        button.setScaleType(ImageView.ScaleType.CENTER);
        android.graphics.drawable.GradientDrawable ring = NativeUi.surface(Color.TRANSPARENT, Color.TRANSPARENT, dp(24));
        ring.setStroke(dp(1), NativeUi.hairline(colors, true));
        button.setBackground(NativeUi.pressable(activity, ring));
        button.setContentDescription(activity.getString(description));
        button.setTooltipText(button.getContentDescription());
        button.setOnClickListener(v -> action.run());
        trailing.addView(button, new FrameLayout.LayoutParams(dp(48), dp(48)));
    }

    private String nameOf(JSONObject item, String fallback) {
        String name = item.optString("name", fallback);
        return "files".equals(name) && item.has("mode") ? activity.getString(R.string.syncslop_files) : name;
    }

    private static boolean needsYou(JSONObject folder) {
        String state = folder.optString("state");
        return "attention".equals(folder.optString("tone")) || "error".equals(folder.optString("tone"))
                || "Needs attention".equals(state) || "Waiting for storage".equals(state) || "Retrying folder scan".equals(state);
    }

    private static final int ALL = 0, NEEDS_YOU = 1, OTHERS = 2;

    private void folderRows(JSONArray folders, boolean existing, boolean ready, int limit, int which) {
        for (int i = 0, shown = 0; folders != null && i < folders.length() && shown < limit; i++) {
            JSONObject folder = folders.optJSONObject(i);
            if (folder == null) continue;
            boolean attention = ready && needsYou(folder);
            if ((which == NEEDS_YOU && !attention) || (which == OTHERS && attention)) continue;
            shown++;
            String name = nameOf(folder, activity.getString(R.string.folder));
            String state = ready ? AppText.status(activity, folder.optString("state"))
                    : activity.getString(existing ? R.string.not_confirmed : R.string.status_unavailable);
            String last = ready ? AppText.status(activity, folder.optString("last_sync")) : "";
            java.util.List<String> meta = new java.util.ArrayList<>();
            if (state.isEmpty()) state = last;
            else if (!last.isEmpty()) meta.add(last);
            if (ready && existing) {
                // Say what kind of problem it is, so the row is not just "needs attention".
                int conflicts = folder.optInt("conflicts"), other = folder.optInt("other_issues"), excluded = folder.optInt("not_synced");
                if (conflicts > 0) meta.add(activity.getResources().getQuantityString(R.plurals.conflict_count, conflicts, conflicts));
                if (other > 0) meta.add(activity.getResources().getQuantityString(R.plurals.other_issue_count, other, other));
                if (excluded > 0) meta.add(activity.getResources().getQuantityString(R.plurals.not_synced_count, excluded, excluded));
            }
            if (ready && !existing && folder.has("phase")) {
                if (folder.has("location")) meta.add(folder.optString("location"));
                if (folder.has("mode")) meta.add("vault".equals(folder.optString("mode")) ? activity.getString(R.string.vault_backup) : activity.getString(R.string.full_sync));
                if (folder.optLong("scanned") > 0 || folder.optLong("changed") > 0)
                    meta.add(activity.getString(R.string.scan_progress_counts, folder.optLong("scanned"), folder.optLong("changed")));
                if (folder.has("issue")) meta.add(folder.optString("issue"));
                else if (folder.optInt("retries") > 0) meta.add(activity.getString(R.string.scan_retry_count, folder.optInt("retries")));
            }
            statusRow(name, state, ready ? folder.optString("tone") : "", String.join(" · ", meta),
                    () -> activity.openDetail(true, folder.optString("id", folder.optString("name")), name, existing));
        }
    }

    private void deviceRows(JSONArray devices, boolean existing, boolean ready) {
        for (int i = 0; devices != null && i < devices.length(); i++) {
            JSONObject device = devices.optJSONObject(i);
            if (device == null) continue;
            String name = nameOf(device, activity.getString(R.string.device));
            String state = ready || existing ? AppText.status(activity, device.optString("state")) : activity.getString(R.string.status_unavailable);
            String meta = existing ? activity.getString(R.string.private_server)
                    : ready && (device.optInt("pending") > 0 || device.optInt("applied") > 0)
                    ? activity.getString(R.string.pending_and_applied, device.optInt("pending"), device.optInt("applied")) : "";
            statusRow(name, state, ready ? device.optString("tone") : "", meta,
                    () -> activity.openDetail(false, device.optString("id", device.optString("name")), name, existing));
        }
    }

    private static int count(JSONArray list) { return list == null ? 0 : list.length(); }

    private void attentionNames(JSONArray folders, java.util.List<String> names) {
        for (int i = 0; folders != null && i < folders.length(); i++) {
            JSONObject folder = folders.optJSONObject(i);
            if (folder != null && needsYou(folder)) names.add(nameOf(folder, activity.getString(R.string.folder)));
        }
    }

    private static int needingYou(JSONArray folders) {
        int total = 0;
        for (int i = 0; folders != null && i < folders.length(); i++) {
            JSONObject folder = folders.optJSONObject(i);
            if (folder != null && needsYou(folder)) total++;
        }
        return total;
    }

    private JSONObject detailRow(JSONArray list) {
        for (int i = 0; list != null && i < list.length(); i++) {
            JSONObject item = list.optJSONObject(i);
            if (item != null && activity.detailKey.equals(item.optString("id", item.optString("name")))) return item;
        }
        return null;
    }

    private boolean existingFresh;
    /** Issue rows the person opened; kept across refreshes, keyed by folder and exact path. */
    private final java.util.Set<String> openIssues = new java.util.HashSet<>();

    /**
     * A private-server folder: what blocks it, every listed path with its cause and devices,
     * exclusions apart from problems, and only actions the server really supports.
     */
    private void existingFolder(JSONObject item) {
        JSONArray issues = item.optJSONArray("issues");
        int conflicts = item.optInt("conflicts");
        boolean approval = false;
        java.util.List<JSONObject> needs = new java.util.ArrayList<>(), excluded = new java.util.ArrayList<>();
        for (int i = 0; issues != null && i < issues.length(); i++) {
            JSONObject issue = issues.optJSONObject(i);
            if (issue == null) continue;
            if (issue.optBoolean("not_synced")) excluded.add(issue);
            else needs.add(issue);
            approval |= issue.optBoolean("approval");
        }
        approval |= item.optBoolean("review_required");
        String name = nameOf(item, activity.getString(R.string.folder));
        if (conflicts > 0) {
            Button resolve = actionRow(activity, R.string.compare_and_resolve, "", () -> activity.reviewConflicts(activity.detailKey, name));
            NativeUi.primary(activity, resolve);
            addAction(actions, resolve, 0);
        }
        if (approval) {
            Button review = actionRow(activity, R.string.deletion_review, "", activity::reviewServerChanges);
            NativeUi.secondary(activity, review);
            addAction(actions, review, 0);
        }
        // A fresh status check is a 48dp circle by the title, so the main actions stay on one line.
        titleAction(R.drawable.sync_mark, R.string.check_now, activity::refreshStatusPage);
        if (!existingFresh) add(rows, text(activity.getString(R.string.status_stale_issues), 15, colors.accent, true), 24);

        if (!needs.isEmpty() || !item.optString("issue").isEmpty()) {
            section(activity.getString(R.string.needs_you));
            if (conflicts > 0) add(rows, text(activity.getResources().getQuantityString(R.plurals.conflict_summary, conflicts, conflicts),
                    17, colors.ink, false), 4);
            else fact(activity.getString(R.string.server_reports), AppText.status(activity, item.optString("issue")));
            for (JSONObject issue : needs) issueRow(issue);
            if (item.optBoolean("issues_more")) add(rows, text(activity.getString(R.string.issues_more_unknown), 15, colors.muted, false), 12);
        }
        if (!excluded.isEmpty()) {
            section(activity.getString(R.string.not_synced));
            for (JSONObject issue : excluded) issueRow(issue);
        }
        section(activity.getString(R.string.details));
        fact(activity.getString(R.string.last_successful_sync), AppText.status(activity, item.optString("synced_at", item.optString("last_sync"))));
        if (item.has("pending")) fact(activity.getString(R.string.pending_checks), String.valueOf(item.optInt("pending")));
        if (item.optInt("retries") > 0) fact(activity.getString(R.string.retries), String.valueOf(item.optInt("retries")));
    }

    /** One issue: full path and short cause; tap for cause, devices, attempts, size and the next step. */
    private void issueRow(JSONObject issue) {
        String path = issue.optString("path");
        String key = activity.detailKey + "\n" + path;
        LinearLayout row = column(activity);
        row.setPadding(0, dp(16), 0, dp(16));
        row.setMinimumHeight(dp(56));
        row.setBackground(NativeUi.row(activity));
        TextView name = text(path.isEmpty() ? activity.getString(R.string.issue_folder_root) : path, 17, colors.ink, true);
        name.setHyphenationFrequency(android.text.Layout.HYPHENATION_FREQUENCY_NONE);
        row.addView(name);
        String git = issue.optString("git");
        String state = issue.optString("short") + (git.isEmpty() ? "" : " · " + activity.getString(R.string.issue_git, git));
        boolean excluded = issue.optBoolean("not_synced");
        add(row, text(state, 15, excluded ? colors.muted : colors.accent, !excluded), 4);
        LinearLayout more = column(activity);
        detail(more, R.string.issue_cause, issue.optString("cause"));
        detail(more, R.string.issue_devices, issue.optString("direction"));
        if (issue.optInt("attempts") > 0) detail(more, R.string.scan_attempts, String.valueOf(issue.optInt("attempts")));
        if (issue.optLong("bytes") > 0) detail(more, R.string.issue_size, amount(issue.optLong("bytes")));
        detail(more, R.string.issue_related, issue.optString("related"));
        detail(more, R.string.scan_next_step, issue.optString("next"));
        Button copy = actionRow(activity, R.string.copy_path, "", () -> copyPath(path));
        NativeUi.secondary(activity, copy);
        LinearLayout.LayoutParams copySize = new LinearLayout.LayoutParams(-2, -2);
        copySize.topMargin = dp(12);
        more.addView(copy, copySize);
        boolean open = openIssues.contains(key);
        more.setVisibility(open ? View.VISIBLE : View.GONE);
        add(row, more, 0);
        row.setClickable(true);
        row.setFocusable(true);
        Runnable describe = () -> row.setContentDescription(String.join(", ", nonEmpty(path, state,
                activity.getString(more.getVisibility() == View.VISIBLE ? R.string.hide_details : R.string.show_details))));
        describe.run();
        row.setOnClickListener(v -> {
            boolean show = more.getVisibility() != View.VISIBLE;
            more.setVisibility(show ? View.VISIBLE : View.GONE);
            if (show) openIssues.add(key); else openIssues.remove(key);
            describe.run();
        });
        add(rows, row, 0);
    }

    private void detail(LinearLayout target, int label, String value) {
        if (value == null || value.isEmpty()) return;
        add(target, text(activity.getString(label), 15, colors.muted, false), 12);
        TextView text = text(value, 17, colors.ink, false);
        text.setTextIsSelectable(true);
        add(target, text, 2);
    }

    private void copyPath(String path) {
        android.content.ClipboardManager clipboard = (android.content.ClipboardManager) activity.getSystemService(android.content.Context.CLIPBOARD_SERVICE);
        clipboard.setPrimaryClip(android.content.ClipData.newPlainText(activity.getString(R.string.copy_path), path));
        android.widget.Toast.makeText(activity, R.string.path_copied, android.widget.Toast.LENGTH_SHORT).show();
    }

    private void detailPage(JSONArray list, boolean known, boolean folderPage) {
        JSONObject item = detailRow(list);
        if (item == null || !known) {
            empty(activity.getString(R.string.waiting_for_status), activity.getString(R.string.pull_to_check_phone));
            return;
        }
        title.setText(nameOf(item, activity.getString(folderPage ? R.string.folder : R.string.device)));
        String state = item.optString("state", "");
        if (folderPage && item.has("mode")) {
            label(eyebrow, "vault".equals(item.optString("mode")) ? activity.getString(R.string.vault_backup) : activity.getString(R.string.full_sync));
        } else if (activity.detailExisting) {
            label(eyebrow, activity.getString(R.string.private_server));
        }
        if (!state.isEmpty()) {
            lede.setTextColor(colors.status(item.optString("tone")));
            lede.setTypeface(Typeface.DEFAULT, Typeface.BOLD);
            label(lede, AppText.status(activity, state));
        }
        if (folderPage && activity.detailExisting) {
            existingFolder(item);
            return;
        }
        if (folderPage) {
            fact(activity.getString(R.string.file_location), item.optString("location"));
            // Controls sit next to the state they change, above the details.
            if (!activity.detailExisting && item.has("mode") && !"Waiting for storage".equals(state)) {
                boolean paused = "Paused".equals(state);
                Button pause = actionRow(activity, paused ? R.string.resume_folder : R.string.pause_folder, "",
                        () -> activity.nativeControls().run(paused ? "resume" : "pause",
                                NativePeerControls.fields("collection", activity.detailKey)));
                NativeUi.secondary(activity, pause);
                enabled(pause, !activity.nativeControls().pending());
                addAction(actions, pause, 0);
            }
            if (!activity.detailExisting && item.optBoolean("can_retry") && !"Paused".equals(state)) {
                Button retry = actionRow(activity, R.string.scan_retry_now, "", () -> activity.nativeControls().run("retry", new JSONObject()));
                NativeUi.secondary(activity, retry);
                enabled(retry, !activity.nativeControls().pending());
                addAction(actions, retry, 0);
            }
            boolean problems = item.has("issue") || count(item.optJSONArray("scan_issues")) > 0
                    || count(item.optJSONArray("source_issues")) > 0 || count(item.optJSONArray("issues")) > 0;
            if (problems) section(activity.getString(R.string.needs_you));
            if (item.has("issue")) {
                fact(activity.getString(R.string.scan_error), AppText.status(activity, item.optString("issue")));
                if (item.has("issue_path")) fact(activity.getString(R.string.scan_affected_path),
                        item.optString("issue_path").isEmpty() ? activity.getString(R.string.scan_folder_root) : item.optString("issue_path"));
                fact(activity.getString(R.string.scan_next_step), AppText.scanHint(activity, item.optString("issue")));
            }
            JSONArray scanIssues = item.optJSONArray("scan_issues");
            for (int i = 0; scanIssues != null && i < scanIssues.length(); i++) {
                JSONObject issue = scanIssues.optJSONObject(i);
                if (issue == null) continue;
                long readyAt = issue.optLong("ready_at");
                String path = issue.optString("path").isEmpty() ? activity.getString(R.string.scan_folder_root) : issue.optString("path");
                statusRow(path, activity.getString(R.string.scan_attempts) + " " + issue.optInt("attempts"), "attention",
                        issue.optString("error") + "\n" + AppText.scanHint(activity, issue.optString("error")) + "\n"
                                + activity.getString(R.string.scan_automatic_retry) + ": " + (readyAt * 1000 <= System.currentTimeMillis()
                                ? activity.getString(R.string.scan_retry_next_pass) : timeOf(readyAt)), null);
            }
            if (scanIssues != null && item.optInt("retries") > scanIssues.length())
                add(rows, text(activity.getString(R.string.more_paths), 15, colors.muted, false), 8);
            JSONArray sourceIssues = item.optJSONArray("source_issues");
            for (int i = 0; sourceIssues != null && i < sourceIssues.length(); i++) {
                JSONObject issue = sourceIssues.optJSONObject(i);
                if (issue == null) continue;
                statusRow(issue.optString("path"), "", "attention",
                        issue.optString("error") + "\n" + activity.getString(R.string.scan_reconnect_path), null);
            }
            if (sourceIssues != null && item.optInt("source_issue_count") > sourceIssues.length())
                add(rows, text(activity.getString(R.string.more_paths), 15, colors.muted, false), 8);
            JSONArray issues = item.optJSONArray("issues");
            for (int i = 0; issues != null && i < issues.length(); i++) statusRow(issues.optString(i), "", "attention", "", null);

            section(activity.getString(R.string.details));
            fact(activity.getString(R.string.last_successful_sync), AppText.status(activity, item.optString("synced_at", item.optString("last_sync"))));
            if (item.has("pending")) fact(activity.getString(R.string.pending_checks), String.valueOf(item.optInt("pending")));
            if (item.optInt("retries") > 0) fact(activity.getString(R.string.retries), String.valueOf(item.optInt("retries")));
            if (item.has("phase")) {
                fact(activity.getString(R.string.scan_phase), AppText.scanPhase(activity, item.optString("phase")));
                fact(activity.getString(R.string.entries_checked), String.valueOf(item.optLong("scanned")));
                fact(activity.getString(R.string.scan_changes_found), String.valueOf(item.optLong("changed")));
                fact(activity.getString(R.string.scan_last_path), item.optString("scan_path"));
            } else if (item.optInt("scanned") > 0) fact(activity.getString(R.string.entries_checked), String.valueOf(item.optInt("scanned")));
            if (item.has("mode")) fact(activity.getString(R.string.mode), "vault".equals(item.optString("mode"))
                    ? activity.getString(R.string.vault_backup_description) : activity.getString(R.string.full_sync_description));
        } else {
            section(activity.getString(R.string.details));
            fact(activity.getString(R.string.connection), AppText.status(activity, item.optString("connection")));
            if (item.has("pending")) fact(activity.getString(R.string.changes_waiting), String.valueOf(item.optInt("pending")));
            if (item.optInt("applied") > 0) fact(activity.getString(R.string.changes_applied), String.valueOf(item.optInt("applied")));
            JSONArray shared = item.optJSONArray("shared");
            if (shared != null && shared.length() != 0) {
                section(activity.getString(R.string.shared_folders));
                for (int i = 0; i < shared.length(); i++) statusRow(shared.optString(i), "", "", "", null);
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

    /** Last few changed files the engine recorded, newest first as the engine lists them. */
    private void recentFiles(JSONObject data) {
        JSONObject stats = data.optJSONObject("activity");
        JSONArray files = stats == null ? null : stats.optJSONArray("files");
        section(activity.getString(R.string.recent));
        for (int i = 0; files != null && i < files.length() && i < 3; i++) {
            JSONObject f = files.optJSONObject(i);
            if (f == null) continue;
            String path = f.optString("path");
            String name = path.substring(path.lastIndexOf('/') + 1);
            String kind = AppText.status(activity, f.optString("kind"));
            statusRow(name.isEmpty() ? path : name, "file".equals(f.optString("kind")) ? amount(f.optLong("size")) : kind, "",
                    String.join(" · ", nonEmpty(f.optString("collection"), "file".equals(f.optString("kind")) ? kind : "")),
                    () -> activity.showPeerScreen("analytics"));
        }
        entry(activity.getString(R.string.file_activity), "", R.drawable.activity_outline, () -> activity.showPeerScreen("analytics"));
    }

    private String deviceName(JSONArray existingDevices, JSONArray devices) {
        for (JSONArray list : new JSONArray[]{devices, existingDevices}) {
            for (int i = 0; list != null && i < list.length(); i++) {
                JSONObject device = list.optJSONObject(i);
                if (device != null && !device.optString("name").isEmpty()) return nameOf(device, "");
            }
        }
        return "";
    }

    private void snapshotRows(String stored, JSONObject data, boolean installed, boolean known, JSONObject existing) {
        boolean recover = installed && (prefs.getBoolean("peer_overview_failed", false) || !activity.canCheckPeerStatus());
        boolean repair = prefs.getBoolean("peer_access_recheck", false);
        String signature = stored + "|" + recover + repair + installed + known + prefs.getBoolean("peer_guide_pending", false) + existing
                + activity.nativeControls().pending() + prefs.getString("clipboard_status", "") + workerSignature();
        if (signature.equals(renderedData)) return;
        renderedData = signature;
        rows.removeAllViews();
        actions.removeAllViews();
        primary = null;
        JSONArray existingFolders = existing == null ? null : existing.optJSONArray("folders");
        boolean existingReady = existing != null && existing.optBoolean("ready");
        JSONArray existingDevices = existing == null ? null : existing.optJSONArray("devices");
        JSONArray folders = data.optJSONArray("folders"), devices = data.optJSONArray("devices");
        boolean storage = data.optBoolean("storage_blocked"), stopped = data.optBoolean("stopped");
        NativePeerControls controls = activity.nativeControls();
        boolean both = existing != null && installed && count(folders) > 0;

        if ("analytics".equals(screen)) {
            showActivity(data, existing, installed);
            return;
        }
        if ("folder.detail".equals(screen) || "device.detail".equals(screen)) {
            boolean isFolder = "folder.detail".equals(screen);
            // Private-server details keep the last status on screen, marked stale, instead of a blank page.
            existingFresh = existingReady;
            detailPage(activity.detailExisting ? (isFolder ? existingFolders : existingDevices)
                    : (isFolder ? folders : devices), activity.detailExisting ? (isFolder ? existingFolders : existingDevices) != null : known, isFolder);
            return;
        }
        if ("home".equals(screen)) {
            String peer = deviceName(existingDevices, devices);
            label(eyebrow, peer.isEmpty() ? "" : activity.getString(R.string.phone_with, peer));
            boolean reviewChanges = installed && (data.optBoolean("review_changes") || "Review changes".equals(data.optString("title")));
            JSONArray localIssues = known ? data.optJSONArray("local_issues") : null;
            boolean worker = existingReady && !existing.optBoolean("phone_online");
            boolean workerUpdate = existing != null && workerAttention();
            if (reviewChanges || (known && data.has("issue")) || count(localIssues) > 0 || worker || workerUpdate
                    || needingYou(known ? folders : null) + needingYou(existingReady ? existingFolders : null) > 0) {
                section(activity.getString(R.string.needs_you));
                if (reviewChanges) statusRow(activity.getString(R.string.review_file_changes), "", "attention", "", activity::reviewPeerChanges);
                if (known && data.has("issue")) statusRow(activity.getString(R.string.scan_error), "", "attention",
                        data.optString("issue") + "\n" + AppText.scanHint(activity, data.optString("issue")), null);
                for (int i = 0; localIssues != null && i < localIssues.length(); i++)
                    statusRow(activity.getString(R.string.scan_error), "", "attention", localIssues.optString(i), null);
                if (worker) statusRow(activity.getString(R.string.phone_sync_worker), activity.getString(R.string.not_responding), "attention", "", null);
                if (workerUpdate) workerRow();
                folderRows(existingFolders, true, existingReady, 3, NEEDS_YOU);
                folderRows(folders, false, known, 3, NEEDS_YOU);
            }
            int directCount = count(folders), existingCount = count(existingFolders);
            if (directCount + existingCount > 0) {
                section(activity.getString(R.string.folders));
                // Folders already listed under Needs you are not repeated here; the Folders tab has the full list.
                folderRows(existingFolders, true, existingReady, 3, OTHERS);
                folderRows(folders, false, known, 3, OTHERS);
                if (directCount > 3 || existingCount > 3)
                    statusRow(activity.getString(R.string.all_folders), activity.getResources().getQuantityString(R.plurals.folders_count,
                            directCount + existingCount, directCount + existingCount), "", "", () -> activity.showPeerScreen("folders"));
            } else if (existing != null || installed) {
                entry(activity.getString(R.string.folders), "", R.drawable.tab_folders, () -> activity.showPeerScreen("folders"));
            }
            if (count(existingDevices) + count(devices) > 0) {
                section(activity.getString(R.string.devices));
                deviceRows(existingDevices, true, existingReady);
                deviceRows(devices, false, known);
            }
            if (!prefs.getString("token", "").isEmpty()) {
                section(activity.getString(R.string.private_server));
                entry(activity.getString(R.string.deletion_review), "", R.drawable.tab_folders, activity::reviewServerChanges);
            }
            recentFiles(data);
        } else if ("folders".equals(screen)) {
            int total = count(folders) + count(existingFolders);
            int attention = needingYou(known ? folders : null) + needingYou(existingReady ? existingFolders : null);
            label(lede, total == 0 ? "" : activity.getResources().getQuantityString(R.plurals.folders_count, total, total)
                    + (attention > 0 ? " · " + activity.getResources().getQuantityString(R.plurals.need_you_count, attention, attention) : ""));
            boolean canAdd = installed && known && data.optBoolean("can_add_folder") && !storage && !stopped;
            // One add action: the + in the title row when there are folders, a text link when the list is empty.
            titleAction(R.drawable.action_plus, R.string.add_folder, canAdd && total > 0 ? controls::addFolder : null);
            if (attention > 0) {
                // A shortcut only: the same folders stay in the full list below, so the counts add up.
                section(activity.getString(R.string.needs_you));
                folderRows(existingFolders, true, existingReady, Integer.MAX_VALUE, NEEDS_YOU);
                folderRows(folders, false, known, Integer.MAX_VALUE, NEEDS_YOU);
            }
            if (existing != null) {
                section(both ? activity.getString(R.string.private_server) : activity.getString(R.string.all_folders));
                if (existingFolders != null) folderRows(existingFolders, true, existingReady, Integer.MAX_VALUE, ALL);
                else if (existing.optBoolean("checking")) add(rows, text(activity.getString(R.string.checking_folders), 15, colors.muted, false), 8);
                else {
                    empty(existing.optString("title"), existing.optString("detail"));
                    reachActions(existing, recover || storage || stopped || !installed);
                }
            }
            if (count(folders) > 0) {
                section(both ? activity.getString(R.string.sync_between_devices) : activity.getString(R.string.all_folders));
                folderRows(folders, false, known, Integer.MAX_VALUE, ALL);
            }
            if ((known || !installed) && total == 0 && existing == null) {
                empty(activity.getString(R.string.no_folders), installed ? activity.getString(R.string.choose_folder_to_share)
                        : activity.getString(R.string.setup_to_share_folders));
                if (canAdd) linkRow(activity.getString(R.string.add_folder), R.drawable.action_plus, controls::addFolder);
            }
            if (installed && known && existing == null && !data.optBoolean("can_add_folder") && !storage && !stopped)
                linkRow(activity.getString(R.string.update_engine_for_folders), R.drawable.update_outline, activity::showUpdates);
        } else if ("devices".equals(screen)) {
            int total = count(existingDevices) + count(devices);
            label(lede, total == 0 ? "" : activity.getResources().getQuantityString(R.plurals.devices_count, total, total));
            titleAction(R.drawable.action_plus, R.string.connect_computer,
                    installed && !storage && !stopped && total > 0 ? () -> controls.pairing(data.optBoolean("needs_network")) : null);
            if (total > 0) {
                section(activity.getString(R.string.saved_devices));
                deviceRows(existingDevices, true, existingReady);
                deviceRows(devices, false, known);
            } else if (known || !installed) {
                empty(activity.getString(R.string.no_devices), installed ? activity.getString(R.string.connect_to_share)
                        : activity.getString(R.string.setup_then_connect));
                if (installed && !storage && !stopped)
                    linkRow(activity.getString(R.string.connect_computer), R.drawable.action_plus, () -> controls.pairing(data.optBoolean("needs_network")));
            }
            // Engine and update controls live in Settings; only the clipboard destination is shown here.
            section(activity.getString(R.string.this_phone));
            if (existing != null) workerRow();
            statusRow(activity.getString(R.string.shared_clipboard), AppText.status(activity, prefs.getString("clipboard_status", "Clipboard sharing is off")),
                    "", ClipboardSync.enabled(activity) ? activity.getString(R.string.clipboard_destination, activity.getString(R.string.laptop)) : "",
                    () -> activity.showPeerScreen("settings.clipboard"));
        }

        if (!installed) {
            if (existing == null || "devices".equals(screen)) {
                primary = actionRow(activity, existing == null ? R.string.setup_this_phone : R.string.setup_direct_sync,
                        "", () -> activity.showPeerScreen("choice"));
            }
        } else if (recover) {
            if ("home".equals(screen))
                linkRow(activity.getString(R.string.setupguide_help), R.drawable.sync_mark, () -> SetupGuide.recovery(activity));
            primary = repair ? actionRow(activity, R.string.repair_termux, "", activity::repairTermux)
                    : actionRow(activity, R.string.recover_engine, "", activity::recoverEngine);
        } else if (storage || stopped) {
            primary = actionRow(activity, storage ? R.string.retry_storage : R.string.start_sync, "",
                    () -> controls.run("retry", new JSONObject()));
        } else if ("home".equals(screen)) {
            boolean needsComputer = (existing == null || prefs.getBoolean("peer_guide_pending", false)) && count(devices) == 0 && known;
            primary = needsComputer ? actionRow(activity, R.string.connect_computer, "", () -> controls.pairing(data.optBoolean("needs_network")))
                    : actionRow(activity, R.string.check_now, "", activity::refreshStatusPage);
        }
        if (primary == null && "home".equals(screen) && existing != null)
            primary = actionRow(activity, R.string.check_now, "", activity::refreshStatusPage);
        if ("home".equals(screen) && existing != null && existing.optBoolean("failed") && !(installed && (recover || storage || stopped))) {
            reachActions(existing, false);
            return;
        }
        if (primary != null && primary.getParent() == null) {
            NativeUi.primary(activity, primary);
            addAction(actions, primary, actions.getChildCount() > 0 ? 12 : 0);
        }
    }

    /** The step that can restore a failed server check, then a retry. Nothing here changes the pairing. */
    private void reachActions(JSONObject existing, boolean extraAction) {
        boolean stack = roomy() || extraAction;
        boolean paused = existing.optBoolean("paused"), tailscale = existing.optBoolean("tailscale");
        // Large text: one action per line, so neither label is cut.
        actions.setOrientation(stack ? LinearLayout.VERTICAL : LinearLayout.HORIZONTAL);
        actions.setGravity(stack ? Gravity.START : Gravity.CENTER_VERTICAL);
        primary = paused ? actionRow(activity, R.string.start_reporting, "", activity::startReporting)
                : tailscale ? actionRow(activity, R.string.open_tailscale, "", activity::openTailscale)
                : actionRow(activity, R.string.try_again, "", activity::refreshStatusPage);
        NativeUi.primary(activity, primary);
        addAction(actions, primary, 0);
        if (!tailscale) return;
        Button retry = actionRow(activity, R.string.try_again, "", activity::refreshStatusPage);
        NativeUi.secondary(activity, retry);
        addAction(actions, retry, stack ? 12 : 0);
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
        boolean accessible = installed && activity.canCheckPeerStatus();
        boolean stale = checked > 0 && System.currentTimeMillis() - checked > 90000;
        JSONObject existing = activity.existingSync();
        if (headline != null) {
            String status = data.optString("title", activity.getString(R.string.checking_phone));
            String explanation = data.optString("detail");
            String tone = data.optString("tone");
            if (!installed) {
                status = activity.getString(R.string.ready_to_start);
                explanation = activity.getString(R.string.setup_to_share_folders);
                tone = "";
            } else if (!accessible) {
                status = activity.getString(R.string.termux_attention);
                explanation = activity.getString(R.string.check_termux_access);
                tone = "attention";
            } else if (failed) {
                status = activity.getString(R.string.status_unavailable);
                int button = prefs.getBoolean("peer_access_recheck", false) ? R.string.repair_termux : R.string.recover_engine;
                String error = prefs.getString("peer_start_error", "");
                String reason = error.startsWith("Termux helper failed") ? activity.getString(R.string.termux_attention)
                        : AppText.status(activity, error);
                explanation = (reason.isEmpty() ? "" : reason + "\n") + activity.getString(R.string.recover_hint, activity.getString(button));
                tone = "attention";
            } else if (stale) {
                status = activity.getString(R.string.waiting_fresh_check);
                explanation = activity.getString(R.string.last_known_pull);
                tone = "";
            }
            if (existing != null) {
                status = existing.optString("title", activity.getString(R.string.checking_sync));
                String dashboard = AppText.status(activity, existing.optString("detail"));
                boolean directFailure = installed && (failed || !accessible);
                explanation = directFailure ? String.join("\n", nonEmpty(dashboard, explanation)) : dashboard;
                tone = directFailure ? "attention" : existing.optString("tone");
            }
            // A healthy engine line must not hide folders that need the person.
            boolean known = accessible && !failed && !stale && checked > 0;
            boolean existingReady = existing != null && existing.optBoolean("ready");
            boolean unanswered = existing != null && existing.optBoolean("failed");
            if (!unanswered && !"attention".equals(tone) && !"error".equals(tone) && (known || existingReady)) {
                java.util.List<String> names = new java.util.ArrayList<>();
                if (known) attentionNames(data.optJSONArray("folders"), names);
                if (existingReady) attentionNames(existing.optJSONArray("folders"), names);
                if (!names.isEmpty()) {
                    status = activity.getResources().getQuantityString(R.plurals.folders_need_attention, names.size(), names.size());
                    explanation = String.join(", ", names.subList(0, Math.min(3, names.size())));
                    tone = "attention";
                }
            }
            label(headline, AppText.status(activity, status));
            label(detail, AppText.status(activity, explanation));
        }
        String checkedAt = checked == 0 ? "" : activity.getString(R.string.checked_at, DateFormat.getTimeFormat(activity).format(new Date(checked)));
        String feedback = "";
        if ("prepare".equals(action)) feedback = activity.getString(R.string.getting_termux_ready);
        else if ("bootstrap".equals(action)) feedback = activity.getString(R.string.installing_syncslop);
        else if ("start".equals(action)) feedback = activity.getString(R.string.getting_phone_ready);
        else if (activity.manuallyRefreshing()) feedback = activity.getString(R.string.checking_now);
        else if (activity.nativeControls().pending()) feedback = activity.getString(R.string.working);
        else if ("status".equals(action) && existing == null) feedback = activity.getString(R.string.checking_status);
        else if (failed && existing == null) feedback = activity.getString(R.string.engine_unreachable);
        String line = feedback.isEmpty() && existing == null ? checkedAt : feedback;
        int pending = existing == null || !existing.optBoolean("ready") ? 0 : existing.optInt("pending");
        if ("home".equals(screen) && pending > 0)
            line = String.join(" · ", nonEmpty(line, activity.getResources().getQuantityString(R.plurals.pending_checks_count, pending, pending)));
        label(note, line);
        snapshotRows(stored, data, installed, accessible && !failed && !stale && checked > 0, existing);
        if (primary != null) enabled(primary, !activity.nativeControls().pending());
    }
}
