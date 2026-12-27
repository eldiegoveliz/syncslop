package dev.syncslop.reporter;

import android.content.SharedPreferences;
import android.graphics.Bitmap;
import android.graphics.Canvas;
import android.view.View;
import android.view.ViewGroup;
import java.io.File;
import java.io.FileOutputStream;
import org.junit.Before;
import org.junit.Test;
import org.junit.runner.RunWith;
import org.robolectric.Robolectric;
import org.robolectric.RobolectricTestRunner;
import org.robolectric.RuntimeEnvironment;
import org.robolectric.annotation.Config;
import org.robolectric.annotation.GraphicsMode;
import org.robolectric.annotation.LooperMode;
import static org.junit.Assert.assertNotNull;
import static org.robolectric.Shadows.shadowOf;

/** Simulated renders (Robolectric native graphics), not a phone. */
@RunWith(RobolectricTestRunner.class)
@Config(sdk = 34, qualifiers = "w393dp-h852dp-xxhdpi")
@LooperMode(LooperMode.Mode.PAUSED)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
public class DockRenderTest {
    static final File OUT = new File(System.getProperty("render.dir", "build/renders"));
    private SharedPreferences prefs;

    @Before public void reset() {
        prefs = ReportService.prefs(RuntimeEnvironment.getApplication());
        prefs.edit().clear().commit();
        OUT.mkdirs();
    }

    static View find(View view, String description) {
        if (description.contentEquals(String.valueOf(view.getContentDescription()))) return view;
        if (view instanceof ViewGroup) {
            ViewGroup group = (ViewGroup) view;
            for (int i = 0; i < group.getChildCount(); i++) {
                View found = find(group.getChildAt(i), description);
                if (found != null) return found;
            }
        }
        return null;
    }

    static Bitmap render(MainActivity activity, String name) throws Exception {
        shadowOf(android.os.Looper.getMainLooper()).idle();
        View root = activity.getWindow().getDecorView();
        root.measure(View.MeasureSpec.makeMeasureSpec(root.getWidth(), View.MeasureSpec.EXACTLY),
                View.MeasureSpec.makeMeasureSpec(root.getHeight(), View.MeasureSpec.EXACTLY));
        root.layout(0, 0, root.getWidth(), root.getHeight());
        shadowOf(android.os.Looper.getMainLooper()).idle();
        Bitmap bitmap = Bitmap.createBitmap(root.getWidth(), root.getHeight(), Bitmap.Config.ARGB_8888);
        root.draw(new Canvas(bitmap));
        try (FileOutputStream out = new FileOutputStream(new File(OUT, name + ".png"))) {
            bitmap.compress(Bitmap.CompressFormat.PNG, 100, out);
        }
        return bitmap;
    }

    private MainActivity linked(String theme) {
        prefs.edit().putString("token", "fixture").putString(AppAppearance.THEME_KEY, theme).commit();
        return Robolectric.buildActivity(MainActivity.class).setup().visible().get();
    }

    /** Simulated engine snapshot: twelve folders, one long name, one laptop. Not real user data. */
    static String overview() {
        StringBuilder folders = new StringBuilder();
        String[] names = {"Documents", "Downloads", "Pictures", "Music", "Camera", "Screenshots", "Notes",
                "Projects/client-archive-2026-final-really-final", "Books", "Recordings", "Wallpapers", "Backups"};
        for (int i = 0; i < names.length; i++) {
            if (i > 0) folders.append(',');
            folders.append("{\"id\":\"f").append(i).append("\",\"name\":\"").append(names[i])
                    .append("\",\"state\":\"Up to date\",\"last_sync\":\"19 minutes ago\"}");
        }
        return "{\"title\":\"Up to date\",\"detail\":\"Phone and laptop match.\",\"tone\":\"active\",\"folders\":["
                + folders + "],\"devices\":[{\"id\":\"laptop\",\"name\":\"Laptop\",\"state\":\"Online\"}]}";
    }

    private MainActivity engine(String theme) {
        prefs.edit().putBoolean("peer_enabled", true).putString("peer_overview", overview())
                .putLong("peer_overview_at", System.currentTimeMillis())
                .putString(AppAppearance.THEME_KEY, theme).commit();
        return Robolectric.buildActivity(MainActivity.class).setup().visible().get();
    }

    static void scroll(MainActivity activity, int dp) {
        View scroller = firstScroll(activity.getWindow().getDecorView());
        shadowOf(android.os.Looper.getMainLooper()).idle();
        scroller.scrollTo(0, Math.round(dp * activity.getResources().getDisplayMetrics().density));
    }

    private static View firstScroll(View view) {
        if (view instanceof android.widget.ScrollView) return view;
        if (view instanceof ViewGroup) {
            ViewGroup group = (ViewGroup) view;
            for (int i = 0; i < group.getChildCount(); i++) {
                View found = firstScroll(group.getChildAt(i));
                if (found != null) return found;
            }
        }
        return null;
    }

    @Test public void rowsUnderDockDark() throws Exception {
        MainActivity activity = engine("dark");
        activity.showPeerScreen("folders");
        render(activity, "rows-dark");
    }

    @Test public void rowsUnderDockLight() throws Exception {
        MainActivity activity = engine("light");
        activity.showPeerScreen("folders");
        render(activity, "rows-light");
    }

    @Test public void rowsUnderDockOffset() throws Exception {
        MainActivity activity = engine("dark");
        activity.showPeerScreen("folders");
        shadowOf(android.os.Looper.getMainLooper()).idle();
        scroll(activity, 40);
        render(activity, "rows-dark-offset");
    }

    @Test public void homeLight() throws Exception {
        MainActivity activity = linked("light");
        assertNotNull(find(activity.getWindow().getDecorView(), activity.getString(R.string.send_clipboard)));
        render(activity, "home-light");
    }

    @Test public void homeDark() throws Exception { render(linked("dark"), "home-dark"); }

    @Test public void foldersLight() throws Exception {
        MainActivity activity = linked("light");
        activity.showPeerScreen("folders");
        render(activity, "folders-light");
    }

    @Test public void settingsDark() throws Exception {
        MainActivity activity = linked("dark");
        activity.showPeerScreen("settings");
        render(activity, "settings-dark");
    }

    @Test @Config(qualifiers = "b+es+419-w393dp-h852dp-xxhdpi") public void devicesSpanish() throws Exception {
        MainActivity activity = linked("light");
        activity.showPeerScreen("devices");
        render(activity, "devices-es");
    }

    @Test public void homeLargeText() throws Exception {
        RuntimeEnvironment.setFontScale(2f);
        render(linked("light"), "home-font200");
    }

    private static View dockPill(MainActivity activity) {
        View dock = findType(activity.getWindow().getDecorView(), PeerScreen.Dock.class);
        return findType(dock, GlassSurface.class);
    }

    private static View findType(View view, Class<?> type) {
        if (type.isInstance(view)) return view;
        if (view instanceof ViewGroup) {
            ViewGroup group = (ViewGroup) view;
            for (int i = 0; i < group.getChildCount(); i++) {
                View found = findType(group.getChildAt(i), type);
                if (found != null) return found;
            }
        }
        return null;
    }

    private static View withText(View view, String text) {
        if (view instanceof android.widget.TextView && ((android.widget.TextView) view).getText().toString().contains(text)) return view;
        if (view instanceof ViewGroup) {
            ViewGroup group = (ViewGroup) view;
            for (int i = 0; i < group.getChildCount(); i++) {
                View found = withText(group.getChildAt(i), text);
                if (found != null) return found;
            }
        }
        return null;
    }

    private static int[] at(View view) {
        int[] xy = new int[2];
        view.getLocationInWindow(xy);
        return xy;
    }

    /** Test-only content: a full-width color stripe and a bold line of text inside the page. */
    private static View stripe(MainActivity activity) {
        android.widget.ScrollView scroller = (android.widget.ScrollView) firstScroll(activity.getWindow().getDecorView());
        ViewGroup content = (ViewGroup) scroller.getChildAt(0);
        android.widget.LinearLayout block = new android.widget.LinearLayout(activity);
        block.setOrientation(android.widget.LinearLayout.VERTICAL);
        View colors = new View(activity);
        colors.setBackground(new android.graphics.drawable.GradientDrawable(
                android.graphics.drawable.GradientDrawable.Orientation.LEFT_RIGHT,
                new int[]{0xffe53935, 0xfffb8c00, 0xfffdd835, 0xff43a047, 0xff1e88e5, 0xff8e24aa}));
        block.addView(colors, new android.widget.LinearLayout.LayoutParams(-1, Math.round(40 * activity.getResources().getDisplayMetrics().density)));
        android.widget.TextView words = new android.widget.TextView(activity);
        words.setText("Quarterly report final v3.pdf");
        words.setTextSize(20);
        words.setTextColor(activity.appearance.ink);
        block.addView(words);
        // After the last folder row: at rest it sits under the dock, so scrolling can center it there.
        View row = withText(content, "Backups");
        ViewGroup parent = (ViewGroup) row.getParent();
        parent.addView(block, parent.indexOfChild(row) + 1);
        idleLayout(activity);
        return block;
    }

    private static void idleLayout(MainActivity activity) {
        View root = activity.getWindow().getDecorView();
        root.measure(View.MeasureSpec.makeMeasureSpec(root.getWidth(), View.MeasureSpec.EXACTLY),
                View.MeasureSpec.makeMeasureSpec(root.getHeight(), View.MeasureSpec.EXACTLY));
        root.layout(0, 0, root.getWidth(), root.getHeight());
        shadowOf(android.os.Looper.getMainLooper()).idle();
    }

    /** Scrolls so the given view's center sits on the dock's center, plus an extra offset. */
    private static void center(MainActivity activity, View target, int extraDp) {
        android.widget.ScrollView scroller = (android.widget.ScrollView) firstScroll(activity.getWindow().getDecorView());
        View pill = dockPill(activity);
        int delta = (at(target)[1] + target.getHeight() / 2) - (at(pill)[1] + pill.getHeight() / 2);
        scroller.scrollBy(0, delta + Math.round(extraDp * activity.getResources().getDisplayMetrics().density));
        idleLayout(activity);
    }

    private void stripeRenders(String theme) throws Exception {
        MainActivity activity = engine(theme);
        activity.showPeerScreen("folders");
        idleLayout(activity);
        View block = stripe(activity);
        android.widget.ScrollView scroller = (android.widget.ScrollView) firstScroll(activity.getWindow().getDecorView());
        View pill = dockPill(activity);
        center(activity, block, -10);
        int firstScroll = scroller.getScrollY();
        assertOverlaps(block, pill);
        Bitmap a = render(activity, "stripe-" + theme + "-a");
        center(activity, block, 14);
        int secondScroll = scroller.getScrollY();
        assertOverlaps(block, pill);
        Bitmap b = render(activity, "stripe-" + theme + "-b");
        org.junit.Assert.assertNotEquals("two distinct scroll offsets", firstScroll, secondScroll);
        int[] p = at(pill);
        int changed = 0, total = 0;
        for (int y = p[1] + 4; y < p[1] + pill.getHeight() - 4; y += 3) {
            for (int x = p[0] + pill.getHeight() / 2; x < p[0] + pill.getWidth() - pill.getHeight() / 2; x += 3) {
                total++;
                if (a.getPixel(x, y) != b.getPixel(x, y)) changed++;
            }
        }
        System.err.println("STRIPE " + theme + " scroll " + firstScroll + "->" + secondScroll + " glass pixels changed " + changed + "/" + total);
        org.junit.Assert.assertTrue("glass shows the content moving beneath it", changed > total / 10);
    }

    private static void assertOverlaps(View content, View glass) {
        int top = at(content)[1], bottom = top + content.getHeight(), glassTop = at(glass)[1], glassBottom = glassTop + glass.getHeight();
        org.junit.Assert.assertTrue("stripe " + top + ".." + bottom + " overlaps glass " + glassTop + ".." + glassBottom,
                top < glassBottom && bottom > glassTop);
    }

    @Test public void stripeDark() throws Exception { stripeRenders("dark"); }

    @Test public void stripeLight() throws Exception { stripeRenders("light"); }

    @Test public void lastRowScrollsClearOfDock() {
        MainActivity activity = engine("dark");
        activity.showPeerScreen("folders");
        idleLayout(activity);
        android.widget.ScrollView scroller = (android.widget.ScrollView) firstScroll(activity.getWindow().getDecorView());
        scroller.scrollTo(0, 1 << 20);
        idleLayout(activity);
        ViewGroup content = (ViewGroup) scroller.getChildAt(0);
        View last = content.getChildAt(content.getChildCount() - 1);
        int lastBottom = at(last)[1] + last.getHeight();
        int dockTop = at(dockPill(activity))[1];
        org.junit.Assert.assertTrue("last row bottom " + lastBottom + " must clear dock top " + dockTop, lastBottom <= dockTop);
    }

    @Test public void tapOnEmptyGlassDoesNotReachRowBehind() {
        MainActivity activity = engine("dark");
        activity.showPeerScreen("folders");
        idleLayout(activity);
        View scroller = firstScroll(activity.getWindow().getDecorView());
        boolean[] leaked = {false};
        scroller.setOnTouchListener((v, e) -> { leaked[0] = true; return false; });
        View pill = dockPill(activity);
        float x = at(pill)[0] + 2 * activity.getResources().getDisplayMetrics().density, y = at(pill)[1] + pill.getHeight() / 2f;
        long now = android.os.SystemClock.uptimeMillis();
        View root = activity.getWindow().getDecorView();
        root.dispatchTouchEvent(android.view.MotionEvent.obtain(now, now, android.view.MotionEvent.ACTION_DOWN, x, y, 0));
        root.dispatchTouchEvent(android.view.MotionEvent.obtain(now, now + 50, android.view.MotionEvent.ACTION_UP, x, y, 0));
        shadowOf(android.os.Looper.getMainLooper()).idle();
        org.junit.Assert.assertFalse("touch on glass padding reached the scroll view", leaked[0]);
    }
}
