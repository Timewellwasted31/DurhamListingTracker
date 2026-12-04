package com.durhamlistings.app;

import android.app.Activity;
import android.content.Context;
import android.net.http.SslCertificate;
import android.os.Build;
import android.os.Bundle;
import android.os.SystemClock;
import android.webkit.WebStorage;

import androidx.appcompat.app.AlertDialog;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.InputStream;
import java.io.InterruptedIOException;
import java.net.SocketTimeoutException;
import java.net.HttpURLConnection;
import java.net.URL;
import java.security.MessageDigest;
import java.security.cert.Certificate;
import java.security.cert.CertificateException;
import java.security.cert.X509Certificate;
import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.Callable;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicBoolean;

import javax.net.ssl.HttpsURLConnection;
import javax.net.ssl.SSLContext;
import javax.net.ssl.SSLSocketFactory;
import javax.net.ssl.TrustManager;
import javax.net.ssl.X509TrustManager;

/**
 * Connections to the paired server. Its certificate is self-signed, so an HTTPS connection is
 * trusted only when the certificate's SHA-256 fingerprint equals the one learned at pairing.
 */
final class ServerLink {

    static final String PREFS = "durham_listings";
    static final String KEY_SERVER = "server_url";
    static final String KEY_URLS = "server_urls";
    static final String KEY_API = "api_key";
    static final String KEY_FP = "cert_fp";

    /** A server address that answered, plus the addresses the server says it has now. */
    static final class Reached {
        final String url;
        final List<String> urls;
        // What the computer calls its listings, and what this phone's key may do there
        final String name;
        final String role;

        Reached(String url, List<String> urls, String name, String role) {
            this.url = url;
            this.urls = urls;
            this.name = name;
            this.role = role;
        }
    }

    private ServerLink() {}

    /**
     * Tries every address at once and returns the first that accepts the key, or null. Each
     * address that fails is kept as a problem to report (see ConnectionProblems); one still
     * trying when another answers is cancelled, and is not: it didn't fail.
     */
    static Reached firstReachable(Context context, List<String> urls, String apiKey, String fingerprint) {
        if (urls.isEmpty()) return null;
        List<Callable<Reached>> attempts = new ArrayList<>();
        AtomicBoolean settled = new AtomicBoolean(false);  // an address answered, or time ran out
        String network = ConnectionProblems.network(context);
        for (String url : urls) {
            attempts.add(() -> {
                long started = SystemClock.elapsedRealtime();
                String requestId = java.util.UUID.randomUUID().toString();
                try {
                    return check(url, apiKey, fingerprint, requestId, network);
                } catch (Exception e) {
                    if (!settled.get() && !cancelled(e)) {
                        ConnectionProblems.add(context, url, "connect", describe(e),
                                SystemClock.elapsedRealtime() - started, requestId);
                    }
                    throw e;
                }
            });
        }
        ExecutorService pool = Executors.newFixedThreadPool(attempts.size());
        try {
            return pool.invokeAny(attempts, 10, TimeUnit.SECONDS);
        } catch (Exception e) {
            ConnectionProblems.add(context, null, "unreachable",
                    "none of the " + urls.size() + " saved addresses answered within 10 s", -1, null);
            return null;
        } finally {
            settled.set(true);
            pool.shutdownNow();
        }
    }

    /** Whether an attempt ended because it was called off, rather than because it failed. A
     *  timeout is a failure, although Java counts it as an interruption too. */
    private static boolean cancelled(Exception e) {
        return Thread.currentThread().isInterrupted() || e instanceof InterruptedException
                || (e instanceof InterruptedIOException && !(e instanceof SocketTimeoutException));
    }

    /** A failure in words: what kind it was (timeout, refused, certificate…) and its detail. */
    static String describe(Throwable e) {
        String text = e.getClass().getSimpleName();
        if (e.getMessage() != null) text += ": " + e.getMessage();
        Throwable cause = e.getCause();
        if (cause != null && cause != e && cause.getMessage() != null) {
            text += " (" + cause.getClass().getSimpleName() + ": " + cause.getMessage() + ")";
        }
        return text;
    }

    private static Reached check(String url, String apiKey, String fingerprint, String requestId,
                                 String network) throws Exception {
        HttpURLConnection conn = get(url + "/api/key-check", apiKey, fingerprint);
        // Lets the computer tell a failed attempt that reached it from one that never did
        conn.setRequestProperty("X-Request-Id", requestId);
        // and log the phone's own address for each connection it gets
        conn.setRequestProperty("X-Phone-Network", network);
        try {
            conn.setReadTimeout(6000);
            if (conn.getResponseCode() != 200) throw new Exception("HTTP " + conn.getResponseCode());

            List<String> current = new ArrayList<>();
            JSONObject info = readJson(conn);
            JSONArray arr = info.optJSONArray("urls");
            for (int i = 0; arr != null && i < arr.length(); i++) current.add(arr.getString(i));
            return new Reached(url, current, info.optString("name", ""), info.optString("role", ""));
        } finally {
            conn.disconnect();
        }
    }

    /** Whether a saved computer answers its key now, at any of its addresses, and what it says
     *  (key-check: its name and this phone's access), or null. Quiet: no connection problems
     *  are recorded, since nothing was being opened. */
    static JSONObject ping(List<String> urls, String apiKey, String fingerprint) {
        for (String url : urls) {
            HttpURLConnection conn = null;
            try {
                conn = get(url + "/api/key-check", apiKey, fingerprint);
                conn.setConnectTimeout(4000);
                conn.setReadTimeout(5000);
                if (conn.getResponseCode() == 200) return readJson(conn);
            } catch (Exception ignored) {
                // try its next address
            } finally {
                if (conn != null) conn.disconnect();
            }
        }
        return null;
    }

    /** A GET to the paired server, authorized with the API key. */
    static HttpURLConnection get(String url, String apiKey, String fingerprint) throws Exception {
        HttpURLConnection conn = open(url, fingerprint);
        conn.setRequestProperty("X-API-Key", apiKey);
        conn.setConnectTimeout(6000);
        conn.setReadTimeout(15000);
        return conn;
    }

    /** The computer turned a request down; the message is its own, worded for the user. */
    static final class Refused extends Exception {
        Refused(String message) {
            super(message);
        }
    }

    /**
     * A POST without a key (an emailed invite, before the phone has one), to the first of the
     * secure addresses that answers. Throws Refused with the computer's reason when it says no,
     * or an IOException when none of the addresses could be reached.
     */
    static JSONObject postFirst(List<String> urls, String fingerprint, String path, JSONObject body)
            throws Exception {
        Exception last = new java.io.IOException("no address");
        for (String url : urls) {
            HttpURLConnection conn;
            try {
                conn = open(url + path, fingerprint);
                conn.setConnectTimeout(6000);
                conn.setReadTimeout(30000);  // the computer may be sending an email meanwhile
                conn.setRequestMethod("POST");
                conn.setDoOutput(true);
                conn.setRequestProperty("Content-Type", "application/json");
                try (java.io.OutputStream out = conn.getOutputStream()) {
                    out.write(body.toString().getBytes("UTF-8"));
                }
            } catch (java.io.IOException e) {
                last = e;  // not this address: try the next
                continue;
            }
            try {
                int code = conn.getResponseCode();
                if (code == 200) return readJson(conn);
                String detail = "";
                try (InputStream err = conn.getErrorStream()) {
                    if (err != null) {
                        ByteArrayOutputStream text = new ByteArrayOutputStream();
                        byte[] buf = new byte[4096];
                        for (int n; (n = err.read(buf)) > 0; ) text.write(buf, 0, n);
                        detail = new JSONObject(text.toString("UTF-8")).optString("detail", "");
                    }
                } catch (Exception ignored) {
                }
                throw new Refused(detail.isEmpty() ? "The computer said no (HTTP " + code + ")." : detail);
            } finally {
                conn.disconnect();
            }
        }
        throw last;
    }

    static JSONObject readJson(HttpURLConnection conn) throws Exception {
        try (InputStream in = conn.getInputStream()) {
            ByteArrayOutputStream body = new ByteArrayOutputStream();
            byte[] buf = new byte[4096];
            for (int n; (n = in.read(buf)) > 0; ) body.write(buf, 0, n);
            return new JSONObject(body.toString("UTF-8"));
        }
    }

    static String hex(byte[] bytes) {
        StringBuilder hex = new StringBuilder(bytes.length * 2);
        for (byte b : bytes) hex.append(String.format("%02x", b));
        return hex.toString();
    }

    // One factory per pinned certificate: connections, and TLS sessions, are only reused
    // between requests that share a factory.
    private static String factoryFp;
    private static SSLSocketFactory factory;

    private static synchronized SSLSocketFactory pinnedFactory(String fingerprint) throws Exception {
        if (factory == null || !fingerprint.equals(factoryFp)) {
            SSLContext ctx = SSLContext.getInstance("TLS");
            ctx.init(null, new TrustManager[]{new PinnedTrustManager(fingerprint)}, null);
            factory = ctx.getSocketFactory();
            factoryFp = fingerprint;
        }
        return factory;
    }

    static HttpURLConnection open(String url, String fingerprint) throws Exception {
        HttpURLConnection conn = (HttpURLConnection) new URL(url).openConnection();
        if (conn instanceof HttpsURLConnection && fingerprint != null && !fingerprint.isEmpty()) {
            HttpsURLConnection https = (HttpsURLConnection) conn;
            https.setSSLSocketFactory(pinnedFactory(fingerprint));
            // The server is addressed by IP; its identity is the pinned certificate, not a name.
            https.setHostnameVerifier((host, session) -> {
                try {
                    Certificate[] chain = session.getPeerCertificates();
                    return chain.length > 0 && matches(chain[0].getEncoded(), fingerprint);
                } catch (Exception e) {
                    return false;
                }
            });
        }
        return conn;
    }

    static boolean matches(byte[] certDer, String fingerprint) {
        if (certDer == null || fingerprint == null || fingerprint.isEmpty()) return false;
        try {
            byte[] digest = MessageDigest.getInstance("SHA-256").digest(certDer);
            return MessageDigest.isEqual(
                    hex(digest).getBytes("US-ASCII"),
                    normalize(fingerprint).getBytes("US-ASCII"));
        } catch (Exception e) {
            return false;
        }
    }

    static boolean matches(SslCertificate cert, String fingerprint) {
        if (cert == null) return false;
        try {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                X509Certificate x509 = cert.getX509Certificate();
                return x509 != null && matches(x509.getEncoded(), fingerprint);
            }
            Bundle state = SslCertificate.saveState(cert);
            return state != null && matches(state.getByteArray("x509-certificate"), fingerprint);
        } catch (Exception e) {
            return false;
        }
    }

    /** Forgets the paired server, including what its page stored in the web view. */
    static void forget(Context context) {
        context.getSharedPreferences(PREFS, Context.MODE_PRIVATE).edit().clear().apply();
        WebStorage.getInstance().deleteAllData();
    }

    static void confirmForget(Activity activity, Runnable onForgotten) {
        new AlertDialog.Builder(activity)
                .setTitle(R.string.disconnect_title)
                .setMessage(R.string.disconnect_message)
                .setNegativeButton(android.R.string.cancel, null)
                .setPositiveButton(R.string.disconnect, (d, w) -> {
                    // Another saved computer, if there is one, takes its place
                    Computers.forgetActive(activity);
                    onForgotten.run();
                })
                .show();
    }

    static String normalize(String fingerprint) {
        return fingerprint == null ? "" : fingerprint.replace(":", "").trim().toLowerCase();
    }

    private static final class PinnedTrustManager implements X509TrustManager {
        private final String fingerprint;

        PinnedTrustManager(String fingerprint) {
            this.fingerprint = fingerprint;
        }

        @Override
        public void checkClientTrusted(X509Certificate[] chain, String authType)
                throws CertificateException {
            throw new CertificateException("Client certificates are not used");
        }

        @Override
        public void checkServerTrusted(X509Certificate[] chain, String authType)
                throws CertificateException {
            if (chain == null || chain.length == 0 || !matches(chain[0].getEncoded(), fingerprint)) {
                throw new CertificateException("Server certificate does not match the paired one");
            }
        }

        @Override
        public X509Certificate[] getAcceptedIssuers() {
            return new X509Certificate[0];
        }
    }
}
