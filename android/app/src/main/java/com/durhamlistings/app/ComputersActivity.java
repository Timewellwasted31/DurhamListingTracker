package com.durhamlistings.app;

import android.content.Intent;
import android.os.Bundle;
import android.text.format.DateUtils;
import android.view.LayoutInflater;
import android.view.View;
import android.view.ViewGroup;
import android.widget.TextView;

import androidx.appcompat.app.AlertDialog;
import androidx.appcompat.app.AppCompatActivity;
import androidx.core.content.ContextCompat;

import org.json.JSONArray;
import org.json.JSONObject;

import java.util.ArrayList;
import java.util.Collections;
import java.util.List;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

/**
 * The landing page when the phone is paired with several computers: each one's listings, with
 * this phone's access there, whether it answers right now and when it was last opened. Tap one
 * to open it; PairActivity then reaches it as usual.
 */
public class ComputersActivity extends AppCompatActivity {

    private final ExecutorService checks = Executors.newFixedThreadPool(4);
    private int generation;  // checks from an earlier drawing of the list are ignored

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        setContentView(R.layout.activity_computers);
        String name = UserInfo.name(this);
        if (!name.isEmpty()) {
            ((TextView) findViewById(R.id.txtHello)).setText(
                    getString(R.string.computers_hello, name.split(" ")[0]));
        }
        findViewById(R.id.btnAddComputer).setOnClickListener(v -> startActivity(
                new Intent(this, PairActivity.class).putExtra(PairActivity.EXTRA_ADD_COMPUTER, true)));
        findViewById(R.id.btnComputersHelp).setOnClickListener(v -> new AlertDialog.Builder(this)
                .setTitle(R.string.computers_help)
                .setMessage(R.string.computers_help_body)
                .setPositiveButton(android.R.string.ok, null)
                .show());
    }

    @Override
    protected void onStart() {
        super.onStart();
        draw();  // again on coming back, say after adding a computer
    }

    private void draw() {
        JSONArray all = Computers.all(this);
        if (all.length() == 0) {  // nothing left: pair again
            startActivity(new Intent(this, PairActivity.class));
            finish();
            return;
        }
        List<JSONObject> list = new ArrayList<>();
        for (int i = 0; i < all.length(); i++) {
            JSONObject c = all.optJSONObject(i);
            if (c != null) list.add(c);
        }
        // The most recently opened first
        Collections.sort(list, (a, b) -> Long.compare(b.optLong("opened"), a.optLong("opened")));

        int run = ++generation;
        ViewGroup box = findViewById(R.id.listComputers);
        box.removeAllViews();
        LayoutInflater inflater = LayoutInflater.from(this);
        for (JSONObject c : list) {
            View row = inflater.inflate(R.layout.item_computer, box, false);
            String id = c.optString("id");
            ((TextView) row.findViewById(R.id.txtName)).setText(Computers.nameOf(c));
            showRole(row, c.optString("role"));
            long opened = c.optLong("opened");
            ((TextView) row.findViewById(R.id.txtOpened)).setText(opened > 0
                    ? getString(R.string.computers_opened, DateUtils.getRelativeTimeSpanString(
                            opened, System.currentTimeMillis(), DateUtils.MINUTE_IN_MILLIS))
                    : getString(R.string.computers_not_opened));
            TextView status = row.findViewById(R.id.txtStatus);
            status.setText(R.string.computers_checking);
            row.setOnClickListener(v -> open(id));
            row.findViewById(R.id.btnRemove).setOnClickListener(v -> confirmRemove(id, Computers.nameOf(c)));
            box.addView(row);
            check(run, c, row);
        }
    }

    private void showRole(View row, String role) {
        TextView view = row.findViewById(R.id.txtRole);
        int label = "viewer".equals(role) ? R.string.role_viewer : "peer".equals(role) ? R.string.role_peer
                : "admin".equals(role) ? R.string.role_admin : 0;
        view.setVisibility(label == 0 ? View.GONE : View.VISIBLE);
        if (label != 0) view.setText(label);
    }

    /** Asks the computer whether it answers this phone's key, and keeps what it calls itself. */
    private void check(int run, JSONObject c, View row) {
        List<String> urls = new ArrayList<>();
        String server = c.optString("server");
        if (!server.isEmpty()) urls.add(server);
        JSONArray saved = c.optJSONArray("urls");
        for (int i = 0; saved != null && i < saved.length(); i++) {
            String u = saved.optString(i);
            if (!u.isEmpty() && !urls.contains(u)) urls.add(u);
        }
        String id = c.optString("id"), key = c.optString("key"), fp = c.optString("fp");
        checks.execute(() -> {
            JSONObject answer = ServerLink.ping(urls, key, fp);
            runOnUiThread(() -> {
                if (isDestroyed() || run != generation) return;
                TextView status = row.findViewById(R.id.txtStatus);
                if (answer == null) {
                    status.setText(R.string.computers_unreachable);
                    status.setTextColor(0xFFE57373);
                    return;
                }
                status.setText(R.string.computers_online);
                status.setTextColor(ContextCompat.getColor(this, R.color.green));
                String name = answer.optString("name"), role = answer.optString("role");
                Computers.update(this, id, name, role);
                if (!name.isEmpty()) ((TextView) row.findViewById(R.id.txtName)).setText(name);
                if (!role.isEmpty()) showRole(row, role);
            });
        });
    }

    private void open(String id) {
        if (!Computers.activate(this, id)) return;
        startActivity(new Intent(this, PairActivity.class).putExtra(PairActivity.EXTRA_CHOSEN, true));
        finish();
    }

    private void confirmRemove(String id, String name) {
        new AlertDialog.Builder(this)
                .setTitle(getString(R.string.computers_remove_title, name))
                .setMessage(R.string.computers_remove_message)
                .setNegativeButton(android.R.string.cancel, null)
                .setPositiveButton(R.string.computers_remove, (d, w) -> {
                    Computers.forget(this, id);
                    if (Computers.count(this) == 1) {
                        // Only one left: no choice to make, open it
                        startActivity(new Intent(this, PairActivity.class).putExtra(PairActivity.EXTRA_CHOSEN, true));
                        finish();
                        return;
                    }
                    draw();
                })
                .show();
    }

    @Override
    protected void onDestroy() {
        super.onDestroy();
        checks.shutdownNow();
    }
}
