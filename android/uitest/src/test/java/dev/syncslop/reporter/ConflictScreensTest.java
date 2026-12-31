package dev.syncslop.reporter;

import android.app.AlertDialog;
import android.content.SharedPreferences;
import android.os.Looper;
import android.view.View;
import android.view.ViewGroup;
import android.widget.Button;
import android.widget.TextView;
import java.io.IOException;
import java.util.ArrayList;
import java.util.List;
import org.json.JSONArray;
import org.json.JSONObject;
import org.junit.Before;
import org.junit.Test;
import org.junit.runner.RunWith;
import org.robolectric.Robolectric;
import org.robolectric.RobolectricTestRunner;
import org.robolectric.RuntimeEnvironment;
import org.robolectric.annotation.Config;
import org.robolectric.annotation.GraphicsMode;
import org.robolectric.annotation.LooperMode;
import org.robolectric.shadows.ShadowAlertDialog;
import static org.junit.Assert.*;
import static org.robolectric.Shadows.shadowOf;

/**
 * The reported private-server case with neutral names: Documents blocked on seven conflicts
 * (one document, its editor lock file, five Git internals) plus four exclusions, three of them in
 * Documents. Simulated server data, not real user files.
 */
@RunWith(RobolectricTestRunner.class)
@Config(sdk = 34, qualifiers = "w393dp-h852dp-xxhdpi")
@LooperMode(LooperMode.Mode.PAUSED)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
public class ConflictScreensTest {
    static final String[] CONFLICTS = {
            "reports/Example Co/model.ods",
            "reports/Example Co/.~lock.model.ods#",
            "project/.git/refs/remotes/origin/main",
            "project/.git/refs/heads/main",
            "project/.git/logs/refs/heads/main",
            "project/.git/logs/refs/remotes/origin/main",
            "project/.git/checkpoints/0000aaaa-1111bbbb/meta.json",
    };
    static final String[] EXCLUDED = {"archive.zip", "school/course/bundle-0001.zip", "school/course/notes/Week 6"};
    private SharedPreferences prefs;

    @Before public void reset() {
        prefs = ReportService.prefs(RuntimeEnvironment.getApplication());
        prefs.edit().clear().commit();
        DockRenderTest.OUT.mkdirs();
    }

    static SyncStatus status() throws Exception {
        long now = System.currentTimeMillis() / 1000;
        JSONArray items = new JSONArray();
        int attempts = 36;
        for (String path : CONFLICTS)
            items.put(NativePeerControls.fields("collection", "documents", "path", path, "kind", "conflict",
                    "action", "conflict", "attempts", attempts++));
        items.put(NativePeerControls.fields("collection", "documents", "path", EXCLUDED[0], "kind", "oversized",
                "policy_excluded", true, "bytes", 677192092L, "source", "phone", "destination", "laptop"));
        for (int i = 1; i < EXCLUDED.length; i++)
            items.put(NativePeerControls.fields("collection", "documents", "path", EXCLUDED[i], "kind", "oversized",
                    "policy_excluded", true));
        items.put(NativePeerControls.fields("collection", "downloads", "path", "video.mkv", "kind", "oversized",
                "policy_excluded", true));
        JSONArray folders = new JSONArray();
        for (String name : new String[]{"documents", "downloads", "pictures"}) {
            boolean blocked = "documents".equals(name);
            folders.put(NativePeerControls.fields("name", name, "state", blocked ? "attention" : "up_to_date",
                    "pending_checks", blocked ? 7 : 0, "retrying_paths", blocked ? 7 : 0, "last_success_at", now - 3300,
                    "last_error", blocked ? "Some changes need review" : JSONObject.NULL));
        }
        JSONObject online = NativePeerControls.fields("online", true);
        return SyncStatus.parse(NativePeerControls.fields("version", 1, "sampled_at", now,
                "title", "Some changes need attention", "state", "attention",
                "detail", "Some changes need review · 7 paths awaiting retry · 4 large files excluded",
                "pending_checks", 7, "retrying_paths", 7, "last_success_at", now - 3300,
                "collections", folders, "devices", NativePeerControls.fields("phone", online, "laptop", online),
                "issues", NativePeerControls.fields("items", items, "more", false)));
    }

    private MainActivity privateServer() throws Exception {
        SyncStatus.Feed feed = org.robolectric.util.ReflectionHelpers.getStaticField(ReportService.class, "syncFeed");
        feed.accept("https://server.example", "token-fixture", status(), android.os.SystemClock.elapsedRealtime());
        prefs.edit().putString("server", "https://server.example").putString("token", "token-fixture")
                .putBoolean("enabled", true).putString(AppAppearance.THEME_KEY, "light").commit();
        MainActivity activity = Robolectric.buildActivity(MainActivity.class).setup().visible().get();
        idle();
        return activity;
    }

    private static void idle() { shadowOf(Looper.getMainLooper()).idle(); }

    static void views(View view, List<View> out) {
        if (view.getVisibility() != View.VISIBLE) return;
        out.add(view);
        if (view instanceof ViewGroup)
            for (int i = 0; i < ((ViewGroup) view).getChildCount(); i++) views(((ViewGroup) view).getChildAt(i), out);
    }

    static List<String> texts(View root) {
        List<View> all = new ArrayList<>();
        views(root, all);
        List<String> out = new ArrayList<>();
        for (View view : all) if (view instanceof TextView) out.add(((TextView) view).getText().toString());
        return out;
    }

    static View withText(View root, String text) {
        List<View> all = new ArrayList<>();
        views(root, all);
        for (View view : all) if (view instanceof TextView && text.equals(((TextView) view).getText().toString())) return view;
        return null;
    }

    private static boolean anyContains(List<String> texts, String part) {
        for (String text : texts) if (text.contains(part)) return true;
        return false;
    }

    static android.content.Context english(android.content.Context context) {
        android.content.res.Configuration config = new android.content.res.Configuration(context.getResources().getConfiguration());
        config.setLocale(java.util.Locale.ENGLISH);
        return context.createConfigurationContext(config);
    }

    private MainActivity documents() throws Exception {
        MainActivity activity = privateServer();
        activity.openDetail(true, "documents", "Documents", true);
        idle();
        return activity;
    }

    @Test public void documentsListsEveryConflictAndKeepsExclusionsApart() throws Exception {
        MainActivity activity = documents();
        View root = activity.findViewById(android.R.id.content);
        List<String> text = texts(root);
        for (String path : CONFLICTS) assertTrue(path, text.contains(path));
        for (String path : EXCLUDED) assertTrue(path, text.contains(path));
        assertFalse("other folders' exclusions stay there", text.contains("video.mkv"));
        assertTrue(text.contains(activity.getResources().getQuantityString(R.plurals.conflict_summary, 7, 7)));
        String upperNotSynced = activity.getString(R.string.not_synced).toUpperCase(AppLanguage.locale(activity));
        int notSynced = text.indexOf(upperNotSynced);
        assertTrue("exclusions in their own group", notSynced > 0);
        for (String path : CONFLICTS) assertTrue(path + " above exclusions", text.indexOf(path) < notSynced);
        for (String path : EXCLUDED) assertTrue(path + " under Not synced", text.indexOf(path) > notSynced);
        assertTrue(text.contains(activity.getString(R.string.issue_short_conflict) + " · " + activity.getString(R.string.issue_git, "project")));
        assertTrue(text.contains(activity.getString(R.string.conflict_reason_lock, "model.ods")));
        assertFalse("no scan advice for server conflicts", text.contains(activity.getString(R.string.scan_check_path_retry)));
        assertFalse("all seven listed, so no overflow claim", text.contains(activity.getString(R.string.issues_more_unknown)));
        assertNotNull(withText(root, activity.getString(R.string.compare_and_resolve)));
        assertNotNull("check now by the title", DockRenderTest.find(root, activity.getString(R.string.check_now)));
        DockRenderTest.render(activity, "conflicts-documents");
    }

    @Test public void tappingARowShowsCauseDevicesAttemptsAndASafeStep() throws Exception {
        MainActivity activity = documents();
        View root = activity.findViewById(android.R.id.content);
        String git = CONFLICTS[3];
        View row = (View) withText(root, git).getParent();
        assertFalse(texts(root).contains(activity.getString(R.string.issue_cause)));
        row.performClick();
        idle();
        List<String> text = texts(root);
        assertTrue(text.contains(activity.getString(R.string.issue_cause)));
        assertTrue(text.contains(activity.getString(R.string.compare_phone_laptop)));
        assertTrue(text.contains("39"));
        assertTrue(text.contains(activity.getString(R.string.conflict_git_step, "project")));
        assertNotNull(withText(row, activity.getString(R.string.copy_path)));
        withText(row, activity.getString(R.string.copy_path)).performClick();
        android.content.ClipboardManager clipboard = (android.content.ClipboardManager)
                activity.getSystemService(android.content.Context.CLIPBOARD_SERVICE);
        assertEquals(git, clipboard.getPrimaryClip().getItemAt(0).getText().toString());
        DockRenderTest.render(activity, "conflicts-row-open");
        row.performClick();
        idle();
        assertFalse(texts(root).contains(activity.getString(R.string.issue_cause)));
    }

    @Test public void homeSaysWhatKindOfProblemDocumentsHas() throws Exception {
        MainActivity activity = privateServer();
        List<String> text = texts(activity.findViewById(android.R.id.content));
        String meta = activity.getResources().getQuantityString(R.plurals.conflict_count, 7, 7) + " · "
                + activity.getResources().getQuantityString(R.plurals.not_synced_count, 3, 3);
        assertTrue("home row meta: " + text, anyContains(text, meta));
    }

    @Test @Config(qualifiers = "b+es+419-w393dp-h852dp-xxhdpi")
    public void spanishDocumentsScreen() throws Exception {
        MainActivity activity = documents();
        List<String> text = texts(activity.findViewById(android.R.id.content));
        assertTrue(text.contains(activity.getResources().getQuantityString(R.plurals.conflict_summary, 7, 7)));
        assertTrue(text.contains(activity.getString(R.string.conflict_reason_lock, "model.ods")));
        assertTrue(text.contains(activity.getString(R.string.issue_short_conflict) + " · " + activity.getString(R.string.issue_git, "project")));
        assertTrue(text.contains(activity.getString(R.string.compare_and_resolve)));
        for (int label : new int[]{R.string.needs_you, R.string.not_synced, R.string.issue_short_conflict, R.string.compare_and_resolve}) {
            String english = english(activity).getString(label);
            assertNotEquals("translated", english, activity.getString(label));
            assertFalse(english, anyContains(text, english));
        }
        DockRenderTest.render(activity, "conflicts-documents-es");
    }

    // Conflict review against a fake server: only the opaque id and compared versions are sent.

    static final String MODEL_ID = "0123456789abcdef0123456789abcdef", LOCK_ID = "fedcba9876543210fedcba9876543210",
            SHA_L = repeat('a'), SHA_P = repeat('b');

    static String repeat(char c) { return new String(new char[64]).replace('\0', c); }

    static JSONObject list() throws Exception {
        JSONArray items = new JSONArray();
        String[] reasons = {"both_changed", "lock_file", "git", "git", "git", "git", "git"};
        for (int i = 0; i < CONFLICTS.length; i++) {
            boolean model = i == 0, lock = i == 1;
            // The lock was removed on the laptop and is left over on the phone.
            items.put(NativePeerControls.fields("id", model ? MODEL_ID : lock ? LOCK_ID : String.format("%032x", i),
                    "path", CONFLICTS[i], "reason", reasons[i],
                    "action", model ? "both" : lock ? "remove_lock" : JSONObject.NULL, "resolvable", model || lock,
                    "git_repository", reasons[i].equals("git") ? "project" : "", "lock_for", lock ? "model.ods" : "",
                    "laptop", lock ? NativePeerControls.fields("kind", JSONObject.NULL, "sha256", JSONObject.NULL)
                            : NativePeerControls.fields("kind", "file", "sha256", model ? SHA_L : repeat('c')),
                    "phone", NativePeerControls.fields("kind", "file", "sha256", model ? SHA_P : repeat('d'))));
        }
        return NativePeerControls.fields("collection", "documents", "items", items, "total", 7, "more", false);
    }

    static JSONObject compared(boolean current) throws Exception {
        return NativePeerControls.fields("id", MODEL_ID, "path", CONFLICTS[0], "reason", "both_changed", "action", "both",
                "current", current, "resolvable", current, "git_repository", "", "lock_for", "",
                "laptop", NativePeerControls.fields("kind", "file", "size", 700588, "modified_at", 1766750000L, "sha256", SHA_L),
                "phone", NativePeerControls.fields("kind", "file", "size", 702000, "modified_at", 1766760000L,
                        "sha256", current ? SHA_P : repeat('e')),
                "copy_names", NativePeerControls.fields("laptop", "reports/Example Co/model (laptop copy 2026-12-27).ods",
                        "phone", "reports/Example Co/model (phone copy 2026-12-27).ods"));
    }

    static JSONObject lockCompared() throws Exception {
        return NativePeerControls.fields("id", LOCK_ID, "path", CONFLICTS[1], "reason", "lock_file", "action", "remove_lock",
                "current", true, "resolvable", true, "git_repository", "", "lock_for", "model.ods",
                "laptop", NativePeerControls.fields("kind", JSONObject.NULL, "size", JSONObject.NULL, "modified_at", JSONObject.NULL,
                        "sha256", JSONObject.NULL),
                "phone", NativePeerControls.fields("kind", "file", "size", 90, "modified_at", 1766760000L, "sha256", repeat('d')),
                "copy_names", NativePeerControls.fields("laptop", "", "phone", ""));
    }

    static String copyName(String device) { return "reports/Example Co/model (" + device + " copy 2026-12-27).ods"; }

    static final class FakeServer implements NativeConflictReview.Poster {
        final List<String> routes = new ArrayList<>();
        final List<JSONObject> bodies = new ArrayList<>();
        boolean current = true, unsupported, timeout;
        @Override public JSONObject post(String route, JSONObject value, int timeoutMillis) throws Exception {
            routes.add(route);
            bodies.add(value);
            if (unsupported) throw new Net.ResponseException(404, "Not found");
            if (route.endsWith("/list")) return list();
            if (route.endsWith("/compare")) return LOCK_ID.equals(value.optString("id")) ? lockCompared() : compared(current);
            if (timeout) throw new java.net.SocketTimeoutException("read timed out");
            if ("remove_lock".equals(value.optString("keep")))
                return NativePeerControls.fields("resolved", "remove_lock", "path", CONFLICTS[1], "from", "phone", "scheduled", false);
            String chosen = value.getString("original"), other = "phone".equals(chosen) ? "laptop" : "phone";
            return NativePeerControls.fields("resolved", "keep_both", "path", CONFLICTS[0], "original", chosen,
                    "copy", NativePeerControls.fields("device", other, "path", copyName(other)), "scheduled", true);
        }
    }

    private static void settle(NativeConflictReview review) throws Exception {
        for (int i = 0; i < 400; i++) {
            idle();
            if (!review.busy()) return;
            Thread.sleep(5);
        }
        fail("review stayed busy");
    }

    private static View dialogButton(NativeConflictReview review, String label) {
        return withText(review.dialog().getWindow().getDecorView(), label);
    }

    /** Draws the review dialog's window for visual inspection. */
    static void renderDialog(NativeConflictReview review, String name) throws Exception {
        View decor = review.dialog().getWindow().getDecorView();
        int width = decor.getWidth() > 0 ? decor.getWidth() : 1080;
        decor.measure(View.MeasureSpec.makeMeasureSpec(width, View.MeasureSpec.EXACTLY),
                View.MeasureSpec.makeMeasureSpec(0, View.MeasureSpec.UNSPECIFIED));
        int height = Math.max(1, decor.getMeasuredHeight());
        decor.layout(0, 0, width, height);
        android.graphics.Bitmap bitmap = android.graphics.Bitmap.createBitmap(width, height, android.graphics.Bitmap.Config.ARGB_8888);
        decor.draw(new android.graphics.Canvas(bitmap));
        try (java.io.FileOutputStream out = new java.io.FileOutputStream(new java.io.File(DockRenderTest.OUT, name + ".png"))) {
            bitmap.compress(android.graphics.Bitmap.CompressFormat.PNG, 100, out);
        }
    }

    private NativeConflictReview open(MainActivity activity, FakeServer server) throws Exception {
        NativeConflictReview review = new NativeConflictReview(activity, "documents", "Documents", server);
        review.show();
        settle(review);
        return review;
    }

    @Test public void reviewListsEveryConflictWithOnlySafeActions() throws Exception {
        MainActivity activity = privateServer();
        FakeServer server = new FakeServer();
        NativeConflictReview review = open(activity, server);
        List<String> text = review.visibleText();
        for (String path : CONFLICTS) assertTrue(path, text.contains(path));
        assertTrue(text.contains(activity.getString(R.string.conflict_lock_orphan_step, activity.getString(R.string.phone), "model.ods")));
        assertTrue(text.contains(activity.getString(R.string.conflict_git_step, "project")));
        List<View> all = new ArrayList<>();
        views(review.dialog().getWindow().getDecorView(), all);
        int compares = 0;
        for (View view : all)
            if (view instanceof Button && activity.getString(R.string.compare_versions).equals(((Button) view).getText().toString())) compares++;
        assertEquals("the document and the leftover lock; Git data stays manual", 2, compares);
        renderDialog(review, "conflicts-review-list");
    }

    /** Picks one version's content; checks the button sits under it and what the server is asked. */
    private void choose(String chosen, int button, int resolved, String render) throws Exception {
        String other = "phone".equals(chosen) ? "laptop" : "phone";
        MainActivity activity = privateServer();
        FakeServer server = new FakeServer();
        NativeConflictReview review = open(activity, server);
        dialogButton(review, activity.getString(R.string.compare_versions)).performClick();
        settle(review);
        List<String> text = review.visibleText();
        assertTrue(text.contains(activity.getString(R.string.conflict_choose)));
        assertTrue(anyContains(text, activity.getString(R.string.version_newer)));
        int phone = text.indexOf(activity.getString(R.string.phone)), laptop = text.indexOf(activity.getString(R.string.laptop));
        assertEquals("under the phone's size and date", phone + 2, text.indexOf(activity.getString(R.string.use_phone_version)));
        assertEquals("under the laptop's size and date", laptop + 2, text.indexOf(activity.getString(R.string.use_laptop_version)));
        String details = text.get(("phone".equals(chosen) ? phone : laptop) + 1).split(" · " + activity.getString(R.string.version_newer))[0];
        renderDialog(review, "conflicts-review-compare" + render);

        dialogButton(review, activity.getString(button)).performClick();
        AlertDialog confirm = ShadowAlertDialog.getLatestAlertDialog();
        assertEquals(activity.getString(button), shadowOf(confirm).getTitle().toString());
        String message = shadowOf(confirm).getMessage().toString();
        assertTrue(message, message.contains(details));
        assertTrue(message, message.indexOf(CONFLICTS[0]) < message.indexOf(copyName(other)) && message.contains(CONFLICTS[0]));
        assertFalse(message, message.contains(copyName(chosen)));
        assertFalse("nothing sent before the confirmation", server.routes.contains("/api/device/conflicts/resolve"));
        assertEquals(activity.getString(R.string.use_version_button), confirm.getButton(AlertDialog.BUTTON_POSITIVE).getText().toString());
        confirm.getButton(AlertDialog.BUTTON_POSITIVE).performClick();
        settle(review);

        JSONObject body = server.bodies.get(server.routes.indexOf("/api/device/conflicts/resolve"));
        assertEquals(MODEL_ID, body.getString("id"));
        assertEquals("both", body.getString("keep"));
        assertEquals(chosen, body.getString("original"));
        assertEquals(SHA_L, body.getJSONObject("expected").getString("laptop"));
        assertEquals(SHA_P, body.getJSONObject("expected").getString("phone"));
        assertFalse("never addressed by path", body.has("path"));
        assertEquals("/api/device/conflicts/list", server.routes.get(server.routes.size() - 1));
        assertTrue(review.visibleText().contains(activity.getString(resolved, copyName(other))));
        assertTrue(review.visibleText().contains(activity.getString(R.string.conflict_queued)));
        assertFalse(review.visibleText().contains(activity.getString(R.string.conflict_waiting)));
    }

    @Test public void phoneContentCanBeChosen() throws Exception {
        choose("phone", R.string.use_phone_version, R.string.conflict_resolved_phone, "");
    }

    @Test public void laptopContentCanBeChosenEvenWhenItIsOlder() throws Exception {
        choose("laptop", R.string.use_laptop_version, R.string.conflict_resolved_laptop, "-laptop");
    }

    @Test @Config(qualifiers = "b+es+419-w393dp-h852dp-xxhdpi")
    public void spanishVersionChoice() throws Exception {
        choose("laptop", R.string.use_laptop_version, R.string.conflict_resolved_laptop, "-es");
        MainActivity activity = privateServer();
        assertEquals("Usar la versión del teléfono", activity.getString(R.string.use_phone_version));
        assertEquals("Usar la versión de la computadora", activity.getString(R.string.use_laptop_version));
    }

    @Test public void cancellingAChoiceSendsNothing() throws Exception {
        MainActivity activity = privateServer();
        FakeServer server = new FakeServer();
        NativeConflictReview review = open(activity, server);
        dialogButton(review, activity.getString(R.string.compare_versions)).performClick();
        settle(review);
        dialogButton(review, activity.getString(R.string.use_phone_version)).performClick();
        ShadowAlertDialog.getLatestAlertDialog().getButton(AlertDialog.BUTTON_NEGATIVE).performClick();
        settle(review);
        assertFalse(server.routes.contains("/api/device/conflicts/resolve"));
        assertNotNull("still offered", dialogButton(review, activity.getString(R.string.use_phone_version)));
    }

    @Test public void leftoverLockIsRemovedOnlyAfterAnExplicitChoice() throws Exception {
        MainActivity activity = privateServer();
        FakeServer server = new FakeServer();
        NativeConflictReview review = open(activity, server);
        List<View> all = new ArrayList<>();
        views(review.dialog().getWindow().getDecorView(), all);
        List<View> compares = new ArrayList<>();
        for (View view : all)
            if (view instanceof Button && activity.getString(R.string.compare_versions).equals(((Button) view).getText().toString())) compares.add(view);
        compares.get(1).performClick();
        settle(review);
        assertTrue(review.visibleText().contains(activity.getString(R.string.version_missing)));
        dialogButton(review, activity.getString(R.string.remove_lock)).performClick();
        AlertDialog confirm = ShadowAlertDialog.getLatestAlertDialog();
        assertTrue(shadowOf(confirm).getMessage().toString().contains("model.ods"));
        assertEquals(activity.getString(R.string.remove_lock_button), confirm.getButton(AlertDialog.BUTTON_POSITIVE).getText().toString());
        confirm.getButton(AlertDialog.BUTTON_POSITIVE).performClick();
        settle(review);
        JSONObject body = server.bodies.get(server.routes.indexOf("/api/device/conflicts/resolve"));
        assertEquals(LOCK_ID, body.getString("id"));
        assertEquals("remove_lock", body.getString("keep"));
        assertTrue(body.isNull("original"));
        assertTrue(body.getJSONObject("expected").isNull("laptop"));
        assertEquals(repeat('d'), body.getJSONObject("expected").getString("phone"));
        assertTrue(review.visibleText().contains(activity.getString(R.string.conflict_waiting)));
        assertFalse(review.visibleText().contains(activity.getString(R.string.conflict_queued)));
        renderDialog(review, "conflicts-review-lock");
    }

    @Test public void changedVersionOffersNoChoice() throws Exception {
        MainActivity activity = privateServer();
        FakeServer server = new FakeServer();
        server.current = false;
        NativeConflictReview review = open(activity, server);
        dialogButton(review, activity.getString(R.string.compare_versions)).performClick();
        settle(review);
        assertTrue(review.visibleText().contains(activity.getString(R.string.conflict_changed)));
        assertTrue(review.visibleText().contains(activity.getString(R.string.version_changed_since)));
        assertNull(dialogButton(review, activity.getString(R.string.use_phone_version)));
        assertNull(dialogButton(review, activity.getString(R.string.use_laptop_version)));
    }

    @Test public void olderServerAndLostAnswersAreHonest() throws Exception {
        MainActivity activity = privateServer();
        FakeServer old = new FakeServer();
        old.unsupported = true;
        NativeConflictReview review = open(activity, old);
        assertTrue(review.visibleText().contains(activity.getString(R.string.conflict_server_update)));
        review.close();

        FakeServer slow = new FakeServer();
        slow.timeout = true;
        review = open(activity, slow);
        dialogButton(review, activity.getString(R.string.compare_versions)).performClick();
        settle(review);
        dialogButton(review, activity.getString(R.string.use_laptop_version)).performClick();
        ShadowAlertDialog.getLatestAlertDialog().getButton(AlertDialog.BUTTON_POSITIVE).performClick();
        settle(review);
        assertTrue("a lost answer is not called a failure",
                review.visibleText().contains(activity.getString(R.string.conflict_no_answer)));
        assertFalse(anyContains(review.visibleText(), activity.getString(R.string.conflict_resolved_laptop, "").substring(0, 14)));
    }
}
