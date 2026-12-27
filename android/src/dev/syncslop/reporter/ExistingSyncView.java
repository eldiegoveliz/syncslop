package dev.syncslop.reporter;

import android.content.Context;
import java.text.DateFormat;
import java.util.Date;
import java.util.Locale;
import java.util.concurrent.TimeUnit;
import org.json.JSONArray;
import org.json.JSONObject;

final class ExistingSyncView {
    private final Context context;
    private String server = "", token = "";
    private JSONArray previousFolders;

    ExistingSyncView(Context context) { this.context = context; }

    JSONObject project(String server, String token, SyncStatus status) {
        if (!this.server.equals(server) || !this.token.equals(token)) {
            this.server = server;
            this.token = token;
            previousFolders = null;
        }
        if (token.isEmpty()) return null;
        boolean ready = status.hasSample && !"unknown".equals(status.state);
        if (ready) {
            JSONArray folders = new JSONArray();
            for (SyncStatus.Collection folder : status.collections) {
                // Every issue the server listed for this folder, with full paths; nothing is cut at a fixed count.
                JSONArray issues = new JSONArray();
                int conflicts = 0, notSynced = 0, other = 0;
                for (SyncIssue issue : status.issues) {
                    if (!folder.name.equals(issue.collection)) continue;
                    issues.put(issue.describe(context));
                    if (issue.notSynced()) notSynced++;
                    else if (issue.conflict()) conflicts++;
                    else other++;
                }
                // A blocked batch can count paths that are not separate issues, and the server's "more"
                // flag covers every folder, so overflow is stated without inventing a number.
                boolean more = status.moreIssues || folder.retryingPaths > conflicts + other;
                folders.put(NativePeerControls.fields("id", folder.name, "name", folderName(folder.name),
                        "state", AppText.status(context, SyncStatus.label(folder.state)), "tone", tone(folder.state),
                        "last_sync", relative(folder.lastSuccessAt), "synced_at", timestamp(folder.lastSuccessAt),
                        "pending", folder.pendingChecks, "retries", folder.retryingPaths,
                        "issue", clean(folder.lastError, 160), "issues", issues,
                        "conflicts", conflicts, "not_synced", notSynced, "other_issues", other,
                        "issues_more", more, "review_required", folder.reviewRequired));
            }
            previousFolders = folders;
        }
        String title = ready ? clean(AppText.status(context, status.title), 96)
                : (context.getString(previousFolders == null ? R.string.checking_your_sync : R.string.sync_status_unavailable));
        JSONArray shared = new JSONArray();
        for (int i = 0; previousFolders != null && i < previousFolders.length(); i++) {
            shared.put(previousFolders.optJSONObject(i).optString("name"));
        }
        JSONObject laptop = NativePeerControls.fields("id", "laptop", "name", context.getString(R.string.laptop),
                "state", context.getString(status.laptopOnline ? R.string.online : R.string.offline), "tone", status.laptopOnline ? "ready" : "",
                "connection", context.getString(R.string.sync_via_server), "shared", shared);
        String last = relative(status.lastSuccessAt);
        String detail = !ready ? "" : "up_to_date".equals(status.state) && !last.isEmpty()
                ? context.getString(R.string.last_sync_relative, last) : clean(AppText.status(context, status.detail), 160);
        return NativePeerControls.fields("title", title, "folders", previousFolders,
                "devices", new JSONArray().put(laptop), "laptop", status.laptopOnline, "phone_online", status.phoneOnline,
                "deliveries", ready ? status.deliveries : null, "detail", detail, "pending", status.pendingChecks, "tone", ready ? tone(status.state) : "",
                "ready", ready);
    }

    private static String tone(String state) {
        switch (state) {
            case "up_to_date": return "ready";
            case "syncing": return "active";
            case "retrying": case "attention": return "attention";
            default: return "";
        }
    }

    private static String clean(String value, int limit) {
        if (value == null) return "";
        String text = value.replaceAll("\\p{Cntrl}", " ").trim();
        return text.length() > limit ? text.substring(0, limit - 1) + "…" : text;
    }

    private String timestamp(Long seconds) {
        return seconds == null || seconds <= 0 ? "" : DateFormat.getDateTimeInstance(
                DateFormat.MEDIUM, DateFormat.SHORT, AppLanguage.locale(context)).format(new Date(seconds * 1000));
    }

    private String relative(Long seconds) {
        if (seconds == null || seconds <= 0) return "";
        long minutes = TimeUnit.MILLISECONDS.toMinutes(Math.max(0, System.currentTimeMillis() - seconds * 1000));
        if (minutes == 0) return context.getString(R.string.just_now);
        if (minutes < 60) return context.getResources().getQuantityString(R.plurals.minutes_ago, (int) minutes, minutes);
        return timestamp(seconds);
    }

    private String folderName(String name) {
        String display = name.replaceAll("\\p{Cntrl}", " ").trim();
        if (display.isEmpty()) return context.getString(R.string.folder);
        return display.substring(0, 1).toUpperCase(Locale.ROOT) + display.substring(1);
    }
}
