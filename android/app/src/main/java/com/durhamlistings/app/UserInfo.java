package com.durhamlistings.app;

import android.content.Context;
import android.content.SharedPreferences;

import org.json.JSONObject;

/**
 * Who uses this phone: the name and email given when the app was first opened. Kept apart from
 * the paired computers (ServerLink.PREFS), so disconnecting from one doesn't forget the person.
 * It never leaves the phone by itself: the email fills in when an invite asks for it, and is
 * marked confirmed once an invite's emailed code proved it.
 */
final class UserInfo {

    private static final String PREFS = "durham_listings_user";
    private static final String KEY_NAME = "name";
    private static final String KEY_EMAIL = "email";
    private static final String KEY_CONFIRMED = "email_confirmed";
    private static final String KEY_DONE = "onboarded";

    private UserInfo() {}

    private static SharedPreferences prefs(Context context) {
        return context.getApplicationContext().getSharedPreferences(PREFS, Context.MODE_PRIVATE);
    }

    static boolean registered(Context context) {
        return prefs(context).getBoolean(KEY_DONE, false);
    }

    static String name(Context context) {
        return prefs(context).getString(KEY_NAME, "");
    }

    static String email(Context context) {
        return prefs(context).getString(KEY_EMAIL, "");
    }

    static void register(Context context, String name, String email) {
        SharedPreferences p = prefs(context);
        boolean same = email.equalsIgnoreCase(p.getString(KEY_EMAIL, ""));
        p.edit().putString(KEY_NAME, name).putString(KEY_EMAIL, email)
                .putBoolean(KEY_CONFIRMED, same && p.getBoolean(KEY_CONFIRMED, false))
                .putBoolean(KEY_DONE, true).apply();
    }

    /** An invite's code reached this address: it's theirs. */
    static void confirmEmail(Context context, String email) {
        prefs(context).edit().putString(KEY_EMAIL, email).putBoolean(KEY_CONFIRMED, true)
                .putBoolean(KEY_DONE, true).apply();
    }

    static boolean validEmail(String email) {
        return email != null && email.matches("[^@\\s]+@[^@\\s]+\\.[^@\\s]+");
    }

    /** For the listings page: {name, email, confirmed}. */
    static String forPage(Context context) {
        try {
            SharedPreferences p = prefs(context);
            return new JSONObject().put("name", p.getString(KEY_NAME, ""))
                    .put("email", p.getString(KEY_EMAIL, ""))
                    .put("confirmed", p.getBoolean(KEY_CONFIRMED, false)).toString();
        } catch (Exception e) {
            return "{}";
        }
    }
}
