package dev.syncslop.reporter;

import java.io.IOException;
import java.net.URI;

/** One HTTP(S) origin; schemes, credentials and effective ports are checked together. */
final class EmbeddedOrigin {
    private final URI origin;
    private EmbeddedOrigin(URI origin) { this.origin = origin; }

    static EmbeddedOrigin coordinator(String initial, String configured) throws Exception {
        EmbeddedOrigin policy = new EmbeddedOrigin(new URI(Net.server(configured)));
        if (!policy.allows(initial)) throw new IOException("Invalid dashboard address");
        return policy;
    }
    static EmbeddedOrigin peer(String initial) throws Exception {
        URI uri = new URI(initial);
        if (!"http".equals(uri.getScheme()) || !"127.0.0.1".equals(uri.getHost())
                || uri.getPort() < 1 || uri.getPort() > 65535 || uri.getUserInfo() != null
                || uri.getRawQuery() != null || !("/".equals(uri.getRawPath()) || "".equals(uri.getRawPath()))
                || uri.getRawFragment() == null || !uri.getRawFragment().matches(
                        "ticket=[0-9a-f]{64}&view=recovery(?:&[A-Za-z]+=[A-Za-z0-9]+)*"))
            throw new IOException("Invalid local review address");
        return new EmbeddedOrigin(uri);
    }
    boolean allows(String address) {
        try {
            URI uri = new URI(address);
            return uri.getUserInfo() == null && uri.getHost() != null
                    && origin.getScheme().equals(uri.getScheme()) && origin.getHost().equalsIgnoreCase(uri.getHost())
                    && port(origin) == port(uri);
        } catch (Exception invalid) { return false; }
    }
    private static int port(URI uri) {
        return uri.getPort() == -1 ? ("https".equals(uri.getScheme()) ? 443 : 80) : uri.getPort();
    }
}
