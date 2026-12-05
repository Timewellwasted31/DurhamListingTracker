package com.durhamlistings.app;

import android.content.ActivityNotFoundException;
import android.content.Intent;
import android.graphics.Bitmap;
import android.net.Uri;
import android.os.Bundle;
import android.view.View;
import android.webkit.CookieManager;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.ProgressBar;
import android.widget.TextView;
import android.widget.Toast;

import androidx.activity.OnBackPressedCallback;
import androidx.appcompat.app.AppCompatActivity;
import androidx.webkit.WebViewCompat;
import androidx.webkit.WebViewFeature;

import org.json.JSONArray;
import org.json.JSONObject;

import java.util.Collections;
import java.util.HashMap;
import java.util.Iterator;
import java.util.Map;

/** A listing on its site, in a screen of its own above the listings: the bar on top always leads
 *  back to them (where they were left), Back steps back through the site and then returns, and
 *  the computer's sign-in for the site is put in place first so the site opens signed in. */
public class SiteActivity extends AppCompatActivity {

    static final String EXTRA_URL = "url";

    // The sign-in handed over by the listings screen (from /api/site-sign-in), kept out of the
    // Intent: it can be large, and it is only for this app's own process
    private static String pendingSignIn;

    private WebView webView;
    private ProgressBar progress;
    private TextView siteNote;
    // Scripts that put the site's page storage in place, by origin, for WebViews that can't run
    // them before the site's own scripts
    private final Map<String, String> signInScripts = new HashMap<>();

    /** Open a listing's page; signIn is the computer's sign-in for its site, "{}" when the
     *  computer isn't signed in there, or empty when it wasn't asked for. */
    static void open(AppCompatActivity from, String url, String signIn) {
        pendingSignIn = signIn;
        from.startActivity(new Intent(from, SiteActivity.class).putExtra(EXTRA_URL, url));
    }

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        setContentView(R.layout.activity_site);

        String url = getIntent().getStringExtra(EXTRA_URL);
        Uri uri = Uri.parse(url == null ? "" : url);
        if (!("https".equals(uri.getScheme()) || "http".equals(uri.getScheme())) || uri.getHost() == null) {
            finish();
            return;
        }
        String host = uri.getHost().toLowerCase();

        webView = findViewById(R.id.siteWebView);
        progress = findViewById(R.id.siteProgress);
        siteNote = findViewById(R.id.txtSiteNote);
        ((TextView) findViewById(R.id.txtSiteName)).setText(host.startsWith("www.") ? host.substring(4) : host);
        findViewById(R.id.btnBackToListings).setOnClickListener(v -> finish());
        findViewById(R.id.btnOpenInBrowser).setOnClickListener(v -> openInBrowser());

        setupWebView();

        String signIn = pendingSignIn;
        pendingSignIn = null;
        siteNote.setText("");
        if (signIn != null && !signIn.isEmpty()) {
            try {
                JSONObject s = new JSONObject(signIn);
                JSONArray cookies = s.optJSONArray("cookies");
                if (cookies != null && cookies.length() > 0) {
                    useSignIn(host, s);
                    siteNote.setText(getString(R.string.site_signed_in));
                } else {
                    siteNote.setText(getString(R.string.site_computer_not_signed_in));
                }
            } catch (Exception e) {
                siteNote.setText(getString(R.string.site_sign_in_failed));
            }
        }

        getOnBackPressedDispatcher().addCallback(this, new OnBackPressedCallback(true) {
            @Override
            public void handleOnBackPressed() {
                if (webView.canGoBack()) webView.goBack();
                else finish();
            }
        });

        if (savedInstanceState == null || webView.restoreState(savedInstanceState) == null) {
            webView.loadUrl(url);
        }
    }

    private void setupWebView() {
        WebSettings settings = webView.getSettings();
        settings.setJavaScriptEnabled(true);
        settings.setDomStorageEnabled(true);
        settings.setLoadWithOverviewMode(true);
        settings.setUseWideViewPort(true);
        settings.setSupportZoom(true);
        settings.setBuiltInZoomControls(true);
        settings.setDisplayZoomControls(false);
        settings.setAllowFileAccess(false);
        // Sites sign in through other services' frames; a sign-in made here is kept for next time
        CookieManager.getInstance().setAcceptCookie(true);
        CookieManager.getInstance().setAcceptThirdPartyCookies(webView, true);

        webView.setWebViewClient(new WebViewClient() {
            @Override
            public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
                String scheme = request.getUrl().getScheme();
                if ("http".equals(scheme) || "https".equals(scheme)) return false;
                // tel:, mailto:, a map: the phone's own app for it
                try {
                    startActivity(new Intent(Intent.ACTION_VIEW, request.getUrl()));
                } catch (ActivityNotFoundException e) {
                    Toast.makeText(SiteActivity.this, R.string.site_no_app, Toast.LENGTH_SHORT).show();
                }
                return true;
            }

            @Override
            public void onPageStarted(WebView view, String url, Bitmap favicon) {
                progress.setVisibility(View.VISIBLE);
            }

            @Override
            public void onPageFinished(WebView view, String url) {
                progress.setVisibility(View.GONE);
                CookieManager.getInstance().flush();
                // Older WebViews can't run a script before the site's own: put the sign-in in
                // place once the page has loaded, then load it again
                String script = signInScripts.get(originOf(url));
                if (script != null && !WebViewFeature.isFeatureSupported(WebViewFeature.DOCUMENT_START_SCRIPT)) {
                    view.evaluateJavascript(script, applied -> {
                        if ("true".equals(applied)) view.reload();
                    });
                }
            }
        });
        webView.setWebChromeClient(new WebChromeClient() {
            @Override
            public void onProgressChanged(WebView view, int newProgress) {
                progress.setProgress(newProgress);
            }
        });
    }

    private void openInBrowser() {
        String current = webView.getUrl();
        if (current == null) return;
        try {
            startActivity(new Intent(Intent.ACTION_VIEW, Uri.parse(current)));
        } catch (ActivityNotFoundException e) {
            Toast.makeText(this, R.string.site_no_app, Toast.LENGTH_SHORT).show();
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
                WebViewCompat.addDocumentStartJavaScript(webView, script, Collections.singleton(origin));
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

    @Override
    protected void onSaveInstanceState(Bundle outState) {
        super.onSaveInstanceState(outState);
        if (webView != null) webView.saveState(outState);
    }

    @Override
    protected void onDestroy() {
        if (webView != null) webView.destroy();
        super.onDestroy();
    }
}
