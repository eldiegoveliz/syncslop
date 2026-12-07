package dev.syncslop.reporter;

import org.json.JSONObject;
import java.nio.charset.StandardCharsets;
import java.util.Base64;

public final class VerifyPairingCode {
    static void require(boolean value) { if (!value) throw new AssertionError(); }
    static String encode(JSONObject value) {
        return "syncslop1:" + Base64.getUrlEncoder().withoutPadding().encodeToString(value.toString().getBytes(StandardCharsets.UTF_8));
    }
    static void rejected(String text) {
        try { PairingCode.read(text); throw new AssertionError("Unexpected code acceptance"); }
        catch (IllegalArgumentException expected) { }
    }
    public static void main(String[] args) throws Exception {
        JSONObject value = new JSONObject().put("version", 1).put("kind", "invite")
                .put("ticket", "0123456789abcdef0123456789abcdef").put("device_name", "Mamá · teléfono")
                .put("expires", System.currentTimeMillis() / 1000 + 600);
        PairingCode invite = PairingCode.read(" \n" + encode(value) + "\n");
        require("invite".equals(invite.kind) && invite.name.equals("Mamá · teléfono") && !invite.expired());
        value.put("kind", "reply");
        require("reply".equals(PairingCode.read(encode(value)).kind));
        value.put("expires", System.currentTimeMillis() / 1000 - 1);
        require(PairingCode.read(encode(value)).expired());
        value.put("expires", System.currentTimeMillis() / 1000 + 10000);
        require(PairingCode.read(encode(value)).expired());
        value.put("kind", "login"); rejected(encode(value));
        value.put("kind", "invite").put("device_name", "Misleading\nname"); rejected(encode(value));
        rejected("syncslop1:bad"); rejected("http://127.0.0.1:1234/#ticket=fixture");
        rejected(encode(new JSONObject().put("version", 1)));
        rejected(encode(value) + "\nmore text");
        require(PairingCode.browserTicket("http://127.0.0.1:1234/#ticket=fixture"));
        require(PairingCode.browserTicket("http://127.0.0.1:1234/#login=fixture"));
        require(!PairingCode.browserTicket(invite.text));
        require(PairingCode.looksLike(invite.text) && !PairingCode.looksLike("ordinary shared text"));
        System.out.println("Pairing code routing, Unicode, malformed input, expiry and private browser links verified");
    }
}
