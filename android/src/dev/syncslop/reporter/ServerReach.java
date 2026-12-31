package dev.syncslop.reporter;

import android.content.Context;
import android.content.Intent;
import android.net.ConnectivityManager;
import android.net.Network;
import android.net.NetworkCapabilities;
import java.net.URI;
import java.util.Locale;

/**
 * Explains a sync check that got no usable answer, from facts this phone has: what failed, whether
 * this app has a network and an active VPN, and what kind of address the server uses.
 * It never says why the server is silent, only what is known and what to try.
 */
final class ServerReach {
    /** Why there is no confirmed status. NONE means there is no problem to explain. */
    enum Problem {NONE, CHECKING, UNREACHABLE, REFUSED, UNEXPECTED, PAUSED}

    /** This app's current network. UNKNOWN when Android does not say. */
    enum Link {UNKNOWN, OFFLINE, DIRECT, VPN}

    static final String TAILSCALE = "com.tailscale.ipn";

    final String title, detail;
    /** The Tailscale app is installed and connecting it is a likely fix. */
    final boolean offerTailscale;

    private ServerReach(Context context, int title, int detail, boolean offerTailscale) {
        this.title = context.getString(title);
        this.detail = context.getString(detail);
        this.offerTailscale = offerTailscale;
    }

    static ServerReach explain(Context context, Problem problem, String server, Link link) {
        switch (problem) {
            case REFUSED: return new ServerReach(context, R.string.reach_refused_title, R.string.reach_refused, false);
            case UNEXPECTED: return new ServerReach(context, R.string.reach_unexpected_title, R.string.reach_unexpected, false);
            case PAUSED: return new ServerReach(context, R.string.reach_paused_title, R.string.reach_paused, false);
            default: break;
        }
        if (link == Link.OFFLINE) return new ServerReach(context, R.string.reach_offline_title, R.string.reach_offline, false);
        if (link == Link.VPN) return new ServerReach(context, R.string.reach_server_title, R.string.reach_vpn_on, false);
        if (link == Link.DIRECT && overlay(server)) {
            if (tailscale(context) != null)
                return new ServerReach(context, R.string.reach_tailscale_title, R.string.reach_tailscale, true);
            return new ServerReach(context, R.string.reach_server_title, R.string.reach_vpn_off, false);
        }
        return new ServerReach(context, R.string.reach_server_title, R.string.reach_server, false);
    }

    /** Addresses that only a private overlay such as Tailscale normally carries. */
    static boolean overlay(String server) {
        try {
            String host = new URI(server).getHost();
            if (host == null) return false;
            host = host.toLowerCase(Locale.ROOT);
            return host.matches("100\\.(6[4-9]|[7-9][0-9]|1[01][0-9]|12[0-7])\\.[0-9]{1,3}\\.[0-9]{1,3}")
                    || host.endsWith(".ts.net") || host.startsWith("[fd7a:115c:a1e0:");
        } catch (Exception invalid) {
            return false;
        }
    }

    static Link link(Context context) {
        try {
            ConnectivityManager manager = (ConnectivityManager) context.getSystemService(Context.CONNECTIVITY_SERVICE);
            Network network = manager.getActiveNetwork();
            if (network == null) return Link.OFFLINE;
            NetworkCapabilities capabilities = manager.getNetworkCapabilities(network);
            if (capabilities == null) return Link.UNKNOWN;
            return capabilities.hasTransport(NetworkCapabilities.TRANSPORT_VPN) ? Link.VPN : Link.DIRECT;
        } catch (RuntimeException unavailable) {
            return Link.UNKNOWN;
        }
    }

    /** Opens the Tailscale app, or null when it is not installed. */
    static Intent tailscale(Context context) {
        return context.getPackageManager().getLaunchIntentForPackage(TAILSCALE);
    }
}
