package dev.syncslop.reporter;

import android.content.Context;
import org.junit.Test;
import org.junit.runner.RunWith;
import org.robolectric.RobolectricTestRunner;
import org.robolectric.RuntimeEnvironment;
import org.robolectric.annotation.Config;
import static org.junit.Assert.*;

/** The engine reports scan problems in English; the phone explains them in its own language. */
@RunWith(RobolectricTestRunner.class)
@Config(sdk = 34, qualifiers = "b+es+419")
public class ScanTextTest {
    private final Context context = RuntimeEnvironment.getApplication();

    private void explained(int expected, String shown) {
        assertEquals(context.getString(expected), shown);
        assertNotEquals("translated", ConflictScreensTest.english(context).getString(expected), shown);
    }

    @Test public void scanProblemsGetAdviceInSpanish() {
        explained(R.string.scan_allow_access, AppText.scanHint(context, "[Errno 13] Permission denied"));
        explained(R.string.scan_rename_path, AppText.scanHint(context, "photos/bad:name.jpg: Path is not portable across paired devices"));
        explained(R.string.scan_rename_path, AppText.scanHint(context, "Case-colliding paths require explicit renaming"));
        explained(R.string.scan_wait_for_file, AppText.scanHint(context, "File changed before capture"));
        explained(R.string.scan_reconnect_path, AppText.scanHint(context, "Collection root identity changed"));
        explained(R.string.scan_free_space, AppText.scanHint(context, "Object exceeds configured size limit"));
    }

    @Test public void scanStatesAreTranslatedAndUnknownErrorsStayExact() {
        explained(R.string.scan_retrying_folder, AppText.scanPhase(context, "retrying"));
        explained(R.string.scan_retrying_folder, AppText.status(context, "Retrying folder scan"));
        explained(R.string.scan_open_error_details,
                AppText.status(context, "Open a folder to see the error, affected path, and retry time."));
        assertEquals("exact local OS diagnostic", AppText.status(context, "exact local OS diagnostic"));
    }
}
