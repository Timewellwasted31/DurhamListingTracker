package com.durhamlistings.app;

import android.content.Intent;
import android.net.Uri;
import android.net.http.SslError;
import android.os.Bundle;
import android.view.KeyEvent;
import android.webkit.CookieManager;
import android.webkit.JavascriptInterface;
import android.webkit.SslErrorHandler;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;

import androidx.appcompat.app.AppCompatActivity;
import androidx.webkit.ScriptHandler;
import androidx.webkit.WebViewCompat;
import androidx.webkit.WebViewFeature;
import androidx.swiperefreshlayout.widget.SwipeRefreshLayout;

import org.json.JSONArray;
import org.json.JSONObject;

import java.util.Collections;
import java.util.HashMap;
import java.util.Iterator;
import java.util.Map;

public class WebViewActivity extends AppCompatActivity {

    private WebView webView;
    private SwipeRefreshLayout swipeRefresh;
    private String serverUrl;
    // The page showing now, kept for the bridge's calls, which arrive off the main thread
    private volatile String pageUrl = "";
    private String apiKey;
    private String certFp;
    private AppUpdater updater;
    // Scripts that put the computer's site sign-ins in place, by site origin
    private final Map<String, String> signInScripts = new HashMap<>();
    private final Map<String, ScriptHandler> signInHandlers = new HashMap<>();

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        setContentView(R.layout.activity_webview);

        // Only PairActivity starts this screen, always after reaching the server
        serverUrl = getIntent().getStringExtra("server_url");
        apiKey = getIntent().getStringExtra("api_key");
        certFp = getIntent().getStringExtra("cert_fp");

        if (serverUrl == null || apiKey == null) {
            startActivity(new Intent(this, PairActivity.class));
            finish();
            return;
        }

        webView = findViewById(R.id.webView);
        swipeRefresh = findViewById(R.id.swipeRefresh);

        setupWebView();
        setupSwipeRefresh();

        // The key rides in the fragment, which the page reads but the browser never sends
        webView.loadUrl(serverUrl + "/#key=" + Uri.encode(apiKey));

        updater = new AppUpdater(this, serverUrl, apiKey, certFp);
        updater.check(false);
    }

    @Override
    protected void onResume() {
        super.onResume();
        if (updater != null) updater.onResume();
    }

    private void setupWebView() {
        WebSettings settings = webView.getSettings();
        settings.setJavaScriptEnabled(true);
        settings.setDomStorageEnabled(true);
        settings.setLoadWithOverviewMode(true);
        settings.setUseWideViewPort(true);
        settings.setCacheMode(WebSettings.LOAD_DEFAULT);
        // Listing photos come from the listing sites; allow plain-http photos but never scripts
        settings.setMixedContentMode(WebSettings.MIXED_CONTENT_COMPATIBILITY_MODE);
        settings.setAllowFileAccess(false);

        webView.setWebViewClient(new WebViewClient() {
            @Override
            public void onPageStarted(WebView view, String url, android.graphics.Bitmap favicon) {
                pageUrl = url == null ? "" : url;
            }

            @Override
            public void onPageFinished(WebView view, String url) {
                pageUrl = url == null ? "" : url;
                swipeRefresh.setRefreshing(false);
                // Older WebViews can't run a script before the site's own: put the sign-in in
                // place once the page has loaded, then load it again
                String script = signInScripts.get(originOf(pageUrl));
                if (script != null && !WebViewFeature.isFeatureSupported(WebViewFeature.DOCUMENT_START_SCRIPT)) {
                    view.evaluateJavascript(script, applied -> {
                        if ("true".equals(applied)) view.reload();
                    });
                }
            }

            @Override
            public void onReceivedSslError(WebView view, SslErrorHandler handler, SslError error) {
                // The server's certificate is self-signed; accept it only if it is the paired one
                if (ServerLink.matches(error.getCertificate(), certFp)) {
                    handler.proceed();
                } else {
                    handler.cancel();
                }
            }

            @Override
            public void onReceivedError(WebView view, WebResourceRequest request, WebResourceError error) {
                // If the server becomes unreachable, offer a retry; the pairing itself is kept.
                // Failed photos and other sub-resources are left to the page.
                int code = error.getErrorCode();
                if (request.isForMainFrame() && (code == ERROR_CONNECT || code == ERROR_TIMEOUT ||
                        code == ERROR_HOST_LOOKUP)) {
                    ConnectionProblems.add(WebViewActivity.this, serverUrl, "page",
                            "the listings page didn't load: " + error.getDescription(), -1, null);
                    Intent intent = new Intent(WebViewActivity.this, PairActivity.class);
                    intent.putExtra(PairActivity.EXTRA_CONNECTION_LOST, true);
                    startActivity(intent);
                    finish();
                }
            }
        });

        webView.setWebChromeClient(new WebChromeClient());
        webView.addJavascriptInterface(new AppBridge(), "AndroidApp");
    }

    /** Actions the page's connection menu hands to the app, which owns the saved pairing. */
    private final class AppBridge {
        /** How the phone is connected and its own addresses, sent with the page's requests so
         *  the computer can log where each connection came from. Only for the server's page. */
        @JavascriptInterface
        public String network() {
            return pageUrl.startsWith(serverUrl + "/") ? ConnectionProblems.network(WebViewActivity.this) : "";
        }

        /** Open a listing on its site, first putting in place the computer's sign-in for that site
         *  (from /api/site-sign-in; empty when there is none), so it opens signed in. */
        @JavascriptInterface
        public void openSite(String url, String signIn) {
            runOnUiThread(() -> {
                if (!fromServerPage()) return;
                Uri uri = Uri.parse(url == null ? "" : url);
                String host = uri.getHost();
                if (!("https".equals(uri.getScheme()) || "http".equals(uri.getScheme())) || host == null) return;
                try {
                    if (signIn != null && !signIn.isEmpty()) useSignIn(host.toLowerCase(), new JSONObject(signIn));
                } catch (Exception e) {
                    ConnectionProblems.add(WebViewActivity.this, serverUrl, "sign-in",
                            "the site sign-in couldn't be used: " + e.getClass().getSimpleName(), -1, null);
                }
                webView.loadUrl(url);
            });
        }

        @JavascriptInterface
        public void reconnect() {
            runOnUiThread(() -> {
                if (!fromServerPage()) return;
                // PairActivity tries every saved address and keeps the first that answers
                startActivity(new Intent(WebViewActivity.this, PairActivity.class));
                finish();
            });
        }

        /** The paired computers' names and levels of access, for the page's menu. No keys. */
        @JavascriptInterface
        public String computers() {
            // Off the main thread: the page address kept for the bridge, not the WebView's own
            if (!pageUrl.startsWith(serverUrl + "/")) return "[]";
            return Computers.forPage(WebViewActivity.this);
        }

        @JavascriptInterface
        public void switchComputer(String id) {
            runOnUiThread(() -> {
                if (!fromServerPage() || id == null || id.equals(Computers.activeId(WebViewActivity.this))) return;
                if (Computers.activate(WebViewActivity.this, id)) {
                    // PairActivity reaches it at whichever of its addresses answers
                    startActivity(new Intent(WebViewActivity.this, PairActivity.class)
                            .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK | Intent.FLAG_ACTIVITY_CLEAR_TASK));
                    finish();
                }
            });
        }

        /** Pair with another computer, such as one whose listings were shared with you. */
        @JavascriptInterface
        public void addComputer() {
            runOnUiThread(() -> {
                if (!fromServerPage()) return;
                startActivity(new Intent(WebViewActivity.this, PairActivity.class)
                        .putExtra(PairActivity.EXTRA_ADD_COMPUTER, true));
            });
        }

        @JavascriptInterface
        public void checkForUpdate() {
            runOnUiThread(() -> {
                if (fromServerPage()) updater.check(true);
            });
        }

        @JavascriptInterface
        public void disconnect() {
            runOnUiThread(() -> {
                if (!fromServerPage()) return;
                ServerLink.confirmForget(WebViewActivity.this, () -> {
                    webView.clearCache(true);
                    startActivity(new Intent(WebViewActivity.this, PairActivity.class)
                            .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK | Intent.FLAG_ACTIVITY_CLEAR_TASK));
                    finish();
                });
            });
        }
    }

    /** Put a site sign-in in place: its cookies, and its page storage, which a script written
     *  into each of the site's pages before the site's own scripts restores. Each sign-in the
     *  computer sends is restored only once, so a sign-in the site renews on the phone is kept.
     *  Nothing is used unless the listing is on that site. */
    private void useSignIn(String host, JSONObject signIn) throws Exception {
        JSONArray domains = signIn.optJSONArray("domains");
        if (domains == null || !onDomains(host, domains)) return;

        CookieManager cookies = CookieManager.getInstance();
        JSONArray list = signIn.optJSONArray("cookies");
        long now = System.currentTimeMillis() / 1000;
        for (int i = 0; list != null && i < list.length(); i++) {
            JSONObject c = list.getJSONObject(i);
            String domain = c.optString("domain", "");
            String bare = domain.startsWith(".") ? domain.substring(1) : domain;
            if (bare.isEmpty() || !onDomains(bare.toLowerCase(), domains)) continue;
            StringBuilder cookie = new StringBuilder(c.getString("name")).append('=').append(c.optString("value", ""));
            if (domain.startsWith(".")) cookie.append("; Domain=").append(domain);
            cookie.append("; Path=").append(c.optString("path", "/"));
            double expires = c.optDouble("expires", -1);
            if (expires > 0) {
                if (expires <= now) continue;
                cookie.append("; Max-Age=").append((long) expires - now);
            }
            if (c.optBoolean("secure")) cookie.append("; Secure");
            if (c.optBoolean("httpOnly")) cookie.append("; HttpOnly");
            String sameSite = c.optString("sameSite", "");
            if (!sameSite.isEmpty() && !"null".equals(sameSite)) cookie.append("; SameSite=").append(sameSite);
            cookies.setCookie("https://" + bare + "/", cookie.toString());
        }
        cookies.flush();

        JSONObject storage = signIn.optJSONObject("storage");
        for (Iterator<String> it = storage == null ? null : storage.keys(); it != null && it.hasNext(); ) {
            String origin = it.next();
            Uri o = Uri.parse(origin);
            if (!"https".equals(o.getScheme()) || o.getHost() == null
                    || !onDomains(o.getHost().toLowerCase(), domains)) continue;
            String data = storage.getJSONObject(origin).toString();
            String script = "(function(){try{var s=window.localStorage,v='" + Integer.toHexString(data.hashCode())
                    + "';if(s.getItem('dlt-sign-in')===v)return false;var d=" + data
                    + ";for(var k in d)s.setItem(k,d[k]);s.setItem('dlt-sign-in',v);return true;}"
                    + "catch(e){return false;}})();";
            origin = originOf(origin);
            signInScripts.put(origin, script);
            if (WebViewFeature.isFeatureSupported(WebViewFeature.DOCUMENT_START_SCRIPT)) {
                ScriptHandler old = signInHandlers.remove(origin);
                if (old != null) old.remove();
                signInHandlers.put(origin, WebViewCompat.addDocumentStartJavaScript(
                        webView, script, Collections.singleton(origin)));
            }
        }
    }

    private static boolean onDomains(String host, JSONArray domains) {
        for (int i = 0; i < domains.length(); i++) {
            String d = domains.optString(i, "").toLowerCase();
            if (!d.isEmpty() && (host.equals(d) || host.endsWith("." + d))) return true;
        }
        return false;
    }

    /** "https://strata.ca" for any page on it. */
    private static String originOf(String url) {
        Uri u = Uri.parse(url == null ? "" : url);
        if (u.getScheme() == null || u.getHost() == null) return "";
        return u.getScheme() + "://" + u.getHost() + (u.getPort() > 0 ? ":" + u.getPort() : "");
    }

    /** The bridge is only honoured while the paired server's own page is showing. */
    private boolean fromServerPage() {
        String current = webView.getUrl();
        return current != null && current.startsWith(serverUrl + "/");
    }

    private void setupSwipeRefresh() {
        swipeRefresh.setColorSchemeResources(R.color.accent);
        swipeRefresh.setProgressBackgroundColorSchemeResource(R.color.bg_card);
        swipeRefresh.setOnRefreshListener(() -> webView.reload());
    }

    @Override
    public boolean onKeyDown(int keyCode, KeyEvent event) {
        if (keyCode == KeyEvent.KEYCODE_BACK && webView.canGoBack()) {
            webView.goBack();
            return true;
        }
        return super.onKeyDown(keyCode, event);
    }

    @Override
    protected void onDestroy() {
        if (updater != null) updater.close();
        if (webView != null) {
            webView.destroy();
        }
        super.onDestroy();
    }
}
