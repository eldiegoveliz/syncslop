package dev.syncslop.reporter;

import android.content.Context;
import android.content.res.Configuration;
import android.content.res.TypedArray;
import java.util.HashMap;
import java.util.Locale;
import java.util.Map;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/** Localizes display messages already saved or received as English text. */
final class AppText {
    private static final Pattern PENDING = Pattern.compile("([0-9]{1,18}) sync changes and ([0-9]{1,18}) backups pending\\.");
    private static final Pattern CONFIRMED = Pattern.compile("([0-9]{1,18}) backed-up versions confirmed by every selected vault\\.");
    private static final Pattern ENGINE_VERSIONS = Pattern.compile("Installed engine (\\d+); bundled engine (\\d+)\\. (.*)");
    private static final Pattern ENGINE_UPDATE = Pattern.compile("Engine update: (\\w+)\\. (.*)");
    private static final String TERMUX_RETRY = ". Return to Syncslop and try Allow and set up again. Use Settings → Advanced device controls → Repair Termux access if permission is blocked.";
    private static final Pattern APP_VERSION = Pattern.compile("App (.+) is up to date");
    private static final Pattern INSTALL_STATUS = Pattern.compile("Android did not install the update \\(status ([-0-9]+)\\)\\.");
    private static final Pattern SETUP_FAILURE = Pattern.compile("Sync setup could not finish \\(([^)]+)\\)\\. Return to Syncslop and try Allow and set up again\\.");
    private static Map<String, Integer> legacy;

    static String scanPhase(Context context, String phase) {
        switch (phase) {
            case "scanning": return context.getString(R.string.scan_checking_files);
            case "retrying": return context.getString(R.string.scan_retrying_folder);
            case "idle": return context.getString(R.string.scan_complete);
            case "blocked": return context.getString(R.string.needs_attention);
            case "paused": return context.getString(R.string.paused);
            default: return context.getString(R.string.scan_waiting);
        }
    }

    /** Local advice accompanies the exact engine/OS error, which stays selectable. */
    static String scanHint(Context context, String error) {
        String message = error.toLowerCase(Locale.ROOT);
        int hint = R.string.scan_check_path_retry;
        if (message.contains("case-colliding") || message.contains("not portable") || message.contains("unsafe component"))
            hint = R.string.scan_rename_path;
        else if (message.contains("permission") || message.contains("access denied") || message.contains("operation not permitted"))
            hint = R.string.scan_allow_access;
        else if (message.contains("changed") && !message.contains("identity"))
            hint = R.string.scan_wait_for_file;
        else if (message.contains("space") || message.contains("budget") || message.contains("size limit"))
            hint = R.string.scan_free_space;
        else if (message.contains("root") || message.contains("storage") || message.contains("unavailable") || message.contains("no such file"))
            hint = R.string.scan_reconnect_path;
        return context.getString(hint);
    }

    static String status(Context context, String message) {
        if (message == null || message.isEmpty() || !"es".equals(AppLanguage.locale(context).getLanguage())) return message;
        if (message.contains(" · ")) {
            String[] parts = message.split(" · ", -1);
            for (int i = 0; i < parts.length; i++) parts[i] = translate(context, parts[i]);
            return String.join(" · ", parts);
        }
        return translate(context, message);
    }

    private static String translate(Context context, String message) {
        Map<String, Integer> translations = legacy(context);
        Integer exact = translations.get(message);
        if (exact != null) return context.getString(exact);
        Matcher match = PENDING.matcher(message);
        if (match.matches()) return context.getString(R.string.sync_work_waiting, Long.parseLong(match.group(1)), Long.parseLong(match.group(2)));
        match = CONFIRMED.matcher(message);
        if (match.matches()) return context.getString(R.string.vault_versions_confirmed, Long.parseLong(match.group(1)));
        match = ENGINE_VERSIONS.matcher(message);
        if (match.matches()) return context.getString(R.string.installed_bundled_version, match.group(1), match.group(2))
                + " " + status(context, match.group(3));
        match = ENGINE_UPDATE.matcher(message);
        if (match.matches()) {
            Integer phase = translations.get(match.group(2));
            if (phase != null) return context.getString(phase);
            return context.getString(R.string.engine_update_state, match.group(1)) + " " + match.group(2);
        }
        if (message.endsWith(TERMUX_RETRY)) {
            return context.getString(R.string.termux_failed_retry, message.substring(0, message.length() - TERMUX_RETRY.length()));
        }
        match = APP_VERSION.matcher(message);
        if (match.matches()) return context.getString(R.string.app_up_to_date, match.group(1));
        match = INSTALL_STATUS.matcher(message);
        if (match.matches()) return context.getString(R.string.android_update_failed, match.group(1));
        match = SETUP_FAILURE.matcher(message);
        if (match.matches()) return context.getString(R.string.setup_error_retry, match.group(1));
        String formatted = format(context, message, "Reporting. Last sent ", R.string.reporting_last_sent);
        if (formatted != null) return formatted;
        formatted = format(context, message, "Waiting to report: ", R.string.waiting_to_report);
        if (formatted != null) return formatted;
        formatted = format(context, message, "Management waiting: ", R.string.management_waiting);
        if (formatted != null) return formatted;
        formatted = format(context, message, "App update deferred: ", R.string.app_update_deferred);
        if (formatted != null) return formatted;
        formatted = format(context, message, "Downloading signed app ", R.string.downloading_signed_app);
        if (formatted != null) return formatted;
        formatted = format(context, message, "Server returned ", R.string.server_http_status);
        if (formatted != null) return formatted;
        formatted = format(context, message, "Dashboard returned ", R.string.dashboard_http_status);
        if (formatted != null) return formatted;
        formatted = format(context, message, "Termux processes connected; ", R.string.termux_processes_connected);
        if (formatted != null) return formatted;
        if (message.startsWith("Sync ") && message.endsWith(" requested"))
            return context.getString(R.string.sync_action_requested, message.substring(5, message.length() - 10));
        if (message.endsWith(" queued change checks")) return count(context, message, R.string.bridge_queued_checks);
        if (message.endsWith(" paths awaiting retry")) return count(context, message, R.string.bridge_paths_retrying);
        if (message.endsWith(" large files excluded")) return count(context, message, R.string.bridge_large_files_excluded);
        int detail = message.indexOf(" (");
        if (detail > 0) {
            Integer summary = translations.get(message.substring(0, detail));
            if (summary != null) return context.getString(summary) + message.substring(detail);
        }
        return message;
    }

    private static String format(Context context, String message, String prefix, int resource) {
        if (!message.startsWith(prefix)) return null;
        String detail = message.substring(prefix.length());
        Integer id = legacy(context).get(detail);
        return context.getString(resource, id == null ? detail : context.getString(id));
    }

    private static String count(Context context, String message, int resource) {
        return context.getString(resource, message.substring(0, message.indexOf(' ')));
    }

    private static synchronized Map<String, Integer> legacy(Context context) {
        if (legacy == null) {
            Configuration override = new Configuration();
            override.setLocale(Locale.ENGLISH);
            Context english = context.createConfigurationContext(override);
            TypedArray entries = english.getResources().obtainTypedArray(R.array.legacy_statuses);
            Map<String, Integer> translations = new HashMap<>();
            try {
                for (int i = 0; i < entries.length(); i++) {
                    int id = entries.getResourceId(i, 0);
                    translations.put(english.getString(id), id);
                }
            } finally {
                entries.recycle();
            }
            legacy = translations;
        }
        return legacy;
    }
}
