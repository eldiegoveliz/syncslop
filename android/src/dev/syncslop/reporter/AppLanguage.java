package dev.syncslop.reporter;

import android.app.Activity;
import android.app.LocaleManager;
import android.content.Context;
import android.content.SharedPreferences;
import android.content.res.Configuration;
import android.os.Build;
import android.os.LocaleList;
import java.util.Locale;

final class AppLanguage {
    private static final String KEY = "app_language";

    enum Choice {
        SYSTEM("", R.string.language_system),
        ENGLISH("en", R.string.language_english),
        SPANISH("es-419", R.string.language_spanish);

        final String tag;
        final int label;

        Choice(String tag, int label) {
            this.tag = tag;
            this.label = label;
        }
    }

    static Choice selected(Context context) {
        String tag;
        if (Build.VERSION.SDK_INT >= 33) {
            LocaleList locales = context.getSystemService(LocaleManager.class).getApplicationLocales();
            tag = locales.isEmpty() ? "" : locales.get(0).getLanguage();
        } else {
            tag = Locale.forLanguageTag(ReportService.prefs(context).getString(KEY, "")).getLanguage();
        }
        if ("es".equals(tag)) return Choice.SPANISH;
        if ("en".equals(tag)) return Choice.ENGLISH;
        return Choice.SYSTEM;
    }

    static Context localized(Context context) {
        if (Build.VERSION.SDK_INT >= 33) return context;
        Choice choice = selected(context);
        if (choice == Choice.SYSTEM) return context;
        Locale locale = Locale.forLanguageTag(choice.tag);
        if (locale.equals(context.getResources().getConfiguration().getLocales().get(0))) return context;
        Configuration override = new Configuration();
        override.setLocales(new LocaleList(locale));
        return context.createConfigurationContext(override);
    }

    static void migrate(Context context) {
        if (Build.VERSION.SDK_INT < 33) return;
        SharedPreferences prefs = ReportService.prefs(context);
        if (!prefs.contains(KEY)) return;
        LocaleManager manager = context.getSystemService(LocaleManager.class);
        if (manager.getApplicationLocales().isEmpty()) {
            manager.setApplicationLocales(LocaleList.forLanguageTags(prefs.getString(KEY, "")));
        }
        prefs.edit().remove(KEY).apply();
    }

    static void select(Activity activity, Choice choice) {
        if (choice == selected(activity)) return;
        if (Build.VERSION.SDK_INT >= 33) {
            activity.getSystemService(LocaleManager.class).setApplicationLocales(LocaleList.forLanguageTags(choice.tag));
        } else {
            ReportService.prefs(activity).edit().putString(KEY, choice.tag).apply();
            activity.recreate();
        }
    }

    static Locale locale(Context context) {
        return context.getResources().getConfiguration().getLocales().get(0);
    }
}
