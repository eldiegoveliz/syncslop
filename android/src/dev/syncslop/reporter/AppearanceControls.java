package dev.syncslop.reporter;

import android.graphics.Typeface;
import android.graphics.drawable.GradientDrawable;
import android.view.Gravity;
import android.view.View;
import android.widget.FrameLayout;
import android.widget.LinearLayout;
import android.widget.TextView;
import static dev.syncslop.reporter.NativeUi.dp;

/** Preferences stay on the Settings page. The entire target surrounds each color sample. */
final class AppearanceControls extends LinearLayout {
    private final MainActivity activity;
    private final AppAppearance colors;

    AppearanceControls(MainActivity activity) {
        super(activity);
        this.activity = activity;
        colors = activity.appearance;
        setOrientation(VERTICAL);
        setPadding(0, dp(this, 12), 0, 0);
        addView(label(R.string.theme));
        LinearLayout themes = new LinearLayout(activity);
        boolean stack = getResources().getConfiguration().fontScale > 1.3f
                || getResources().getConfiguration().screenWidthDp < 360;
        themes.setOrientation(stack ? VERTICAL : HORIZONTAL);
        themes.setBackground(NativeUi.surface((colors.ink & 0xffffff) | 0x14000000, 0, dp(this, 24)));
        int gap = dp(this, 4);
        themes.setPadding(gap, gap, gap, gap);
        LayoutParams track = new LayoutParams(-1, -2);
        track.topMargin = dp(this, 12);
        addView(themes, track);
        for (AppAppearance.Theme theme : AppAppearance.Theme.values()) {
            TextView choice = new TextView(activity);
            choice.setText(theme.label);
            choice.setTextSize(colors.largeText ? 17 : 15);
            choice.setGravity(Gravity.CENTER);
            choice.setMinimumHeight(dp(this, 48));
            choice.setTextColor(colors.ink);
            boolean selected = colors.theme == theme;
            if (selected) choice.setTypeface(Typeface.DEFAULT, Typeface.BOLD);
            choice.setBackground(NativeUi.feedback(activity, selected
                    ? NativeUi.surface(colors.paper, colors.muted, dp(this, 24)) : null, 24));
            option(choice, selected, AppAppearance.THEME_KEY, theme.id);
            themes.addView(choice, stack ? new LayoutParams(-1, -2) : new LayoutParams(0, -2, 1));
        }

        LinearLayout accents = new LinearLayout(activity);
        accents.setGravity(Gravity.CENTER_VERTICAL);
        accents.setBackground(NativeUi.row(activity));
        accents.setPadding(0, dp(this, 12), 0, dp(this, 12));
        if (stack) {
            accents.setOrientation(VERTICAL);
            accents.setGravity(Gravity.START);
        }
        accents.addView(label(R.string.accent_color), stack ? new LayoutParams(-1, -2) : new LayoutParams(0, -2, 1));
        LinearLayout swatches = new LinearLayout(activity);
        accents.addView(swatches, new LayoutParams(-2, -2));
        for (AppAppearance.Accent accent : AppAppearance.Accent.values()) {
            boolean selected = accent == colors.color;
            int color = activity.getColor(colorResource(accent));
            FrameLayout choice = new FrameLayout(activity);
            choice.setContentDescription(activity.getString(accent.label));
            choice.setBackground(NativeUi.feedback(activity, null, 24));
            if (selected) {
                GradientDrawable ring = NativeUi.surface(0, 0, dp(this, 20));
                ring.setStroke(dp(this, 2), color);
                circle(choice, 38, ring);
            }
            circle(choice, 28, NativeUi.surface(color, 0, dp(this, 14)));
            option(choice, selected, AppAppearance.COLOR_KEY, accent.id);
            swatches.addView(choice, new LayoutParams(dp(this, 48), dp(this, 48)));
        }
        addView(accents);
    }

    private int colorResource(AppAppearance.Accent accent) {
        switch (accent) {
            case COPPER: return colors.dark ? R.color.copper_accent_dark_surface : R.color.copper_accent;
            case PLUM: return colors.dark ? R.color.plum_accent_dark_surface : R.color.plum_accent;
            default: return colors.dark ? R.color.icon_blue_dark_surface : R.color.ui_accent;
        }
    }

    private void circle(FrameLayout parent, int size, GradientDrawable background) {
        View sample = new View(activity);
        sample.setBackground(background);
        parent.addView(sample, new FrameLayout.LayoutParams(dp(this, size), dp(this, size), Gravity.CENTER));
    }

    private void option(View view, boolean selected, String key, String value) {
        view.setSelected(selected);
        view.setFocusable(true);
        view.setAccessibilityDelegate(new View.AccessibilityDelegate() {
            @Override public void onInitializeAccessibilityNodeInfo(View host, android.view.accessibility.AccessibilityNodeInfo info) {
                super.onInitializeAccessibilityNodeInfo(host, info);
                info.setClassName(android.widget.RadioButton.class.getName());
                info.setCheckable(true);
                info.setChecked(selected);
            }
        });
        view.setOnClickListener(v -> { if (!selected) activity.applyAppearance(key, value); });
    }

    private TextView label(int id) {
        TextView label = new TextView(activity);
        label.setText(id);
        label.setTextColor(colors.ink);
        label.setTextSize(20);
        label.setTypeface(Typeface.DEFAULT, Typeface.BOLD);
        return label;
    }
}
