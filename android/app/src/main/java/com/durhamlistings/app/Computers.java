package com.durhamlistings.app;

import android.content.Context;
import android.content.SharedPreferences;

import org.json.JSONArray;
import org.json.JSONObject;

import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;

/**
 * The computers this phone is paired with: your own, and any whose listings someone shared with
 * you. The one in use is kept in ServerLink's keys, where the rest of the app reads it; the others
 * wait in a list beside it. A computer is known by its certificate, so pairing with the same
 * computer again (say, with a different level of access) replaces it rather than adding another.
 */
final class Computers {
    static final String KEY_LIST = "computers";
    static final String KEY_NAME = "server_name";
    static final String KEY_ROLE = "server_role";
    static final String KEY_OPENED = "server_opened";  // when its listings were last opened (ms)

    private Computers() {}

    private static SharedPreferences prefs(Context context) {
        return context.getApplicationContext().getSharedPreferences(ServerLink.PREFS, Context.MODE_PRIVATE);
    }

    static String idOf(String fp, String key) {
        String basis = fp != null && !fp.isEmpty() ? "fp:" + fp : "key:" + key;
        try {
            MessageDigest sha = MessageDigest.getInstance("SHA-256");
            return ServerLink.hex(sha.digest(basis.getBytes(StandardCharsets.UTF_8))).substring(0, 16);
        } catch (Exception e) {
            return Integer.toHexString(basis.hashCode());
        }
    }

    static boolean hasActive(Context context) {
        return !prefs(context).getString(ServerLink.KEY_API, "").isEmpty();
    }

    /** The computer in use, as a list entry, or null. */
    private static JSONObject active(SharedPreferences p) {
        String key = p.getString(ServerLink.KEY_API, "");
        if (key.isEmpty()) return null;
        String fp = p.getString(ServerLink.KEY_FP, "");
        try {
            JSONObject c = new JSONObject();
            c.put("id", idOf(fp, key));
            c.put("name", p.getString(KEY_NAME, ""));
            c.put("role", p.getString(KEY_ROLE, ""));
            c.put("opened", p.getLong(KEY_OPENED, 0));
            c.put("server", p.getString(ServerLink.KEY_SERVER, ""));
            c.put("urls", new JSONArray(p.getString(ServerLink.KEY_URLS, "[]")));
            c.put("key", key);
            c.put("fp", fp);
            return c;
        } catch (Exception e) {
            return null;
        }
    }

    private static JSONArray stored(SharedPreferences p) {
        try {
            return new JSONArray(p.getString(KEY_LIST, "[]"));
        } catch (Exception e) {
            return new JSONArray();
        }
    }

    /** Every paired computer, with the one in use brought up to date in the list. */
    static synchronized JSONArray all(Context context) {
        SharedPreferences p = prefs(context);
        JSONArray list = stored(p);
        JSONObject current = active(p);
        if (current == null) return list;
        JSONArray out = new JSONArray();
        boolean found = false;
        for (int i = 0; i < list.length(); i++) {
            JSONObject c = list.optJSONObject(i);
            if (c == null) continue;
            if (current.optString("id").equals(c.optString("id"))) {
                if (!found) out.put(current);
                found = true;
            } else {
                out.put(c);
            }
        }
        if (!found) out.put(current);
        p.edit().putString(KEY_LIST, out.toString()).apply();
        return out;
    }

    /** Names, levels of access and which is in use: what the listings page may see (no keys). */
    static String forPage(Context context) {
        JSONArray out = new JSONArray();
        String activeId = activeId(context);
        JSONArray list = all(context);
        for (int i = 0; i < list.length(); i++) {
            JSONObject c = list.optJSONObject(i);
            if (c == null) continue;
            try {
                JSONObject row = new JSONObject();
                row.put("id", c.optString("id"));
                row.put("name", nameOf(c));
                row.put("role", c.optString("role"));
                row.put("active", c.optString("id").equals(activeId));
                out.put(row);
            } catch (Exception ignored) {
            }
        }
        return out.toString();
    }

    static String activeId(Context context) {
        JSONObject current = active(prefs(context));
        return current == null ? "" : current.optString("id");
    }

    /** Use another saved computer. False if there's no such computer. */
    static synchronized boolean activate(Context context, String id) {
        JSONArray list = all(context);  // keeps the one in use before it's replaced
        for (int i = 0; i < list.length(); i++) {
            JSONObject c = list.optJSONObject(i);
            if (c != null && c.optString("id").equals(id)) {
                write(context, c);
                // Problems met while reaching one computer are for that computer alone
                ConnectionProblems.clear(context);
                return true;
            }
        }
        return false;
    }

    private static void write(Context context, JSONObject c) {
        JSONArray urls = c.optJSONArray("urls");
        prefs(context).edit()
                .putString(ServerLink.KEY_SERVER, c.optString("server"))
                .putString(ServerLink.KEY_URLS, urls == null ? "[]" : urls.toString())
                .putString(ServerLink.KEY_API, c.optString("key"))
                .putString(ServerLink.KEY_FP, c.optString("fp"))
                .putString(KEY_NAME, c.optString("name"))
                .putString(KEY_ROLE, c.optString("role"))
                .putLong(KEY_OPENED, c.optLong("opened", 0))
                .apply();
    }

    /** How many computers this phone is paired with. */
    static int count(Context context) {
        return all(context).length();
    }

    /** The computer in use was just opened. */
    static void markOpened(Context context) {
        prefs(context).edit().putLong(KEY_OPENED, System.currentTimeMillis()).apply();
        all(context);
    }

    /** What a computer now calls its listings, and this phone's access there, as it just said. */
    static synchronized void update(Context context, String id, String name, String role) {
        if (id.equals(activeId(context))) {
            SharedPreferences.Editor edit = prefs(context).edit();
            if (!name.isEmpty()) edit.putString(KEY_NAME, name);
            if (!role.isEmpty()) edit.putString(KEY_ROLE, role);
            edit.apply();
            all(context);
            return;
        }
        JSONArray list = all(context);
        try {
            for (int i = 0; i < list.length(); i++) {
                JSONObject c = list.optJSONObject(i);
                if (c == null || !c.optString("id").equals(id)) continue;
                if (!name.isEmpty()) c.put("name", name);
                if (!role.isEmpty()) c.put("role", role);
            }
        } catch (Exception ignored) {
        }
        prefs(context).edit().putString(KEY_LIST, list.toString()).apply();
    }

    /** Forget one computer, in use or not. */
    static synchronized void forget(Context context, String id) {
        if (id.equals(activeId(context))) {
            forgetActive(context);
            return;
        }
        JSONArray list = all(context);
        JSONArray kept = new JSONArray();
        for (int i = 0; i < list.length(); i++) {
            JSONObject c = list.optJSONObject(i);
            if (c != null && !c.optString("id").equals(id)) kept.put(c);
        }
        prefs(context).edit().putString(KEY_LIST, kept.toString()).apply();
    }

    /** A computer's display name: what it calls its listings, or its address. */
    static String nameOf(JSONObject c) {
        String name = c.optString("name");
        return name.isEmpty() ? hostOf(c.optString("server")) : name;
    }

    /** Forget the computer in use. Returns true if another saved computer took its place. */
    static synchronized boolean forgetActive(Context context) {
        String gone = activeId(context);
        JSONArray list = all(context);
        JSONArray kept = new JSONArray();
        for (int i = 0; i < list.length(); i++) {
            JSONObject c = list.optJSONObject(i);
            if (c != null && !c.optString("id").equals(gone)) kept.put(c);
        }
        if (kept.length() == 0) {
            ServerLink.forget(context);
            return false;
        }
        prefs(context).edit().putString(KEY_LIST, kept.toString()).apply();
        write(context, kept.optJSONObject(0));
        ConnectionProblems.clear(context);
        return true;
    }

    private static String hostOf(String url) {
        try {
            return android.net.Uri.parse(url).getHost();
        } catch (Exception e) {
            return url;
        }
    }
}
