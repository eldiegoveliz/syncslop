package dev.syncslop.reporter;

import android.app.Application;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.PackageInfo;
import android.os.Bundle;
import android.os.Looper;
import android.view.View;
import java.io.ByteArrayOutputStream;
import java.io.DataInputStream;
import java.io.InputStream;
import java.net.Socket;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.util.Arrays;
import java.util.Base64;
import java.util.List;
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
 * The signed worker in the APK installs through Termux after an app update or on launch.
 * No server, dashboard or diagnostic sharing is involved; results come back as fixed fields.
 */
@RunWith(RobolectricTestRunner.class)
@Config(sdk = 34, qualifiers = "w393dp-h852dp-xxhdpi")
@LooperMode(LooperMode.Mode.PAUSED)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
public class WorkerInstallTest {
    private Application app;
    private SharedPreferences prefs;
    private String sha;
    private int bundledVersion;

    @Before public void reset() throws Exception {
        app = RuntimeEnvironment.getApplication();
        prefs = ReportService.prefs(app);
        prefs.edit().clear().commit();
        JSONObject release = WorkerTermuxInstall.bundled(app);
        sha = release.getString("sha256");
        bundledVersion = release.getInt("agent_version");
        DockRenderTest.OUT.mkdirs();
    }

    private void termux(String version) {
        PackageInfo info = new PackageInfo();
        info.packageName = "com.termux";
        info.versionName = version;
        shadowOf(app.getPackageManager()).installPackage(info);
    }

    private void ready() {
        termux("0.118.1");
        shadowOf(app).grantPermissions(WorkerTermuxInstall.PERMISSION);
        // Offline server, diagnostics never enabled.
        prefs.edit().putString("server", "https://offline.invalid").putString("token", "token-fixture").commit();
        assertFalse(DiagnosticConsent.allowed(prefs));
    }

    private Intent started() {
        Intent intent = shadowOf(app).getNextStartedService();
        while (intent != null && !"com.termux.RUN_COMMAND".equals(intent.getAction())) intent = shadowOf(app).getNextStartedService();
        return intent;
    }

    private static byte[] read(InputStream input) throws Exception {
        ByteArrayOutputStream out = new ByteArrayOutputStream();
        byte[] buffer = new byte[8192];
        int n;
        while ((n = input.read(buffer)) != -1) out.write(buffer, 0, n);
        return out.toByteArray();
    }

    private byte[] asset(String name) throws Exception {
        try (InputStream input = app.getAssets().open(name)) { return read(input); }
    }

    private static Bundle result(String stdout) {
        Bundle value = new Bundle();
        value.putInt("exitCode", 0);
        value.putInt("err", -1);
        value.putString("stdout", stdout);
        return value;
    }

    private void deliver(Bundle value) {
        Intent intent = new Intent(app, WorkerInstallResult.class).putExtra("worker_sha256", sha).putExtra("result", value);
        new WorkerInstallResult().onReceive(app, intent);
    }

    private static String installed(String outcome, int version, boolean running, boolean desired, boolean capable) {
        return "{\"worker_install\":{\"result\":\"" + outcome + "\",\"previous_version\":28,\"agent_version\":" + version
                + ",\"running\":" + running + ",\"desired\":" + desired + ",\"conflict_copy\":" + capable + "}}";
    }

    @Test public void bundledWorkerIsTheSignedV32OrNewer() throws Exception {
        assertTrue(bundledVersion >= 32);
        byte[] zip = asset("worker_agent.zip");
        String digest = String.format("%064x", new java.math.BigInteger(1, MessageDigest.getInstance("SHA-256").digest(zip)));
        assertEquals(sha, digest);
        assertTrue(new String(asset("device_manager.py"), StandardCharsets.UTF_8).contains("def install_local("));
    }

    @Test public void installsOfflineWithoutDiagnosticsOverLoopback() throws Exception {
        ready();
        assertTrue(WorkerTermuxInstall.maybe(app, false));
        Intent command = started();
        assertNotNull(command);
        assertEquals("com.termux", command.getComponent().getPackageName());
        String[] arguments = command.getStringArrayExtra("com.termux.RUN_COMMAND_ARGUMENTS");
        assertArrayEquals(new String[]{"-B", "-c", WorkerTermuxInstall.PROGRAM}, arguments);
        assertTrue(command.getBooleanExtra("com.termux.RUN_COMMAND_BACKGROUND", false));
        assertEquals("running", prefs.getString("worker_install_state", ""));
        // The bundle never crosses Binder: stdin only names the loopback transfer.
        String stdin = command.getStringExtra("com.termux.RUN_COMMAND_STDIN");
        assertTrue(stdin.length() < 1024);
        JSONObject transfer = new JSONObject(stdin).getJSONObject("transfer");
        byte[] body;
        try (Socket socket = new Socket("127.0.0.1", transfer.getInt("port"))) {
            socket.getOutputStream().write(transfer.getString("token").getBytes(StandardCharsets.US_ASCII));
            body = new byte[transfer.getInt("size")];
            new DataInputStream(socket.getInputStream()).readFully(body);
        }
        assertArrayEquals(Base64.getDecoder().decode(transfer.getString("sha256")), MessageDigest.getInstance("SHA-256").digest(body));
        JSONObject payload = new JSONObject(new String(body, StandardCharsets.UTF_8));
        assertArrayEquals(asset("worker_agent.zip"), Base64.getDecoder().decode(payload.getString("bundle")));
        assertArrayEquals(asset("device_manager.py"), Base64.getDecoder().decode(payload.getString("manager")));
        assertEquals(new JSONObject(new String(asset("worker_agent.json"), StandardCharsets.UTF_8)).toString(), payload.getJSONObject("metadata").toString());
        assertEquals(new JSONObject(new String(asset("release_key.json"), StandardCharsets.UTF_8)).toString(), payload.getJSONObject("public_key").toString());
        assertEquals("https://offline.invalid", payload.getString("server"));
        assertFalse("one install at a time", WorkerTermuxInstall.maybe(app, true));
    }

    @Test public void settledBundleIsNotInstalledAgain() throws Exception {
        ready();
        assertTrue(WorkerTermuxInstall.maybe(app, false));
        started();
        deliver(result(installed("installed", bundledVersion, true, true, true)));
        assertEquals("installed", prefs.getString("worker_install_state", ""));
        assertEquals(sha, prefs.getString("worker_install_done", ""));
        assertEquals(28, prefs.getInt("worker_install_previous", 0));
        assertEquals(0, prefs.getLong("worker_install_running_until", -1));
        assertFalse(WorkerTermuxInstall.maybe(app, false));
        assertEquals("only the keeper follows", WorkerTermuxInstall.KEEPER, program(started()));
        assertNull(started());
    }

    private void settle(String outcome, boolean running, boolean desired) {
        WorkerTermuxInstall.maybe(app, true);
        while (started() != null) { }
        deliver(result(installed(outcome, bundledVersion, running, desired, true)));
    }

    private static String program(Intent command) {
        return command.getStringArrayExtra("com.termux.RUN_COMMAND_ARGUMENTS")[2];
    }

    private JSONObject payload(Intent command) throws Exception {
        JSONObject transfer = new JSONObject(command.getStringExtra("com.termux.RUN_COMMAND_STDIN")).getJSONObject("transfer");
        try (Socket socket = new Socket("127.0.0.1", transfer.getInt("port"))) {
            socket.getOutputStream().write(transfer.getString("token").getBytes(StandardCharsets.US_ASCII));
            byte[] body = new byte[transfer.getInt("size")];
            new DataInputStream(socket.getInputStream()).readFully(body);
            return new JSONObject(new String(body, StandardCharsets.UTF_8));
        }
    }

    @Test public void runningWorkerGetsAKeeperSoTermuxStaysAlive() {
        ready();
        settle("current", true, true);
        Intent keeper = started();
        assertNotNull(keeper);
        assertEquals(WorkerTermuxInstall.KEEPER, program(keeper));
        assertEquals("https://offline.invalid", keeper.getStringArrayExtra("com.termux.RUN_COMMAND_ARGUMENTS")[3]);
        assertTrue(keeper.getBooleanExtra("com.termux.RUN_COMMAND_BACKGROUND", false));
        settle("current", false, false);
        assertNull("a paused worker is not kept", started());
    }

    @Test public void settledWorkerIsCheckedAgainInTheBackgroundAndOnOpen() throws Exception {
        ready();
        settle("current", true, true);
        started();
        assertFalse(WorkerTermuxInstall.opened(app));
        long now = System.currentTimeMillis();
        assertTrue(prefs.getLong("worker_check_at", 0) > now + WorkerTermuxInstall.CHECK_EVERY - 60000);
        prefs.edit().putLong("worker_install_at", now - WorkerTermuxInstall.CHECK_ON_OPEN).commit();
        assertFalse("the background check waits its turn", WorkerTermuxInstall.maybe(app, false));
        assertTrue("opening the app looks right away", WorkerTermuxInstall.opened(app));
        assertFalse("a routine check never ends a pause", payload(started()).getBoolean("start"));
        assertEquals("nothing flickers on screen", "current", prefs.getString("worker_install_state", ""));
        deliver(result("{\"worker_install\":{\"result\":\"busy\"}}"));
        assertEquals("current", prefs.getString("worker_install_state", ""));
        prefs.edit().putLong("worker_check_at", now - 1).commit();
        assertTrue(WorkerTermuxInstall.maybe(app, false));
        deliver(result(installed("current", bundledVersion, false, true, true)));
        assertEquals("failed", prefs.getString("worker_install_state", ""));
        assertEquals("stopped", prefs.getString("worker_install_reason", ""));
        assertFalse(WorkerTermuxInstall.maybe(app, false));
    }

    @Test public void rebootChecksWithoutWaiting() {
        ready();
        settle("current", true, true);
        prefs.edit().putLong("worker_install_running_until", System.currentTimeMillis() + 60000).commit();
        assertFalse(WorkerTermuxInstall.maybe(app, false));
        new BootReceiver().onReceive(app, new Intent(Intent.ACTION_BOOT_COMPLETED));
        assertTrue(WorkerTermuxInstall.maybe(app, false));
    }

    @Test public void deadCheckIsNotCalledAnUpdate() {
        ready();
        settle("current", true, true);
        WorkerTermuxInstall.maybe(app, true);
        Bundle dead = new Bundle();
        dead.putInt("exitCode", 137);
        dead.putInt("err", -1);
        deliver(dead);
        assertEquals("check", prefs.getString("worker_install_reason", ""));
        assertTrue(prefs.getLong("worker_check_at", 0) <= System.currentTimeMillis() + WorkerTermuxInstall.RETRY_DIED);
    }

    @Test public void pausedAndStoppedWorkersStartFromTheirRow() throws Exception {
        ready();
        prefs.edit().putString(AppAppearance.THEME_KEY, "light").commit();
        settle("current", false, false);
        MainActivity activity = devices();
        while (started() != null) { }
        View root = activity.findViewById(android.R.id.content);
        assertTrue(ConflictScreensTest.texts(root).contains(activity.getString(R.string.worker_paused)));
        DockRenderTest.render(activity, "worker-paused");
        ((View) ConflictScreensTest.withText(root, activity.getString(R.string.worker_paused_hint)).getParent()).performClick();
        shadowOf(Looper.getMainLooper()).idle();
        assertTrue(payload(started()).getBoolean("start"));
        assertTrue(ConflictScreensTest.texts(root).contains(activity.getString(R.string.worker_starting)));
        deliver(result(installed("current", bundledVersion, false, true, true)));
        shadowOf(Looper.getMainLooper()).idle();
        assertTrue(ConflictScreensTest.texts(root).contains(activity.getString(R.string.worker_stopped)));
        DockRenderTest.render(activity, "worker-stopped");
        ((View) ConflictScreensTest.withText(root, activity.getString(R.string.worker_reason_stopped)).getParent()).performClick();
        assertTrue(payload(started()).getBoolean("start"));
        deliver(result(installed("current", bundledVersion, true, true, true)));
        shadowOf(Looper.getMainLooper()).idle();
        assertTrue(ConflictScreensTest.texts(root).contains(activity.getString(R.string.worker_check_hint)));
        DockRenderTest.render(activity, "worker-running");
    }

    @Test public void newerWorkerIsLeftAlone() {
        ready();
        WorkerTermuxInstall.maybe(app, false);
        deliver(result(installed("current", bundledVersion + 5, true, true, true)));
        assertEquals("current", prefs.getString("worker_install_state", ""));
        assertEquals(bundledVersion + 5, prefs.getInt("worker_install_version", 0));
        assertEquals(sha, prefs.getString("worker_install_done", ""));
    }

    @Test public void pausedWorkerStaysPausedAndCounts() {
        ready();
        WorkerTermuxInstall.maybe(app, false);
        deliver(result(installed("installed", bundledVersion, false, false, true)));
        assertEquals("installed", prefs.getString("worker_install_state", ""));
    }

    @Test public void olderOrIncapableWorkerIsAFailureWithRetry() {
        ready();
        WorkerTermuxInstall.maybe(app, false);
        deliver(result(installed("current", bundledVersion - 1, true, true, false)));
        assertEquals("failed", prefs.getString("worker_install_state", ""));
        assertEquals("verify", prefs.getString("worker_install_reason", ""));
        assertEquals("", prefs.getString("worker_install_done", ""));
        assertFalse("waits before an automatic retry", WorkerTermuxInstall.maybe(app, false));
        assertTrue("the in-app retry runs now", WorkerTermuxInstall.maybe(app, true));
    }

    @Test public void rollbackAndBadSignatureReportFixedReasonsOnly() {
        ready();
        WorkerTermuxInstall.maybe(app, false);
        deliver(result("{\"worker_error\":\"ValueError\",\"worker_reason\":\"start\",\"worker_stage\":\"install\",\"worker_line\":507}"));
        assertEquals("start", prefs.getString("worker_install_reason", ""));
        WorkerTermuxInstall.maybe(app, true);
        deliver(result("{\"worker_error\":\"ValueError\",\"worker_reason\":\"signed_release\"}"));
        assertEquals("signed_release", prefs.getString("worker_install_reason", ""));
        WorkerTermuxInstall.maybe(app, true);
        deliver(result("{\"worker_error\":\"ValueError\",\"worker_reason\":\"/home/secret path\"}"));
        assertEquals("setup", prefs.getString("worker_install_reason", ""));
        String secret = "TEST_CREDENTIAL_DO_NOT_PERSIST";
        Bundle failed = new Bundle();
        failed.putInt("exitCode", 1);
        failed.putInt("err", -1);
        failed.putString("stderr", "ValueError: " + secret);
        failed.putString("stdout", secret);
        WorkerTermuxInstall.maybe(app, true);
        deliver(failed);
        assertEquals("exit", prefs.getString("worker_install_reason", ""));
        assertTrue("a killed installer is retried on the next launch within a minute",
                prefs.getLong("worker_install_next_at", 0) <= System.currentTimeMillis() + WorkerTermuxInstall.RETRY_DIED);
        assertFalse(prefs.getAll().toString().contains(secret));
    }

    @Test public void busyAndAbsentWaitWithoutAttention() {
        ready();
        WorkerTermuxInstall.maybe(app, false);
        deliver(result("{\"worker_install\":{\"result\":\"busy\"}}"));
        assertEquals("busy", prefs.getString("worker_install_state", ""));
        WorkerTermuxInstall.maybe(app, true);
        deliver(result("{\"worker_install\":{\"result\":\"absent\"}}"));
        assertEquals("absent", prefs.getString("worker_install_state", ""));
        assertTrue(prefs.getLong("worker_install_next_at", 0) > System.currentTimeMillis() + 60 * 60 * 1000L);
        assertFalse(WorkerTermuxInstall.maybe(app, false));
    }

    @Test public void missingPermissionOrTermuxRunsNothing() {
        prefs.edit().putString("server", "https://offline.invalid").putString("token", "token-fixture").commit();
        assertFalse(WorkerTermuxInstall.maybe(app, false));
        assertEquals("termux_missing", prefs.getString("worker_install_state", ""));
        termux("0.108.0");
        assertFalse(WorkerTermuxInstall.maybe(app, false));
        assertEquals("termux_old", prefs.getString("worker_install_state", ""));
        termux("0.118.1");
        assertFalse(WorkerTermuxInstall.maybe(app, false));
        assertEquals("permission", prefs.getString("worker_install_state", ""));
        assertNull(started());
    }

    @Test public void standaloneOnlyPhoneIsUntouched() {
        termux("0.118.1");
        shadowOf(app).grantPermissions(WorkerTermuxInstall.PERMISSION);
        prefs.edit().putBoolean("peer_enabled", true).commit();
        assertFalse(WorkerTermuxInstall.maybe(app, false));
        assertNull(started());
        assertFalse(prefs.contains("worker_install_state"));
    }

    @Test public void appUpdateStartsTheInstall() {
        ready();
        new BootReceiver().onReceive(app, new Intent(Intent.ACTION_MY_PACKAGE_REPLACED));
        assertNotNull(started());
        assertEquals("running", prefs.getString("worker_install_state", ""));
    }

    private MainActivity devices() throws Exception {
        SyncStatus.Feed feed = org.robolectric.util.ReflectionHelpers.getStaticField(ReportService.class, "syncFeed");
        feed.accept("https://offline.invalid", "token-fixture", ConflictScreensTest.status(), android.os.SystemClock.elapsedRealtime());
        MainActivity activity = Robolectric.buildActivity(MainActivity.class).setup().visible().get();
        shadowOf(Looper.getMainLooper()).idle();
        activity.showPeerScreen("devices");
        shadowOf(Looper.getMainLooper()).idle();
        return activity;
    }

    @Test public void devicesScreenShowsVersionAfterLaunchInstall() throws Exception {
        ready();
        prefs.edit().putString(AppAppearance.THEME_KEY, "light").commit();
        MainActivity activity = devices();
        assertNotNull("launch started the install", started());
        deliver(result(installed("installed", bundledVersion, true, true, true)));
        shadowOf(Looper.getMainLooper()).idle();
        View root = activity.findViewById(android.R.id.content);
        List<String> text = ConflictScreensTest.texts(root);
        assertTrue(text.toString(), text.contains(activity.getString(R.string.phone_sync_worker)));
        assertTrue(text.contains(activity.getString(R.string.worker_version, bundledVersion)));
        assertTrue(text.contains(activity.getString(R.string.worker_updated, 28)));
        DockRenderTest.render(activity, "worker-installed");
    }

    @Test public void failedInstallOffersRetryThatAsksForTermuxAccess() throws Exception {
        termux("0.118.1");
        prefs.edit().putString("server", "https://offline.invalid").putString("token", "token-fixture")
                .putString(AppAppearance.THEME_KEY, "light").commit();
        MainActivity activity = devices();
        View root = activity.findViewById(android.R.id.content);
        assertTrue(ConflictScreensTest.texts(root).contains(activity.getString(R.string.worker_access_needed)));
        View row = ConflictScreensTest.withText(root, activity.getString(R.string.worker_permission));
        assertNotNull(row);
        ((View) row.getParent()).performClick();
        shadowOf(Looper.getMainLooper()).idle();
        assertTrue(Arrays.asList(shadowOf(activity).getLastRequestedPermission().requestedPermissions)
                .contains(WorkerTermuxInstall.PERMISSION));
        shadowOf(app).grantPermissions(WorkerTermuxInstall.PERMISSION);
        activity.onRequestPermissionsResult(21, new String[]{WorkerTermuxInstall.PERMISSION},
                new int[]{android.content.pm.PackageManager.PERMISSION_GRANTED});
        assertNotNull("retry runs once access is granted", started());
        deliver(result("{\"worker_error\":\"ValueError\",\"worker_reason\":\"start\"}"));
        shadowOf(Looper.getMainLooper()).idle();
        List<String> text = ConflictScreensTest.texts(root);
        assertTrue(text.contains(activity.getString(R.string.worker_failed)));
        assertTrue(text.contains(activity.getString(R.string.worker_reason_start)));
        DockRenderTest.render(activity, "worker-failed");
    }
}
