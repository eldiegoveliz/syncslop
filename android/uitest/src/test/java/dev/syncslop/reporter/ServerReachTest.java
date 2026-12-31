package dev.syncslop.reporter;

import android.content.ComponentName;
import android.content.Context;
import android.content.Intent;
import android.content.IntentFilter;
import android.content.SharedPreferences;
import android.net.ConnectivityManager;
import android.net.NetworkCapabilities;
import android.os.Looper;
import android.os.SystemClock;
import android.text.Layout;
import android.view.View;
import android.view.ViewGroup;
import android.widget.Button;
import android.widget.TextView;
import java.net.SocketTimeoutException;
import java.time.Duration;
import java.util.ArrayList;
import java.util.List;
import org.json.JSONArray;
import org.json.JSONException;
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
import org.robolectric.shadows.ShadowNetworkCapabilities;
import static org.junit.Assert.*;
import static org.robolectric.Shadows.shadowOf;

/** A paired phone whose server does not answer: bounded, explained without guessing, and recoverable. */
@RunWith(RobolectricTestRunner.class)
@Config(sdk = 34, qualifiers = "w360dp-h780dp-xhdpi")
@LooperMode(LooperMode.Mode.PAUSED)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
public class ServerReachTest {
    private static final String OVERLAY = "http://100.64." + "0.10:8787", PUBLIC = "https://sync.example.org";
    private Context app;
    private SharedPreferences prefs;
    private SyncStatus.Feed feed;

    @Before public void reset() {
        app = RuntimeEnvironment.getApplication();
        prefs = ReportService.prefs(app);
        prefs.edit().clear().commit();
        feed = org.robolectric.util.ReflectionHelpers.getStaticField(ReportService.class, "syncFeed");
        feed.reset();
        DockRenderTest.OUT.mkdirs();
        network(NetworkCapabilities.TRANSPORT_CELLULAR);
    }

    private void network(int transport) {
        ConnectivityManager manager = app.getSystemService(ConnectivityManager.class);
        shadowOf(manager).setDefaultNetworkActive(true);
        NetworkCapabilities capabilities = ShadowNetworkCapabilities.newInstance();
        shadowOf(capabilities).addTransportType(transport);
        shadowOf(manager).setNetworkCapabilities(manager.getActiveNetwork(), capabilities);
    }

    private void installTailscale() {
        ComponentName name = new ComponentName(ServerReach.TAILSCALE, ServerReach.TAILSCALE + ".Main");
        shadowOf(app.getPackageManager()).addActivityIfNotPresent(name);
        IntentFilter launcher = new IntentFilter(Intent.ACTION_MAIN);
        launcher.addCategory(Intent.CATEGORY_LAUNCHER);
        try { shadowOf(app.getPackageManager()).addIntentFilterForActivity(name, launcher); }
        catch (Exception error) { throw new AssertionError(error); }
    }

    private MainActivity paired(String server) {
        prefs.edit().putString("server", server).putString("token", "fixture").putBoolean("enabled", true).commit();
        MainActivity activity = Robolectric.buildActivity(MainActivity.class).setup().visible().get();
        idle();
        return activity;
    }

    private void result(String server, SyncStatus status) {
        status.link = ServerReach.link(app);
        feed.accept(server, "fixture", status, SystemClock.elapsedRealtime());
    }

    private static SyncStatus answer(boolean laptop) throws Exception {
        long now = System.currentTimeMillis() / 1000;
        JSONObject folder = NativePeerControls.fields("name", "documents", "state", laptop ? "up_to_date" : "waiting", "pending_checks", 0,
                "retrying_paths", 0, "last_success_at", now - 60, "last_error", JSONObject.NULL);
        return SyncStatus.parse(NativePeerControls.fields("version", 1, "sampled_at", now, "state", laptop ? "up_to_date" : "waiting",
                "title", laptop ? "Up to date" : "Waiting for laptop", "detail", "Sync will continue when both devices are connected",
                "last_success_at", now - 60, "pending_checks", 0, "retrying_paths", 0, "collections", new JSONArray().put(folder),
                "devices", NativePeerControls.fields("phone", NativePeerControls.fields("online", true),
                        "laptop", NativePeerControls.fields("online", laptop))));
    }

    private static void idle() { shadowOf(Looper.getMainLooper()).idle(); }

    /** Lets the app's own two-second screen refresh run. */
    private static void after(long seconds) { shadowOf(Looper.getMainLooper()).idleFor(Duration.ofSeconds(seconds)); }

    private static void texts(View view, List<TextView> out) {
        if (view.getVisibility() != View.VISIBLE) return;
        if (view instanceof TextView) out.add((TextView) view);
        if (view instanceof ViewGroup) for (int i = 0; i < ((ViewGroup) view).getChildCount(); i++) texts(((ViewGroup) view).getChildAt(i), out);
    }

    private static List<TextView> views(MainActivity activity) {
        List<TextView> out = new ArrayList<>();
        texts(activity.findViewById(android.R.id.content), out);
        return out;
    }

    private static List<String> text(MainActivity activity) {
        List<String> out = new ArrayList<>();
        for (TextView view : views(activity)) out.add(view.getText().toString());
        return out;
    }

    private static Button action(MainActivity activity, int label) {
        for (TextView view : views(activity))
            if (view instanceof Button && view.getText().toString().equals(activity.getString(label))) return (Button) view;
        return null;
    }

    private static void shows(MainActivity activity, int... ids) {
        List<String> text = text(activity);
        for (int id : ids) assertTrue(activity.getString(id) + " in " + text, text.contains(activity.getString(id)));
    }

    private static void hides(MainActivity activity, int... ids) {
        List<String> text = text(activity);
        for (int id : ids) assertFalse(activity.getString(id) + " in " + text, text.contains(activity.getString(id)));
    }

    @Test public void theFirstCheckIsBoundedEvenWithoutAnyResult() {
        MainActivity activity = paired(OVERLAY);
        shows(activity, R.string.checking_your_sync);
        after(30);
        hides(activity, R.string.checking_your_sync);
        shows(activity, R.string.reach_server_title, R.string.reach_vpn_off, R.string.try_again);
    }

    @Test public void privateAddressWithoutVpnOffersTailscaleAndKeepsThePairing() throws Exception {
        installTailscale();
        MainActivity activity = paired(OVERLAY);
        result(OVERLAY, SyncStatus.failure(new SocketTimeoutException()));
        after(3);
        shows(activity, R.string.reach_tailscale_title, R.string.reach_tailscale, R.string.not_confirmed);
        hides(activity, R.string.checking_your_sync, R.string.offline, R.string.status_unavailable);
        assertNotNull(action(activity, R.string.try_again));
        DockRenderTest.render(activity, "reach-tailscale");
        shadowOf(activity).clearNextStartedActivities();
        action(activity, R.string.open_tailscale).performClick();
        assertEquals(ServerReach.TAILSCALE, shadowOf(activity).getNextStartedActivity().getComponent().getPackageName());
        assertEquals("fixture", prefs.getString("token", null));
        assertEquals(OVERLAY, prefs.getString("server", null));
    }

    @Test public void tailscaleIsNotSuggestedWhenItIsNotTheLikelyCause() {
        installTailscale();
        MainActivity activity = paired(PUBLIC);
        result(PUBLIC, SyncStatus.disconnected());
        after(3);
        shows(activity, R.string.reach_server_title, R.string.reach_server);
        assertNull("unrelated server", action(activity, R.string.open_tailscale));
        for (String line : text(activity)) assertFalse(line, line.contains("Tailscale"));

        network(NetworkCapabilities.TRANSPORT_VPN);
        ServerReach vpn = ServerReach.explain(app, ServerReach.Problem.UNREACHABLE, OVERLAY, ServerReach.link(app));
        assertEquals(app.getString(R.string.reach_vpn_on), vpn.detail);
        assertFalse(vpn.offerTailscale);
        assertEquals(app.getString(R.string.reach_offline_title),
                ServerReach.explain(app, ServerReach.Problem.UNREACHABLE, OVERLAY, ServerReach.Link.OFFLINE).title);
        assertFalse("nothing is known about the network",
                ServerReach.explain(app, ServerReach.Problem.UNREACHABLE, OVERLAY, ServerReach.Link.UNKNOWN).offerTailscale);
    }

    @Test public void privateAddressesAreRecognizedExactly() {
        for (String yes : new String[]{OVERLAY, "https://host.tail1234.ts.net", "https://100.127." + "1.1", "https://[fd7a:115c:a1e0::1]:8787"})
            assertTrue(yes, ServerReach.overlay(yes));
        for (String no : new String[]{PUBLIC, "https://100.128.1.1", "https://100.63.1.1", "https://ts.net.example.org", "https://192.168.1.4", "", "not a url"})
            assertFalse(no, ServerReach.overlay(no));
    }

    @Test public void anAnswerFromTheServerIsNeverCalledAConnectionProblem() {
        assertEquals(ServerReach.Problem.REFUSED, SyncStatus.failure(new Net.ResponseException(401, "x")).problem);
        assertEquals(ServerReach.Problem.REFUSED, SyncStatus.failure(new Net.ResponseException(403, "x")).problem);
        assertEquals(ServerReach.Problem.UNEXPECTED, SyncStatus.failure(new Net.ResponseException(500, "x")).problem);
        assertEquals(ServerReach.Problem.UNEXPECTED, SyncStatus.failure(new JSONException("x")).problem);
        assertEquals(ServerReach.Problem.UNREACHABLE, SyncStatus.failure(new SocketTimeoutException()).problem);
        installTailscale();
        MainActivity activity = paired(OVERLAY);
        result(OVERLAY, SyncStatus.failure(new Net.ResponseException(401, "x")));
        after(3);
        shows(activity, R.string.reach_refused_title, R.string.reach_refused);
        assertNull(action(activity, R.string.open_tailscale));
    }

    @Test public void turningTheVpnOnRecoversWithoutPairingAgain() throws Exception {
        installTailscale();
        MainActivity activity = paired(OVERLAY);
        result(OVERLAY, SyncStatus.disconnected());
        after(3);
        shows(activity, R.string.reach_tailscale_title);
        network(NetworkCapabilities.TRANSPORT_VPN);
        after(3);
        shows(activity, R.string.checking_your_sync);
        hides(activity, R.string.reach_tailscale_title);
        result(OVERLAY, answer(true));
        after(3);
        shows(activity, R.string.up_to_date, R.string.online);
        hides(activity, R.string.checking_your_sync, R.string.not_confirmed);
        assertEquals("fixture", prefs.getString("token", null));
        // The recheck is bounded too: a VPN that does not help is explained, not left as checking.
        network(NetworkCapabilities.TRANSPORT_CELLULAR);
        result(OVERLAY, SyncStatus.disconnected());
        network(NetworkCapabilities.TRANSPORT_VPN);
        after(35);
        shows(activity, R.string.reach_vpn_on);
        assertTrue("earlier folder stays listed", text(activity).contains("Documents"));
    }

    @Test public void aLaptopThatIsOffIsNotAServerProblem() throws Exception {
        MainActivity activity = paired(OVERLAY);
        result(OVERLAY, answer(false));
        after(3);
        shows(activity, R.string.offline);
        assertTrue(text(activity).contains("Waiting for laptop"));
        hides(activity, R.string.not_confirmed, R.string.reach_server_title, R.string.checking_your_sync);
    }

    @Test public void retryAndReturningToTheAppAskForAFreshCheck() {
        MainActivity activity = paired(PUBLIC);
        assertEquals("dev.syncslop.reporter.REFRESH_STATUS", shadowOf((android.app.Application) app).getNextStartedService().getAction());
        result(PUBLIC, SyncStatus.disconnected());
        after(3);
        while (shadowOf((android.app.Application) app).getNextStartedService() != null) { }
        action(activity, R.string.try_again).performClick();
        assertEquals("dev.syncslop.reporter.REFRESH_STATUS", shadowOf((android.app.Application) app).getNextStartedService().getAction());
        after(6);
        shows(activity, R.string.checking_now);
        result(PUBLIC, SyncStatus.disconnected());
        after(3);
        hides(activity, R.string.checking_now);
    }

    @Test public void pausedMonitoringOffersToStartIt() {
        prefs.edit().putString("server", OVERLAY).putString("token", "fixture").putBoolean("enabled", false).commit();
        MainActivity activity = Robolectric.buildActivity(MainActivity.class).setup().visible().get();
        after(3);
        shows(activity, R.string.reach_paused_title, R.string.start_reporting);
        hides(activity, R.string.checking_your_sync);
    }

    @Test public void theFoldersTabExplainsTheSameProblem() {
        prefs.edit().putBoolean("peer_enabled", true).putString("peer_overview", "{\"stopped\":true}").commit();
        MainActivity activity = paired(OVERLAY);
        result(OVERLAY, SyncStatus.disconnected());
        activity.showPeerScreen("folders");
        after(3);
        shows(activity, R.string.reach_server_title, R.string.reach_vpn_off, R.string.try_again);
        hides(activity, R.string.checking_folders);
    }

    @Test public void theServiceChecksAgainWhenTheConnectionChanges() throws Exception {
        // No pairing: the check itself is skipped, so no network is used here.
        ReportService service = Robolectric.buildService(ReportService.class).create().get();
        try {
            ConnectivityManager manager = app.getSystemService(ConnectivityManager.class);
            assertFalse("the service watches this app's network", shadowOf(manager).getNetworkCallbacks().isEmpty());
            service.connectionChanged(manager.getActiveNetwork(), ServerReach.Link.VPN);
            java.util.concurrent.ScheduledFuture<?> check = org.robolectric.util.ReflectionHelpers.getField(service, "networkCheck");
            assertNotNull(check);
            service.connectionChanged(manager.getActiveNetwork(), ServerReach.Link.VPN);
            assertSame("signal changes on the same network do not repeat it", check,
                    org.robolectric.util.ReflectionHelpers.getField(service, "networkCheck"));
            check.get(5, java.util.concurrent.TimeUnit.SECONDS);
        } finally { service.onDestroy(); }
    }

    @Test @Config(qualifiers = "b+es+419-w360dp-h780dp-xhdpi")
    public void spanishFitsAtDoubleFontScale() throws Exception {
        RuntimeEnvironment.setFontScale(2f);
        installTailscale();
        MainActivity activity = paired(OVERLAY);
        result(OVERLAY, SyncStatus.disconnected());
        after(3);
        assertTrue(text(activity).toString(), text(activity).contains(activity.getString(R.string.reach_tailscale_title)));
        assertNotEquals("translated", ConflictScreensTest.english(activity).getString(R.string.reach_tailscale_title),
                activity.getString(R.string.reach_tailscale_title));
        assertNotNull(action(activity, R.string.open_tailscale));
        for (TextView view : views(activity)) {
            Layout layout = view.getLayout();
            if (layout == null || view.getText().length() == 0) continue;
            int last = layout.getLineCount() - 1;
            assertEquals("cut: " + view.getText(), view.getText().length(), layout.getLineEnd(last));
            assertEquals("ellipsized: " + view.getText(), 0, layout.getEllipsisCount(last));
        }
        DockRenderTest.render(activity, "reach-es-font200");
    }
}
