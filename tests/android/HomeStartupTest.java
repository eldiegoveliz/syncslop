package dev.syncslop.reporter;

import android.content.SharedPreferences;
import android.view.View;
import android.view.ViewGroup;
import android.widget.TextView;
import org.junit.Before;
import org.junit.Test;
import org.junit.runner.RunWith;
import org.robolectric.Robolectric;
import org.robolectric.RobolectricTestRunner;
import org.robolectric.RuntimeEnvironment;
import org.robolectric.annotation.Config;
import org.robolectric.annotation.LooperMode;
import static org.junit.Assert.assertTrue;

@RunWith(RobolectricTestRunner.class)
@Config(sdk = 35, qualifiers = "w360dp-h780dp-mdpi")
@LooperMode(LooperMode.Mode.PAUSED)
public class HomeStartupTest {
    private SharedPreferences prefs;

    @Before public void clearDeviceState() {
        prefs = ReportService.prefs(RuntimeEnvironment.getApplication());
        prefs.edit().clear().commit();
    }

    private boolean containsText(View view, String text) {
        if (view instanceof TextView && ((TextView) view).getText().toString().contains(text)) return true;
        if (view instanceof ViewGroup) {
            ViewGroup group = (ViewGroup) view;
            for (int index = 0; index < group.getChildCount(); index++) {
                if (containsText(group.getChildAt(index), text)) return true;
            }
        }
        return false;
    }

    private void assertPageContains(MainActivity activity, int label) {
        assertTrue(containsText(activity.findViewById(android.R.id.content), activity.getString(label)));
    }

    private MainActivity launch() {
        return Robolectric.buildActivity(MainActivity.class).setup().get();
    }

    @Test public void linkedDashboardOpensAtHome() {
        prefs.edit().putString("token", "fixture").commit();
        assertPageContains(launch(), R.string.deletion_review);
    }

    @Test public void pendingDirectChangesOpenAtHome() {
        prefs.edit().putBoolean("peer_enabled", true)
                .putString("peer_overview", "{\"review_changes\":true}").commit();
        assertPageContains(launch(), R.string.review_file_changes);
    }

    @Test public void newPhoneOffersSetup() {
        assertPageContains(launch(), R.string.setup_this_phone);
    }

    @Test public void installScreenShowsSetupSteps() {
        MainActivity activity = launch();
        activity.showPeerScreen("install");
        assertPageContains(activity, R.string.setupguide_install);
        assertPageContains(activity, R.string.setupguide_ready);
        assertPageContains(activity, R.string.setupguide_steps);
    }

    @Test public void engineFailureOffersRecoveryOnHome() {
        prefs.edit().putBoolean("peer_enabled", true).putBoolean("peer_overview_failed", true).commit();
        prefs.edit().putLong("peer_overview_at", System.currentTimeMillis())
                .putString("peer_start_error", "Fixture start failure").commit();
        MainActivity activity = launch();
        assertPageContains(activity, R.string.recover_engine);
        View page = activity.findViewById(android.R.id.content);
        assertTrue(containsText(page, "Fixture start failure"));
        assertTrue(containsText(page, activity.getString(R.string.recover_hint, activity.getString(R.string.recover_engine))));
    }
}
