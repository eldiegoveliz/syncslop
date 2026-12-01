package dev.syncslop.reporter;

import android.content.res.ColorStateList;
import android.graphics.Color;
import android.graphics.Typeface;
import android.graphics.drawable.Drawable;
import android.graphics.drawable.GradientDrawable;
import android.graphics.drawable.RippleDrawable;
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
import java.util.Locale;

/** Shared native surfaces. Glass stays translucent without blurring labels or icons. */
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

    static GradientDrawable glass(MainActivity activity, int radius) {
        AppAppearance c = activity.appearance;
        GradientDrawable fill = new GradientDrawable(GradientDrawable.Orientation.TL_BR,
                new int[]{c.glassTop, c.glassBottom});
        fill.setCornerRadius(Math.round(radius * activity.getResources().getDisplayMetrics().density));
        fill.setStroke(1, c.glassEdge);
        return fill;
    }

    static RippleDrawable feedback(MainActivity activity, Drawable background, int radius) {
        return new RippleDrawable(ColorStateList.valueOf(0x20000000 | (activity.appearance.accent & 0xffffff)),
                background, surface(Color.WHITE, Color.TRANSPARENT,
                radius * activity.getResources().getDisplayMetrics().density));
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
        button.setTextColor(c.dark ? c.paper : Color.WHITE);
        button.setBackground(feedback(activity, surface(c.accent, Color.TRANSPARENT, dp(button, 19)), 19));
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
        GradientDrawable fill = surface(c.surface, Color.TRANSPARENT, dp(field, 16));
        fill.setStroke(dp(field, 1), stroke);
        field.setBackground(fill);
        LinearLayout.LayoutParams layout = new LinearLayout.LayoutParams(-1, -2);
        layout.topMargin = dp(field, 8);
        layout.bottomMargin = dp(field, 8);
        field.setLayoutParams(layout);
    }

    static String actionIcon(String label) {
        String s = label.toLowerCase(Locale.ROOT);
        if (s.contains("clipboard")) return "clipboard_toolbar";
        if (s.contains("folder")) return "tab_folders";
        if (s.contains("device") || s.contains("computer")) return "tab_devices";
        if (s.contains("appearance") || s.contains("theme") || s.contains("accent")) return "appearance_outline";
        if (s.contains("update") || s.contains("version") || s.contains("release")) return "update_outline";
        if (s.contains("connect") || s.contains("server") || s.contains("termux")) return "link_outline";
        if (s.contains("stop") || s.contains("pause")) return "stop_outline";
        if (s.contains("start") || s.contains("resume")) return "play_outline";
        if (s.contains("about") || s.contains("license") || s.contains("diagnostic")) return "info_outline";
        if (s.contains("phone")) return "phone_outline";
        return "sync_mark";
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
                if (text.getTextSize() < 14 * text.getResources().getDisplayMetrics().scaledDensity) text.setTextSize(14);
                group = null;
            }
            if (control) {
                if (group == null) {
                    group = PeerScreen.column(activity);
                    group.setPadding(dp(group, 4), dp(group, 4), dp(group, 4), dp(group, 4));
                    group.setBackground(surface(activity.appearance.surface, activity.appearance.glassEdge, dp(group, 22)));
                    LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(-1, -2);
                    lp.topMargin = dp(group, 8);
                    lp.bottomMargin = dp(group, 8);
                    page.addView(group, lp);
                }
                if (group.getChildCount() > 0) {
                    View divider = new View(activity);
                    divider.setBackgroundColor(activity.appearance.glassEdge);
                    LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(-1, 1);
                    lp.setMarginStart(dp(divider, 48));
                    lp.setMarginEnd(dp(divider, 14));
                    group.addView(divider, lp);
                }
                group.addView(child, new LinearLayout.LayoutParams(-1, -2));
            } else {
                group = null;
                page.addView(child);
            }
        }
    }
}
