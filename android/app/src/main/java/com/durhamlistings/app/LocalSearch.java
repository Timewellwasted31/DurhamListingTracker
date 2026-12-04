package com.durhamlistings.app;

import android.content.Context;
import android.net.ConnectivityManager;
import android.net.LinkAddress;
import android.net.LinkProperties;
import android.net.Network;
import android.os.SystemClock;

import java.net.Inet4Address;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.net.Socket;
import java.net.URL;
import java.util.ArrayList;
import java.util.Collections;
import java.util.LinkedHashMap;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.TimeUnit;

/**
 * Finds the computer on the home Wi-Fi when its home-network address has changed (the router
 * hands addresses out again from time to time) and none of the saved ones answer.
 *
 * It looks only on the Wi-Fi the phone is on, and only when that is the network one of the
 * computer's saved home addresses belongs to, so a stranger's network is never searched. It
 * asks each address there whether the computer's port is open; the ones that are go to the
 * usual check, where only the computer whose certificate matches the one learned at pairing is
 * sent the key.
 */
final class LocalSearch {

    private static final int CONNECT_MS = 500;
    private static final int THREADS = 48;

    private LocalSearch() {}

    /** Addresses on the home Wi-Fi where the computer's port answers, other than the saved ones.
     *  Empty when the phone isn't on the computer's home network. */
    static List<String> newAddresses(Context context, List<String> saved) {
        long started = SystemClock.elapsedRealtime();
        List<String> out = new ArrayList<>();
        Network wifi = RouterLookup.wifiNetwork(context);
        int[] own = wifi == null ? null : ownAddress(context, wifi);  // {address, prefix length}
        if (own == null) {
            note(context, "not on Wi-Fi", started);
            return out;
        }

        // The saved home addresses on this Wi-Fi, by the block of 256 addresses each is in
        Map<Integer, Set<Integer>> ports = new LinkedHashMap<>();
        Set<Integer> skip = new LinkedHashSet<>();  // already tried, or the phone itself
        skip.add(own[0]);
        for (String url : saved) {
            try {
                URL u = new URL(url);
                Integer ip = ipv4(u.getHost());
                if (!"https".equals(u.getProtocol()) || ip == null || RouterLookup.isPublic(u.getHost())
                        || !sameNetwork(ip, own[0], own[1])) continue;
                int port = u.getPort() > 0 ? u.getPort() : 443;
                Set<Integer> p = ports.get(ip & 0xffffff00);
                if (p == null) ports.put(ip & 0xffffff00, p = new LinkedHashSet<>());
                p.add(port);
                skip.add(ip);
            } catch (Exception ignored) {
                // not an address to search around
            }
        }
        if (ports.isEmpty()) {
            note(context, "this Wi-Fi isn't the computer's home network", started);
            return out;
        }

        List<String> found = Collections.synchronizedList(new ArrayList<>());
        ExecutorService pool = Executors.newFixedThreadPool(THREADS);
        try {
            for (Map.Entry<Integer, Set<Integer>> block : ports.entrySet()) {
                for (int host = 1; host < 255; host++) {
                    int ip = block.getKey() | host;
                    if (skip.contains(ip)) continue;
                    for (int port : block.getValue()) {
                        pool.execute(() -> {
                            if (open(wifi, ip, port)) found.add("https://" + text(ip) + ":" + port);
                        });
                    }
                }
            }
            pool.shutdown();
            pool.awaitTermination(15, TimeUnit.SECONDS);
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
        } finally {
            pool.shutdownNow();
        }
        out.addAll(found);
        note(context, out.isEmpty() ? "nothing on this Wi-Fi answered on the computer's port"
                : "trying " + out.size() + " address(es) where the computer's port answered", started);
        return out;
    }

    /** Whether something accepts a connection at this address and port, over the Wi-Fi. */
    private static boolean open(Network wifi, int ip, int port) {
        try (Socket s = wifi.getSocketFactory().createSocket()) {
            s.connect(new InetSocketAddress(InetAddress.getByName(text(ip)), port), CONNECT_MS);
            return true;
        } catch (Exception e) {
            return false;
        }
    }

    /** The phone's own IPv4 address on the Wi-Fi and its prefix length, or null. */
    private static int[] ownAddress(Context context, Network wifi) {
        ConnectivityManager cm = (ConnectivityManager)
                context.getApplicationContext().getSystemService(Context.CONNECTIVITY_SERVICE);
        LinkProperties lp = cm.getLinkProperties(wifi);
        if (lp == null) return null;
        for (LinkAddress la : lp.getLinkAddresses()) {
            if (la.getAddress() instanceof Inet4Address) {
                return new int[]{toInt(la.getAddress().getAddress()), la.getPrefixLength()};
            }
        }
        return null;
    }

    static boolean sameNetwork(int a, int b, int prefix) {
        // A network wider than 256 addresses still counts; the search covers the saved
        // address's own block of 256
        int mask = prefix <= 0 ? 0 : -1 << (32 - Math.min(prefix, 32));
        return (a & mask) == (b & mask);
    }

    /** "192.168.1.20" as a number, or null if it isn't a literal IPv4 address. */
    static Integer ipv4(String host) {
        if (host == null || !host.matches("\\d{1,3}(\\.\\d{1,3}){3}")) return null;
        String[] parts = host.split("\\.");
        int out = 0;
        for (String p : parts) {
            int v = Integer.parseInt(p);
            if (v > 255) return null;
            out = (out << 8) | v;
        }
        return out;
    }

    static String text(int ip) {
        return ((ip >>> 24) & 0xff) + "." + ((ip >>> 16) & 0xff) + "." + ((ip >>> 8) & 0xff) + "." + (ip & 0xff);
    }

    private static int toInt(byte[] b) {
        return ((b[0] & 0xff) << 24) | ((b[1] & 0xff) << 16) | ((b[2] & 0xff) << 8) | (b[3] & 0xff);
    }

    private static void note(Context context, String what, long started) {
        ConnectionProblems.add(context, null, "local search", "searching the home Wi-Fi for the computer: "
                + what, SystemClock.elapsedRealtime() - started, null);
    }
}
