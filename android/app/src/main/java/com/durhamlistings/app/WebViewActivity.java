package com.durhamlistings.app;

import android.content.ActivityNotFoundException;
import android.content.ClipData;
import android.content.Intent;
import android.database.Cursor;
import android.net.Uri;
import android.provider.ContactsContract;
import android.util.Base64;
import android.widget.Toast;
import android.net.http.SslError;
import android.os.Bundle;
import android.view.KeyEvent;
import android.webkit.JavascriptInterface;
import android.webkit.SslErrorHandler;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;

import androidx.activity.result.ActivityResult;
import androidx.activity.result.ActivityResultLauncher;
import androidx.activity.result.contract.ActivityResultContracts;
import androidx.appcompat.app.AppCompatActivity;
import androidx.core.content.FileProvider;
import androidx.swiperefreshlayout.widget.SwipeRefreshLayout;

import org.json.JSONObject;

import java.io.File;
import java.io.FileOutputStream;

public class WebViewActivity extends AppCompatActivity {

    private WebView webView;
    private SwipeRefreshLayout swipeRefresh;
    private String serverUrl;
    // The page showing now, kept for the bridge's calls, which arrive off the main thread
    private volatile String pageUrl = "";
    private String apiKey;
    private String certFp;
    private AppUpdater updater;
    // Picks one email address from the phone's contacts, for an invite. The picker grants access
    // to that one entry only: the app never asks to read the contacts.
    private final ActivityResultLauncher<Intent> contactPicker =
            registerForActivityResult(new ActivityResultContracts.StartActivityForResult(), this::onContactPicked);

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

        /** Open a listing on its site, in a screen of its own above the listings (SiteActivity),
         *  with the computer's sign-in for that site (from /api/site-sign-in; "{}" when the
         *  computer isn't signed in there) put in place first, so it opens signed in. */
        @JavascriptInterface
        public void openSite(String url, String signIn) {
            runOnUiThread(() -> {
                if (!fromServerPage()) return;
                Uri uri = Uri.parse(url == null ? "" : url);
                if (!("https".equals(uri.getScheme()) || "http".equals(uri.getScheme())) || uri.getHost() == null) return;
                SiteActivity.open(WebViewActivity.this, url, signIn);
            });
        }

        @JavascriptInterface
        public void reconnect() {
            runOnUiThread(() -> {
                if (!fromServerPage()) return;
                // PairActivity tries every saved address and keeps the first that answers
                startActivity(new Intent(WebViewActivity.this, PairActivity.class)
                        .putExtra(PairActivity.EXTRA_CHOSEN, true));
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
                            .putExtra(PairActivity.EXTRA_CHOSEN, true)
                            .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK | Intent.FLAG_ACTIVITY_CLEAR_TASK));
                    finish();
                }
            });
        }

        /** The landing page listing every paired computer, to open another's listings. */
        @JavascriptInterface
        public void showComputers() {
            runOnUiThread(() -> {
                if (!fromServerPage()) return;
                startActivity(new Intent(WebViewActivity.this, ComputersActivity.class));
                finish();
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

        /** Pick someone's email address from the phone's contacts; the page gets it through
         *  onContactPicked({name, email}). */
        @JavascriptInterface
        public void pickContactEmail() {
            runOnUiThread(() -> {
                if (!fromServerPage()) return;
                try {
                    contactPicker.launch(new Intent(Intent.ACTION_PICK,
                            ContactsContract.CommonDataKinds.Email.CONTENT_URI));
                } catch (ActivityNotFoundException e) {
                    Toast.makeText(WebViewActivity.this, R.string.no_contacts_app, Toast.LENGTH_LONG).show();
                }
            });
        }

        /** Send an invite from the phone's own email app: {to, subject, text, picture (base64
         *  PNG), filename}, as the computer made it. The person sending it still picks Send. */
        @JavascriptInterface
        public void sendInviteEmail(String json) {
            runOnUiThread(() -> {
                if (!fromServerPage()) return;
                try {
                    openEmailApp(new JSONObject(json));
                } catch (Exception e) {
                    Toast.makeText(WebViewActivity.this, R.string.invite_email_failed, Toast.LENGTH_LONG).show();
                }
            });
        }

        /** The name and email given when the app was first opened (UserInfo), for Help. */
        @JavascriptInterface
        public String user() {
            if (!pageUrl.startsWith(serverUrl + "/")) return "{}";
            return UserInfo.forPage(WebViewActivity.this);
        }

        @JavascriptInterface
        public void editUser() {
            runOnUiThread(() -> {
                if (fromServerPage()) {
                    startActivity(new Intent(WebViewActivity.this, WelcomeActivity.class).putExtra("about", true));
                }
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

    /** The bridge is only honoured while the paired server's own page is showing. */
    private void onContactPicked(ActivityResult result) {
        Uri uri = result.getData() == null ? null : result.getData().getData();
        if (result.getResultCode() != RESULT_OK || uri == null) return;
        String[] columns = {ContactsContract.CommonDataKinds.Email.ADDRESS,
                ContactsContract.Contacts.DISPLAY_NAME_PRIMARY};
        try (Cursor c = getContentResolver().query(uri, columns, null, null, null)) {
            if (c == null || !c.moveToFirst()) return;
            JSONObject picked = new JSONObject();
            picked.put("email", c.getString(0) == null ? "" : c.getString(0));
            picked.put("name", c.getString(1) == null ? "" : c.getString(1));
            if (fromServerPage()) {
                webView.evaluateJavascript("window.onContactPicked && onContactPicked(" + picked + ")", null);
            }
        } catch (Exception e) {
            Toast.makeText(this, R.string.no_contacts_app, Toast.LENGTH_LONG).show();
        }
    }

    private void openEmailApp(JSONObject mail) throws Exception {
        String filename = new File(mail.optString("filename", "invite.png")).getName();
        if (!filename.endsWith(".png")) filename = "invite.png";
        File dir = new File(getCacheDir(), "invites");
        if (!dir.isDirectory() && !dir.mkdirs()) throw new Exception("no cache folder");
        File[] old = dir.listFiles();
        for (int i = 0; old != null && i < old.length; i++) old[i].delete();  // only the latest
        File picture = new File(dir, filename);
        try (FileOutputStream out = new FileOutputStream(picture)) {
            out.write(Base64.decode(mail.getString("picture"), Base64.DEFAULT));
        }
        Uri uri = FileProvider.getUriForFile(this, getPackageName() + ".files", picture);

        Intent send = new Intent(Intent.ACTION_SEND)
                .setType("image/png")
                .putExtra(Intent.EXTRA_EMAIL, new String[]{mail.getString("to")})
                .putExtra(Intent.EXTRA_SUBJECT, mail.optString("subject"))
                .putExtra(Intent.EXTRA_TEXT, mail.optString("text"))
                .putExtra(Intent.EXTRA_STREAM, uri)
                .addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION);
        send.setClipData(ClipData.newRawUri("", uri));
        // Email apps only, when the phone's email app supports it; otherwise any app that sends
        Intent emailOnly = new Intent(send);
        emailOnly.setSelector(new Intent(Intent.ACTION_SENDTO, Uri.parse("mailto:")));
        try {
            startActivity(emailOnly);
        } catch (ActivityNotFoundException e) {
            startActivity(Intent.createChooser(send, getString(R.string.invite_send_with)));
        }
    }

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
        // Paired with several computers: Back from the listings goes to the list of them
        if (keyCode == KeyEvent.KEYCODE_BACK && Computers.count(this) > 1) {
            startActivity(new Intent(this, ComputersActivity.class));
            finish();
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
