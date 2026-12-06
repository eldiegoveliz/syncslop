package dev.syncslop.reporter;

import android.app.Activity;
import android.content.SharedPreferences;
import android.content.res.Configuration;
import android.util.TypedValue;

final class AppAppearance {
    static final String THEME_KEY = "ui_theme";
    static final String COLOR_KEY = "ui_color";

    enum Theme {
        SYSTEM("system", R.string.system), LIGHT("light", R.string.light_theme), DARK("dark", R.string.dark_theme);

        final String id;
        final int label;
        Theme(String id, int label) { this.id = id; this.label = label; }

        static Theme read(SharedPreferences prefs) {
            String saved = prefs.getString(THEME_KEY, SYSTEM.id);
            for (Theme theme : values()) if (theme.id.equals(saved)) return theme;
            return SYSTEM;
        }
    }

    enum Accent {
        ICON("icon", R.string.blue_accent, ""), PLUM("plum", R.string.plum_accent, "SyncslopPlum"),
        COPPER("copper", R.string.copper_accent, "SyncslopCopper");

        final String id, overlay;
        final int label;
        Accent(String id, int label, String overlay) {
            this.id = id;
            this.label = label;
            this.overlay = overlay;
        }

        static Accent read(SharedPreferences prefs) {
            String saved = prefs.getString(COLOR_KEY, ICON.id);
            for (Accent accent : values()) if (accent.id.equals(saved)) return accent;
            return ICON;
        }
    }

    static final String CONTRAST_KEY = "text_contrast";
    static final String LARGE_TEXT_KEY = "larger_small_text";
    final boolean dark, highContrast, largeText;
    final int paper, ink, muted, accent, attention, glassEdge, surface;
    final Theme theme;
    final Accent color;

    AppAppearance(Activity activity, SharedPreferences prefs) {
        highContrast = prefs.getBoolean(CONTRAST_KEY, false);
        largeText = prefs.getBoolean(LARGE_TEXT_KEY, false);
        theme = Theme.read(prefs);
        color = Accent.read(prefs);
        int system = activity.getResources().getConfiguration().uiMode & Configuration.UI_MODE_NIGHT_MASK;
        dark = theme == Theme.DARK || (theme == Theme.SYSTEM && system == Configuration.UI_MODE_NIGHT_YES);
        activity.setTheme(style(activity, dark ? "SyncslopThemeDark" : "SyncslopThemeLight"));
        if (!color.overlay.isEmpty()) {
            activity.getTheme().applyStyle(style(activity, color.overlay + (dark ? "Dark" : "")), true);
        }
        TypedValue primary = new TypedValue();
        activity.getTheme().resolveAttribute(android.R.attr.colorAccent, primary, true);
        accent = primary.resourceId == 0 ? primary.data : activity.getColor(primary.resourceId);
        int surfaceResource = activity.getResources().getIdentifier(dark ? "paper_dark" : "paper_light",
                "color", activity.getPackageName());
        paper = activity.getColor(surfaceResource);
        ink = dark ? 0xffedf0f3 : 0xff18202a;
        muted = highContrast ? ink : dark ? 0xffabb4bd : 0xff52606d;
        attention = ink;
        surface = paper;
        glassEdge = muted;
    }

    private static int style(Activity activity, String name) {
        return activity.getResources().getIdentifier(name, "style", activity.getPackageName());
    }

    int status(String tone) {
        return "active".equals(tone) ? accent : ink;
    }

    int smallSize() { return largeText ? 16 : 14; }

    String browserFragment() {
        return "&appearance=" + theme.id + "&accent=" + color.id + "&contrast=" + highContrast + "&largeText=" + largeText;
    }
}
