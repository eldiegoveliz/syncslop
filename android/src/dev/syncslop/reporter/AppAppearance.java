package dev.syncslop.reporter;

import android.app.Activity;
import android.content.SharedPreferences;
import android.content.res.Configuration;
import android.util.TypedValue;

final class AppAppearance {
    static final String THEME_KEY = "ui_theme";
    static final String COLOR_KEY = "ui_color";

    enum Theme {
        SYSTEM("system", "System"), LIGHT("light", "Light"), DARK("dark", "Dark");

        final String id, label;
        Theme(String id, String label) { this.id = id; this.label = label; }

        static Theme read(SharedPreferences prefs) {
            String saved = prefs.getString(THEME_KEY, SYSTEM.id);
            for (Theme theme : values()) if (theme.id.equals(saved)) return theme;
            return SYSTEM;
        }
    }

    enum Accent {
        ICON("icon", "App icon blue", ""), PLUM("plum", "Plum", "SyncslopPlum"),
        COPPER("copper", "Copper", "SyncslopCopper");

        final String id, label, overlay;
        Accent(String id, String label, String overlay) {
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

    final boolean dark;
    final int paper, ink, muted, accent, attention, glassTop, glassBottom, glassEdge;
    final Theme theme;
    final Accent color;

    AppAppearance(Activity activity, SharedPreferences prefs) {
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
        int surface = activity.getResources().getIdentifier(dark ? "paper_dark" : "paper_light",
                "color", activity.getPackageName());
        paper = activity.getColor(surface);
        ink = dark ? 0xffedf1fc : 0xff1b2536;
        muted = dark ? 0xffb4bed2 : 0xff536176;
        attention = dark ? 0xffffc18c : 0xff8c431d;
        glassTop = dark ? 0xff30374c : 0xfff3f7ff;
        glassBottom = dark ? 0xff21283b : 0xffe5ecfa;
        glassEdge = dark ? 0xff46516c : 0xffc9d7ee;
    }

    private static int style(Activity activity, String name) {
        return activity.getResources().getIdentifier(name, "style", activity.getPackageName());
    }

    int status(String tone) {
        switch (tone) {
            case "ready": return dark ? 0xff8ddbb1 : 0xff176342;
            case "active": return dark ? 0xff9cc7ff : 0xff225f9c;
            case "attention": return attention;
            case "error": return dark ? 0xffffb3b2 : 0xffa2282c;
            default: return ink;
        }
    }

    String browserFragment() {
        return "&appearance=" + theme.id + "&accent=" + color.id;
    }
}
