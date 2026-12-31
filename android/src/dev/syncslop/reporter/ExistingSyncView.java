package dev.syncslop.reporter;

import android.content.Context;
import android.os.SystemClock;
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
    private long linkChangedAt;

    ExistingSyncView(Context context) { this.context = context; }

    JSONObject project(String server, String token, SyncStatus status) {
        if (!this.server.equals(server) || !this.token.equals(token)) {
            this.server = server;
            this.token = token;
            previousFolders = null;
            linkChangedAt = 0;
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
        ServerReach reach = ready || status.hasSample ? null : reach(server, status);
        boolean checking = !ready && !status.hasSample && reach == null && status.problem != ServerReach.Problem.NONE;
        String title = checking ? context.getString(R.string.checking_your_sync)
                : reach != null ? reach.title : clean(AppText.status(context, status.title), 96);
        JSONArray shared = new JSONArray();
        for (int i = 0; previousFolders != null && i < previousFolders.length(); i++) {
            shared.put(previousFolders.optJSONObject(i).optString("name"));
        }
        JSONObject laptop = NativePeerControls.fields("id", "laptop", "name", context.getString(R.string.laptop),
                "state", context.getString(!status.hasSample ? R.string.not_confirmed
                        : status.laptopOnline ? R.string.online : R.string.offline), "tone", status.laptopOnline ? "ready" : "",
                "connection", context.getString(R.string.sync_via_server), "shared", shared);
        String last = relative(status.lastSuccessAt);
        String detail = checking ? "" : reach != null ? reach.detail : "up_to_date".equals(status.state) && !last.isEmpty()
                ? context.getString(R.string.last_sync_relative, last) : clean(AppText.status(context, status.detail), 160);
        return NativePeerControls.fields("title", title, "folders", previousFolders,
                "devices", new JSONArray().put(laptop), "laptop", status.laptopOnline, "phone_online", status.phoneOnline,
                "deliveries", ready ? status.deliveries : null, "detail", detail, "pending", status.pendingChecks, "tone", ready ? tone(status.state) : "",
                "ready", ready, "checking", checking, "failed", reach != null,
                "paused", status.problem == ServerReach.Problem.PAUSED, "tailscale", reach != null && reach.offerTailscale);
    }

    /** What to tell the person about a failed check, or null while a check is still expected to answer. */
    private ServerReach reach(String server, SyncStatus status) {
        ServerReach.Problem problem = status.problem;
        if (problem == ServerReach.Problem.NONE || problem == ServerReach.Problem.CHECKING) {
            linkChangedAt = 0;
            return null;
        }
        ServerReach.Link link = ServerReach.link(context);
        // The failure belongs to the network it happened on. After a change the service checks again.
        boolean moved = problem == ServerReach.Problem.UNREACHABLE && status.link != ServerReach.Link.UNKNOWN
                && link != ServerReach.Link.UNKNOWN && link != ServerReach.Link.OFFLINE && link != status.link;
        if (!moved) linkChangedAt = 0;
        else {
            long now = SystemClock.elapsedRealtime();
            if (linkChangedAt == 0) linkChangedAt = now;
            if (now - linkChangedAt < SyncStatus.CHECK_LIMIT_MS) return null;
        }
        return ServerReach.explain(context, problem, server, link);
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
