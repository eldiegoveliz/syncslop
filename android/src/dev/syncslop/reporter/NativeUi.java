package dev.syncslop.reporter;

import android.content.res.ColorStateList;
import android.graphics.Color;
import android.graphics.Typeface;
import android.graphics.drawable.Drawable;
import android.graphics.drawable.GradientDrawable;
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

    static Drawable icon(MainActivity activity, String name, int tint, int size) {
        int id = activity.getResources().getIdentifier(name, "drawable", activity.getPackageName());
        Drawable icon = activity.getDrawable(id).mutate();
        icon.setTint(tint);
        int px = Math.round(size * activity.getResources().getDisplayMetrics().density);
        icon.setBounds(0, 0, px, px);
        return icon;
    }

    static void primary(MainActivity activity, Button button) {
        AppAppearance c = activity.appearance;
        button.setTextColor(c.paper);
        button.setBackground(surface(c.ink, Color.TRANSPARENT, dp(button, 8)));
        button.setPadding(dp(button, 18), dp(button, 14), dp(button, 18), dp(button, 14));
        button.setGravity(Gravity.CENTER);
        button.setCompoundDrawablesRelative(null, null, null, null);
        button.setTypeface(Typeface.DEFAULT, Typeface.BOLD);
        button.setMinHeight(dp(button, 56));
    }

    static void field(MainActivity activity, EditText field) {
        AppAppearance c = activity.appearance;
        field.setTextColor(c.ink);
        field.setHintTextColor(c.muted);
        field.setTextSize(16);
        field.setMinHeight(dp(field, 56));
        field.setPadding(dp(field, 16), dp(field, 14), dp(field, 16), dp(field, 14));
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

    static String actionIcon(int label) {
        switch (label) {
            case R.string.language: return "language_outline";
            case R.string.shared_clipboard: return "clipboard_toolbar";
            case R.string.choose_setup_data: return "tab_folders";
            case R.string.devices:
            case R.string.check_device_status: return "tab_devices";
            case R.string.appearance:
            case R.string.theme:
            case R.string.accent_color: return "appearance_outline";
            case R.string.updates:
            case R.string.app_version:
            case R.string.check_signed_update:
            case R.string.install_signed_update:
            case R.string.restore_previous_release:
            case R.string.open_releases:
            case R.string.check_app_updates:
            case R.string.check_bundled_engine: return "update_outline";
            case R.string.connectivity:
            case R.string.private_server:
            case R.string.repair_termux:
            case R.string.connect_phone:
            case R.string.enable_termux_reporting: return "link_outline";
            case R.string.stop_sync:
            case R.string.stop_reporting: return "stop_outline";
            case R.string.start_sync:
            case R.string.start_reporting: return "play_outline";
            case R.string.about:
            case R.string.diagnostics:
            case R.string.sync_diagnostics:
            case R.string.license_and_notices: return "info_outline";
            default: return "sync_mark";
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
                toggle.setTextSize(16);
                toggle.setMinHeight(dp(toggle, 64));
                toggle.setPadding(dp(toggle, 14), dp(toggle, 12), dp(toggle, 14), dp(toggle, 12));
                control = true;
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
