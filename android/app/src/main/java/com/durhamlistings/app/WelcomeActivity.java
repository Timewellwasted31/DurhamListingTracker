package com.durhamlistings.app;

import android.accounts.AccountManager;
import android.content.ActivityNotFoundException;
import android.content.Intent;
import android.os.Bundle;
import android.view.View;
import android.widget.TextView;

import androidx.activity.OnBackPressedCallback;
import androidx.activity.result.ActivityResult;
import androidx.activity.result.ActivityResultLauncher;
import androidx.activity.result.contract.ActivityResultContracts;
import androidx.appcompat.app.AppCompatActivity;

import com.google.android.material.textfield.TextInputEditText;
import com.google.android.material.textfield.TextInputLayout;

/**
 * The first time the app opens: what it is, then who's using it (name and email), then on to
 * the screen that connects with a QR code (PairActivity), which carries step 3's instructions.
 */
public class WelcomeActivity extends AppCompatActivity {

    private View groupIntro, groupAbout;
    private TextInputEditText inputName, inputEmail;
    private TextInputLayout layoutName, layoutEmail;

    // Android's own account chooser: the person picks one of this phone's Google accounts and
    // only that address comes back. No permission to read the phone's accounts is needed.
    private final ActivityResultLauncher<Intent> accountPicker =
            registerForActivityResult(new ActivityResultContracts.StartActivityForResult(), this::onAccount);

    private final OnBackPressedCallback backToIntro = new OnBackPressedCallback(false) {
        @Override
        public void handleOnBackPressed() {
            show(false);
        }
    };

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        setContentView(R.layout.activity_welcome);
        getOnBackPressedDispatcher().addCallback(this, backToIntro);

        groupIntro = findViewById(R.id.groupIntro);
        groupAbout = findViewById(R.id.groupAbout);
        inputName = findViewById(R.id.inputName);
        inputEmail = findViewById(R.id.inputEmail);
        layoutName = findViewById(R.id.layoutName);
        layoutEmail = findViewById(R.id.layoutEmail);
        inputName.setText(UserInfo.name(this));
        inputEmail.setText(UserInfo.email(this));

        findViewById(R.id.btnStart).setOnClickListener(v -> show(true));
        findViewById(R.id.btnBack).setOnClickListener(v -> show(false));
        findViewById(R.id.btnContinue).setOnClickListener(v -> register());
        findViewById(R.id.btnUseAccount).setOnClickListener(v -> {
            try {
                accountPicker.launch(AccountManager.newChooseAccountIntent(null, null,
                        new String[]{"com.google"}, null, null, null, null));
            } catch (ActivityNotFoundException e) {
                layoutEmail.setError(getString(R.string.welcome_no_account));
            }
        });
        boolean editing = getIntent().getBooleanExtra("about", false);
        if (editing) findViewById(R.id.btnBack).setVisibility(View.GONE);
        show(editing);
    }

    private void show(boolean about) {
        groupIntro.setVisibility(about ? View.GONE : View.VISIBLE);
        groupAbout.setVisibility(about ? View.VISIBLE : View.GONE);
        // Editing from Help: Back leaves, as it does anywhere else
        backToIntro.setEnabled(about && !getIntent().getBooleanExtra("about", false));
        if (about) inputName.requestFocus();
    }

    private void onAccount(ActivityResult result) {
        if (result.getResultCode() != RESULT_OK || result.getData() == null) return;
        String email = result.getData().getStringExtra(AccountManager.KEY_ACCOUNT_NAME);
        if (email != null && UserInfo.validEmail(email)) {
            inputEmail.setText(email);
            layoutEmail.setError(null);
        }
    }

    private void register() {
        String name = text(inputName), email = text(inputEmail).toLowerCase();
        layoutName.setError(name.isEmpty() ? getString(R.string.welcome_need_name) : null);
        layoutEmail.setError(UserInfo.validEmail(email) ? null : getString(R.string.welcome_need_email));
        if (name.isEmpty() || !UserInfo.validEmail(email)) return;
        UserInfo.register(this, name, email);
        // Changing them later (from Help) goes back where it came from; the first time, on to step 3
        if (!getIntent().getBooleanExtra("about", false)) {
            startActivity(new Intent(this, PairActivity.class).putExtra(PairActivity.EXTRA_ONBOARDING, true));
        }
        finish();
    }

    private static String text(TextView view) {
        return view.getText() == null ? "" : view.getText().toString().trim();
    }
}
