package dev.syncslop.reporter;

import android.content.res.ColorStateList;
import android.graphics.Color;
import android.graphics.Typeface;
import android.graphics.drawable.ColorDrawable;
import android.graphics.drawable.Drawable;
import android.graphics.drawable.GradientDrawable;
import android.graphics.drawable.LayerDrawable;
import android.graphics.drawable.RippleDrawable;
import android.graphics.drawable.StateListDrawable;
import android.view.Gravity;
import android.view.View;
import android.widget.Button;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.Spinner;
import android.widget.Switch;
import android.widget.TextView;
import java.util.ArrayList;
import java.util.List;

/** Shared controls and surfaces for the native screens. */
final class NativeUi {
    static final String SECTION = "section";

    static int dp(View view, int value) {
        return Math.round(value * view.getResources().getDisplayMetrics().density);
    }

    static GradientDrawable surface(int color, int edge, float radius) {
        GradientDrawable fill = new GradientDrawable();
        fill.setColor(color);
        fill.setCornerRadius(radius);
        if (edge != Color.TRANSPARENT) fill.setStroke(1, edge);
        return fill;
    }

    static Drawable feedback(MainActivity activity, Drawable background, int radius) {
        StateListDrawable states = new StateListDrawable();
        GradientDrawable pressed = surface(activity.appearance.paper, activity.appearance.accent,
                radius * activity.getResources().getDisplayMetrics().density);
        states.addState(new int[]{android.R.attr.state_pressed}, pressed);
        states.addState(new int[]{android.R.attr.state_focused}, pressed);
        states.addState(new int[]{}, background == null ? surface(Color.TRANSPARENT, 0, 0) : background);
        return states;
    }

    static Drawable icon(MainActivity activity, int id, int tint, int size) {
        Drawable icon = activity.getDrawable(id).mutate();
        icon.setTint(tint);
        int px = Math.round(size * activity.getResources().getDisplayMetrics().density);
        icon.setBounds(0, 0, px, px);
        return icon;
    }

    /** Filled pill: the one main action of a screen (DESIGN.md: 48 dp, fully rounded). */
    static void primary(MainActivity activity, Button button) {
        AppAppearance c = activity.appearance;
        pill(activity, button, c.paper, pressable(activity, surface(c.ink, Color.TRANSPARENT, dp(button, 24))));
    }

    /** Outlined pill for secondary actions such as Pause or Retry. */
    static void secondary(MainActivity activity, Button button) {
        AppAppearance c = activity.appearance;
        GradientDrawable outline = surface(Color.TRANSPARENT, Color.TRANSPARENT, dp(button, 24));
        outline.setStroke(dp(button, 1), hairline(c, true));
        pill(activity, button, c.ink, pressable(activity, outline));
    }

    private static void pill(MainActivity activity, Button button, int text, Drawable background) {
        button.setTextColor(text);
        button.setBackground(background);
        button.setPadding(dp(button, 24), 0, dp(button, 24), 0);
        button.setGravity(Gravity.CENTER);
        button.setCompoundDrawablesRelative(null, null, null, null);
        button.setTypeface(Typeface.DEFAULT, Typeface.BOLD);
        button.setTextSize(17);
        button.setMinWidth(0);
        button.setMinimumWidth(0);
        button.setMinHeight(dp(button, 48));
        button.setMinimumHeight(dp(button, 48));
        button.setStateListAnimator(null);
    }

    static Drawable pressable(MainActivity activity, Drawable content) {
        return new RippleDrawable(ColorStateList.valueOf(press(activity.appearance)), content, null);
    }

    static int press(AppAppearance c) {
        return (c.ink & 0x00ffffff) | 0x1f000000;
    }

    /** Divider and outline colors: ink 8 % / white 10 %, or a stronger 16 % for outlines. */
    static int hairline(AppAppearance c, boolean strong) {
        if (c.dark) return strong ? 0x33ffffff : 0x1affffff;
        return strong ? 0x2918202a : 0x1418202a;
    }

    /** Row background: press ripple over the full row, 1 dp divider along the bottom. */
    static Drawable row(MainActivity activity) {
        GradientDrawable line = new GradientDrawable();
        line.setColor(hairline(activity.appearance, false));
        LayerDrawable divider = new LayerDrawable(new Drawable[]{line});
        divider.setLayerGravity(0, Gravity.BOTTOM | Gravity.FILL_HORIZONTAL);
        divider.setLayerHeight(0, Math.max(1, Math.round(activity.getResources().getDisplayMetrics().density)));
        return new RippleDrawable(ColorStateList.valueOf(press(activity.appearance)), divider, new ColorDrawable(Color.WHITE));
    }

    /** Section label: 13 sp, semibold, uppercase, muted. */
    static TextView sectionLabel(MainActivity activity, String label) {
        TextView heading = new TextView(activity);
        heading.setText(label.toUpperCase(AppLanguage.locale(activity)));
        heading.setTextColor(activity.appearance.muted);
        heading.setTextSize(activity.appearance.largeText ? 15 : 13);
        heading.setLetterSpacing(.05f);
        heading.setTypeface(Typeface.DEFAULT, Typeface.BOLD);
        heading.setIncludeFontPadding(false);
        if (android.os.Build.VERSION.SDK_INT >= 28) heading.setAccessibilityHeading(true);
        heading.setPadding(0, 0, 0, dp(heading, 4));
        return heading;
    }

    static void field(MainActivity activity, EditText field) {
        AppAppearance c = activity.appearance;
        field.setTextColor(c.ink);
        field.setHintTextColor(c.muted);
        field.setTextSize(activity.appearance.largeText ? 20 : 17);
        field.setMinHeight(dp(field, 56));
        field.setPadding(dp(field, 16), dp(field, 16), dp(field, 16), dp(field, 16));
        ColorStateList stroke = new ColorStateList(new int[][]{
                new int[]{android.R.attr.state_focused}, new int[]{}}, new int[]{c.accent, c.glassEdge});
        GradientDrawable fill = surface(c.surface, Color.TRANSPARENT, dp(field, 10));
        fill.setStroke(dp(field, 1), stroke);
        field.setBackground(fill);
        LinearLayout.LayoutParams layout = new LinearLayout.LayoutParams(-1, -2);
        layout.topMargin = dp(field, 8);
        layout.bottomMargin = dp(field, 8);
        field.setLayoutParams(layout);
    }

    static int actionIcon(int label) {
        switch (label) {
            case R.string.language: return R.drawable.language_outline;
            case R.string.shared_clipboard: return R.drawable.clipboard_toolbar;
            case R.string.choose_setup_data: return R.drawable.tab_folders;
            case R.string.devices:
            case R.string.check_device_status: return R.drawable.tab_devices;
            case R.string.appearance:
            case R.string.theme:
            case R.string.accent_color: return R.drawable.appearance_outline;
            case R.string.updates:
            case R.string.app_version:
            case R.string.check_signed_update:
            case R.string.install_signed_update:
            case R.string.restore_previous_release:
            case R.string.open_releases:
            case R.string.check_app_updates:
            case R.string.check_bundled_engine: return R.drawable.update_outline;
            case R.string.connectivity:
            case R.string.private_server:
            case R.string.repair_termux:
            case R.string.connect_phone:
            case R.string.enable_termux_reporting: return R.drawable.link_outline;
            case R.string.stop_sync:
            case R.string.stop_reporting: return R.drawable.stop_outline;
            case R.string.start_sync:
            case R.string.start_reporting: return R.drawable.play_outline;
            case R.string.about:
            case R.string.diagnostics:
            case R.string.sync_diagnostics:
            case R.string.license_and_notices: return R.drawable.info_outline;
            default: return R.drawable.sync_mark;
        }
    }

    /** Group adjacent controls once, while retaining the original views and listeners. */
    static void settings(MainActivity activity, LinearLayout page) {
        List<View> children = new ArrayList<>();
        for (int i = 0; i < page.getChildCount(); i++) children.add(page.getChildAt(i));
        page.removeAllViews();
        LinearLayout group = null;
        for (View child : children) {
            boolean control = child instanceof Button || child instanceof Spinner;
            if (child instanceof EditText) {
                group = null;
                field(activity, (EditText) child);
            } else if (child instanceof Switch) {
                Switch toggle = (Switch) child;
                toggle.setTextColor(activity.appearance.ink);
                toggle.setTextSize(20);
                toggle.setTypeface(Typeface.DEFAULT, Typeface.BOLD);
                toggle.setMinHeight(dp(toggle, 64));
                toggle.setPadding(0, dp(toggle, 12), 0, dp(toggle, 12));
                toggle.setBackground(row(activity));
                toggle.setSwitchMinWidth(dp(toggle, 48));
                toggle.setSwitchPadding(dp(toggle, 12));
                toggle.setThumbTintList(new ColorStateList(new int[][]{{android.R.attr.state_checked}, {}},
                        new int[]{activity.appearance.accent, activity.appearance.muted}));
                toggle.setTrackTintList(new ColorStateList(new int[][]{{android.R.attr.state_checked}, {}},
                        new int[]{(activity.appearance.accent & 0xffffff) | 0x66000000, hairline(activity.appearance, true)}));
                control = true;
            } else if (SECTION.equals(child.getTag())) {
                group = null;
            } else if (child instanceof TextView && !(child instanceof Button)) {
                TextView text = (TextView) child;
                text.setTextColor(activity.appearance.muted);
                text.setLineSpacing(dp(text, 3), 1);
                if (text.getTextSize() <= 14 * text.getResources().getDisplayMetrics().scaledDensity) text.setTextSize(activity.appearance.smallSize());
                group = null;
            }
            if (control) {
                if (group == null) {
                    group = PeerScreen.column(activity);
                    LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(-1, -2);
                    lp.topMargin = dp(group, 8);
                    lp.bottomMargin = dp(group, 8);
                    page.addView(group, lp);
                }
                group.addView(child, new LinearLayout.LayoutParams(-1, -2));
            } else {
                group = null;
                page.addView(child);
            }
        }
    }
}
