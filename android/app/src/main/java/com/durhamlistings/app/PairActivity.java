package com.durhamlistings.app;

import android.content.Intent;
import android.content.SharedPreferences;
import android.content.ClipData;
import android.content.ClipboardManager;
import android.graphics.Bitmap;
import android.graphics.BitmapFactory;
import android.net.Uri;
import android.widget.Toast;
import androidx.activity.result.contract.ActivityResultContracts;
import com.google.android.material.textfield.TextInputLayout;
import com.google.zxing.BarcodeFormat;
import com.google.zxing.BinaryBitmap;
import com.google.zxing.DecodeHintType;
import com.google.zxing.RGBLuminanceSource;
import com.google.zxing.common.HybridBinarizer;
import com.google.zxing.qrcode.QRCodeReader;
import java.io.InputStream;
import java.util.EnumMap;
import java.util.Map;
import android.os.Bundle;
import android.view.View;
import android.widget.TextView;

import androidx.activity.OnBackPressedCallback;
import androidx.activity.result.ActivityResultLauncher;
import androidx.appcompat.app.AppCompatActivity;

import com.google.android.material.button.MaterialButton;
import com.google.android.material.textfield.TextInputEditText;
import com.journeyapps.barcodescanner.ScanContract;
import com.journeyapps.barcodescanner.ScanIntentResult;
import com.journeyapps.barcodescanner.ScanOptions;

import org.json.JSONArray;
import org.json.JSONObject;

import java.util.ArrayList;
import java.util.Collections;
import java.util.List;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

public class PairActivity extends AppCompatActivity {

    static final String EXTRA_CONNECTION_LOST = "connection_lost";
    // Arrived from the first-run welcome (WelcomeActivity): this is its step 3
    static final String EXTRA_ONBOARDING = "onboarding";
    // Chosen on the landing page (ComputersActivity): open this one, don't ask again
    static final String EXTRA_CHOSEN = "chosen";

    private enum Mode { QR, MANUAL, UNREACHABLE }

    private View groupQr, groupManual, groupUnreachable;
    private TextInputEditText inputServerUrl, inputApiKey;
    private TextView txtError;
    private MaterialButton btnScanQr, btnConnect, btnRetry, btnForget, btnToggleMode, btnNewAddress, btnScanPicture,
            btnAddressPicture;
    private TextInputLayout layoutApiKey;
    private MaterialButton btnSwitchComputer, btnScanInvite, btnAskInvite, btnHelp;
    // Paired from a picture of the QR code: remind the user to delete it, since it holds the key
    private boolean fromPicture;
    private Mode mode = Mode.QR;
    private CharSequence busyLabel;
    private final ExecutorService executor = Executors.newSingleThreadExecutor();

    private List<String> savedUrls = Collections.emptyList();
    private String savedKey = "";
    private String savedFp = "";
    // Opened from the link in the computer's new-address email
    private boolean fromLink;
    // Adding another computer from the listings page: scan its QR code, keep the others
    static final String EXTRA_ADD_COMPUTER = "add_computer";
    private boolean adding;

    private final ActivityResultLauncher<ScanOptions> qrLauncher =
            registerForActivityResult(new ScanContract(), this::onQrResult);

    private final ActivityResultLauncher<String> pictureLauncher =
            registerForActivityResult(new ActivityResultContracts.GetContent(), this::onPicture);

    private final OnBackPressedCallback backToQr = new OnBackPressedCallback(false) {
        @Override
        public void handleOnBackPressed() {
            showMode(isPaired() ? Mode.UNREACHABLE : Mode.QR);
        }
    };

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        getOnBackPressedDispatcher().addCallback(this, backToQr);

        SharedPreferences prefs = getSharedPreferences(ServerLink.PREFS, MODE_PRIVATE);
        savedUrls = loadUrls(prefs);
        savedKey = prefs.getString(ServerLink.KEY_API, "");
        savedFp = prefs.getString(ServerLink.KEY_FP, "");

        boolean paired = !savedUrls.isEmpty() && !savedKey.isEmpty();
        adding = getIntent().getBooleanExtra(EXTRA_ADD_COMPUTER, false);
        if (adding) {
            showPairScreen();
            showMode(Mode.QR);
            btnToggleMode.setVisibility(View.GONE);  // a new computer needs its QR code
            return;
        }
        String emailed = reconnectAddress(getIntent().getData());
        if (emailed != null) {
            fromLink = true;
            if (!paired || savedFp.isEmpty()) {
                showPairScreen();
                showMode(Mode.QR);
                showError(getString(R.string.link_needs_pairing));
                return;
            }
            // The emailed address first, then every address the phone knows
            List<String> urls = new ArrayList<>(Collections.singletonList(emailed));
            for (String u : savedUrls) if (!urls.contains(u)) urls.add(u);
            verifyAndLaunch(urls, savedKey, savedFp, null);
            return;
        }
        if (paired && !getIntent().getBooleanExtra(EXTRA_CONNECTION_LOST, false)) {
            if (!getIntent().getBooleanExtra(EXTRA_CHOSEN, false) && Computers.count(this) > 1) {
                // Paired with several computers: which listings to open?
                startActivity(new Intent(this, ComputersActivity.class));
                finish();
                return;
            }
            verifyAndLaunch(savedUrls, savedKey, savedFp, null);
            return;
        }

        if (!paired && !UserInfo.registered(this)) {
            // First time: who they are first, then back here to connect
            startActivity(new Intent(this, WelcomeActivity.class));
            finish();
            return;
        }
        showPairScreen();
        showMode(paired ? Mode.UNREACHABLE : Mode.QR);
    }

    /** The server address in a "durhamlistings://reconnect?url=https://..." link, or null. Only a
     *  secure address is taken: the phone checks it against the paired computer's certificate
     *  before sending anything, so a link from anyone else can't lead it to another server. */
    static String reconnectAddress(Uri link) {
        if (link == null || !"durhamlistings".equals(link.getScheme()) || !"reconnect".equals(link.getHost())) {
            return null;
        }
        return secureAddress(link.getQueryParameter("url"));
    }

    /** The address copied from the computer's email fills in by itself (mail apps such as
     *  Gmail won't open a link straight into the app). Read only when the user taps. */
    private void fillFromClipboard() {
        try {
            ClipboardManager cm = (ClipboardManager) getSystemService(CLIPBOARD_SERVICE);
            ClipData clip = cm != null ? cm.getPrimaryClip() : null;
            if (clip == null || clip.getItemCount() == 0) return;
            String found = findAddress(String.valueOf(clip.getItemAt(0).coerceToText(this)));
            if (found != null) inputServerUrl.setText(found);
        } catch (Exception ignored) {
        }
    }

    /** The first secure server address in a piece of text, such as a copied sentence. */
    static String findAddress(String text) {
        if (text == null) return null;
        for (String word : text.split("[\\s<>\"']+")) {
            word = word.replaceAll("[.,;)]+$", "");
            // The email shows "host:port" (no https://, so mail apps don't make it a web link)
            if (word.matches("[A-Za-z0-9.-]+:\\d{1,5}/?")) word = "https://" + word;
            // Gmail turns "host:port" into an http:// link, and copying it copies that. The
            // computer only takes a pairing over https, checked against its certificate.
            if (word.regionMatches(true, 0, "http://", 0, 7)) word = "https://" + word.substring(7);
            String found = secureAddress(word);
            if (found != null) return found;
        }
        return null;
    }

    /** "https://host:port" from what was typed, pasted or linked, or null if it isn't one. */
    static String secureAddress(String text) {
        if (text == null) return null;
        text = text.trim();
        if (text.startsWith("durhamlistings://")) return reconnectAddress(Uri.parse(text));
        Uri u = Uri.parse(text);
        String path = u.getPath();
        if (!"https".equals(u.getScheme()) || u.getHost() == null || u.getHost().isEmpty()
                || u.getUserInfo() != null || (path != null && !path.isEmpty() && !"/".equals(path))
                || u.getQuery() != null || u.getFragment() != null) {
            return null;
        }
        return "https://" + u.getHost() + (u.getPort() > 0 ? ":" + u.getPort() : "");
    }

    private static List<String> loadUrls(SharedPreferences prefs) {
        List<String> urls = new ArrayList<>();
        try {
            JSONArray arr = new JSONArray(prefs.getString(ServerLink.KEY_URLS, "[]"));
            for (int i = 0; i < arr.length(); i++) urls.add(arr.getString(i));
        } catch (Exception ignored) {
        }
        String last = prefs.getString(ServerLink.KEY_SERVER, "");
        if (!last.isEmpty() && !urls.contains(last)) urls.add(0, last);
        return urls;
    }

    private void showPairScreen() {
        setContentView(R.layout.activity_pair);
        groupQr = findViewById(R.id.groupQr);
        groupManual = findViewById(R.id.groupManual);
        groupUnreachable = findViewById(R.id.groupUnreachable);
        inputServerUrl = findViewById(R.id.inputServerUrl);
        inputApiKey = findViewById(R.id.inputApiKey);
        txtError = findViewById(R.id.txtError);
        btnScanQr = findViewById(R.id.btnScanQr);
        btnConnect = findViewById(R.id.btnConnect);
        btnRetry = findViewById(R.id.btnRetry);
        btnForget = findViewById(R.id.btnForget);
        btnToggleMode = findViewById(R.id.btnToggleMode);
        btnNewAddress = findViewById(R.id.btnNewAddress);
        btnScanPicture = findViewById(R.id.btnScanPicture);
        btnAddressPicture = findViewById(R.id.btnAddressPicture);
        layoutApiKey = findViewById(R.id.layoutApiKey);

        btnScanQr.setOnClickListener(v -> startQrScan());
        btnConnect.setOnClickListener(v -> manualConnect());
        btnRetry.setOnClickListener(v -> verifyAndLaunch(savedUrls, savedKey, savedFp, btnRetry));
        btnForget.setOnClickListener(v -> confirmForget());
        btnToggleMode.setOnClickListener(v -> showMode(mode != Mode.MANUAL ? Mode.MANUAL
                : isPaired() ? Mode.UNREACHABLE : Mode.QR));
        btnSwitchComputer = findViewById(R.id.btnSwitchComputer);
        btnSwitchComputer.setOnClickListener(v -> chooseComputer());
        btnNewAddress.setOnClickListener(v -> {
            showMode(Mode.MANUAL);
            fillFromClipboard();
        });
        btnScanPicture.setOnClickListener(v -> pictureLauncher.launch("image/*"));
        btnAddressPicture.setOnClickListener(v -> pictureLauncher.launch("image/*"));

        btnScanInvite = findViewById(R.id.btnScanInvite);
        btnAskInvite = findViewById(R.id.btnAskInvite);
        btnHelp = findViewById(R.id.btnHelp);
        btnScanInvite.setOnClickListener(v -> startQrScan());
        btnAskInvite.setOnClickListener(v -> askForInvite());
        btnHelp.setOnClickListener(v -> showHelp());
        findViewById(R.id.txtStep).setVisibility(
                getIntent().getBooleanExtra(EXTRA_ONBOARDING, false) ? View.VISIBLE : View.GONE);
        showInviteSteps();
    }

    /** The invite instructions, with the email address the invite should have gone to. */
    private void showInviteSteps() {
        TextView steps = findViewById(R.id.txtInviteSteps);
        if (steps == null) return;
        String email = UserInfo.email(this);
        steps.setText(email.isEmpty() ? getString(R.string.connect_invited_steps)
                : getString(R.string.connect_invited_steps) + "\n\n" + getString(R.string.connect_invited_for, email));
    }

    @Override
    protected void onResume() {
        super.onResume();
        showInviteSteps();  // after changing their email from Help
    }

    /** No invite yet: a message, to send however they like, asking to be invited at their email. */
    private void askForInvite() {
        String email = UserInfo.email(this);
        String text = email.isEmpty() ? getString(R.string.ask_invite_text_no_email)
                : getString(R.string.ask_invite_text, email);
        Intent send = new Intent(Intent.ACTION_SEND).setType("text/plain")
                .putExtra(Intent.EXTRA_SUBJECT, getString(R.string.ask_invite_subject))
                .putExtra(Intent.EXTRA_TEXT, text);
        try {
            startActivity(Intent.createChooser(send, getString(R.string.connect_ask_invite)));
        } catch (android.content.ActivityNotFoundException e) {
            showError(getString(R.string.ask_invite_none));
        }
    }

    /** The longer instructions: where QR codes come from, and what to do when one doesn't work. */
    private void showHelp() {
        new androidx.appcompat.app.AlertDialog.Builder(this)
                .setTitle(R.string.help_title)
                .setMessage(R.string.help_body)
                .setPositiveButton(android.R.string.ok, null)
                .setNeutralButton(R.string.help_change_me, (d, w) ->
                        startActivity(new Intent(this, WelcomeActivity.class).putExtra("about", true)))
                .show();
    }

    private boolean isPaired() {
        return !savedKey.isEmpty() && !savedFp.isEmpty();
    }

    private void showMode(Mode next) {
        mode = next;
        groupQr.setVisibility(next == Mode.QR ? View.VISIBLE : View.GONE);
        groupManual.setVisibility(next == Mode.MANUAL ? View.VISIBLE : View.GONE);
        groupUnreachable.setVisibility(next == Mode.UNREACHABLE ? View.VISIBLE : View.GONE);
        if (next == Mode.UNREACHABLE) {
            btnSwitchComputer.setVisibility(Computers.all(this).length() > 1 ? View.VISIBLE : View.GONE);
        }
        btnToggleMode.setVisibility(next == Mode.UNREACHABLE ? View.GONE : View.VISIBLE);
        btnToggleMode.setText(next != Mode.MANUAL ? R.string.enter_manually
                : isPaired() ? R.string.back : R.string.back_to_qr);
        // Paired: a new address is enough, the saved key and certificate still apply
        layoutApiKey.setHint(isPaired() ? R.string.api_key_keep_hint : R.string.api_key_hint);
        txtError.setVisibility(View.GONE);
        backToQr.setEnabled(next == Mode.MANUAL);
    }

    private void startQrScan() {
        ScanOptions options = new ScanOptions();
        options.setDesiredBarcodeFormats(ScanOptions.QR_CODE);
        options.setPrompt(getString(R.string.scan_prompt));
        options.setCameraId(0);
        options.setBeepEnabled(false);
        options.setBarcodeImageEnabled(false);
        options.setOrientationLocked(true);
        qrLauncher.launch(options);
    }

    private void onQrResult(ScanIntentResult result) {
        if (result.getContents() == null) return;
        fromPicture = false;
        useQr(result.getContents());
    }

    /** A picture of the QR code, such as a screenshot taken through remote desktop while away
     *  from the computer. */
    private void onPicture(Uri picture) {
        if (picture == null) return;
        executor.execute(() -> {
            String contents = readQr(picture);
            runOnUiThread(() -> {
                if (isDestroyed()) return;
                if (contents == null) {
                    showError(getString(R.string.no_qr_in_picture));
                } else {
                    fromPicture = true;
                    useQr(contents);
                }
            });
        });
    }

    private String readQr(Uri picture) {
        try {
            BitmapFactory.Options bounds = new BitmapFactory.Options();
            bounds.inJustDecodeBounds = true;
            try (InputStream in = getContentResolver().openInputStream(picture)) {
                BitmapFactory.decodeStream(in, null, bounds);
            }
            BitmapFactory.Options opts = new BitmapFactory.Options();
            opts.inSampleSize = 1;
            while (Math.max(bounds.outWidth, bounds.outHeight) / opts.inSampleSize > 3000) opts.inSampleSize *= 2;
            Bitmap bmp;
            try (InputStream in = getContentResolver().openInputStream(picture)) {
                bmp = BitmapFactory.decodeStream(in, null, opts);
            }
            if (bmp == null) return null;
            int w = bmp.getWidth(), h = bmp.getHeight();
            int[] px = new int[w * h];
            bmp.getPixels(px, 0, w, 0, 0, w, h);
            bmp.recycle();
            Map<DecodeHintType, Object> hints = new EnumMap<>(DecodeHintType.class);
            hints.put(DecodeHintType.TRY_HARDER, Boolean.TRUE);
            hints.put(DecodeHintType.POSSIBLE_FORMATS, Collections.singletonList(BarcodeFormat.QR_CODE));
            return new QRCodeReader().decode(
                    new BinaryBitmap(new HybridBinarizer(new RGBLuminanceSource(w, h, px))), hints).getText();
        } catch (Exception | OutOfMemoryError e) {
            return null;
        }
    }

    private void useQr(String contents) {
        // The QR code in the computer's new-address email holds only the address: the pairing's
        // key and certificate, which the computer must still match, stay the phone's own
        if (!contents.trim().startsWith("{")) {
            String address = findAddress(contents);
            if (address == null) {
                showError(getString(R.string.invalid_qr));
            } else if (!isPaired()) {
                showError(getString(R.string.address_qr_needs_pairing));
            } else {
                fromPicture = false;  // no key in it, so nothing to delete
                List<String> urls = new ArrayList<>(Collections.singletonList(address));
                for (String u : savedUrls) if (!urls.contains(u)) urls.add(u);
                verifyAndLaunch(urls, savedKey, savedFp,
                        mode == Mode.UNREACHABLE ? btnAddressPicture : btnScanQr);
            }
            return;
        }
        try {
            JSONObject json = new JSONObject(contents);
            String key = json.optString("key", "");
            String fp = ServerLink.normalize(json.optString("fp", ""));

            // "urls" holds the secure addresses; "url" is the plain home-network address, kept for
            // the browser version and servers too old to offer HTTPS. The key would travel
            // unencrypted on it, so it is used only when there is nothing else.
            List<String> urls = new ArrayList<>();
            JSONArray arr = json.optJSONArray("urls");
            for (int i = 0; arr != null && i < arr.length(); i++) urls.add(arr.getString(i));
            String invite = json.optString("invite", "");
            if (key.isEmpty() && !invite.isEmpty()) {
                // An emailed invite: no key in it, only a code that works for the person who can
                // read the email it was sent to. Only secure addresses: the answer is a key.
                List<String> secure = new ArrayList<>();
                for (String u : urls) if (u.startsWith("https://")) secure.add(u);
                if (secure.isEmpty() || fp.isEmpty()) {
                    showError(getString(R.string.invite_needs_secure));
                    return;
                }
                fromPicture = false;  // the invite is used up once accepted: nothing to delete
                inviteUrls = secure;
                inviteFp = fp;
                inviteToken = invite;
                inviteName = json.optString("name", "");
                askInviteEmail(UserInfo.email(this), null);
                return;
            }
            String plain = json.optString("url", "");
            if (urls.isEmpty() && !plain.isEmpty()) urls.add(plain);

            if (urls.isEmpty() || key.isEmpty()) {
                showError(getString(R.string.invalid_qr));
                return;
            }
            verifyAndLaunch(urls, key, fp, btnScanQr);

        } catch (Exception e) {
            showError(getString(R.string.invalid_qr));
        }
    }

    // --- An emailed invite: the address it was sent to, then the code emailed there -----------

    private List<String> inviteUrls = Collections.emptyList();
    private String inviteFp = "", inviteToken = "", inviteName = "", inviteEmail = "";

    private android.widget.EditText inviteField(String hint, int inputType, String text) {
        android.widget.EditText field = new android.widget.EditText(this);
        field.setHint(hint);
        field.setInputType(inputType);
        field.setSingleLine(true);
        field.setText(text);
        return field;
    }

    private View padded(View child) {
        android.widget.FrameLayout box = new android.widget.FrameLayout(this);
        int pad = Math.round(20 * getResources().getDisplayMetrics().density);
        box.setPadding(pad, 0, pad, 0);
        box.addView(child);
        return box;
    }

    /** Asks for the address the invite was emailed to; `error` is the last try's problem. */
    private void askInviteEmail(String prefill, String error) {
        android.widget.EditText field = inviteField(getString(R.string.invite_email_hint),
                android.text.InputType.TYPE_CLASS_TEXT | android.text.InputType.TYPE_TEXT_VARIATION_EMAIL_ADDRESS,
                prefill);
        String message = getString(R.string.invite_email_message,
                inviteName.isEmpty() ? getString(R.string.app_name) : inviteName);
        new androidx.appcompat.app.AlertDialog.Builder(this)
                .setTitle(R.string.invite_title)
                .setMessage(error == null ? message : error + "\n\n" + message)
                .setView(padded(field))
                .setNegativeButton(android.R.string.cancel, null)
                .setPositiveButton(R.string.invite_send_code, (d, w) -> {
                    String email = field.getText().toString().trim();
                    if (email.isEmpty()) {
                        askInviteEmail("", null);
                        return;
                    }
                    sendInviteCode(email, false);
                })
                .show();
    }

    /** Has the computer email a code to `email`, if it's the invited address. */
    private void sendInviteCode(String email, boolean again) {
        setBusy(btnScanPicture, true);
        executor.execute(() -> {
            String problem = null;
            try {
                JSONObject body = new JSONObject().put("invite", inviteToken).put("email", email);
                ServerLink.postFirst(inviteUrls, inviteFp, "/api/invite/start", body);
            } catch (ServerLink.Refused e) {
                problem = e.getMessage();
            } catch (Exception e) {
                problem = getString(R.string.invite_unreachable);
            }
            final String error = problem;
            runOnUiThread(() -> {
                if (isDestroyed()) return;
                setBusy(btnScanPicture, false);
                if (error == null) {
                    inviteEmail = email;
                    askInviteCode(null);
                } else if (again) {
                    askInviteCode(error);
                } else {
                    askInviteEmail(email, error);
                }
            });
        });
    }

    /** Asks for the code emailed to the invited address. */
    private void askInviteCode(String error) {
        android.widget.EditText field = inviteField(getString(R.string.invite_code_hint),
                android.text.InputType.TYPE_CLASS_NUMBER, "");
        String message = getString(R.string.invite_code_message, inviteEmail);
        new androidx.appcompat.app.AlertDialog.Builder(this)
                .setTitle(R.string.invite_code_title)
                .setMessage(error == null ? message : error + "\n\n" + message)
                .setView(padded(field))
                .setNegativeButton(android.R.string.cancel, null)
                .setNeutralButton(R.string.invite_new_code, (d, w) -> sendInviteCode(inviteEmail, true))
                .setPositiveButton(R.string.invite_confirm, (d, w) ->
                        finishInvite(field.getText().toString().trim()))
                .show();
    }

    /** The code from the email: the computer answers with this phone's own key. */
    private void finishInvite(String code) {
        setBusy(btnScanPicture, true);
        executor.execute(() -> {
            String key = null, problem = null;
            try {
                JSONObject body = new JSONObject().put("invite", inviteToken).put("code", code);
                key = ServerLink.postFirst(inviteUrls, inviteFp, "/api/invite/finish", body)
                        .optString("key", "");
            } catch (ServerLink.Refused e) {
                problem = e.getMessage();
            } catch (Exception e) {
                problem = getString(R.string.invite_unreachable);
            }
            final String newKey = key, error = problem;
            runOnUiThread(() -> {
                if (isDestroyed()) return;
                setBusy(btnScanPicture, false);
                if (error != null || newKey == null || newKey.isEmpty()) {
                    askInviteCode(error != null ? error : getString(R.string.invite_unreachable));
                    return;
                }
                inviteToken = "";
                UserInfo.confirmEmail(this, inviteEmail);  // the code reached it: it's theirs
                verifyAndLaunch(inviteUrls, newKey, inviteFp, btnScanPicture);
            });
        });
    }

    private void manualConnect() {
        String text = inputServerUrl.getText() != null ? inputServerUrl.getText().toString().trim() : "";
        String key = inputApiKey.getText() != null ? inputApiKey.getText().toString().trim() : "";

        // A new address for the paired computer (from its email): keep the pairing's key and
        // certificate, which the computer must still match
        String emailed = findAddress(text);
        if (key.isEmpty() && emailed != null && !savedKey.isEmpty() && !savedFp.isEmpty()) {
            List<String> urls = new ArrayList<>(Collections.singletonList(emailed));
            for (String u : savedUrls) if (!urls.contains(u)) urls.add(u);
            verifyAndLaunch(urls, savedKey, savedFp, btnConnect);
            return;
        }

        if (text.isEmpty() || key.isEmpty()) {
            showError("Please enter both the server address and API key.");
            return;
        }

        // A secure address carries the certificate fingerprint after '#'
        String url = text, fp = "";
        int hash = text.indexOf('#');
        if (hash >= 0) {
            url = text.substring(0, hash);
            fp = ServerLink.normalize(text.substring(hash + 1));
        }
        while (url.endsWith("/")) url = url.substring(0, url.length() - 1);
        if (!url.contains("://")) url = "http://" + url;

        if (url.startsWith("https://") && fp.isEmpty()) {
            showError(getString(R.string.fingerprint_needed));
            return;
        }

        verifyAndLaunch(Collections.singletonList(url), key, fp, btnConnect);
    }

    /** `trigger` is the button the user pressed, or null for the silent check at startup. */
    private void verifyAndLaunch(List<String> urls, String apiKey, String fp, MaterialButton trigger) {
        if (trigger != null) setBusy(trigger, true);

        executor.execute(() -> {
            ServerLink.Reached first = ServerLink.firstReachable(this, urls, apiKey, fp);
            if (first == null) {
                // The internet provider may have changed the home's address: on the home Wi-Fi the
                // router can say what it is now
                List<String> fresh = RouterLookup.newAddresses(this, urls);
                if (!fresh.isEmpty()) first = ServerLink.firstReachable(this, fresh, apiKey, fp);
            }
            if (first == null) {
                // The router may have given the computer a new home-network address: look for it
                // on this Wi-Fi (only the computer whose certificate matches is sent the key)
                List<String> nearby = LocalSearch.newAddresses(this, urls);
                if (!nearby.isEmpty()) first = ServerLink.firstReachable(this, nearby, apiKey, fp);
            }
            final ServerLink.Reached reached = first;
            if (reached != null) {
                // Whatever went wrong while it was out of reach goes to the computer now
                android.content.Context app = getApplicationContext();
                new Thread(() -> ConnectionProblems.send(app, reached.url, apiKey, fp),
                        "send-problems").start();
            }

            runOnUiThread(() -> {
                if (isDestroyed()) return;
                if (reached != null) {
                    // The server reports its current addresses, so a changed home IP is picked up
                    // the next time the phone reaches it by any route.
                    List<String> known = new ArrayList<>(reached.urls.isEmpty() ? urls : reached.urls);
                    if (!known.contains(reached.url)) known.add(reached.url);

                    // Keep the computer used until now in the saved list before this one
                    // takes its place (a computer paired again just replaces its old entry)
                    Computers.all(this);
                    SharedPreferences.Editor edit = getSharedPreferences(ServerLink.PREFS, MODE_PRIVATE)
                            .edit()
                            .putString(ServerLink.KEY_SERVER, reached.url)
                            .putString(ServerLink.KEY_URLS, new JSONArray(known).toString())
                            .putString(ServerLink.KEY_API, apiKey)
                            .putString(ServerLink.KEY_FP, fp);
                    if (!reached.name.isEmpty()) edit.putString(Computers.KEY_NAME, reached.name);
                    if (!reached.role.isEmpty()) edit.putString(Computers.KEY_ROLE, reached.role);
                    edit.apply();
                    Computers.markOpened(this);

                    Intent intent = new Intent(this, WebViewActivity.class);
                    // From the email's link: replace the app's screens left from before
                    if (fromLink || adding) intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK | Intent.FLAG_ACTIVITY_CLEAR_TASK);
                    intent.putExtra("server_url", reached.url);
                    intent.putExtra("api_key", apiKey);
                    intent.putExtra("cert_fp", fp);
                    if (fromPicture) Toast.makeText(this, R.string.delete_qr_picture, Toast.LENGTH_LONG).show();
                    startActivity(intent);
                    finish();
                } else if (trigger == null) {
                    showPairScreen();
                    showMode(Mode.UNREACHABLE);
                    if (fromLink) showError(getString(R.string.link_failed));
                } else {
                    setBusy(trigger, false);
                    showError(getString(trigger == btnScanQr ? R.string.qr_connect_failed
                            : trigger == btnRetry ? R.string.still_unreachable
                            : R.string.connection_failed));
                }
            });
        });
    }

    private void setBusy(MaterialButton trigger, boolean busy) {
        for (MaterialButton b : new MaterialButton[]{btnScanQr, btnConnect, btnRetry, btnForget, btnToggleMode,
                btnNewAddress, btnScanPicture, btnAddressPicture, btnScanInvite, btnAskInvite, btnHelp}) {
            b.setEnabled(!busy);
        }
        if (busy) {
            busyLabel = trigger.getText();
            trigger.setText(R.string.connecting);
            txtError.setVisibility(View.GONE);
        } else {
            trigger.setText(busyLabel);
        }
    }

    private void confirmForget() {
        ServerLink.confirmForget(this, () -> {
            if (Computers.hasActive(this)) {  // another saved computer: go to it
                startActivity(new Intent(this, PairActivity.class));
                finish();
                return;
            }
            savedUrls = Collections.emptyList();
            savedKey = "";
            savedFp = "";
            showMode(Mode.QR);
        });
    }

    /** The other computers this phone is paired with: the landing page, to open another. */
    private void chooseComputer() {
        startActivity(new Intent(this, ComputersActivity.class));
        finish();
    }

    private void showError(String msg) {
        txtError.setText(msg);
        txtError.setVisibility(View.VISIBLE);
    }

    @Override
    protected void onDestroy() {
        super.onDestroy();
        executor.shutdown();
    }
}
