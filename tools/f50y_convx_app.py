#!/usr/bin/env python3
"""
F50Y-adapted Convx Music player (com.convx.music) builder.

Adapts cosmictaserdev-creator/Convx for LYF JioPhone F50Y (Android 6.0.1 API 23,
240x320 keypad screen, 405MB RAM) using:
  - Official Convx launcher icon & obsidian/crimson (#0A0A0B / #FA2D48) design tokens
  - Convx InnerTube YouTube Music protocol (WEB_REMIX search/home + IOS direct m4a stream)
  - LRCLIB synced lyrics ([mm:ss.xx]) + offline /sdcard/Music scanner
  - Foreground MediaPlayer service with hardware D-pad navigation & stream volume control
"""

import os
from typing import Callable

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONVX_ICON = os.path.join(ROOT_DIR, "custom", "assets", "convx_ic_launcher.png")

CONVX_MANIFEST = """<?xml version="1.0" encoding="utf-8"?>
<manifest xmlns:android="http://schemas.android.com/apk/res/android"
    package="com.convx.music"
    android:versionCode="3"
    android:versionName="2.1-f50y">
    <uses-sdk android:minSdkVersion="23" android:targetSdkVersion="23" />
    <uses-permission android:name="android.permission.INTERNET" />
    <uses-permission android:name="android.permission.ACCESS_NETWORK_STATE" />
    <uses-permission android:name="android.permission.WAKE_LOCK" />
    <uses-permission android:name="android.permission.READ_EXTERNAL_STORAGE" />
    <uses-permission android:name="android.permission.FOREGROUND_SERVICE" />
    <uses-permission android:name="android.permission.FOREGROUND_SERVICE_MEDIA_PLAYBACK" />
    <uses-permission android:name="android.permission.POST_NOTIFICATIONS" />
    <application
        android:label="Convx"
        android:icon="@mipmap/ic_launcher"
        android:usesCleartextTraffic="true"
        android:allowBackup="false">
        <activity
            android:name=".ConvxActivity"
            android:label="Convx"
            android:launchMode="singleTop"
            android:windowSoftInputMode="stateHidden|adjustResize"
            android:theme="@android:style/Theme.Material.NoActionBar"
            android:exported="true">
            <intent-filter>
                <action android:name="android.intent.action.MAIN" />
                <category android:name="android.intent.category.LAUNCHER" />
            </intent-filter>
        </activity>
        <service
            android:name=".ConvxService"
            android:foregroundServiceType="mediaPlayback"
            android:exported="true">
            <intent-filter>
                <action android:name="com.convx.music.QUERY" />
                <action android:name="com.convx.music.TOGGLE" />
                <action android:name="com.convx.music.PREV" />
                <action android:name="com.convx.music.NEXT" />
            </intent-filter>
        </service>
    </application>
</manifest>
"""

CONVX_INNERTUBE_JAVA = r"""package com.convx.music;

import android.content.Context;
import android.database.Cursor;
import android.net.Uri;
import android.provider.MediaStore;
import android.util.Base64;
import java.io.BufferedReader;
import java.io.File;
import java.io.InputStreamReader;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.net.URLEncoder;
import java.util.ArrayList;
import java.util.Collections;
import java.util.Comparator;
import java.util.HashMap;
import java.util.HashSet;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import java.util.regex.Matcher;
import java.util.regex.Pattern;
import javax.crypto.Cipher;
import javax.crypto.spec.SecretKeySpec;
import org.json.JSONArray;
import org.json.JSONObject;

public final class ConvxInnertube {
    public static final String UA_WEB =
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:128.0) Gecko/20100101 Firefox/128.0";
    public static final String UA_IOS =
        "com.google.ios.youtube/21.03.1 (iPhone16,2; U; CPU iOS 18_3 like Mac OS X)";

    private static final String SONG_PARAMS = "EgWKAQIIAWoMEAMQBBAJEAoQBRAV";
    public static final String[] HOME_DISCOVERY_QUERIES = {
        "Trending Hindi Songs", "Latest Bollywood Hits", "Global Pop Hits", "Lo-Fi Chill Beats", "Punjabi Hit Songs"
    };
    private static volatile String cachedVisitorData = null;

    public static class PageResult {
        public final List<Track> tracks = new ArrayList<>();
        public String continuation = null;
    }

    public static class Track {
        public String id;
        public String title;
        public String artist;
        public String subtitle;
        public String localPath;
        public int durationSec;
        public String cachedUrl;
        public long cacheExpiresAt;
    }

    public static class LyricLine {
        public int timeMs;
        public String text;
    }

    private ConvxInnertube() {}

    public static Map<String, String> iosMediaHeaders() {
        Map<String, String> m = new HashMap<>();
        m.put("User-Agent", UA_IOS);
        return m;
    }

    private static String httpPostJson(String endpoint, String clientName, String clientVer, String clientId, String ua, String visitorData, boolean isWeb, String jsonBody) throws Exception {
        URL u = new URL("https://music.youtube.com/youtubei/v1/" + endpoint + "?prettyPrint=false");
        HttpURLConnection conn = (HttpURLConnection) u.openConnection();
        conn.setConnectTimeout(12000);
        conn.setReadTimeout(15000);
        conn.setRequestMethod("POST");
        conn.setDoOutput(true);
        conn.setRequestProperty("Content-Type", "application/json; charset=UTF-8");
        conn.setRequestProperty("User-Agent", ua);
        conn.setRequestProperty("X-YouTube-Client-Name", clientId);
        conn.setRequestProperty("X-YouTube-Client-Version", clientVer);
        if (visitorData != null && !visitorData.isEmpty()) {
            conn.setRequestProperty("X-Goog-Visitor-Id", visitorData);
        }
        if (isWeb) {
            conn.setRequestProperty("Origin", "https://music.youtube.com");
            conn.setRequestProperty("Referer", "https://music.youtube.com/");
        }
        try (OutputStream os = conn.getOutputStream()) {
            os.write(jsonBody.getBytes("UTF-8"));
        }
        int code = conn.getResponseCode();
        BufferedReader br = new BufferedReader(new InputStreamReader(
            code >= 400 ? conn.getErrorStream() : conn.getInputStream(), "UTF-8"));
        StringBuilder sb = new StringBuilder();
        String line;
        while ((line = br.readLine()) != null) sb.append(line);
        br.close();
        if (code >= 400) throw new Exception("HTTP " + code);
        return sb.toString();
    }

    private static String httpGet(String urlStr) throws Exception {
        URL u = new URL(urlStr);
        HttpURLConnection conn = (HttpURLConnection) u.openConnection();
        conn.setConnectTimeout(10000);
        conn.setReadTimeout(12000);
        conn.setRequestProperty("User-Agent", "Convx-F50Y/1.0");
        int code = conn.getResponseCode();
        if (code >= 400) throw new Exception("HTTP " + code);
        BufferedReader br = new BufferedReader(new InputStreamReader(conn.getInputStream(), "UTF-8"));
        StringBuilder sb = new StringBuilder();
        String line;
        while ((line = br.readLine()) != null) sb.append(line);
        br.close();
        return sb.toString();
    }

    private static JSONObject makeContext(String clientName, String clientVer, String visitorData, boolean isIos) throws Exception {
        JSONObject client = new JSONObject();
        client.put("clientName", clientName);
        client.put("clientVersion", clientVer);
        client.put("hl", "en");
        client.put("gl", "IN");
        if (visitorData != null && !visitorData.isEmpty()) {
            client.put("visitorData", visitorData);
        }
        if (isIos) {
            client.put("deviceMake", "Apple");
            client.put("deviceModel", "iPhone16,2");
            client.put("osName", "iOS");
            client.put("osVersion", "18.3.2.22D82");
        }
        JSONObject ctx = new JSONObject();
        ctx.put("client", client);
        return ctx;
    }

    private static void saveVisitorData(JSONObject root) {
        if (root == null) return;
        JSONObject rc = root.optJSONObject("responseContext");
        if (rc != null) {
            String vd = rc.optString("visitorData", "");
            if (!vd.isEmpty()) cachedVisitorData = vd;
        }
    }

    private static String runsText(JSONObject textObj) {
        if (textObj == null) return "";
        JSONArray runs = textObj.optJSONArray("runs");
        if (runs == null) return "";
        StringBuilder sb = new StringBuilder();
        for (int i = 0; i < runs.length(); i++) {
            JSONObject r = runs.optJSONObject(i);
            if (r != null) sb.append(r.optString("text", ""));
        }
        return sb.toString().trim();
    }

    private static void collectTracks(Object node, List<Track> primary, List<Track> secondary, Set<String> seen) {
        if (node instanceof JSONObject) {
            JSONObject obj = (JSONObject) node;
            if (obj.has("musicResponsiveListItemRenderer")) {
                JSONObject r = obj.optJSONObject("musicResponsiveListItemRenderer");
                if (r != null) {
                    String vid = null;
                    JSONObject pid = r.optJSONObject("playlistItemData");
                    if (pid != null) vid = pid.optString("videoId", null);
                    if (vid == null || vid.isEmpty()) {
                        JSONObject ov = r.optJSONObject("overlay");
                        JSONObject mt = ov != null ? ov.optJSONObject("musicItemThumbnailOverlayRenderer") : null;
                        JSONObject ct = mt != null ? mt.optJSONObject("content") : null;
                        JSONObject pb = ct != null ? ct.optJSONObject("musicPlayButtonRenderer") : null;
                        JSONObject pn = pb != null ? pb.optJSONObject("playNavigationEndpoint") : null;
                        JSONObject we = pn != null ? pn.optJSONObject("watchEndpoint") : null;
                        if (we != null) vid = we.optString("videoId", null);
                    }
                    JSONArray cols = r.optJSONArray("flexColumns");
                    String title = "";
                    String sub = "";
                    if (cols != null && cols.length() > 0) {
                        JSONObject c0 = cols.optJSONObject(0);
                        JSONObject fc0 = c0 != null ? c0.optJSONObject("musicResponsiveListItemFlexColumnRenderer") : null;
                        title = runsText(fc0 != null ? fc0.optJSONObject("text") : null);
                    }
                    if (cols != null && cols.length() > 1) {
                        JSONObject c1 = cols.optJSONObject(1);
                        JSONObject fc1 = c1 != null ? c1.optJSONObject("musicResponsiveListItemFlexColumnRenderer") : null;
                        sub = runsText(fc1 != null ? fc1.optJSONObject("text") : null);
                    }
                    if (vid != null && !vid.isEmpty() && !title.isEmpty() && seen.add(vid)) {
                        Track t = new Track();
                        t.id = vid;
                        t.title = title;
                        t.subtitle = sub;
                        t.artist = extractArtist(sub);
                        primary.add(t);
                    }
                }
            } else if (obj.has("musicTwoRowItemRenderer")) {
                JSONObject r = obj.optJSONObject("musicTwoRowItemRenderer");
                if (r != null) {
                    JSONObject nav = r.optJSONObject("navigationEndpoint");
                    JSONObject we = nav != null ? nav.optJSONObject("watchEndpoint") : null;
                    String vid = we != null ? we.optString("videoId", null) : null;
                    String title = runsText(r.optJSONObject("title"));
                    String sub = runsText(r.optJSONObject("subtitle"));
                    if (vid != null && !vid.isEmpty() && !title.isEmpty() && seen.add(vid)) {
                        Track t = new Track();
                        t.id = vid;
                        t.title = title;
                        t.subtitle = sub;
                        t.artist = extractArtist(sub);
                        secondary.add(t);
                    }
                }
            }
            JSONArray names = obj.names();
            if (names != null) {
                for (int i = 0; i < names.length(); i++) {
                    String k = names.optString(i);
                    collectTracks(obj.opt(k), primary, secondary, seen);
                }
            }
        } else if (node instanceof JSONArray) {
            JSONArray arr = (JSONArray) node;
            for (int i = 0; i < arr.length(); i++) {
                collectTracks(arr.opt(i), primary, secondary, seen);
            }
        }
    }

    private static List<Track> mergeTracks(JSONObject root) {
        List<Track> primary = new ArrayList<>();
        List<Track> secondary = new ArrayList<>();
        collectTracks(root, primary, secondary, new HashSet<String>());
        primary.addAll(secondary);
        return primary;
    }

    private static String extractArtist(String sub) {
        if (sub == null || sub.isEmpty()) return "YouTube Music";
        int dot = sub.indexOf('\u2022');
        String first = dot > 0 ? sub.substring(0, dot).trim() : sub.trim();
        if ("Song".equalsIgnoreCase(first) || "Video".equalsIgnoreCase(first)) {
            int dot2 = sub.indexOf('\u2022', dot + 1);
            if (dot2 > dot) return sub.substring(dot + 1, dot2).trim();
            if (dot > 0) return sub.substring(dot + 1).trim();
        }
        return first.isEmpty() ? "YouTube Music" : first;
    }

    private static int parseDurationSec(String lenText) {
        if (lenText == null || lenText.isEmpty()) return 0;
        String[] p = lenText.trim().split(":");
        try {
            int sec = 0;
            for (String s : p) {
                sec = sec * 60 + Integer.parseInt(s.trim());
            }
            return sec;
        } catch (Exception ignored) {
            return 0;
        }
    }

    private static String findContinuation(Object node) {
        if (node instanceof JSONObject) {
            JSONObject obj = (JSONObject) node;
            for (String k : new String[] { "nextRadioContinuationData", "nextContinuationData" }) {
                if (obj.has(k)) {
                    JSONObject cd = obj.optJSONObject(k);
                    if (cd != null) {
                        String tok = cd.optString("continuation", "");
                        if (!tok.isEmpty()) return tok;
                    }
                }
            }
            if (obj.has("continuationCommand")) {
                JSONObject cc = obj.optJSONObject("continuationCommand");
                if (cc != null) {
                    String tok = cc.optString("token", "");
                    if (!tok.isEmpty()) return tok;
                }
            }
            JSONArray names = obj.names();
            if (names != null) {
                for (int i = 0; i < names.length(); i++) {
                    String res = findContinuation(obj.opt(names.optString(i)));
                    if (res != null) return res;
                }
            }
        } else if (node instanceof JSONArray) {
            JSONArray arr = (JSONArray) node;
            for (int i = 0; i < arr.length(); i++) {
                String res = findContinuation(arr.opt(i));
                if (res != null) return res;
            }
        }
        return null;
    }

    private static void collectPanelTracks(Object node, List<Track> out, Set<String> seen) {
        if (node instanceof JSONObject) {
            JSONObject obj = (JSONObject) node;
            if (obj.has("playlistPanelVideoRenderer")) {
                JSONObject r = obj.optJSONObject("playlistPanelVideoRenderer");
                if (r != null) {
                    String vid = r.optString("videoId", null);
                    String title = runsText(r.optJSONObject("title"));
                    String byline = runsText(r.optJSONObject("shortBylineText"));
                    if (byline.isEmpty()) byline = runsText(r.optJSONObject("longBylineText"));
                    String lenStr = runsText(r.optJSONObject("lengthText"));
                    if (vid != null && !vid.isEmpty() && !title.isEmpty() && seen.add(vid)) {
                        Track t = new Track();
                        t.id = vid;
                        t.title = title;
                        t.artist = extractArtist(byline);
                        t.subtitle = lenStr.isEmpty() ? byline : (byline + " \u2022 " + lenStr);
                        t.durationSec = parseDurationSec(lenStr);
                        out.add(t);
                    }
                }
            }
            JSONArray names = obj.names();
            if (names != null) {
                for (int i = 0; i < names.length(); i++) {
                    collectPanelTracks(obj.opt(names.optString(i)), out, seen);
                }
            }
        } else if (node instanceof JSONArray) {
            JSONArray arr = (JSONArray) node;
            for (int i = 0; i < arr.length(); i++) {
                collectPanelTracks(arr.opt(i), out, seen);
            }
        }
    }

    public static List<Track> fetchHomeTracks() throws Exception {
        return fetchHomePage().tracks;
    }

    public static PageResult fetchHomePage() throws Exception {
        JSONObject req = new JSONObject();
        req.put("context", makeContext("WEB_REMIX", "1.20260323.03.00", cachedVisitorData, false));
        req.put("browseId", "FEmusic_home");
        String raw = httpPostJson("browse", "WEB_REMIX", "1.20260323.03.00", "67", UA_WEB, cachedVisitorData, true, req.toString());
        JSONObject root = new JSONObject(raw);
        saveVisitorData(root);
        PageResult pr = new PageResult();
        pr.tracks.addAll(mergeTracks(root));
        if (pr.tracks.isEmpty()) {
            return searchTracksPage(HOME_DISCOVERY_QUERIES[0], null);
        }
        return pr;
    }

    public static PageResult fetchHomeNext(int discoveryIdx, String continuation) throws Exception {
        String q = HOME_DISCOVERY_QUERIES[Math.abs(discoveryIdx) % HOME_DISCOVERY_QUERIES.length];
        return searchTracksPage(q, continuation);
    }

    public static List<Track> searchTracks(String query) throws Exception {
        return searchTracksPage(query, null).tracks;
    }

    public static PageResult searchTracksPage(String query, String continuation) throws Exception {
        JSONObject req = new JSONObject();
        req.put("context", makeContext("WEB_REMIX", "1.20260323.03.00", cachedVisitorData, false));
        if (continuation != null && !continuation.isEmpty()) {
            req.put("continuation", continuation);
        } else {
            req.put("query", query);
            req.put("params", SONG_PARAMS);
        }
        String raw = httpPostJson("search", "WEB_REMIX", "1.20260323.03.00", "67", UA_WEB, cachedVisitorData, true, req.toString());
        JSONObject root = new JSONObject(raw);
        saveVisitorData(root);
        PageResult pr = new PageResult();
        pr.tracks.addAll(mergeTracks(root));
        pr.continuation = findContinuation(root);
        if (pr.tracks.isEmpty() && continuation == null) {
            req.remove("params");
            raw = httpPostJson("search", "WEB_REMIX", "1.20260323.03.00", "67", UA_WEB, cachedVisitorData, true, req.toString());
            root = new JSONObject(raw);
            saveVisitorData(root);
            pr.tracks.addAll(mergeTracks(root));
            pr.continuation = findContinuation(root);
        }
        return pr;
    }

    public static PageResult fetchRadioNext(String seedVideoId, String seedTitle, String seedArtist, String continuation) throws Exception {
        JSONObject req = new JSONObject();
        req.put("context", makeContext("WEB_REMIX", "1.20260323.03.00", cachedVisitorData, false));
        if (continuation != null && !continuation.isEmpty()) {
            req.put("continuation", continuation);
        } else {
            req.put("videoId", seedVideoId);
            req.put("playlistId", "RDAMVM" + seedVideoId);
            req.put("isAudioOnly", true);
        }
        String raw = httpPostJson("next", "WEB_REMIX", "1.20260323.03.00", "67", UA_WEB, cachedVisitorData, true, req.toString());
        JSONObject root = new JSONObject(raw);
        saveVisitorData(root);
        PageResult pr = new PageResult();
        collectPanelTracks(root, pr.tracks, new HashSet<String>());
        pr.continuation = findContinuation(root);
        if (pr.tracks.isEmpty() && continuation == null && seedTitle != null && !seedTitle.isEmpty()) {
            return searchTracksPage(seedTitle + (seedArtist != null && !seedArtist.isEmpty() ? " " + seedArtist : ""), null);
        }
        return pr;
    }

    private static String decryptSaavnUrl(String encB64) {
        try {
            byte[] raw = Base64.decode(encB64, Base64.DEFAULT);
            Cipher cipher = Cipher.getInstance("DES/ECB/PKCS5Padding");
            cipher.init(Cipher.DECRYPT_MODE, new SecretKeySpec("38346591".getBytes("US-ASCII"), "DES"));
            String dec = new String(cipher.doFinal(raw), "UTF-8").trim();
            if (dec.contains("_96.mp4")) dec = dec.replace("_96.mp4", "_160.mp4");
            return dec.startsWith("http") ? dec : null;
        } catch (Exception ignored) {
            return null;
        }
    }

    private static String resolveFullCdnStream(Track t) {
        try {
            String baseTitle = t.title != null ? t.title.replaceAll("\\s*[\\(\\[].*?[\\)\\]]", "").trim() : "";
            if (baseTitle.isEmpty()) baseTitle = t.title != null ? t.title : "";
            String art = (t.artist != null && !"YouTube Music".equals(t.artist)) ? t.artist.split("[,&\\u2022]")[0].trim() : "";
            String q = URLEncoder.encode((baseTitle + " " + art).trim(), "UTF-8");
            String raw = httpGet("https://www.jiosaavn.com/api.php?__call=search.getResults&_format=json&_marker=0&api_version=4&ctx=web6dot0&q=" + q + "&n=5");
            JSONObject obj = new JSONObject(raw);
            JSONArray res = obj.optJSONArray("results");
            if ((res == null || res.length() == 0) && !art.isEmpty()) {
                raw = httpGet("https://www.jiosaavn.com/api.php?__call=search.getResults&_format=json&_marker=0&api_version=4&ctx=web6dot0&q=" + URLEncoder.encode(baseTitle, "UTF-8") + "&n=5");
                res = new JSONObject(raw).optJSONArray("results");
            }
            if (res == null) return null;
            String wantTitle = baseTitle.toLowerCase(Locale.US).replaceAll("[^a-z0-9]", "");
            for (int i = 0; i < res.length(); i++) {
                JSONObject item = res.optJSONObject(i);
                if (item == null) continue;
                String candTitle = item.optString("title", "").replace("&quot;", "\"").replace("&amp;", "&").toLowerCase(Locale.US).replaceAll("[^a-z0-9]", "");
                if (!wantTitle.isEmpty() && !candTitle.isEmpty()
                    && !(candTitle.contains(wantTitle) || wantTitle.contains(candTitle))) {
                    continue;
                }
                JSONObject mi = item.optJSONObject("more_info");
                if (mi == null) continue;
                String enc = mi.optString("encrypted_media_url", "");
                if (enc.isEmpty()) continue;
                String cdn = decryptSaavnUrl(enc);
                if (cdn != null) {
                    try {
                        int dur = Integer.parseInt(mi.optString("duration", "0"));
                        if (dur > 0 && t.durationSec <= 0) t.durationSec = dur;
                    } catch (Exception ignored) {}
                    return cdn;
                }
            }
        } catch (Exception ignored) {}
        return null;
    }

    public static void resolveAudioStream(Track t) throws Exception {
        if (t.localPath != null) {
            t.cachedUrl = t.localPath;
            return;
        }
        long now = System.currentTimeMillis();
        if (t.cachedUrl != null && now < t.cacheExpiresAt) {
            return;
        }
        // Prefer full un-truncated AAC MP4 CDN stream if track exists in catalog
        String fullCdn = resolveFullCdnStream(t);
        if (fullCdn != null) {
            t.cachedUrl = fullCdn;
            t.cacheExpiresAt = now + 3600000L;
            return;
        }
        if (cachedVisitorData == null) {
            try { fetchHomeTracks(); } catch (Exception ignored) {}
        }
        JSONObject cpCtx = new JSONObject();
        cpCtx.put("signatureTimestamp", 20073);
        JSONObject pbCtx = new JSONObject();
        pbCtx.put("contentPlaybackContext", cpCtx);

        JSONObject root = null;
        String lastErr = "Unplayable";
        String[] tryVisitors = { cachedVisitorData, null };
        for (String vd : tryVisitors) {
            JSONObject req = new JSONObject();
            req.put("context", makeContext("IOS", "21.03.1", vd, true));
            req.put("videoId", t.id);
            req.put("playbackContext", pbCtx);
            req.put("contentCheckOk", true);
            req.put("racyCheckOk", true);
            String raw = httpPostJson("player", "IOS", "21.03.1", "5", UA_IOS, vd, false, req.toString());
            JSONObject cand = new JSONObject(raw);
            JSONObject ps = cand.optJSONObject("playabilityStatus");
            String st = ps != null ? ps.optString("status", "") : "";
            if ("OK".equals(st) && cand.optJSONObject("streamingData") != null) {
                root = cand;
                break;
            }
            if (ps != null) lastErr = ps.optString("reason", st);
        }
        if (root == null) throw new Exception("Stream: " + lastErr);
        JSONObject vd = root.optJSONObject("videoDetails");
        if (vd != null) {
            try {
                int len = Integer.parseInt(vd.optString("lengthSeconds", "0"));
                if (len > 0) t.durationSec = len;
            } catch (Exception ignored) {}
        }
        JSONObject sd = root.optJSONObject("streamingData");
        if (sd == null) throw new Exception("No streamingData");

        String best140 = null;
        String bestAudioMp4 = null;
        String bestAny = null;

        JSONArray adaptive = sd.optJSONArray("adaptiveFormats");
        if (adaptive != null) {
            for (int i = 0; i < adaptive.length(); i++) {
                JSONObject f = adaptive.optJSONObject(i);
                if (f == null) continue;
                String url = f.optString("url", "");
                if (url.isEmpty()) continue;
                int itag = f.optInt("itag", 0);
                String mime = f.optString("mimeType", "");
                if (itag == 140) best140 = url;
                else if (mime.startsWith("audio/mp4")) {
                    if (bestAudioMp4 == null) bestAudioMp4 = url;
                } else if (mime.startsWith("audio/")) {
                    if (bestAny == null) bestAny = url;
                }
            }
        }
        if (best140 == null && bestAudioMp4 == null) {
            JSONArray fmts = sd.optJSONArray("formats");
            if (fmts != null) {
                for (int i = 0; i < fmts.length(); i++) {
                    JSONObject f = fmts.optJSONObject(i);
                    if (f == null) continue;
                    String url = f.optString("url", "");
                    if (!url.isEmpty()) { bestAny = url; break; }
                }
            }
        }
        String picked = best140 != null ? best140 : (bestAudioMp4 != null ? bestAudioMp4 : bestAny);
        if (picked == null) throw new Exception("No direct audio stream");
        t.cachedUrl = picked;
        long expSec = 18000L;
        try { expSec = Long.parseLong(sd.optString("expiresInSeconds", "18000")); } catch (Exception ignored) {}
        t.cacheExpiresAt = now + Math.max(60000L, (expSec - 120L) * 1000L);
    }

    public static List<LyricLine> fetchLyrics(String title, String artist) {
        List<LyricLine> out = new ArrayList<>();
        try {
            String cleanTitle = title.replaceAll("\\s*[\\(\\[].*?[\\)\\]]", "").trim();
            if (cleanTitle.isEmpty()) cleanTitle = title;
            String q = URLEncoder.encode(cleanTitle + (artist != null && !artist.isEmpty() ? " " + artist : ""), "UTF-8");
            String raw = httpGet("https://lrclib.net/api/search?q=" + q);
            JSONArray arr = new JSONArray(raw);
            String synced = null;
            String plain = null;
            for (int i = 0; i < arr.length(); i++) {
                JSONObject o = arr.optJSONObject(i);
                if (o == null) continue;
                String s = o.optString("syncedLyrics", "");
                String p = o.optString("plainLyrics", "");
                if (!s.isEmpty() && !"null".equals(s)) { synced = s; break; }
                if (plain == null && !p.isEmpty() && !"null".equals(p)) plain = p;
            }
            if (synced != null) {
                Pattern pat = Pattern.compile("\\[(\\d+):(\\d+(?:\\.\\d+)?)\\]\\s*(.*)");
                for (String ln : synced.split("\n")) {
                    Matcher m = pat.matcher(ln.trim());
                    if (m.find()) {
                        int min = Integer.parseInt(m.group(1));
                        double sec = Double.parseDouble(m.group(2));
                        String txt = m.group(3).trim();
                        if (!txt.isEmpty()) {
                            LyricLine ll = new LyricLine();
                            ll.timeMs = (int) Math.round((min * 60.0 + sec) * 1000.0);
                            ll.text = txt;
                            out.add(ll);
                        }
                    }
                }
                Collections.sort(out, new Comparator<LyricLine>() {
                    @Override public int compare(LyricLine a, LyricLine b) { return a.timeMs - b.timeMs; }
                });
            } else if (plain != null) {
                for (String ln : plain.split("\n")) {
                    String t = ln.trim();
                    if (!t.isEmpty()) {
                        LyricLine ll = new LyricLine();
                        ll.timeMs = -1;
                        ll.text = t;
                        out.add(ll);
                    }
                }
            }
        } catch (Exception ignored) {}
        return out;
    }

    public static List<Track> scanLocalMusic(Context ctx) {
        List<Track> out = new ArrayList<>();
        Set<String> seenPaths = new HashSet<>();
        try {
            Cursor c = ctx.getContentResolver().query(
                MediaStore.Audio.Media.EXTERNAL_CONTENT_URI,
                new String[] {
                    MediaStore.Audio.Media.DATA,
                    MediaStore.Audio.Media.TITLE,
                    MediaStore.Audio.Media.ARTIST,
                    MediaStore.Audio.Media.DURATION
                },
                MediaStore.Audio.Media.IS_MUSIC + "!=0",
                null,
                MediaStore.Audio.Media.TITLE + " ASC"
            );
            if (c != null) {
                try {
                    while (c.moveToNext()) {
                        String path = c.getString(0);
                        if (path == null || !new File(path).exists() || !seenPaths.add(path)) continue;
                        Track t = new Track();
                        t.id = "local:" + path;
                        t.title = c.getString(1);
                        if (t.title == null || t.title.trim().isEmpty()) t.title = new File(path).getName();
                        t.artist = c.getString(2);
                        if (t.artist == null || t.artist.equals("<unknown>")) t.artist = "Local Audio";
                        t.durationSec = Math.max(0, c.getInt(3) / 1000);
                        t.subtitle = t.artist + " \u2022 Offline";
                        t.localPath = path;
                        out.add(t);
                    }
                } finally {
                    c.close();
                }
            }
        } catch (Exception ignored) {}

        String[] dirs = { "/sdcard/Music", "/sdcard/Download", "/sdcard" };
        for (String d : dirs) {
            File dir = new File(d);
            File[] files = dir.listFiles();
            if (files == null) continue;
            for (File f : files) {
                if (!f.isFile()) continue;
                String low = f.getName().toLowerCase(Locale.US);
                if (!(low.endsWith(".mp3") || low.endsWith(".m4a") || low.endsWith(".aac") || low.endsWith(".ogg") || low.endsWith(".wav") || low.endsWith(".flac"))) {
                    continue;
                }
                if (!seenPaths.add(f.getAbsolutePath())) continue;
                Track t = new Track();
                t.id = "local:" + f.getAbsolutePath();
                t.title = f.getName().replaceFirst("\\.[^.]+$", "");
                t.artist = "Offline File";
                t.subtitle = f.getParentFile().getName() + " \u2022 Local";
                t.localPath = f.getAbsolutePath();
                out.add(t);
            }
        }
        return out;
    }
}
"""

CONVX_SERVICE_JAVA = r"""package com.convx.music;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.content.Context;
import android.content.Intent;
import android.media.AudioManager;
import android.media.MediaPlayer;
import android.net.Uri;
import android.net.wifi.WifiManager;
import android.os.Build;
import android.os.Handler;
import android.os.IBinder;
import android.os.Looper;
import android.os.PowerManager;
import android.util.Log;
import java.io.BufferedReader;
import java.io.InputStream;
import java.io.InputStreamReader;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.InetAddress;
import java.net.ServerSocket;
import java.net.Socket;
import java.net.URL;
import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

public class ConvxService extends Service {
    public static final String ACTION_PLAY_QUEUE = "com.convx.music.PLAY_QUEUE";
    public static final String ACTION_TOGGLE = "com.convx.music.TOGGLE";
    public static final String ACTION_NEXT = "com.convx.music.NEXT";
    public static final String ACTION_PREV = "com.convx.music.PREV";
    public static final String ACTION_SEEK_REL = "com.convx.music.SEEK_REL";
    public static final String ACTION_STOP = "com.convx.music.STOP";
    public static final String ACTION_QUERY = "com.convx.music.QUERY";
    public static final String ACTION_STATE = "com.convx.music.STATE";

    public interface StateListener {
        void onStateChanged();
    }

    public static final List<ConvxInnertube.Track> queue = new ArrayList<>();
    public static volatile int currentIndex = -1;
    public static volatile boolean isPlaying = false;
    public static volatile boolean isLoading = false;
    public static volatile String statusMessage = "Select a track";
    public static final List<ConvxInnertube.LyricLine> lyrics = new ArrayList<>();
    public static volatile int posMs = 0;
    public static volatile int durMs = 0;
    public static volatile StateListener listener = null;

    private static final List<ConvxInnertube.Track> pendingQueue = new ArrayList<>();
    private static int pendingIndex = 0;

    private MediaPlayer mp;
    private AudioManager am;
    private WifiManager.WifiLock wifiLock;
    private final ExecutorService exec = Executors.newSingleThreadExecutor();
    private final ExecutorService autoExec = Executors.newSingleThreadExecutor();
    private final ExecutorService proxyPool = Executors.newCachedThreadPool();
    private final Handler mainH = new Handler(Looper.getMainLooper());
    private int playGeneration = 0;
    private int queueGeneration = 0;
    private volatile String activeStreamUrl = null;
    private ServerSocket proxyServer = null;
    private int proxyPort = 0;
    private String lastBroadcastKey = "";
    private String radioContinuation = null;
    private String radioSeedId = null;
    private volatile boolean isFetchingMore = false;

    private final AudioManager.OnAudioFocusChangeListener focusListener = new AudioManager.OnAudioFocusChangeListener() {
        @Override
        public void onAudioFocusChange(int focusChange) {
            if (focusChange == AudioManager.AUDIOFOCUS_LOSS) {
                pausePlayback();
            } else if (focusChange == AudioManager.AUDIOFOCUS_LOSS_TRANSIENT) {
                pausePlayback();
            }
        }
    };

    private final Runnable progressTask = new Runnable() {
        @Override
        public void run() {
            if (mp != null && isPlaying) {
                try {
                    posMs = mp.getCurrentPosition();
                    int d = mp.getDuration();
                    if (d > 0) durMs = d;
                    notifyUi();
                } catch (Exception ignored) {}
            }
            mainH.postDelayed(this, 450L);
        }
    };

    public static void playQueue(Context ctx, List<ConvxInnertube.Track> items, int idx) {
        synchronized (pendingQueue) {
            pendingQueue.clear();
            pendingQueue.addAll(items);
            pendingIndex = idx;
        }
        Intent i = new Intent(ctx, ConvxService.class);
        i.setAction(ACTION_PLAY_QUEUE);
        ctx.startService(i);
    }

    public static void sendAction(Context ctx, String action) {
        Intent i = new Intent(ctx, ConvxService.class);
        i.setAction(action);
        ctx.startService(i);
    }

    public static void seekRelative(Context ctx, int deltaMs) {
        Intent i = new Intent(ctx, ConvxService.class);
        i.setAction(ACTION_SEEK_REL);
        i.putExtra("delta", deltaMs);
        ctx.startService(i);
    }

    public static ConvxInnertube.Track currentTrack() {
        if (currentIndex >= 0 && currentIndex < queue.size()) return queue.get(currentIndex);
        return null;
    }

    @Override
    public void onCreate() {
        super.onCreate();
        am = (AudioManager) getSystemService(AUDIO_SERVICE);
        try {
            WifiManager wm = (WifiManager) getApplicationContext().getSystemService(WIFI_SERVICE);
            if (wm != null) {
                wifiLock = wm.createWifiLock(WifiManager.WIFI_MODE_FULL_HIGH_PERF, "ConvxWifi");
                wifiLock.setReferenceCounted(false);
            }
        } catch (Exception ignored) {}
        startLocalProxy();
        mainH.postDelayed(progressTask, 450L);
    }

    private void startLocalProxy() {
        try {
            proxyServer = new ServerSocket(0, 8, InetAddress.getByName("127.0.0.1"));
            proxyPort = proxyServer.getLocalPort();
            Thread acceptThread = new Thread(new Runnable() {
                @Override
                public void run() {
                    while (proxyServer != null && !proxyServer.isClosed()) {
                        try {
                            final Socket client = proxyServer.accept();
                            proxyPool.execute(new Runnable() {
                                @Override public void run() { handleProxyClient(client); }
                            });
                        } catch (Exception ignored) {
                            break;
                        }
                    }
                }
            }, "ConvxProxy");
            acceptThread.setDaemon(true);
            acceptThread.start();
        } catch (Exception ignored) {}
    }

    private void handleProxyClient(Socket client) {
        try {
            client.setSoTimeout(20000);
            BufferedReader br = new BufferedReader(new InputStreamReader(client.getInputStream(), "US-ASCII"));
            String reqLine = br.readLine();
            if (reqLine == null || reqLine.isEmpty()) {
                client.close();
                return;
            }
            String rangeHdr = null;
            String line;
            while ((line = br.readLine()) != null && !line.isEmpty()) {
                if (line.regionMatches(true, 0, "Range:", 0, 6)) {
                    rangeHdr = line.substring(6).trim();
                }
            }
            boolean isHead = reqLine.startsWith("HEAD ");
            String target = activeStreamUrl;
            if (target == null || target.isEmpty()) {
                OutputStream os = client.getOutputStream();
                os.write("HTTP/1.1 404 Not Found\r\nConnection: close\r\n\r\n".getBytes("US-ASCII"));
                os.flush();
                client.close();
                return;
            }

            long reqStart = 0L;
            long reqEnd = -1L;
            if (rangeHdr != null && rangeHdr.startsWith("bytes=")) {
                String spec = rangeHdr.substring(6).split(",")[0].trim();
                int dash = spec.indexOf('-');
                if (dash >= 0) {
                    String s1 = spec.substring(0, dash).trim();
                    String s2 = spec.substring(dash + 1).trim();
                    if (!s1.isEmpty()) reqStart = Long.parseLong(s1);
                    if (!s2.isEmpty()) reqEnd = Long.parseLong(s2);
                }
            }

            Log.i("ConvxProxy", "REQ " + reqLine + " range=" + rangeHdr);
            long firstChunkEnd = reqEnd >= 0 ? Math.min(reqEnd, reqStart + 262143L) : (reqStart + 262143L);
            HttpURLConnection c0 = openUpstream(target, "bytes=" + reqStart + "-" + firstChunkEnd, isHead);
            int code = c0.getResponseCode();
            String ct = c0.getContentType();
            if (ct == null || ct.isEmpty()) ct = "audio/mp4";
            String cr = c0.getHeaderField("Content-Range");
            long totalLen = -1L;
            if (cr != null && cr.contains("/")) {
                try { totalLen = Long.parseLong(cr.substring(cr.indexOf('/') + 1).trim()); } catch (Exception ignored) {}
            }
            if (totalLen <= 0 && code == 200) {
                String cl = c0.getHeaderField("Content-Length");
                if (cl != null) try { totalLen = Long.parseLong(cl.trim()); } catch (Exception ignored) {}
            }
            Log.i("ConvxProxy", "UP0 code=" + code + " ct=" + ct + " cr=" + cr + " total=" + totalLen);

            OutputStream out = client.getOutputStream();
            if (code >= 400 || totalLen <= 0) {
                int errCode = code >= 400 ? code : 502;
                out.write(("HTTP/1.1 " + errCode + " Error\r\nConnection: close\r\n\r\n").getBytes("US-ASCII"));
                out.flush();
                c0.disconnect();
                client.close();
                return;
            }

            long finalEnd = reqEnd >= 0 ? Math.min(reqEnd, totalLen - 1L) : (totalLen - 1L);
            long outLen = Math.max(0L, finalEnd - reqStart + 1L);
            boolean partial = (rangeHdr != null);
            StringBuilder hdr = new StringBuilder();
            hdr.append("HTTP/1.1 ").append(partial ? "206 Partial Content" : "200 OK").append("\r\n");
            hdr.append("Content-Type: ").append(ct).append("\r\n");
            hdr.append("Accept-Ranges: bytes\r\n");
            hdr.append("Content-Length: ").append(outLen).append("\r\n");
            if (partial) {
                hdr.append("Content-Range: bytes ").append(reqStart).append("-").append(finalEnd).append("/").append(totalLen).append("\r\n");
            }
            hdr.append("Connection: close\r\n\r\n");
            out.write(hdr.toString().getBytes("US-ASCII"));
            if (isHead) {
                out.flush();
                c0.disconnect();
                client.close();
                return;
            }

            long cursor = reqStart;
            long sent = 0L;
            HttpURLConnection curConn = c0;
            while (cursor <= finalEnd) {
                if (curConn == null) {
                    long cEnd = Math.min(finalEnd, cursor + 524287L);
                    curConn = openUpstream(target, "bytes=" + cursor + "-" + cEnd, false);
                    int sc = curConn.getResponseCode();
                    if (sc >= 400) {
                        Log.e("ConvxProxy", "Chunk err HTTP " + sc + " at " + cursor);
                        curConn.disconnect();
                        break;
                    }
                }
                InputStream in = curConn.getInputStream();
                byte[] buf = new byte[32768];
                int n;
                long chunkRead = 0L;
                while ((n = in.read(buf)) > 0) {
                    long remain = (finalEnd - cursor + 1L);
                    int toWrite = (int) Math.min((long) n, remain);
                    if (toWrite <= 0) break;
                    out.write(buf, 0, toWrite);
                    cursor += toWrite;
                    sent += toWrite;
                    chunkRead += toWrite;
                }
                in.close();
                curConn.disconnect();
                curConn = null;
                if (chunkRead == 0L) break;
            }
            out.flush();
            Log.i("ConvxProxy", "DONE sent=" + sent + " / " + outLen);
        } catch (Exception e) {
            Log.e("ConvxProxy", "ERR " + e);
        } finally {
            try { client.close(); } catch (Exception ignored) {}
        }
    }

    private HttpURLConnection openUpstream(String target, String byteRange, boolean isHead) throws Exception {
        String curUrl = target;
        HttpURLConnection conn = null;
        for (int redir = 0; redir < 4; redir++) {
            conn = (HttpURLConnection) new URL(curUrl).openConnection();
            conn.setInstanceFollowRedirects(false);
            conn.setConnectTimeout(12000);
            conn.setReadTimeout(20000);
            conn.setRequestMethod(isHead ? "HEAD" : "GET");
            boolean isYt = curUrl.contains("googlevideo.com") || curUrl.contains("youtube.com");
            conn.setRequestProperty("User-Agent", isYt ? ConvxInnertube.UA_IOS : "Mozilla/5.0 (Linux; Android 6.0.1) AppleWebKit/537.36");
            conn.setRequestProperty("Accept", "*/*");
            conn.setRequestProperty("Accept-Encoding", "identity");
            conn.setRequestProperty("Connection", "close");
            if (byteRange != null) {
                conn.setRequestProperty("Range", byteRange);
            }
            int code = conn.getResponseCode();
            if (code == 301 || code == 302 || code == 303 || code == 307 || code == 308) {
                String loc = conn.getHeaderField("Location");
                conn.disconnect();
                if (loc == null || loc.isEmpty()) break;
                curUrl = loc;
                continue;
            }
            return conn;
        }
        return conn;
    }

    @Override
    public IBinder onBind(Intent intent) {
        return null;
    }

    @Override
    public int onStartCommand(Intent intent, int flags, int startId) {
        String act = intent != null ? intent.getAction() : null;
        if (ACTION_PLAY_QUEUE.equals(act)) {
            queueGeneration++;
            radioContinuation = null;
            radioSeedId = null;
            isFetchingMore = false;
            synchronized (pendingQueue) {
                queue.clear();
                queue.addAll(pendingQueue);
                currentIndex = Math.max(0, Math.min(pendingIndex, queue.size() - 1));
            }
            loadAndPlayCurrent(false);
        } else if (ACTION_TOGGLE.equals(act)) {
            if (mp != null) {
                try {
                    if (isPlaying) pausePlayback();
                    else resumePlayback();
                } catch (Exception ignored) {}
            } else if (!queue.isEmpty()) {
                loadAndPlayCurrent(false);
            }
        } else if (ACTION_NEXT.equals(act)) {
            if (!queue.isEmpty()) {
                currentIndex = (currentIndex + 1) % queue.size();
                loadAndPlayCurrent(false);
            }
        } else if (ACTION_PREV.equals(act)) {
            if (!queue.isEmpty()) {
                currentIndex = (currentIndex - 1 + queue.size()) % queue.size();
                loadAndPlayCurrent(false);
            }
        } else if (ACTION_SEEK_REL.equals(act)) {
            int delta = intent.getIntExtra("delta", 0);
            if (mp != null && durMs > 0) {
                try {
                    int target = Math.max(0, Math.min(durMs - 500, mp.getCurrentPosition() + delta));
                    mp.seekTo(target);
                    posMs = target;
                    notifyUi();
                } catch (Exception ignored) {}
            }
        } else if (ACTION_STOP.equals(act)) {
            releasePlayer();
            isPlaying = false;
            isLoading = false;
            statusMessage = "Stopped";
            stopForeground(true);
            broadcastState(true);
            notifyUi();
            stopSelf();
        } else if (ACTION_QUERY.equals(act)) {
            broadcastState(true);
            if (!isPlaying && !isLoading && currentTrack() == null) {
                stopSelf();
            }
        }
        return START_NOT_STICKY;
    }

    private void loadAndPlayCurrent(final boolean isRetry) {
        final ConvxInnertube.Track t = currentTrack();
        if (t == null) return;
        final int gen = ++playGeneration;
        releasePlayer();
        isPlaying = false;
        isLoading = true;
        posMs = 0;
        durMs = t.durationSec * 1000;
        statusMessage = "Connecting stream...";
        synchronized (lyrics) {
            lyrics.clear();
        }
        notifyUi();
        updateNotif();
        maybeExpandQueue(t);

        if (wifiLock != null && !wifiLock.isHeld()) {
            try { wifiLock.acquire(); } catch (Exception ignored) {}
        }

        exec.execute(new Runnable() {
            @Override
            public void run() {
                try {
                    if (isRetry) t.cachedUrl = null;
                    ConvxInnertube.resolveAudioStream(t);
                    if (gen != playGeneration) return;
                    mainH.post(new Runnable() {
                        @Override
                        public void run() {
                            if (gen != playGeneration) return;
                            startMediaPlayer(t, gen, isRetry);
                        }
                    });
                } catch (final Exception e) {
                    if (gen != playGeneration) return;
                    mainH.post(new Runnable() {
                        @Override
                        public void run() {
                            isLoading = false;
                            isPlaying = false;
                            statusMessage = "Error: " + e.getMessage();
                            notifyUi();
                        }
                    });
                }
            }
        });
    }

    private void startMediaPlayer(final ConvxInnertube.Track t, final int gen, final boolean isRetry) {
        try {
            if (am != null) {
                am.requestAudioFocus(focusListener, AudioManager.STREAM_MUSIC, AudioManager.AUDIOFOCUS_GAIN);
            }
            MediaPlayer player = new MediaPlayer();
            player.setWakeMode(getApplicationContext(), PowerManager.PARTIAL_WAKE_LOCK);
            player.setAudioStreamType(AudioManager.STREAM_MUSIC);
            if (t.localPath != null) {
                player.setDataSource(t.localPath);
            } else if (proxyPort > 0) {
                activeStreamUrl = t.cachedUrl;
                player.setDataSource("http://127.0.0.1:" + proxyPort + "/play?g=" + gen);
            } else {
                player.setDataSource(getApplicationContext(), Uri.parse(t.cachedUrl), ConvxInnertube.iosMediaHeaders());
            }
            player.setOnPreparedListener(new MediaPlayer.OnPreparedListener() {
                @Override
                public void onPrepared(MediaPlayer p) {
                    if (gen != playGeneration) {
                        p.release();
                        return;
                    }
                    isLoading = false;
                    isPlaying = true;
                    statusMessage = "Playing";
                    durMs = p.getDuration() > 0 ? p.getDuration() : Math.max(durMs, t.durationSec * 1000);
                    p.start();
                    updateNotif();
                    notifyUi();
                }
            });
            player.setOnCompletionListener(new MediaPlayer.OnCompletionListener() {
                @Override
                public void onCompletion(MediaPlayer p) {
                    if (gen != playGeneration) return;
                    if (!queue.isEmpty()) {
                        currentIndex = (currentIndex + 1) % queue.size();
                        loadAndPlayCurrent(false);
                    }
                }
            });
            player.setOnErrorListener(new MediaPlayer.OnErrorListener() {
                @Override
                public boolean onError(MediaPlayer p, int what, int extra) {
                    if (gen != playGeneration) return true;
                    if (!isRetry && t.localPath == null) {
                        loadAndPlayCurrent(true);
                        return true;
                    }
                    isLoading = false;
                    isPlaying = false;
                    statusMessage = "Playback failed (" + what + ")";
                    notifyUi();
                    return true;
                }
            });
            mp = player;
            statusMessage = "Buffering...";
            notifyUi();
            player.prepareAsync();
        } catch (Exception e) {
            isLoading = false;
            isPlaying = false;
            statusMessage = "Play error: " + e.getMessage();
            notifyUi();
        }
    }

    private void pausePlayback() {
        if (mp != null) {
            try {
                if (mp.isPlaying()) mp.pause();
            } catch (Exception ignored) {}
        }
        isPlaying = false;
        statusMessage = "Paused";
        updateNotif();
        notifyUi();
    }

    private void resumePlayback() {
        if (mp != null) {
            try {
                if (am != null) {
                    am.requestAudioFocus(focusListener, AudioManager.STREAM_MUSIC, AudioManager.AUDIOFOCUS_GAIN);
                }
                mp.start();
                isPlaying = true;
                statusMessage = "Playing";
                updateNotif();
                notifyUi();
            } catch (Exception ignored) {}
        }
    }

    private void releasePlayer() {
        if (mp != null) {
            try { mp.stop(); } catch (Exception ignored) {}
            try { mp.release(); } catch (Exception ignored) {}
            mp = null;
        }
    }

    private void updateNotif() {
        ConvxInnertube.Track t = currentTrack();
        String title = t != null ? t.title : "Convx";
        String text = (t != null ? t.artist : "Ready") + " \u2022 " + (isLoading ? "Buffering" : (isPlaying ? "Playing" : "Paused"));
        Intent openIntent = new Intent(this, ConvxActivity.class);
        openIntent.setFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP | Intent.FLAG_ACTIVITY_CLEAR_TOP);
        PendingIntent openPi = PendingIntent.getActivity(this, 0, openIntent, PendingIntent.FLAG_UPDATE_CURRENT);

        Intent togIntent = new Intent(this, ConvxService.class).setAction(ACTION_TOGGLE);
        PendingIntent togPi = PendingIntent.getService(this, 1, togIntent, PendingIntent.FLAG_UPDATE_CURRENT);

        Intent nxtIntent = new Intent(this, ConvxService.class).setAction(ACTION_NEXT);
        PendingIntent nxtPi = PendingIntent.getService(this, 2, nxtIntent, PendingIntent.FLAG_UPDATE_CURRENT);

        Notification.Builder nb = new Notification.Builder(this)
            .setSmallIcon(android.R.drawable.ic_media_play)
            .setContentTitle(title)
            .setContentText(text)
            .setContentIntent(openPi)
            .setOngoing(isPlaying || isLoading)
            .addAction(isPlaying ? android.R.drawable.ic_media_pause : android.R.drawable.ic_media_play, isPlaying ? "Pause" : "Play", togPi)
            .addAction(android.R.drawable.ic_media_next, "Next", nxtPi);
        if (Build.VERSION.SDK_INT >= 26) {
            NotificationManager nm = (NotificationManager) getSystemService(NOTIFICATION_SERVICE);
            if (nm != null && nm.getNotificationChannel("convx_play") == null) {
                nm.createNotificationChannel(new NotificationChannel("convx_play", "Convx Music", NotificationManager.IMPORTANCE_LOW));
            }
            nb.setChannelId("convx_play");
        }
        Notification n = nb.build();
        startForeground(101, n);
    }

    private void maybeExpandQueue(final ConvxInnertube.Track cur) {
        if (isFetchingMore || cur == null || cur.localPath != null || cur.id == null) return;
        final int remaining = queue.size() - 1 - currentIndex;
        if (remaining > 8 && queue.size() > 25) return;
        final int qGen = queueGeneration;
        final String useCont = (cur.id.equals(radioSeedId) ? radioContinuation : null);
        isFetchingMore = true;
        autoExec.execute(new Runnable() {
            @Override
            public void run() {
                try {
                    final ConvxInnertube.PageResult pr = ConvxInnertube.fetchRadioNext(cur.id, cur.title, cur.artist, useCont);
                    mainH.post(new Runnable() {
                        @Override
                        public void run() {
                            isFetchingMore = false;
                            if (qGen != queueGeneration || pr == null || pr.tracks.isEmpty()) return;
                            java.util.HashSet<String> existing = new java.util.HashSet<String>();
                            for (ConvxInnertube.Track qt : queue) {
                                if (qt.id != null) existing.add(qt.id);
                            }
                            int added = 0;
                            for (ConvxInnertube.Track nt : pr.tracks) {
                                if (nt.id != null && existing.add(nt.id)) {
                                    queue.add(nt);
                                    added++;
                                }
                            }
                            radioSeedId = cur.id;
                            radioContinuation = pr.continuation;
                            if (added > 0) notifyUi();
                        }
                    });
                } catch (Exception ignored) {
                    mainH.post(new Runnable() {
                        @Override public void run() { isFetchingMore = false; }
                    });
                }
            }
        });
    }

    private void broadcastState(boolean force) {
        try {
            ConvxInnertube.Track t = currentTrack();
            boolean hasTrack = (t != null);
            String title = t != null ? t.title : "";
            String artist = t != null ? t.artist : "";
            String key = hasTrack + "|" + isPlaying + "|" + isLoading + "|" + title + "|" + artist;
            if (!force && key.equals(lastBroadcastKey)) return;
            lastBroadcastKey = key;
            Intent b = new Intent(ACTION_STATE);
            b.putExtra("hasTrack", hasTrack);
            b.putExtra("playing", isPlaying);
            b.putExtra("loading", isLoading);
            b.putExtra("title", title);
            b.putExtra("artist", artist);
            sendBroadcast(b);
        } catch (Exception ignored) {}
    }

    private void notifyUi() {
        broadcastState(false);
        StateListener l = listener;
        if (l != null) {
            try { l.onStateChanged(); } catch (Exception ignored) {}
        }
    }

    @Override
    public void onDestroy() {
        mainH.removeCallbacks(progressTask);
        releasePlayer();
        if (wifiLock != null && wifiLock.isHeld()) {
            try { wifiLock.release(); } catch (Exception ignored) {}
        }
        exec.shutdownNow();
        autoExec.shutdownNow();
        proxyPool.shutdownNow();
        if (proxyServer != null) {
            try { proxyServer.close(); } catch (Exception ignored) {}
            proxyServer = null;
        }
        super.onDestroy();
    }
}
"""

CONVX_ACTIVITY_JAVA = r"""package com.convx.music;

import android.app.Activity;
import android.content.Context;
import android.graphics.Color;
import android.graphics.Typeface;
import android.graphics.drawable.GradientDrawable;
import android.media.AudioManager;
import android.os.Bundle;
import android.text.TextUtils;
import android.view.Gravity;
import android.view.KeyEvent;
import android.view.View;
import android.view.ViewGroup;
import android.view.inputmethod.EditorInfo;
import android.view.inputmethod.InputMethodManager;
import android.widget.AbsListView;
import android.widget.AdapterView;
import android.widget.BaseAdapter;
import android.widget.EditText;
import android.widget.FrameLayout;
import android.widget.LinearLayout;
import android.widget.ListView;
import android.widget.ProgressBar;
import android.widget.TextView;
import java.util.ArrayList;
import java.util.List;
import java.util.Locale;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

public class ConvxActivity extends Activity implements ConvxService.StateListener {
    private static final int TAB_HOME = 0;
    private static final int TAB_SEARCH = 1;
    private static final int TAB_PLAYER = 2;
    private static final int TAB_LOCAL = 3;

    private int listSelected(ListView lv, TrackAdapter ad) {
        int sel = lv.getSelectedItemPosition();
        return sel >= 0 ? sel : ad.selected;
    }

    private void handleTrackDpad(int kc, ListView lv, TrackAdapter ad, List<ConvxInnertube.Track> list) {
        int cur = listSelected(lv, ad);
        if (kc == KeyEvent.KEYCODE_DPAD_DOWN && cur + 1 < list.size()) {
            cur++;
            ad.setSelected(cur);
            lv.setSelection(cur);
            if (cur >= list.size() - 4) {
                if (lv == homeList) loadMoreHomeAsync();
                else if (lv == searchList && !showingPresets) loadMoreSearchAsync();
            }
        } else if (kc == KeyEvent.KEYCODE_DPAD_UP && cur > 0) {
            cur--;
            ad.setSelected(cur);
            lv.setSelection(cur);
        }
    }

    private static final String[] PRESETS = {
        "Trending Hindi", "Arijit Singh", "Lo-Fi Chill", "English Pop", "Phonk Beats", "90s Bollywood"
    };

    private int activeTab = TAB_HOME;
    private final TextView[] tabViews = new TextView[4];
    private FrameLayout contentDeck;
    private TextView topStatus;
    private TextView miniBar;
    private TextView footerView;

    // Home Tab
    private LinearLayout homePane;
    private ListView homeList;
    private TextView homeMsg;
    private final List<ConvxInnertube.Track> homeTracks = new ArrayList<>();
    private TrackAdapter homeAdapter;
    private int homeDiscoveryIdx = 0;
    private String homeNextToken = null;
    private boolean homeLoadingMore = false;

    // Search Tab
    private LinearLayout searchPane;
    private EditText searchInput;
    private ListView searchList;
    private TextView searchMsg;
    private final List<ConvxInnertube.Track> searchTracks = new ArrayList<>();
    private boolean showingPresets = true;
    private TrackAdapter searchAdapter;
    private String lastSearchQuery = "";
    private String searchNextToken = null;
    private boolean searchLoadingMore = false;

    // Player Tab
    private LinearLayout playerPane;
    private TextView npTitle;
    private TextView npArtist;
    private TextView npStatus;
    private ProgressBar npProgress;
    private TextView npTime;
    private TextView npVol;
    private TextView npQueueInfo;
    private TextView btnPrev;
    private TextView btnPlay;
    private TextView btnNext;

    // Local Tab
    private LinearLayout localPane;
    private ListView localList;
    private TextView localMsg;
    private final List<ConvxInnertube.Track> localTracks = new ArrayList<>();
    private TrackAdapter localAdapter;

    private AudioManager am;
    private final ExecutorService io = Executors.newCachedThreadPool();

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        am = (AudioManager) getSystemService(AUDIO_SERVICE);

        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setBackgroundColor(0xFF0A0A0B);

        // Top Convx brand strip
        LinearLayout hdr = new LinearLayout(this);
        hdr.setOrientation(LinearLayout.HORIZONTAL);
        hdr.setBackgroundColor(0xFF141416);
        hdr.setPadding(6, 4, 6, 4);
        hdr.setGravity(Gravity.CENTER_VERTICAL);

        TextView brand = new TextView(this);
        brand.setText("CONVX");
        brand.setTextColor(0xFFFA2D48);
        brand.setTextSize(12.5f);
        brand.setTypeface(Typeface.DEFAULT_BOLD);
        hdr.addView(brand, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));

        TextView quickSearch = new TextView(this);
        quickSearch.setText("Search");
        quickSearch.setTextColor(Color.WHITE);
        quickSearch.setTextSize(9.5f);
        quickSearch.setTypeface(Typeface.DEFAULT_BOLD);
        quickSearch.setPadding(6, 2, 6, 2);
        GradientDrawable sBg = new GradientDrawable();
        sBg.setColor(0xFF2C2C2E);
        sBg.setCornerRadius(6f);
        quickSearch.setBackground(sBg);
        quickSearch.setClickable(true);
        quickSearch.setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View v) { switchTab(TAB_SEARCH); }
        });
        LinearLayout.LayoutParams qslp = new LinearLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        qslp.setMargins(0, 0, 6, 0);
        hdr.addView(quickSearch, qslp);

        topStatus = new TextView(this);
        topStatus.setTextColor(0xFF98989D);
        topStatus.setTextSize(10f);
        topStatus.setGravity(Gravity.END);
        hdr.addView(topStatus);
        root.addView(hdr, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));

        // 4 Tab Selector Bar
        LinearLayout tabRow = new LinearLayout(this);
        tabRow.setOrientation(LinearLayout.HORIZONTAL);
        tabRow.setBackgroundColor(0xFF141416);
        tabRow.setPadding(4, 2, 4, 4);
        String[] tabNames = { "1.Home", "2.Search", "3.Play", "4.Local" };
        for (int i = 0; i < 4; i++) {
            final int ti = i;
            TextView tv = new TextView(this);
            tv.setText(tabNames[i]);
            tv.setTextSize(10f);
            tv.setGravity(Gravity.CENTER);
            tv.setPadding(2, 4, 2, 4);
            tv.setClickable(true);
            tv.setOnClickListener(new View.OnClickListener() {
                @Override public void onClick(View v) { switchTab(ti); }
            });
            LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f);
            lp.setMargins(2, 0, 2, 0);
            tabRow.addView(tv, lp);
            tabViews[i] = tv;
        }
        root.addView(tabRow, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));

        View divider = new View(this);
        divider.setBackgroundColor(0xFFFA2D48);
        root.addView(divider, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, 1));

        contentDeck = new FrameLayout(this);
        buildHomeTab();
        buildSearchTab();
        buildPlayerTab();
        buildLocalTab();
        contentDeck.addView(homePane);
        contentDeck.addView(searchPane);
        contentDeck.addView(playerPane);
        contentDeck.addView(localPane);
        root.addView(contentDeck, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, 0, 1f));

        // Mini Now Playing Bar (when off Player tab)
        miniBar = new TextView(this);
        miniBar.setBackgroundColor(0xFF1F1215);
        miniBar.setTextColor(Color.WHITE);
        miniBar.setTextSize(10f);
        miniBar.setSingleLine(true);
        miniBar.setEllipsize(TextUtils.TruncateAt.END);
        miniBar.setPadding(6, 4, 6, 4);
        miniBar.setVisibility(View.GONE);
        miniBar.setClickable(true);
        miniBar.setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View v) { switchTab(TAB_PLAYER); }
        });
        root.addView(miniBar, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));

        // Key guide footer
        footerView = new TextView(this);
        footerView.setBackgroundColor(0xFF111114);
        footerView.setTextColor(0xFF98989D);
        footerView.setTextSize(9.5f);
        footerView.setGravity(Gravity.CENTER);
        footerView.setPadding(2, 3, 2, 3);
        root.addView(footerView, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));

        setContentView(root);
        switchTab(ConvxService.currentTrack() != null ? TAB_PLAYER : TAB_HOME);
        loadHomeAsync();
        loadLocalAsync();
    }

    private void buildHomeTab() {
        homePane = new LinearLayout(this);
        homePane.setOrientation(LinearLayout.VERTICAL);

        homeMsg = new TextView(this);
        homeMsg.setText("Loading YouTube Music...");
        homeMsg.setTextColor(0xFF98989D);
        homeMsg.setTextSize(10.5f);
        homeMsg.setPadding(8, 6, 8, 4);
        homePane.addView(homeMsg);

        homeList = new ListView(this);
        homeList.setDividerHeight(1);
        homeList.setFocusable(true);
        homeAdapter = new TrackAdapter(homeTracks);
        homeList.setAdapter(homeAdapter);
        homeList.setOnItemSelectedListener(new AdapterView.OnItemSelectedListener() {
            @Override public void onItemSelected(AdapterView<?> p, View v, int pos, long id) {
                homeAdapter.setSelected(pos);
            }
            @Override public void onNothingSelected(AdapterView<?> p) {}
        });
        homeList.setOnItemClickListener(new AdapterView.OnItemClickListener() {
            @Override public void onItemClick(AdapterView<?> p, View v, int pos, long id) {
                if (pos >= 0 && pos < homeTracks.size()) {
                    ConvxService.playQueue(ConvxActivity.this, homeTracks, pos);
                    switchTab(TAB_PLAYER);
                }
            }
        });
        homeList.setOnScrollListener(new AbsListView.OnScrollListener() {
            @Override public void onScrollStateChanged(AbsListView v, int state) {}
            @Override public void onScroll(AbsListView v, int first, int vis, int total) {
                if (total > 0 && (first + vis) >= total - 4) loadMoreHomeAsync();
            }
        });
        homePane.addView(homeList, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, 0, 1f));
    }

    private void buildSearchTab() {
        searchPane = new LinearLayout(this);
        searchPane.setOrientation(LinearLayout.VERTICAL);

        LinearLayout box = new LinearLayout(this);
        box.setOrientation(LinearLayout.HORIZONTAL);
        box.setPadding(6, 5, 6, 4);

        searchInput = new EditText(this);
        searchInput.setHint("Search YT Music...");
        searchInput.setHintTextColor(0xFF636366);
        searchInput.setTextColor(Color.WHITE);
        searchInput.setTextSize(11.5f);
        searchInput.setSingleLine(true);
        searchInput.setImeOptions(EditorInfo.IME_ACTION_SEARCH);
        GradientDrawable etBg = new GradientDrawable();
        etBg.setColor(0xFF1C1C1E);
        etBg.setCornerRadius(6f);
        etBg.setStroke(1, 0xFF3A3A3C);
        searchInput.setBackground(etBg);
        searchInput.setPadding(6, 5, 6, 5);
        searchInput.setOnEditorActionListener(new TextView.OnEditorActionListener() {
            @Override
            public boolean onEditorAction(TextView v, int actionId, KeyEvent ev) {
                runSearch(searchInput.getText().toString().trim());
                return true;
            }
        });
        box.addView(searchInput, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));

        TextView goBtn = new TextView(this);
        goBtn.setText("GO");
        goBtn.setTextColor(Color.WHITE);
        goBtn.setTextSize(10.5f);
        goBtn.setTypeface(Typeface.DEFAULT_BOLD);
        goBtn.setPadding(8, 6, 8, 6);
        GradientDrawable gBg = new GradientDrawable();
        gBg.setColor(0xFFFA2D48);
        gBg.setCornerRadius(6f);
        goBtn.setBackground(gBg);
        goBtn.setClickable(true);
        goBtn.setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View v) { runSearch(searchInput.getText().toString().trim()); }
        });
        LinearLayout.LayoutParams glp = new LinearLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        glp.setMargins(4, 0, 0, 0);
        box.addView(goBtn, glp);
        searchPane.addView(box);

        searchMsg = new TextView(this);
        searchMsg.setText("Type song & press OK (Down: Quick Picks)");
        searchMsg.setTextColor(0xFF98989D);
        searchMsg.setTextSize(9.5f);
        searchMsg.setPadding(6, 1, 6, 3);
        searchPane.addView(searchMsg);

        searchList = new ListView(this);
        searchList.setDividerHeight(1);
        searchList.setFocusable(true);
        searchAdapter = new TrackAdapter(searchTracks);
        searchList.setAdapter(searchAdapter);
        seedSearchPresets();
        searchList.setOnItemSelectedListener(new AdapterView.OnItemSelectedListener() {
            @Override public void onItemSelected(AdapterView<?> p, View v, int pos, long id) {
                searchAdapter.setSelected(pos);
            }
            @Override public void onNothingSelected(AdapterView<?> p) {}
        });
        searchList.setOnItemClickListener(new AdapterView.OnItemClickListener() {
            @Override public void onItemClick(AdapterView<?> p, View v, int pos, long id) {
                if (showingPresets) {
                    if (pos >= 0 && pos < PRESETS.length) {
                        searchInput.setText(PRESETS[pos]);
                        runSearch(PRESETS[pos]);
                    }
                } else if (pos >= 0 && pos < searchTracks.size()) {
                    ConvxService.playQueue(ConvxActivity.this, searchTracks, pos);
                    switchTab(TAB_PLAYER);
                }
            }
        });
        searchList.setOnScrollListener(new AbsListView.OnScrollListener() {
            @Override public void onScrollStateChanged(AbsListView v, int state) {}
            @Override public void onScroll(AbsListView v, int first, int vis, int total) {
                if (!showingPresets && total > 0 && (first + vis) >= total - 4) loadMoreSearchAsync();
            }
        });
        searchPane.addView(searchList, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, 0, 1f));
    }

    private void seedSearchPresets() {
        showingPresets = true;
        searchTracks.clear();
        for (String p : PRESETS) {
            ConvxInnertube.Track t = new ConvxInnertube.Track();
            t.id = p;
            t.title = p;
            t.subtitle = "Tap OK to search YouTube Music";
            t.artist = "Preset";
            searchTracks.add(t);
        }
        searchAdapter.notifyDataSetChanged();
    }

    private void buildPlayerTab() {
        playerPane = new LinearLayout(this);
        playerPane.setOrientation(LinearLayout.VERTICAL);
        playerPane.setPadding(8, 6, 8, 4);
        playerPane.setFocusable(true);
        playerPane.setFocusableInTouchMode(true);

        LinearLayout hero = new LinearLayout(this);
        hero.setOrientation(LinearLayout.VERTICAL);
        hero.setPadding(8, 8, 8, 8);
        GradientDrawable hbg = new GradientDrawable();
        hbg.setColor(0xFF1C1C1E);
        hbg.setCornerRadius(10f);
        hbg.setStroke(1, 0xFF3A1A22);
        hero.setBackground(hbg);

        npTitle = new TextView(this);
        npTitle.setText("No track playing");
        npTitle.setTextColor(Color.WHITE);
        npTitle.setTextSize(14f);
        npTitle.setTypeface(Typeface.DEFAULT_BOLD);
        npTitle.setMaxLines(2);
        npTitle.setEllipsize(TextUtils.TruncateAt.END);
        hero.addView(npTitle);

        npArtist = new TextView(this);
        npArtist.setText("Pick a song from Home or Search");
        npArtist.setTextColor(0xFFFA2D48);
        npArtist.setTextSize(11f);
        npArtist.setSingleLine(true);
        npArtist.setEllipsize(TextUtils.TruncateAt.END);
        npArtist.setPadding(0, 2, 0, 6);
        hero.addView(npArtist);

        npProgress = new ProgressBar(this, null, android.R.attr.progressBarStyleHorizontal);
        npProgress.setMax(1000);
        hero.addView(npProgress, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, 8));

        LinearLayout metaRow = new LinearLayout(this);
        metaRow.setOrientation(LinearLayout.HORIZONTAL);
        metaRow.setPadding(0, 4, 0, 2);

        npTime = new TextView(this);
        npTime.setText("0:00 / 0:00");
        npTime.setTextColor(0xFF98989D);
        npTime.setTextSize(10f);
        npTime.setSingleLine(true);
        metaRow.addView(npTime, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT));

        npStatus = new TextView(this);
        npStatus.setText("Idle");
        npStatus.setTextColor(0xFFE2E8F0);
        npStatus.setTextSize(10f);
        npStatus.setSingleLine(true);
        npStatus.setEllipsize(TextUtils.TruncateAt.END);
        npStatus.setGravity(Gravity.END);
        npStatus.setPadding(6, 0, 0, 0);
        metaRow.addView(npStatus, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));
        hero.addView(metaRow);

        playerPane.addView(hero, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));

        // Transport Buttons + Volume Indicator
        LinearLayout ctrl = new LinearLayout(this);
        ctrl.setOrientation(LinearLayout.HORIZONTAL);
        ctrl.setGravity(Gravity.CENTER);
        ctrl.setPadding(0, 8, 0, 4);

        btnPrev = makePillBtn("<< Prev", 0xFF1C1C1E);
        btnPrev.setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View v) { ConvxService.sendAction(ConvxActivity.this, ConvxService.ACTION_PREV); }
        });
        btnPlay = makePillBtn("Play", 0xFFFA2D48);
        btnPlay.setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View v) { ConvxService.sendAction(ConvxActivity.this, ConvxService.ACTION_TOGGLE); }
        });
        btnNext = makePillBtn("Next >>", 0xFF1C1C1E);
        btnNext.setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View v) { ConvxService.sendAction(ConvxActivity.this, ConvxService.ACTION_NEXT); }
        });
        ctrl.addView(btnPrev, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));
        LinearLayout.LayoutParams plp = new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1.2f);
        plp.setMargins(4, 0, 4, 0);
        ctrl.addView(btnPlay, plp);
        ctrl.addView(btnNext, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));
        playerPane.addView(ctrl);

        npVol = new TextView(this);
        npVol.setTextColor(0xFF98989D);
        npVol.setTextSize(10f);
        npVol.setGravity(Gravity.CENTER);
        npVol.setPadding(0, 2, 0, 6);
        playerPane.addView(npVol);

        // Compact Queue / Up Next card (no lyrics)
        LinearLayout infoCard = new LinearLayout(this);
        infoCard.setOrientation(LinearLayout.VERTICAL);
        infoCard.setGravity(Gravity.CENTER);
        infoCard.setPadding(8, 6, 8, 6);
        GradientDrawable ibg = new GradientDrawable();
        ibg.setColor(0xFF141416);
        ibg.setCornerRadius(8f);
        infoCard.setBackground(ibg);

        npQueueInfo = new TextView(this);
        npQueueInfo.setText("Up Next: Select a song from Home or Search");
        npQueueInfo.setTextColor(0xFFD1D5DB);
        npQueueInfo.setTextSize(10.5f);
        npQueueInfo.setGravity(Gravity.CENTER);
        npQueueInfo.setMaxLines(2);
        npQueueInfo.setEllipsize(TextUtils.TruncateAt.END);
        infoCard.addView(npQueueInfo);

        playerPane.addView(infoCard, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, 0, 1f));
    }

    private TextView makePillBtn(String text, int bgColor) {
        TextView tv = new TextView(this);
        tv.setText(text);
        tv.setTextColor(Color.WHITE);
        tv.setTextSize(11f);
        tv.setTypeface(Typeface.DEFAULT_BOLD);
        tv.setGravity(Gravity.CENTER);
        tv.setPadding(4, 7, 4, 7);
        GradientDrawable bg = new GradientDrawable();
        bg.setColor(bgColor);
        bg.setCornerRadius(8f);
        bg.setStroke(1, bgColor == 0xFFFA2D48 ? 0xFFFF6B81 : 0xFF3A3A3C);
        tv.setBackground(bg);
        tv.setClickable(true);
        return tv;
    }

    private void buildLocalTab() {
        localPane = new LinearLayout(this);
        localPane.setOrientation(LinearLayout.VERTICAL);

        localMsg = new TextView(this);
        localMsg.setText("Scanning offline audio...");
        localMsg.setTextColor(0xFF98989D);
        localMsg.setTextSize(10f);
        localMsg.setPadding(8, 5, 8, 4);
        localPane.addView(localMsg);

        localList = new ListView(this);
        localList.setDividerHeight(1);
        localList.setFocusable(true);
        localAdapter = new TrackAdapter(localTracks);
        localList.setAdapter(localAdapter);
        localList.setOnItemSelectedListener(new AdapterView.OnItemSelectedListener() {
            @Override public void onItemSelected(AdapterView<?> p, View v, int pos, long id) {
                localAdapter.setSelected(pos);
            }
            @Override public void onNothingSelected(AdapterView<?> p) {}
        });
        localList.setOnItemClickListener(new AdapterView.OnItemClickListener() {
            @Override public void onItemClick(AdapterView<?> p, View v, int pos, long id) {
                if (pos >= 0 && pos < localTracks.size()) {
                    ConvxService.playQueue(ConvxActivity.this, localTracks, pos);
                    switchTab(TAB_PLAYER);
                }
            }
        });
        localPane.addView(localList, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, 0, 1f));
    }

    private void switchTab(int tab) {
        activeTab = tab;
        homePane.setVisibility(tab == TAB_HOME ? View.VISIBLE : View.GONE);
        searchPane.setVisibility(tab == TAB_SEARCH ? View.VISIBLE : View.GONE);
        playerPane.setVisibility(tab == TAB_PLAYER ? View.VISIBLE : View.GONE);
        localPane.setVisibility(tab == TAB_LOCAL ? View.VISIBLE : View.GONE);

        for (int i = 0; i < 4; i++) {
            GradientDrawable bg = new GradientDrawable();
            bg.setCornerRadius(6f);
            if (i == tab) {
                bg.setColor(0xFFFA2D48);
                tabViews[i].setTextColor(Color.WHITE);
                tabViews[i].setTypeface(Typeface.DEFAULT_BOLD);
            } else {
                bg.setColor(0xFF1C1C1E);
                tabViews[i].setTextColor(0xFF98989D);
                tabViews[i].setTypeface(Typeface.DEFAULT);
            }
            tabViews[i].setBackground(bg);
        }

        if (tab == TAB_HOME) {
            footerView.setText("L/R:Tab  U/D:Move  OK:Play  2:Search");
            homeList.requestFocus();
        } else if (tab == TAB_SEARCH) {
            footerView.setText("Type song + OK:Go  Down:Picks  Back:List");
            if (showingPresets) {
                searchInput.requestFocus();
                try {
                    InputMethodManager imm = (InputMethodManager) getSystemService(Context.INPUT_METHOD_SERVICE);
                    if (imm != null) imm.showSoftInput(searchInput, 0);
                } catch (Exception ignored) {}
            } else {
                searchList.requestFocus();
            }
        } else if (tab == TAB_PLAYER) {
            footerView.setText("OK:Play U/D:Vol L/R:Track *:Rew #:Fwd");
            playerPane.requestFocus();
        } else {
            footerView.setText("L/R:Tab  U/D:Move  OK:Play  5:Rescan");
            localList.requestFocus();
        }
        renderPlayerState();
    }

    private void appendUniqueTracks(List<ConvxInnertube.Track> target, List<ConvxInnertube.Track> extra) {
        java.util.HashSet<String> seen = new java.util.HashSet<String>();
        for (ConvxInnertube.Track t : target) {
            if (t.id != null) seen.add(t.id);
        }
        for (ConvxInnertube.Track t : extra) {
            if (t.id != null && seen.add(t.id)) {
                target.add(t);
            }
        }
    }

    private void loadHomeAsync() {
        homeMsg.setVisibility(View.VISIBLE);
        homeMsg.setText("Loading YouTube Music...");
        homeDiscoveryIdx = 0;
        homeNextToken = null;
        homeLoadingMore = true;
        io.execute(new Runnable() {
            @Override public void run() {
                try {
                    final ConvxInnertube.PageResult pr = ConvxInnertube.fetchHomePage();
                    runOnUiThread(new Runnable() {
                        @Override public void run() {
                            homeLoadingMore = false;
                            homeTracks.clear();
                            homeTracks.addAll(pr.tracks);
                            homeNextToken = pr.continuation;
                            homeAdapter.notifyDataSetChanged();
                            homeMsg.setText(pr.tracks.isEmpty() ? "No tracks loaded" : "YouTube Music (" + homeTracks.size() + "+)");
                            if (!pr.tracks.isEmpty() && activeTab == TAB_HOME) {
                                homeList.requestFocus();
                                homeList.setSelection(0);
                            }
                        }
                    });
                } catch (final Exception e) {
                    runOnUiThread(new Runnable() {
                        @Override public void run() {
                            homeLoadingMore = false;
                            homeMsg.setText("Offline / check Wi-Fi");
                        }
                    });
                }
            }
        });
    }

    private void loadMoreHomeAsync() {
        if (homeLoadingMore) return;
        homeLoadingMore = true;
        final int idx = homeDiscoveryIdx;
        final String tok = homeNextToken;
        io.execute(new Runnable() {
            @Override public void run() {
                try {
                    final ConvxInnertube.PageResult pr = ConvxInnertube.fetchHomeNext(idx, tok);
                    runOnUiThread(new Runnable() {
                        @Override public void run() {
                            homeLoadingMore = false;
                            int before = homeTracks.size();
                            appendUniqueTracks(homeTracks, pr.tracks);
                            if (pr.continuation != null && !pr.continuation.isEmpty()) {
                                homeNextToken = pr.continuation;
                            } else {
                                homeNextToken = null;
                                homeDiscoveryIdx = idx + 1;
                            }
                            if (homeTracks.size() > before) {
                                homeAdapter.notifyDataSetChanged();
                                homeMsg.setText("YouTube Music (" + homeTracks.size() + "+)");
                            }
                        }
                    });
                } catch (Exception ignored) {
                    runOnUiThread(new Runnable() {
                        @Override public void run() { homeLoadingMore = false; }
                    });
                }
            }
        });
    }

    private void runSearch(final String query) {
        if (query == null || query.trim().isEmpty()) {
            seedSearchPresets();
            return;
        }
        try {
            InputMethodManager imm = (InputMethodManager) getSystemService(Context.INPUT_METHOD_SERVICE);
            if (imm != null) imm.hideSoftInputFromWindow(searchInput.getWindowToken(), 0);
        } catch (Exception ignored) {}
        showingPresets = false;
        lastSearchQuery = query.trim();
        searchNextToken = null;
        searchLoadingMore = true;
        searchMsg.setText("Searching '" + lastSearchQuery + "'...");
        searchTracks.clear();
        searchAdapter.notifyDataSetChanged();
        io.execute(new Runnable() {
            @Override public void run() {
                try {
                    final ConvxInnertube.PageResult pr = ConvxInnertube.searchTracksPage(lastSearchQuery, null);
                    runOnUiThread(new Runnable() {
                        @Override public void run() {
                            searchLoadingMore = false;
                            searchTracks.clear();
                            searchTracks.addAll(pr.tracks);
                            searchNextToken = pr.continuation;
                            searchAdapter.notifyDataSetChanged();
                            searchMsg.setText(pr.tracks.isEmpty() ? "No results" : "Results (" + searchTracks.size() + (searchNextToken != null ? "+) - Press OK to Play" : ") - Press OK to Play"));
                            if (!pr.tracks.isEmpty()) {
                                searchList.requestFocus();
                                searchList.setSelection(0);
                            }
                        }
                    });
                } catch (final Exception e) {
                    runOnUiThread(new Runnable() {
                        @Override public void run() {
                            searchLoadingMore = false;
                            searchMsg.setText("Search error: " + e.getMessage());
                        }
                    });
                }
            }
        });
    }

    private void loadMoreSearchAsync() {
        if (showingPresets || searchLoadingMore || searchNextToken == null || searchNextToken.isEmpty()) return;
        searchLoadingMore = true;
        final String tok = searchNextToken;
        final String q = lastSearchQuery;
        io.execute(new Runnable() {
            @Override public void run() {
                try {
                    final ConvxInnertube.PageResult pr = ConvxInnertube.searchTracksPage(q, tok);
                    runOnUiThread(new Runnable() {
                        @Override public void run() {
                            searchLoadingMore = false;
                            if (!q.equals(lastSearchQuery)) return;
                            int before = searchTracks.size();
                            appendUniqueTracks(searchTracks, pr.tracks);
                            searchNextToken = pr.continuation;
                            if (searchTracks.size() > before) {
                                searchAdapter.notifyDataSetChanged();
                                searchMsg.setText("Results (" + searchTracks.size() + (searchNextToken != null ? "+) - Press OK to Play" : ") - Press OK to Play"));
                            }
                        }
                    });
                } catch (Exception ignored) {
                    runOnUiThread(new Runnable() {
                        @Override public void run() { searchLoadingMore = false; }
                    });
                }
            }
        });
    }

    private void loadLocalAsync() {
        io.execute(new Runnable() {
            @Override public void run() {
                final List<ConvxInnertube.Track> res = ConvxInnertube.scanLocalMusic(getApplicationContext());
                runOnUiThread(new Runnable() {
                    @Override public void run() {
                        localTracks.clear();
                        localTracks.addAll(res);
                        localAdapter.notifyDataSetChanged();
                        localMsg.setText(res.isEmpty() ? "No local audio in /sdcard/Music" : "Offline Library (" + res.size() + ")");
                    }
                });
            }
        });
    }

    private void renderPlayerState() {
        int vol = am != null ? am.getStreamVolume(AudioManager.STREAM_MUSIC) : 0;
        int maxVol = am != null ? am.getStreamMaxVolume(AudioManager.STREAM_MUSIC) : 15;
        topStatus.setText("Vol " + vol + "/" + maxVol);
        npVol.setText("Volume: " + vol + "/" + maxVol + " (Up/Down to adjust)");

        ConvxInnertube.Track t = ConvxService.currentTrack();
        if (t == null) {
            miniBar.setVisibility(View.GONE);
            npTitle.setText("No track playing");
            npArtist.setText("Open Home, Search or Local");
            npStatus.setText("Idle");
            npTime.setText("0:00 / 0:00");
            npProgress.setProgress(0);
            btnPlay.setText("Play");
            return;
        }

        if (activeTab != TAB_PLAYER) {
            miniBar.setVisibility(View.VISIBLE);
            miniBar.setText((ConvxService.isPlaying ? "\u25b6 " : "\u23f8 ") + t.title + " - " + t.artist);
        } else {
            miniBar.setVisibility(View.GONE);
        }

        npTitle.setText(t.title);
        npArtist.setText(t.artist);
        npStatus.setText(ConvxService.statusMessage);
        btnPlay.setText(ConvxService.isLoading ? "..." : (ConvxService.isPlaying ? "Pause" : "Play"));

        int pos = Math.max(0, ConvxService.posMs);
        int dur = Math.max(1, ConvxService.durMs);
        npProgress.setProgress((int) Math.min(1000L, (pos * 1000L) / dur));
        npTime.setText(fmtMs(pos) + " / " + (ConvxService.durMs > 0 ? fmtMs(dur) : "?:??"));

        int qSz = ConvxService.queue.size();
        int qIdx = ConvxService.currentIndex;
        if (qSz > 1 && qIdx >= 0) {
            ConvxInnertube.Track nxt = ConvxService.queue.get((qIdx + 1) % qSz);
            npQueueInfo.setText("Track " + (qIdx + 1) + "/" + qSz + "  \u2022  Next: " + nxt.title);
        } else {
            npQueueInfo.setText(ConvxService.isLoading ? "Buffering stream..." : "Queue: Track 1/1  \u2022  Background Play Ready");
        }
    }

    private static String fmtMs(int ms) {
        int s = Math.max(0, ms / 1000);
        return String.format(Locale.US, "%d:%02d", s / 60, s % 60);
    }

    @Override
    public void onStateChanged() {
        runOnUiThread(new Runnable() {
            @Override public void run() { renderPlayerState(); }
        });
    }

    @Override
    protected void onResume() {
        super.onResume();
        ConvxService.listener = this;
        renderPlayerState();
    }

    @Override
    protected void onPause() {
        if (ConvxService.listener == this) ConvxService.listener = null;
        super.onPause();
    }

    @Override
    public boolean dispatchKeyEvent(KeyEvent ev) {
        if (ev.getAction() == KeyEvent.ACTION_DOWN) {
            int kc = ev.getKeyCode();
            boolean editingSearch = (activeTab == TAB_SEARCH && searchInput.hasFocus());
            if (!editingSearch) {
                if (kc == KeyEvent.KEYCODE_1) { switchTab(TAB_HOME); return true; }
                if (kc == KeyEvent.KEYCODE_2) { switchTab(TAB_SEARCH); searchInput.requestFocus(); return true; }
                if (kc == KeyEvent.KEYCODE_3) { switchTab(TAB_PLAYER); return true; }
                if (kc == KeyEvent.KEYCODE_4) { switchTab(TAB_LOCAL); return true; }
                if (kc == KeyEvent.KEYCODE_5 && activeTab == TAB_HOME) { loadHomeAsync(); return true; }
                if (kc == KeyEvent.KEYCODE_5 && activeTab == TAB_LOCAL) { loadLocalAsync(); return true; }
            }

            if (activeTab == TAB_PLAYER) {
                if (kc == KeyEvent.KEYCODE_DPAD_CENTER || kc == KeyEvent.KEYCODE_ENTER) {
                    ConvxService.sendAction(this, ConvxService.ACTION_TOGGLE);
                    return true;
                }
                if (kc == KeyEvent.KEYCODE_DPAD_RIGHT) {
                    ConvxService.sendAction(this, ConvxService.ACTION_NEXT);
                    return true;
                }
                if (kc == KeyEvent.KEYCODE_DPAD_LEFT) {
                    ConvxService.sendAction(this, ConvxService.ACTION_PREV);
                    return true;
                }
                if (kc == KeyEvent.KEYCODE_DPAD_UP) {
                    if (am != null) am.adjustStreamVolume(AudioManager.STREAM_MUSIC, AudioManager.ADJUST_RAISE, AudioManager.FLAG_SHOW_UI);
                    renderPlayerState();
                    return true;
                }
                if (kc == KeyEvent.KEYCODE_DPAD_DOWN) {
                    if (am != null) am.adjustStreamVolume(AudioManager.STREAM_MUSIC, AudioManager.ADJUST_LOWER, AudioManager.FLAG_SHOW_UI);
                    renderPlayerState();
                    return true;
                }
                if (kc == KeyEvent.KEYCODE_STAR) {
                    ConvxService.seekRelative(this, -10000);
                    return true;
                }
                if (kc == KeyEvent.KEYCODE_POUND) {
                    ConvxService.seekRelative(this, 10000);
                    return true;
                }
                if (kc == KeyEvent.KEYCODE_BACK) {
                    switchTab(TAB_HOME);
                    return true;
                }
            } else if (!editingSearch) {
                if (kc == KeyEvent.KEYCODE_DPAD_LEFT) {
                    switchTab((activeTab + 3) % 4);
                    return true;
                }
                if (kc == KeyEvent.KEYCODE_DPAD_RIGHT) {
                    switchTab((activeTab + 1) % 4);
                    return true;
                }
                if (activeTab == TAB_SEARCH && kc == KeyEvent.KEYCODE_DPAD_UP && listSelected(searchList, searchAdapter) <= 0) {
                    searchInput.requestFocus();
                    return true;
                }
                if (kc == KeyEvent.KEYCODE_DPAD_UP || kc == KeyEvent.KEYCODE_DPAD_DOWN) {
                    if (activeTab == TAB_HOME) handleTrackDpad(kc, homeList, homeAdapter, homeTracks);
                    else if (activeTab == TAB_SEARCH) handleTrackDpad(kc, searchList, searchAdapter, searchTracks);
                    else if (activeTab == TAB_LOCAL) handleTrackDpad(kc, localList, localAdapter, localTracks);
                    return true;
                }
                if (kc == KeyEvent.KEYCODE_DPAD_CENTER || kc == KeyEvent.KEYCODE_ENTER) {
                    if (activeTab == TAB_HOME && !homeTracks.isEmpty()) {
                        int p = Math.max(0, Math.min(homeTracks.size() - 1, listSelected(homeList, homeAdapter)));
                        ConvxService.playQueue(this, homeTracks, p);
                        switchTab(TAB_PLAYER);
                        return true;
                    }
                    if (activeTab == TAB_LOCAL && !localTracks.isEmpty()) {
                        int p = Math.max(0, Math.min(localTracks.size() - 1, listSelected(localList, localAdapter)));
                        ConvxService.playQueue(this, localTracks, p);
                        switchTab(TAB_PLAYER);
                        return true;
                    }
                    if (activeTab == TAB_SEARCH) {
                        int p = Math.max(0, listSelected(searchList, searchAdapter));
                        if (showingPresets && p < PRESETS.length) {
                            searchInput.setText(PRESETS[p]);
                            runSearch(PRESETS[p]);
                            return true;
                        } else if (!showingPresets && p < searchTracks.size()) {
                            ConvxService.playQueue(this, searchTracks, p);
                            switchTab(TAB_PLAYER);
                            return true;
                        }
                    }
                }
            } else {
                if (kc == KeyEvent.KEYCODE_DPAD_DOWN) {
                    try {
                        InputMethodManager imm = (InputMethodManager) getSystemService(Context.INPUT_METHOD_SERVICE);
                        if (imm != null) imm.hideSoftInputFromWindow(searchInput.getWindowToken(), 0);
                    } catch (Exception ignored) {}
                    searchList.requestFocus();
                    return true;
                }
                if (kc == KeyEvent.KEYCODE_DPAD_LEFT && searchInput.getText().length() == 0) {
                    switchTab(TAB_HOME);
                    return true;
                }
                if (kc == KeyEvent.KEYCODE_DPAD_RIGHT && searchInput.getText().length() == 0) {
                    switchTab(TAB_PLAYER);
                    return true;
                }
                if (kc == KeyEvent.KEYCODE_BACK) {
                    try {
                        InputMethodManager imm = (InputMethodManager) getSystemService(Context.INPUT_METHOD_SERVICE);
                        if (imm != null) imm.hideSoftInputFromWindow(searchInput.getWindowToken(), 0);
                    } catch (Exception ignored) {}
                    searchList.requestFocus();
                    return true;
                }
                if (kc == KeyEvent.KEYCODE_ENTER || kc == KeyEvent.KEYCODE_DPAD_CENTER) {
                    runSearch(searchInput.getText().toString().trim());
                    return true;
                }
            }
        }
        return super.dispatchKeyEvent(ev);
    }

    class TrackAdapter extends BaseAdapter {
        private final List<ConvxInnertube.Track> items;
        int selected = 0;

        TrackAdapter(List<ConvxInnertube.Track> items) {
            this.items = items;
        }

        void setSelected(int pos) {
            selected = pos;
            notifyDataSetChanged();
        }

        @Override public int getCount() { return items.size(); }
        @Override public Object getItem(int p) { return items.get(p); }
        @Override public long getItemId(int p) { return p; }

        @Override
        public View getView(int p, View convertView, ViewGroup parent) {
            LinearLayout row;
            TextView tv1;
            TextView tv2;
            if (convertView == null) {
                row = new LinearLayout(ConvxActivity.this);
                row.setOrientation(LinearLayout.VERTICAL);
                row.setPadding(8, 6, 8, 6);
                tv1 = new TextView(ConvxActivity.this);
                tv1.setTextColor(Color.WHITE);
                tv1.setTextSize(11.5f);
                tv1.setTypeface(Typeface.DEFAULT_BOLD);
                tv1.setSingleLine(true);
                tv1.setEllipsize(TextUtils.TruncateAt.END);
                row.addView(tv1);
                tv2 = new TextView(ConvxActivity.this);
                tv2.setTextColor(0xFF98989D);
                tv2.setTextSize(9.5f);
                tv2.setSingleLine(true);
                tv2.setEllipsize(TextUtils.TruncateAt.END);
                row.addView(tv2);
            } else {
                row = (LinearLayout) convertView;
                tv1 = (TextView) row.getChildAt(0);
                tv2 = (TextView) row.getChildAt(1);
            }
            ConvxInnertube.Track t = items.get(p);
            ConvxInnertube.Track cur = ConvxService.currentTrack();
            boolean isCurrent = cur != null && t.id != null && t.id.equals(cur.id);
            tv1.setText((isCurrent ? "\u25b6 " : "") + t.title);
            tv1.setTextColor(isCurrent ? 0xFFFA2D48 : Color.WHITE);
            tv2.setText(t.subtitle != null && !t.subtitle.isEmpty() ? t.subtitle : t.artist);
            boolean sel = (p == selected);
            row.setBackgroundColor(sel ? 0xFF2C1319 : (isCurrent ? 0xFF181114 : 0xFF0A0A0B));
            return row;
        }
    }
}
"""


def build_convx_apk(compile_fn: Callable) -> str:
    res: dict[str, str | bytes] = {}
    if os.path.exists(CONVX_ICON):
        res["mipmap-xhdpi/ic_launcher.png"] = open(CONVX_ICON, "rb").read()
    return compile_fn(
        "ConvxMusic",
        os.path.join("com", "convx", "music"),
        CONVX_MANIFEST,
        {
            "ConvxInnertube.java": CONVX_INNERTUBE_JAVA,
            "ConvxService.java": CONVX_SERVICE_JAVA,
            "ConvxActivity.java": CONVX_ACTIVITY_JAVA,
        },
        res_files=res,
    )
