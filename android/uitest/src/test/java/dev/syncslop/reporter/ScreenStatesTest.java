package dev.syncslop.reporter;

import android.content.SharedPreferences;
import android.content.pm.PackageInfo;
import android.os.Looper;
import android.os.SystemClock;
import android.text.Layout;
import android.view.View;
import android.view.ViewGroup;
import android.widget.Button;
import android.widget.TextView;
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
import static org.junit.Assert.*;
import static org.robolectric.Shadows.shadowOf;

/**
 * Round 2 screens with populated, simulated engine data (not real user data, not a phone):
 * layout order, counts, single add actions, no full-width buttons, Settings groups, text that fits.
 */
@RunWith(RobolectricTestRunner.class)
@Config(sdk = 34, qualifiers = "w393dp-h852dp-xxhdpi")
@LooperMode(LooperMode.Mode.PAUSED)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
public class ScreenStatesTest {
    private SharedPreferences prefs;

    @Before public void reset() {
        prefs = ReportService.prefs(RuntimeEnvironment.getApplication());
        prefs.edit().clear().commit();
        DockRenderTest.OUT.mkdirs();
        // An engine snapshot is only trusted while Termux is installed and allowed.
        PackageInfo termux = new PackageInfo();
        termux.packageName = "com.termux";
        termux.versionName = "0.118.3";
        shadowOf(RuntimeEnvironment.getApplication().getPackageManager()).installPackage(termux);
        shadowOf(RuntimeEnvironment.getApplication()).grantPermissions(WorkerTermuxInstall.PERMISSION);
    }

    /** Standalone engine snapshot: five folders (Music needs you), one laptop, three recent files. */
    static String populated() throws Exception {
        JSONArray folders = new JSONArray();
        String[][] rows = {{"Documents", "", ""}, {"Downloads", "", ""}, {"Pictures", "Preparing", "active"},
                {"Music", "Needs attention", "attention"}, {"Camera", "", ""}};
        for (String[] row : rows) {
            JSONObject folder = NativePeerControls.fields("name", row[0], "state", row[1], "tone", row[2],
                    "mode", "sync", "phase", row[2].equals("active") ? "scanning" : "idle", "scanned", 1200, "changed", 3);
            if (row[0].equals("Music")) folder.put("issue", "Permission denied").put("issue_path", "Albums/2019").put("can_retry", true);
            folders.put(folder);
        }
        JSONArray files = new JSONArray()
                .put(NativePeerControls.fields("path", "Pictures/IMG_2041.jpg", "collection", "Pictures", "kind", "file", "size", 2900000))
                .put(NativePeerControls.fields("path", "Documents/Invoice-Dec.pdf", "collection", "Documents", "kind", "file", "size", 180000))
                .put(NativePeerControls.fields("path", "Documents/old", "collection", "Documents", "kind", "deleted", "size", 0));
        return NativePeerControls.fields("title", "Up to date", "detail", "Phone and laptop match.", "tone", "ready",
                "folders", folders, "can_add_folder", true, "engine_version", 43,
                "devices", new JSONArray().put(NativePeerControls.fields("id", "laptop", "name", "Laptop", "state", "Work pending",
                        "pending", 2, "applied", 14, "tone", "active")),
                "activity", NativePeerControls.fields("files", files)).toString();
    }

    private MainActivity engine(String overview, String theme) {
        prefs.edit().putBoolean("peer_enabled", true).putString("peer_overview", overview)
                .putLong("peer_overview_at", System.currentTimeMillis())
                // The launch check is still in flight: this test APK has no peer assets, so a real one would fail.
                .putString("peer_active_action", "status").putLong("peer_elapsed_until", SystemClock.elapsedRealtime() + 29000)
                .putString(AppAppearance.THEME_KEY, theme).commit();
        MainActivity activity = Robolectric.buildActivity(MainActivity.class).setup().visible().get();
        idle();
        return activity;
    }

    private static void idle() { shadowOf(Looper.getMainLooper()).idle(); }

    private static View root(MainActivity activity) { return activity.findViewById(android.R.id.content); }

    private static void texts(View view, List<TextView> out) {
        if (view.getVisibility() != View.VISIBLE) return;
        if (view instanceof TextView) out.add((TextView) view);
        if (view instanceof ViewGroup) {
            ViewGroup group = (ViewGroup) view;
            for (int i = 0; i < group.getChildCount(); i++) texts(group.getChildAt(i), out);
        }
    }

    private static List<String> visibleText(MainActivity activity) {
        List<TextView> views = new ArrayList<>();
        texts(root(activity), views);
        List<String> out = new ArrayList<>();
        for (TextView view : views) out.add(view.getText().toString());
        return out;
    }

    private static int indexOf(List<String> list, String value) {
        for (int i = 0; i < list.size(); i++) if (list.get(i).equals(value)) return i;
        return -1;
    }

    private static int occurrences(List<String> list, String value) {
        int total = 0;
        for (String item : list) if (item.equals(value)) total++;
        return total;
    }

    private static String upper(MainActivity activity, int id) {
        return activity.getString(id).toUpperCase(AppLanguage.locale(activity));
    }

    private static void noFullWidthButtons(MainActivity activity, String route) {
        List<TextView> views = new ArrayList<>();
        texts(root(activity), views);
        int full = activity.findViewById(android.R.id.content).getWidth();
        for (TextView view : views) {
            if (!(view instanceof Button) || view.getBackground() == null) continue;
            boolean pill = view.getCurrentTextColor() == activity.appearance.paper;
            if (pill) assertTrue(route + ": main action \"" + view.getText() + "\" is " + view.getWidth() + "px of " + full,
                    view.getWidth() < full * 0.6);
        }
    }

    /** Every heading and status line shows its whole text: nothing is cut by the line limit. */
    private static void nothingCut(MainActivity activity, String route) {
        List<TextView> views = new ArrayList<>();
        texts(root(activity), views);
        for (TextView view : views) {
            Layout layout = view.getLayout();
            if (layout == null || view.getText().length() == 0) continue;
            int last = layout.getLineCount() - 1;
            assertEquals(route + ": \"" + view.getText() + "\" is cut at " + view.getMaxLines() + " lines",
                    view.getText().length(), layout.getLineEnd(last));
            assertEquals(route + ": \"" + view.getText() + "\" is ellipsized", 0, layout.getEllipsisCount(last));
            String value = view.getText().toString();
            for (int line = 0; line < last; line++) {
                int end = layout.getLineEnd(line);
                char before = value.charAt(end - 1), after = value.charAt(end);
                assertTrue(route + ": \"" + value + "\" splits a word at " + end,
                        Character.isWhitespace(before) || before == '/' || before == '-' || Character.isWhitespace(after) || !Character.isLetter(after));
            }
        }
    }

    @Test public void homeLeadsWithStatusAndDoesNotRepeatFolders() throws Exception {
        MainActivity activity = engine(populated(), "light");
        List<String> text = visibleText(activity);
        assertTrue(text.contains(activity.getString(R.string.phone_with, "Laptop")));
        String attention = activity.getResources().getQuantityString(R.plurals.folders_need_attention, 1, 1);
        assertTrue("headline leads with the problem, not \"Up to date\"", text.contains(attention));
        assertFalse(text.contains("Up to date"));
        assertEquals("Music: named in the hero, one row under Needs you, not repeated in Folders", 2, occurrences(text, "Music"));
        assertTrue(indexOf(text, upper(activity, R.string.needs_you)) < text.lastIndexOf("Music"));
        assertTrue(text.lastIndexOf("Music") < indexOf(text, upper(activity, R.string.folders)));
        assertTrue("recent file by name", text.contains("IMG_2041.jpg"));
        assertTrue(text.contains(activity.getString(R.string.check_now)));
        assertFalse("no progress is invented", text.toString().contains("%"));
        noFullWidthButtons(activity, "home");
        DockRenderTest.render(activity, "states-home");
    }

    @Test public void foldersCountsAddUpWithOneAddAction() throws Exception {
        MainActivity activity = engine(populated(), "light");
        activity.showPeerScreen("folders");
        idle();
        List<String> text = visibleText(activity);
        String lede = activity.getResources().getQuantityString(R.plurals.folders_count, 5, 5) + " · "
                + activity.getResources().getQuantityString(R.plurals.need_you_count, 1, 1);
        assertTrue(text.contains(lede));
        assertEquals("Music in Needs you and in All folders", 2, occurrences(text, "Music"));
        for (String name : new String[]{"Documents", "Downloads", "Pictures", "Camera"}) assertEquals(name, 1, occurrences(text, name));
        assertNotNull("+ in the title row", DockRenderTest.find(root(activity), activity.getString(R.string.add_folder)));
        assertFalse("no second add link", text.contains(activity.getString(R.string.add_folder)));
        noFullWidthButtons(activity, "folders");
        DockRenderTest.render(activity, "states-folders");
    }

    @Test public void emptyFoldersUseOneTextLinkAndNoStaleCount() throws Exception {
        MainActivity activity = engine(populated(), "light");
        activity.showPeerScreen("folders");
        idle();
        prefs.edit().putString("peer_overview", NativePeerControls.fields("title", "Up to date", "folders", new JSONArray(),
                "can_add_folder", true).toString()).putLong("peer_overview_at", System.currentTimeMillis()).commit();
        activity.showPeerScreen("folders");
        idle();
        List<String> text = visibleText(activity);
        assertTrue(text.contains(activity.getString(R.string.add_folder)));
        assertNull("no + when the list is empty", DockRenderTest.find(root(activity), activity.getString(R.string.add_folder)));
        String stale = activity.getResources().getQuantityString(R.plurals.folders_count, 5, 5);
        for (String line : text) assertFalse("stale count: " + line, line.contains(stale));
        DockRenderTest.render(activity, "states-folders-empty");
    }

    @Test public void devicesShowPeersAndClipboardOnly() throws Exception {
        MainActivity activity = engine(populated(), "dark");
        activity.showPeerScreen("devices");
        idle();
        List<String> text = visibleText(activity);
        assertTrue(text.contains(upper(activity, R.string.saved_devices)));
        assertTrue(text.contains("Laptop"));
        assertTrue(text.contains(activity.getString(R.string.pending_and_applied, 2, 14)));
        assertTrue(text.contains(activity.getString(R.string.shared_clipboard)));
        assertFalse("engine controls live in Settings", text.contains(activity.getString(R.string.sync_engine)));
        assertFalse("update controls live in Settings", text.contains(activity.getString(R.string.app_updates)));
        assertNotNull(DockRenderTest.find(root(activity), activity.getString(R.string.connect_computer)));
        noFullWidthButtons(activity, "devices");
        DockRenderTest.render(activity, "states-devices-dark");
    }

    @Test public void folderDetailPutsPauseAndProblemsAboveDetails() throws Exception {
        MainActivity activity = engine(populated(), "light");
        activity.openDetail(true, "Music", "Music", false);
        idle();
        List<String> text = visibleText(activity);
        assertTrue(text.contains(activity.getString(R.string.full_sync)));
        int pause = indexOf(text, activity.getString(R.string.pause_folder));
        int needs = indexOf(text, upper(activity, R.string.needs_you));
        int details = indexOf(text, upper(activity, R.string.details));
        assertTrue("pause " + pause + " before problems " + needs, pause >= 0 && pause < needs);
        assertTrue("problems before details", needs < details);
        assertTrue(text.contains("Albums/2019"));
        noFullWidthButtons(activity, "folder.detail");
        DockRenderTest.render(activity, "states-folder-detail");
    }

    @Test public void settingsGroupsAndKeepsEveryPage() throws Exception {
        MainActivity activity = engine(populated(), "light");
        activity.showPeerScreen("settings");
        idle();
        List<String> text = visibleText(activity);
        int last = -1;
        for (int id : new int[]{R.string.synchronization, R.string.appearance, R.string.general, R.string.support, R.string.advanced}) {
            int at = indexOf(text, upper(activity, id));
            assertTrue(activity.getString(id) + " group in order", at > last);
            last = at;
        }
        List<TextView> views = new ArrayList<>();
        texts(root(activity), views);
        for (TextView view : views)
            if (view instanceof Button && view.getText().length() > 0) assertTrue(view.getText() + " can be used", view.isEnabled() && view.isClickable());
        DockRenderTest.render(activity, "states-settings");
    }

    @Test public void darkThemeApplies() throws Exception {
        MainActivity activity = engine(populated(), "dark");
        assertTrue(activity.appearance.dark);
        int paper = activity.appearance.paper;
        assertTrue("dark paper", android.graphics.Color.luminance(paper) < 0.2f);
        android.graphics.Bitmap shot = DockRenderTest.render(activity, "states-home-dark");
        assertEquals("page is painted with the dark paper", paper, shot.getPixel(2, shot.getHeight() / 2));
    }

    @Test @Config(qualifiers = "b+es+419-w360dp-h780dp-xxhdpi")
    public void spanishAtDoubleFontScaleFits() throws Exception {
        RuntimeEnvironment.setFontScale(2f);
        MainActivity activity = engine(populated(), "light");
        for (String route : new String[]{"home", "folders", "devices", "settings"}) {
            activity.showPeerScreen(route);
            idle();
            nothingCut(activity, route);
            DockRenderTest.render(activity, "states-es-font200-" + route);
        }
    }
}
