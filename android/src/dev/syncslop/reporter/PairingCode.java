package dev.syncslop.reporter;

import org.json.JSONObject;
import java.nio.charset.StandardCharsets;
import java.util.Base64;

/** Local display/routing only. The peer still validates identity and proof. */
final class PairingCode {
    final String text, kind, name;
    final long expires;

    private PairingCode(String text, JSONObject value) {
        this.text = text;
        kind = value.optString("kind");
        name = value.optString("device_name", "");
        expires = value.optLong("expires");
    }

    static boolean looksLike(String text) {
        return text != null && text.trim().startsWith("syncslop1:");
    }

    static boolean browserTicket(String text) {
        // Browser credentials must never enter the server clipboard relay or
        // the pairing share sheet. Only the on-device browser consumes them.
        return text != null && (text.contains("#ticket=") || text.contains("#login="));
    }

    static PairingCode read(String text) {
        if (text == null) throw new IllegalArgumentException();
        text = text.trim();
        if (text.length() > 16000 || !text.matches("syncslop1:[A-Za-z0-9_-]+"))
            throw new IllegalArgumentException();
        try {
            JSONObject value = new JSONObject(new String(Base64.getUrlDecoder().decode(text.substring(10)), StandardCharsets.UTF_8));
            PairingCode code = new PairingCode(text, value);
            if (value.optInt("version") != 1 || !("invite".equals(code.kind) || "reply".equals(code.kind))
                    || !value.optString("ticket").matches("[a-f0-9]{32}")
                    || code.name.length() > 64 || code.name.matches("(?s).*[\\p{Cntrl}].*"))
                throw new IllegalArgumentException();
            return code;
        } catch (Exception invalid) { throw new IllegalArgumentException(); }
    }

    boolean expired() {
        long now = System.currentTimeMillis() / 1000;
        return expires <= now || expires > now + 901;
    }
}
