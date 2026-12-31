package dev.syncslop.reporter;

import java.nio.charset.StandardCharsets;
import java.util.Base64;
import org.json.JSONException;
import org.json.JSONObject;
import org.junit.Test;
import org.junit.runner.RunWith;
import org.robolectric.RobolectricTestRunner;
import org.robolectric.annotation.Config;
import static org.junit.Assert.*;

/** Codes and links pasted into the app: what is accepted, and that the panel stays on this phone. */
@RunWith(RobolectricTestRunner.class)
@Config(sdk = 34)
public class PairingCodeTest {
    private static String encode(JSONObject value) {
        return "syncslop1:" + Base64.getUrlEncoder().withoutPadding().encodeToString(value.toString().getBytes(StandardCharsets.UTF_8));
    }

    private static JSONObject invite() throws JSONException {
        return new JSONObject().put("version", 1).put("kind", "invite")
                .put("ticket", "0123456789abcdef0123456789abcdef").put("device_name", "Mamá · teléfono")
                .put("expires", System.currentTimeMillis() / 1000 + 600);
    }

    private static void rejected(String text) {
        assertThrows(text, IllegalArgumentException.class, () -> PairingCode.read(text));
    }

    @Test public void inviteAndReplyAreReadWithTheirDeviceName() throws Exception {
        PairingCode invite = PairingCode.read(" \n" + encode(invite()) + "\n");
        assertEquals("invite", invite.kind);
        assertEquals("Mamá · teléfono", invite.name);
        assertFalse(invite.expired());
        assertEquals("reply", PairingCode.read(encode(invite().put("kind", "reply"))).kind);
        assertTrue(PairingCode.looksLike(invite.text));
        assertFalse(PairingCode.looksLike("ordinary shared text"));
    }

    @Test public void pastAndImplausiblyDistantExpiryCountAsExpired() throws Exception {
        long now = System.currentTimeMillis() / 1000;
        assertTrue(PairingCode.read(encode(invite().put("expires", now - 1))).expired());
        assertTrue(PairingCode.read(encode(invite().put("expires", now + 10000))).expired());
    }

    @Test public void malformedOrMisleadingCodesAreRejected() throws Exception {
        rejected(encode(invite().put("kind", "login")));
        rejected(encode(invite().put("device_name", "Misleading\nname")));
        rejected(encode(new JSONObject().put("version", 1)));
        rejected(encode(invite()) + "\nmore text");
        rejected("syncslop1:bad");
        rejected("http://127.0.0.1:1234/#ticket=fixture");
    }

    @Test public void privateBrowserLinksAreNotPairingCodes() throws Exception {
        assertTrue(PairingCode.browserTicket("http://127.0.0.1:1234/#ticket=fixture"));
        assertTrue(PairingCode.browserTicket("http://127.0.0.1:1234/#login=fixture"));
        assertFalse(PairingCode.browserTicket(encode(invite())));
    }

    @Test public void embeddedPanelAllowsOnlyItsOwnLocalAddress() throws Exception {
        EmbeddedOrigin local = EmbeddedOrigin.peer("http://127.0.0.1:8472/#ticket=" + String.format("%064d", 1) + "&view=recovery");
        assertTrue(local.allows("http://127.0.0.1:8472/api/status"));
        assertFalse(local.allows("http://127.0.0.1:8473/"));
        assertFalse(local.allows("file:///tmp/link"));
        assertFalse(local.allows("https://example.invalid/"));
    }
}
