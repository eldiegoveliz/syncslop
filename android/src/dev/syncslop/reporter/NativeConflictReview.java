package dev.syncslop.reporter;

import android.app.AlertDialog;
import android.content.SharedPreferences;
import android.text.format.Formatter;
import android.widget.Button;
import android.widget.LinearLayout;
import android.widget.ProgressBar;
import android.widget.ScrollView;
import android.widget.TextView;
import java.text.DateFormat;
import java.util.ArrayList;
import java.util.Date;
import java.util.List;
import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

/**
 * One folder's open conflicts on the private server: list, compare live versions, then an
 * explicit choice of the content to use. The server first saves the other version as a copy, so
 * every version is kept. Requests carry the server's opaque conflict id and the exact versions
 * compared; paths are only displayed, never used to address a change.
 */
final class NativeConflictReview {
    interface Poster { JSONObject post(String route, JSONObject value, int timeoutMillis) throws Exception; }

    static final int LIST_TIMEOUT = 30000, DEVICE_TIMEOUT = 200000;
    private final MainActivity activity;
    private final String collection, title;
    private final Poster poster;
    private AlertDialog dialog, confirmation;
    private LinearLayout content;
    private ScrollView scroll;
    private JSONObject listed, compared, selected;
    private String failure = "", outcome = "", outcomeNote = "";
    private boolean busy;
    private int generation;
    private interface Job { JSONObject run() throws Exception; }
    private interface Done { void accept(JSONObject result); }

    NativeConflictReview(MainActivity activity, SharedPreferences prefs, String collection, String title) {
        this(activity, collection, title, (route, value, timeout) -> {
            String server = prefs.getString("server", ""), token = prefs.getString("token", "");
            if (server.isEmpty() || token.isEmpty()) throw new Net.ResponseException(401, "Not paired");
            return Net.post(server, route, value, token, timeout);
        });
    }

    NativeConflictReview(MainActivity activity, String collection, String title, Poster poster) {
        this.activity = activity; this.collection = collection; this.title = title; this.poster = poster;
    }

    void show() {
        content = new LinearLayout(activity);
        content.setOrientation(LinearLayout.VERTICAL);
        int padding = NativeUi.dp(content, 20);
        content.setPadding(padding, 0, padding, padding);
        scroll = new ScrollView(activity);
        scroll.addView(content);
        dialog = new AlertDialog.Builder(activity).setTitle(title).setView(scroll)
                .setNegativeButton(R.string.close, null).create();
        dialog.setOnDismissListener(d -> { if (d == dialog) close(); });
        dialog.show();
        list();
    }

    void close() {
        generation++;
        busy = false;
        if (confirmation != null) { confirmation.dismiss(); confirmation = null; }
        AlertDialog old = dialog;
        dialog = null;
        if (old != null) old.dismiss();
    }

    AlertDialog dialog() { return dialog; }
    boolean busy() { return busy; }

    private JSONObject body(String... pairs) {
        JSONObject value = new JSONObject();
        try {
            value.put("collection", collection);
            for (int i = 0; i + 1 < pairs.length; i += 2) value.put(pairs[i], pairs[i + 1]);
        } catch (JSONException impossible) { throw new IllegalStateException(impossible); }
        return value;
    }

    private void list() {
        selected = null; compared = null;
        request(false, () -> poster.post("/api/device/conflicts/list", body(), LIST_TIMEOUT), result -> listed = result);
    }

    private void compare(JSONObject item) {
        selected = item; compared = null; outcome = ""; outcomeNote = "";
        request(false, () -> poster.post("/api/device/conflicts/compare", body("id", item.optString("id")), DEVICE_TIMEOUT),
                result -> compared = result);
    }

    private void resolve(String keep, String original) {
        JSONObject item = compared;
        if (item == null || busy) return;
        request(true, () -> {
            JSONObject value = body("id", item.getString("id"), "keep", keep);
            value.put("original", original == null ? JSONObject.NULL : original);
            JSONObject expected = new JSONObject();
            for (String device : new String[]{"laptop", "phone"}) {
                String sha = item.getJSONObject(device).optString("sha256", "");
                expected.put(device, sha.isEmpty() || "null".equals(sha) ? JSONObject.NULL : sha);
            }
            value.put("expected", expected);
            return poster.post("/api/device/conflicts/resolve", value, DEVICE_TIMEOUT);
        }, result -> {
            String resolved = result.optString("resolved");
            outcome = "restore".equals(resolved)
                    ? activity.getString(R.string.conflict_resolved_restore, device(result.optString("to")))
                    : "remove_lock".equals(resolved)
                    ? activity.getString(R.string.conflict_resolved_lock, device(result.optString("from")))
                    : activity.getString("laptop".equals(result.optString("original"))
                                    ? R.string.conflict_resolved_laptop : R.string.conflict_resolved_phone,
                            result.optJSONObject("copy") == null ? "" : result.optJSONObject("copy").optString("path"));
            // Without a scheduler wake the server applies it on its next retry; say so to prevent repeats.
            outcomeNote = activity.getString(result.optBoolean("scheduled", false)
                    ? R.string.conflict_queued : R.string.conflict_waiting);
            compared = null; selected = null; listed = null;
            activity.refreshStatusPage();
            list();
        });
    }

    private void request(boolean mutation, Job job, Done done) {
        if (busy) return;
        busy = true; failure = "";
        int expected = ++generation;
        render();
        new Thread(() -> {
            JSONObject result = null; Exception problem = null;
            try { result = job.run(); } catch (Exception error) { problem = error; }
            final JSONObject value = result; final Exception error = problem;
            activity.runOnUiThread(() -> {
                if (generation != expected || dialog == null || activity.isFinishing() || activity.isDestroyed()) return;
                busy = false;
                if (error == null) done.accept(value);
                else failure = errorText(error, mutation);
                render();
            });
        }, "syncslop-conflict-review").start();
    }

    private String errorText(Exception error, boolean mutation) {
        int status = error instanceof Net.ResponseException ? ((Net.ResponseException) error).status : 0;
        if (status == 401 || status == 403) return activity.getString(R.string.deletion_reconnect);
        if (status == 404 || status == 405) return activity.getString(R.string.conflict_server_update);
        if (status == 409 || status == 400) return activity.getString(R.string.conflict_refused) + "\n"
                + MainActivity.displayText(error.getMessage(), 300);
        if (error instanceof JSONException) return activity.getString(R.string.deletion_invalid);
        if (status >= 500) return activity.getString(R.string.conflict_refused) + "\n" + MainActivity.displayText(error.getMessage(), 300);
        // A timeout after sending a change does not prove the change failed.
        return activity.getString(mutation ? R.string.conflict_no_answer : R.string.conflict_unreachable);
    }

    private String device(String id) {
        return activity.getString("laptop".equals(id) ? R.string.laptop : R.string.phone);
    }

    static String reason(MainActivity activity, JSONObject item) {
        String reason = item.optString("reason");
        switch (reason) {
            case "both_changed": return activity.getString(R.string.conflict_reason_both_changed);
            case "created_on_both": return activity.getString(R.string.conflict_reason_created_on_both);
            case "deleted_on_laptop": return activity.getString(R.string.conflict_reason_deleted,
                    activity.getString(R.string.laptop), activity.getString(R.string.phone));
            case "deleted_on_phone": return activity.getString(R.string.conflict_reason_deleted,
                    activity.getString(R.string.phone), activity.getString(R.string.laptop));
            case "lock_file": return activity.getString(R.string.conflict_reason_lock, item.optString("lock_for"));
            case "git": return activity.getString(R.string.conflict_reason_git, item.optString("git_repository"));
            default: return activity.getString(R.string.conflict_reason_types);
        }
    }

    /** The exact manual step for conflicts that have no safe action on the phone. */
    static String manualStep(MainActivity activity, JSONObject item) {
        switch (item.optString("reason")) {
            case "lock_file":
                if ("remove_lock".equals(item.optString("action"))) {
                    String holder = item.optJSONObject("phone") != null && "file".equals(item.optJSONObject("phone").optString("kind"))
                            ? "phone" : "laptop";
                    return activity.getString(R.string.conflict_lock_orphan_step,
                            activity.getString("laptop".equals(holder) ? R.string.laptop : R.string.phone), item.optString("lock_for"));
                }
                return activity.getString(R.string.conflict_lock_step, item.optString("lock_for"));
            case "git": return activity.getString(R.string.conflict_git_step, item.optString("git_repository"));
            case "types_differ": return activity.getString(R.string.conflict_types_step);
            default: return "";
        }
    }

    private void render() {
        if (dialog == null) return;
        content.removeAllViews();
        if (busy) {
            content.addView(new ProgressBar(activity));
            text(activity.getString(R.string.conflict_loading), false);
            return;
        }
        if (!outcome.isEmpty()) text(outcome, true);
        if (!outcomeNote.isEmpty()) text(outcomeNote, false);
        if (!failure.isEmpty()) {
            text(failure, true);
            action(activity.getString(R.string.deletion_refresh), selected == null ? this::list : () -> compare(selected));
        }
        if (selected != null) renderItem();
        else if (listed != null) renderList();
        if (selected != null) action(activity.getString(R.string.conflict_back), () -> { selected = null; compared = null; failure = ""; render(); });
        scroll.post(() -> scroll.scrollTo(0, 0));
    }

    private void renderList() {
        JSONArray items = listed.optJSONArray("items");
        if (items == null || items.length() == 0) { text(activity.getString(R.string.conflict_none), false); return; }
        if (listed.optBoolean("more")) text(activity.getString(R.string.conflict_more, items.length(), listed.optInt("total")), false);
        for (int i = 0; i < items.length(); i++) {
            JSONObject item = items.optJSONObject(i);
            if (item == null) continue;
            text(item.optString("path"), true);
            text(reason(activity, item), false);
            String manual = manualStep(activity, item);
            if (!manual.isEmpty()) text(manual, false);
            if (item.optBoolean("resolvable")) action(activity.getString(R.string.compare_versions), () -> compare(item));
        }
    }

    private void renderItem() {
        text(selected.optString("path"), true);
        text(reason(activity, selected), false);
        if (compared == null) return;
        boolean choice = compared.optBoolean("current") && compared.optBoolean("resolvable")
                && "both".equals(compared.optString("action"));
        if (choice) text(activity.getString(R.string.conflict_choose), false);
        long laptopTime = compared.optJSONObject("laptop").optLong("modified_at"), phoneTime = compared.optJSONObject("phone").optLong("modified_at");
        long newest = laptopTime == phoneTime ? 0 : Math.max(laptopTime, phoneTime);
        for (String id : new String[]{"phone", "laptop"}) {
            JSONObject version = compared.optJSONObject(id);
            text(device(id), true);
            text(versionText(version, newest), false);
            String recorded = selected.optJSONObject(id) == null ? "" : selected.optJSONObject(id).optString("sha256");
            if (!recorded.equals(version.optString("sha256")) && !(recorded.equals("null") && version.isNull("sha256")))
                text(activity.getString(R.string.version_changed_since), false);
            if (choice) action(activity.getString(useVersion(id)), () -> confirmUse(id));
        }
        if (!compared.optBoolean("current")) { text(activity.getString(R.string.conflict_changed), true); return; }
        if (!compared.optBoolean("resolvable")) { text(manualStep(activity, compared), false); return; }
        if ("restore".equals(compared.optString("action"))) {
            action(activity.getString(R.string.restore_file), this::confirmRestore);
        } else if ("remove_lock".equals(compared.optString("action"))) {
            text(manualStep(activity, compared), false);
            action(activity.getString(R.string.remove_lock), this::confirmRemoveLock);
        }
    }

    private String versionText(JSONObject version, long newest) {
        if (version == null || version.isNull("kind")) return activity.getString(R.string.version_missing);
        if ("directory".equals(version.optString("kind"))) return activity.getString(R.string.version_folder);
        String when = DateFormat.getDateTimeInstance(DateFormat.MEDIUM, DateFormat.SHORT, AppLanguage.locale(activity))
                .format(new Date(version.optLong("modified_at") * 1000));
        String text = activity.getString(R.string.version_detail, Formatter.formatShortFileSize(activity, version.optLong("size")), when);
        return newest > 0 && version.optLong("modified_at") == newest ? text + " · " + activity.getString(R.string.version_newer) : text;
    }

    private static int useVersion(String device) {
        return "laptop".equals(device) ? R.string.use_laptop_version : R.string.use_phone_version;
    }

    /** `chosen` keeps the path on both devices; the server saves the other version first. */
    private void confirmUse(String chosen) {
        String other = "phone".equals(chosen) ? "laptop" : "phone";
        String copy = compared.optJSONObject("copy_names") == null ? "" : compared.optJSONObject("copy_names").optString(other);
        confirm(activity.getString(useVersion(chosen)),
                activity.getString("laptop".equals(chosen) ? R.string.use_laptop_confirm : R.string.use_phone_confirm,
                        versionText(compared.optJSONObject(chosen), 0), compared.optString("path"),
                        versionText(compared.optJSONObject(other), 0), copy),
                R.string.use_version_button, () -> resolve("both", chosen));
    }

    private void confirmRestore() {
        String missing = compared.optString("reason").replace("deleted_on_", "");
        String holder = "laptop".equals(missing) ? "phone" : "laptop";
        confirm(null, activity.getString(R.string.restore_confirm, device(holder), device(missing)), R.string.conflict_confirm_button,
                () -> resolve("restore", null));
    }

    private void confirmRemoveLock() {
        String holder = "file".equals(compared.optJSONObject("phone").optString("kind")) ? "phone" : "laptop";
        confirm(null, activity.getString(R.string.remove_lock_confirm, device(holder), compared.optString("lock_for")),
                R.string.remove_lock_button, () -> resolve("remove_lock", null));
    }

    private void confirm(String title, String message, int button, Runnable accept) {
        if (busy || confirmation != null) return;
        JSONObject bound = compared;
        confirmation = new AlertDialog.Builder(activity).setTitle(title).setMessage(message)
                .setNegativeButton(R.string.cancel, null)
                .setPositiveButton(button, (d, w) -> { if (compared == bound) accept.run(); })
                .create();
        confirmation.setOnDismissListener(d -> confirmation = null);
        confirmation.show();
    }

    private void text(String copy, boolean bold) {
        TextView label = new TextView(activity);
        label.setText(copy);
        label.setTextSize(bold ? 17 : activity.appearance.smallSize());
        label.setTextColor(bold ? activity.appearance.ink : activity.appearance.muted);
        label.setPadding(0, NativeUi.dp(label, 12), 0, NativeUi.dp(label, 4));
        label.setTextIsSelectable(true);
        if (bold) label.setTypeface(null, android.graphics.Typeface.BOLD);
        content.addView(label);
    }

    private void action(String label, Runnable callback) {
        Button button = new Button(activity);
        button.setText(label);
        button.setAllCaps(false);
        button.setMinHeight(NativeUi.dp(button, 48));
        button.setTextColor(activity.appearance.ink);
        button.setEnabled(!busy);
        button.setOnClickListener(v -> callback.run());
        content.addView(button);
    }

    /** Visible text, for tests. */
    List<String> visibleText() {
        List<String> out = new ArrayList<>();
        for (int i = 0; content != null && i < content.getChildCount(); i++) {
            if (content.getChildAt(i) instanceof TextView) out.add(((TextView) content.getChildAt(i)).getText().toString());
        }
        return out;
    }
}
