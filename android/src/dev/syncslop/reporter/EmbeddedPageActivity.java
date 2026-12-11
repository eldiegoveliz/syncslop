package dev.syncslop.reporter;

import android.app.Activity;
import android.content.Context;
import android.graphics.Bitmap;
import android.net.http.SslError;
import android.os.Bundle;
import android.view.View;
import android.view.WindowInsets;
import android.webkit.CookieManager;
import android.webkit.PermissionRequest;
import android.webkit.SslErrorHandler;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebResourceResponse;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.Button;
import android.widget.LinearLayout;
import android.widget.ProgressBar;
import android.widget.TextView;
import java.io.ByteArrayInputStream;
import java.util.Collections;

/** Existing advanced controls remain inside the app, isolated to their authenticated origin. */
public final class EmbeddedPageActivity extends Activity {
    private WebView web;
    private EmbeddedOrigin origin;
    private TextView status;
    private ProgressBar progress;
    private Button retry;
    private boolean failed;

    @Override protected void attachBaseContext(Context base) { super.attachBaseContext(AppLanguage.localized(base)); }

    @Override public void onCreate(Bundle saved) {
        AppAppearance colors = new AppAppearance(this, ReportService.prefs(this));
        super.onCreate(saved);
        String url = getIntent().getStringExtra("url");
        boolean peer = getIntent().getBooleanExtra("peer", false);
        try {
            origin = peer ? EmbeddedOrigin.peer(url) : EmbeddedOrigin.coordinator(url,
                    ReportService.prefs(this).getString("server", ""));
        } catch (Exception invalid) { finish(); return; }
        // A ticket is single-use. Recreating the activity returns to native controls for a fresh one.
        if (saved != null) { finish(); return; }
        LinearLayout root = new LinearLayout(this); root.setOrientation(LinearLayout.VERTICAL);
        root.setBackgroundColor(colors.paper);
        root.setOnApplyWindowInsetsListener((view, insets) -> {
            if (android.os.Build.VERSION.SDK_INT >= 30) {
                android.graphics.Insets safe = insets.getInsets(WindowInsets.Type.systemBars() | WindowInsets.Type.ime());
                view.setPadding(safe.left, safe.top, safe.right, safe.bottom);
            } else view.setPadding(insets.getSystemWindowInsetLeft(), insets.getSystemWindowInsetTop(),
                    insets.getSystemWindowInsetRight(), insets.getSystemWindowInsetBottom());
            return insets;
        });
        Button close = new Button(this); close.setAllCaps(false); close.setText(R.string.embedded_close);
        close.setTextColor(colors.ink); close.setOnClickListener(v -> finish()); root.addView(close);
        status = new TextView(this); status.setTextColor(colors.ink); status.setTextSize(16);
        status.setPadding(20, 8, 20, 8); status.setAccessibilityLiveRegion(View.ACCESSIBILITY_LIVE_REGION_POLITE);
        root.addView(status);
        progress = new ProgressBar(this, null, android.R.attr.progressBarStyleHorizontal); root.addView(progress);
        retry = new Button(this); retry.setAllCaps(false); retry.setText(R.string.embedded_retry);
        retry.setTextColor(colors.ink); retry.setVisibility(View.GONE);
        retry.setOnClickListener(v -> {
            // Reload the current location only; never reuse the initial one-time login ticket.
            String current = web.getUrl();
            if (current != null && origin.allows(current) && !current.contains("#login=") && !current.contains("#ticket=")) web.reload();
            else finish();
        });
        root.addView(retry);
        try { web = new WebView(this); }
        catch (RuntimeException unavailable) {
            status.setText(R.string.embedded_unavailable); setContentView(root); return;
        }
        WebSettings settings = web.getSettings();
        settings.setJavaScriptEnabled(true); settings.setDomStorageEnabled(true);
        settings.setAllowFileAccess(false); settings.setAllowContentAccess(false);
        settings.setAllowFileAccessFromFileURLs(false); settings.setAllowUniversalAccessFromFileURLs(false);
        settings.setMixedContentMode(WebSettings.MIXED_CONTENT_NEVER_ALLOW);
        settings.setGeolocationEnabled(false); settings.setSupportMultipleWindows(false);
        settings.setJavaScriptCanOpenWindowsAutomatically(false);
        settings.setMediaPlaybackRequiresUserGesture(true);
        settings.setCacheMode(WebSettings.LOAD_NO_CACHE);
        CookieManager.getInstance().setAcceptThirdPartyCookies(web, false);
        web.setWebChromeClient(new WebChromeClient() {
            @Override public void onPermissionRequest(PermissionRequest request) { request.deny(); }
            @Override public void onProgressChanged(WebView view, int value) { progress.setProgress(value); }
        });
        web.setWebViewClient(new WebViewClient() {
            @Override public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
                if (origin.allows(request.getUrl().toString())) return false;
                runOnUiThread(() -> status.setText(R.string.embedded_blocked)); return true;
            }
            @Override public boolean shouldOverrideUrlLoading(WebView view, String address) {
                if (origin.allows(address)) return false;
                status.setText(R.string.embedded_blocked); return true;
            }
            @Override public WebResourceResponse shouldInterceptRequest(WebView view, WebResourceRequest request) {
                if (origin.allows(request.getUrl().toString())) return null;
                return new WebResourceResponse("text/plain", "UTF-8", 403, "Blocked", Collections.emptyMap(),
                        new ByteArrayInputStream(new byte[0]));
            }
            @Override public void onPageStarted(WebView view, String address, Bitmap icon) {
                if (!origin.allows(address)) { view.stopLoading(); showFailure(R.string.embedded_blocked); return; }
                failed = false; retry.setVisibility(View.GONE); progress.setVisibility(View.VISIBLE);
                status.setText(R.string.embedded_loading);
            }
            @Override public void onPageFinished(WebView view, String address) {
                progress.setVisibility(View.GONE);
                if (!failed) status.setText(peer ? R.string.review_file_changes : R.string.open_dashboard);
            }
            @Override public void onReceivedError(WebView view, WebResourceRequest request, WebResourceError error) {
                if (request.isForMainFrame()) showFailure(R.string.embedded_failed);
            }
            @Override public void onReceivedHttpError(WebView view, WebResourceRequest request, WebResourceResponse response) {
                if (request.isForMainFrame()) showFailure(R.string.embedded_failed);
            }
            @Override public void onReceivedSslError(WebView view, SslErrorHandler handler, SslError error) {
                handler.cancel(); showFailure(R.string.embedded_tls_error);
            }
        });
        web.setDownloadListener((address, agent, disposition, type, size) -> status.setText(R.string.embedded_download));
        root.addView(web, new LinearLayout.LayoutParams(-1, 0, 1));
        setContentView(root); web.loadUrl(url);
    }
    private void showFailure(int message) {
        failed = true; status.setText(message); progress.setVisibility(View.GONE); retry.setVisibility(View.VISIBLE);
    }
    @Override public void onBackPressed() {
        if (web != null && web.canGoBack()) web.goBack(); else finish();
    }
    @Override protected void onDestroy() {
        if (web != null) {
            web.stopLoading(); web.setWebChromeClient(null); web.setWebViewClient(new WebViewClient());
            ((android.view.ViewGroup) web.getParent()).removeView(web); web.destroy(); web = null;
        }
        super.onDestroy();
    }
}
