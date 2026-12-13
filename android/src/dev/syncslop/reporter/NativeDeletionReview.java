package dev.syncslop.reporter;

import android.app.AlertDialog;
import android.content.SharedPreferences;
import android.view.View;
import android.widget.Button;
import android.widget.LinearLayout;
import android.widget.ProgressBar;
import android.widget.ScrollView;
import android.widget.TextView;
import java.io.IOException;
import java.util.List;
import org.json.JSONException;
import org.json.JSONObject;

/** Native, paged coordinator review. No coordinator token enters the embedded interface. */
final class NativeDeletionReview {
    private final MainActivity activity;
    private final SharedPreferences prefs;
    private AlertDialog dialog, confirmation;
    private LinearLayout content;
    private ScrollView scroll;
    private String server, token, selected = "", failure = "";
    private List<String> collections;
    private DeletionReview review;
    private int pageIndex, generation;
    private boolean busy, failed, approved, reconnect;
    private static final class PairingChanged extends IOException { }
    private interface Job<T> { T run() throws Exception; }
    private interface Done<T> { void accept(T result); }

    NativeDeletionReview(MainActivity activity, SharedPreferences prefs) {
        this.activity = activity; this.prefs = prefs;
    }
    void show() {
        close();
        server = prefs.getString("server", ""); token = prefs.getString("token", "");
        if (server.isEmpty() || token.isEmpty()) {
            new AlertDialog.Builder(activity).setMessage(R.string.deletion_pair_first)
                    .setPositiveButton(R.string.private_server, (d, w) -> activity.showPeerScreen("settings.connection"))
                    .setNegativeButton(R.string.cancel, null).show();
            return;
        }
        content = new LinearLayout(activity); content.setOrientation(LinearLayout.VERTICAL);
        int padding = NativeUi.dp(content, 20); content.setPadding(padding, 0, padding, padding);
        scroll = new ScrollView(activity); scroll.addView(content);
        dialog = new AlertDialog.Builder(activity).setTitle(R.string.deletion_review).setView(scroll)
                .setNegativeButton(R.string.close, null).create();
        dialog.setOnDismissListener(d -> { if (d == dialog) close(); });
        dialog.show();
        list();
    }
    void close() {
        generation++; busy = false;
        if (confirmation != null) { confirmation.dismiss(); confirmation = null; }
        AlertDialog old = dialog; dialog = null;
        if (old != null) old.dismiss();
    }
    private JSONObject post(String route, JSONObject value) throws Exception {
        if (!server.equals(prefs.getString("server", "")) || !token.equals(prefs.getString("token", "")))
            throw new PairingChanged();
        return Net.post(server, route, value, token);
    }
    private void list() {
        selected = ""; review = null; collections = null; approved = false;
        request(() -> DeletionReview.collections(post("/api/device/deletions/list", new JSONObject())), result -> collections = result);
    }
    private void loadPlan(String name) {
        selected = name; review = null; approved = false; pageIndex = 0;
        request(() -> {
            DeletionReview fresh = new DeletionReview(this::post, name); fresh.next(); return fresh;
        }, result -> review = result);
    }
    private <T> void request(Job<T> job, Done<T> done) {
        if (busy) return;
        busy = true; failed = false; failure = ""; reconnect = false;
        int expected = ++generation;
        render();
        new Thread(() -> {
            T result = null; Exception problem = null;
            try { result = job.run(); } catch (Exception error) { problem = error; }
            final T value = result; final Exception error = problem;
            activity.runOnUiThread(() -> {
                if (generation != expected || dialog == null || activity.isFinishing() || activity.isDestroyed()) return;
                busy = false;
                if (error == null) done.accept(value);
                else { failed = true; failure = errorText(error); }
                render();
            });
        }, "syncslop-deletion-review").start();
    }
    private String errorText(Exception error) {
        int status = error instanceof Net.ResponseException ? ((Net.ResponseException) error).status : 0;
        reconnect = error instanceof PairingChanged || status == 401 || status == 403;
        if (reconnect) return activity.getString(R.string.deletion_reconnect);
        if (error instanceof DeletionReview.Changed || status == 409) return activity.getString(R.string.deletion_changed);
        if (status == 404 || status == 410) return activity.getString(R.string.deletion_unavailable);
        if (error instanceof JSONException) return activity.getString(R.string.deletion_invalid);
        if (status >= 400 && status < 500) return activity.getString(R.string.deletion_rejected)
                + "\n" + MainActivity.displayText(error.getMessage(), 300);
        return activity.getString(R.string.deletion_connection_error);
    }
    private void render() {
        if (dialog == null) return;
        content.removeAllViews();
        dialog.setTitle(selected.isEmpty() ? activity.getString(R.string.deletion_review) : selected);
        if (busy) {
            content.addView(new ProgressBar(activity));
            text(activity.getString(R.string.deletion_loading), false);
        }
        if (!failure.isEmpty()) {
            text(failure, true);
            if (!busy) {
                if (reconnect) action(R.string.private_server, () -> { close(); activity.showPeerScreen("settings.connection"); });
                else action(R.string.deletion_review_again, () -> { if (selected.isEmpty()) list(); else loadPlan(selected); });
            }
        }
        if (busy) return;
        if (selected.isEmpty()) {
            if (collections != null) {
                text(activity.getString(collections.isEmpty() ? R.string.deletion_none : R.string.deletion_choose), false);
                for (String collection : collections) action(collection, () -> loadPlan(collection));
            }
        } else if (review != null) {
            DeletionReview.Page page = review.pages().get(pageIndex);
            text(activity.getString(R.string.deletion_summary, page.total, page.collection,
                    page.id.substring(0, Math.min(8, page.id.length()))), true);
            if (approved || page.approved) text(activity.getString(R.string.deletion_approved), true);
            else text(activity.getString(R.string.deletion_review_help), false);
            if (!page.entries.isEmpty()) {
                text(activity.getString(R.string.deletion_range, page.offset + 1, page.offset + page.entries.size(), page.total), false);
                for (DeletionReview.Entry entry : page.entries) {
                    text(entry.path, true);
                    text(activity.getString(R.string.deletion_destination, entry.device, entry.kind), false);
                }
            }
            if (pageIndex > 0) action(R.string.deletion_previous, () -> { pageIndex--; render(); });
            if (!failed && page.next >= 0) action(R.string.deletion_next, () -> {
                if (pageIndex + 1 < review.pages().size()) { pageIndex++; render(); }
                else request(() -> { review.next(); return review; }, result -> pageIndex++);
            });
            if (!busy && !failed && !approved && review.canApprove() && page.next == -1)
                action(R.string.deletion_approve, this::confirm);
        }
        if (!busy) {
            if (!selected.isEmpty()) action(R.string.deletion_collections, this::list);
            action(R.string.deletion_refresh, () -> { if (selected.isEmpty()) list(); else loadPlan(selected); });
            action(R.string.open_dashboard, () -> { close(); activity.openDashboard(); });
        }
        scroll.post(() -> scroll.scrollTo(0, 0));
    }
    private void confirm() {
        if (busy || failed || approved || review == null || !review.canApprove() || confirmation != null) return;
        DeletionReview bound = review;
        DeletionReview.Page plan = bound.first();
        confirmation = new AlertDialog.Builder(activity).setTitle(R.string.deletion_confirm_title)
                .setMessage(activity.getString(R.string.deletion_confirm, plan.total, plan.collection))
                .setNegativeButton(R.string.cancel, null)
                .setPositiveButton(R.string.deletion_confirm_button, (d, w) -> {
                    if (review != bound || busy || !bound.canApprove()) return;
                    request(() -> { bound.approve(); return true; }, result -> approved = true);
                }).create();
        confirmation.setOnDismissListener(d -> confirmation = null);
        confirmation.show();
    }
    private void text(String copy, boolean bold) {
        TextView label = new TextView(activity); label.setText(copy);
        label.setTextSize(bold ? 16 : activity.appearance.smallSize());
        label.setTextColor(bold ? activity.appearance.ink : activity.appearance.muted);
        label.setPadding(0, NativeUi.dp(label, 10), 0, NativeUi.dp(label, 4));
        label.setTextIsSelectable(true);
        if (bold) label.setTypeface(null, android.graphics.Typeface.BOLD);
        content.addView(label);
    }
    private void action(int label, Runnable callback) { action(activity.getString(label), callback); }
    private void action(String label, Runnable callback) {
        Button button = new Button(activity); button.setText(label); button.setAllCaps(false);
        button.setMinHeight(NativeUi.dp(button, 48)); button.setTextColor(activity.appearance.ink);
        button.setEnabled(!busy); button.setOnClickListener(v -> callback.run()); content.addView(button);
    }
}
