#!/usr/bin/env python3
"""
F50Y-adapted YouTube client (com.f50y.youtube) builder.

Designed for Android 6.0.1 (API 23), 240x320 QVGA non-touch keypad phones:
  - YouTube InnerTube v1 protocol (WEB search/next feeds + IOS direct H.264/AAC playback)
  - Local HTTP loopback range proxy for TLS-1.3 / Header / Seek compatibility on API 23
  - Hardware-accelerated H.264 SurfaceView + synced AAC Audio with -10s/+10s seek & Up Next
  - Pure D-Pad & number-key UX (1:Home, 2:Search, 3:Saved, #:Expand, 0:Quality, 1/3:Prev/Next)
"""

from __future__ import annotations
import os
import struct
import zlib
from typing import Callable


def _gen_youtube_icon_png(size: int = 96) -> bytes:
    """Render a crisp 96x96 YouTube rounded-square icon with centered white play triangle."""
    w = h = size
    cx = w / 2.0
    cy = h / 2.0
    rw = w * 0.44
    rh = h * 0.34
    rad = w * 0.12

    rows = []
    for y in range(h):
        row = bytearray([0])  # filter type 0
        py = y + 0.5
        for x in range(w):
            px = x + 0.5
            # Signed distance to rounded box centered at (cx, cy)
            dx = abs(px - cx) - (rw - rad)
            dy = abs(py - cy) - (rh - rad)
            ox = max(dx, 0.0)
            oy = max(dy, 0.0)
            dist_box = (ox * ox + oy * oy) ** 0.5 + min(max(dx, dy), 0.0) - rad

            # Play triangle: vertices around center
            tx0, ty0 = cx - w * 0.11, cy - h * 0.14
            tx1, ty1 = cx - w * 0.11, cy + h * 0.14
            tx2, ty2 = cx + w * 0.15, cy

            def edge(ax, ay, bx, by, px_, py_):
                return (px_ - ax) * (by - ay) - (py_ - ay) * (bx - ax)

            e0 = edge(tx0, ty0, tx1, ty1, px, py)
            e1 = edge(tx1, ty1, tx2, ty2, px, py)
            e2 = edge(tx2, ty2, tx0, ty0, px, py)
            in_tri = (e0 <= 0 and e1 <= 0 and e2 <= 0) or (e0 >= 0 and e1 >= 0 and e2 >= 0)

            if dist_box <= -0.8:
                if in_tri:
                    row.extend((255, 255, 255, 255))
                else:
                    row.extend((242, 18, 18, 255))
            elif dist_box < 0.8:
                a = int(max(0.0, min(1.0, (0.8 - dist_box) / 1.6)) * 255)
                row.extend((242, 18, 18, a))
            else:
                row.extend((0, 0, 0, 0))
        rows.append(bytes(row))

    raw = b"".join(rows)

    def chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + chunk(b"IDAT", zlib.compress(raw, 9))
        + chunk(b"IEND", b"")
    )


YOUTUBE_MANIFEST = """<?xml version="1.0" encoding="utf-8"?>
<manifest xmlns:android="http://schemas.android.com/apk/res/android"
    package="com.f50y.youtube"
    android:versionCode="1"
    android:versionName="1.0-f50y">
    <uses-sdk android:minSdkVersion="21" android:targetSdkVersion="23" />
    <uses-permission android:name="android.permission.INTERNET" />
    <uses-permission android:name="android.permission.WAKE_LOCK" />
    <application
        android:label="YouTube"
        android:icon="@mipmap/ic_launcher"
        android:allowBackup="false">
        <activity
            android:name=".MainActivity"
            android:label="YouTube"
            android:launchMode="singleTask"
            android:windowSoftInputMode="stateHidden|adjustResize"
            android:theme="@android:style/Theme.Material.NoActionBar"
            android:exported="true">
            <intent-filter>
                <action android:name="android.intent.action.MAIN" />
                <category android:name="android.intent.category.LAUNCHER" />
            </intent-filter>
        </activity>
        <activity
            android:name=".PlayerActivity"
            android:label="YouTube Player"
            android:configChanges="orientation|screenSize|keyboardHidden"
            android:theme="@android:style/Theme.Material.NoActionBar"
            android:exported="false" />
    </application>
</manifest>"""


YT_INNERTUBE_JAVA = r"""package com.f50y.youtube;

import android.content.Context;
import android.content.SharedPreferences;
import android.graphics.Bitmap;
import android.graphics.BitmapFactory;
import android.os.Handler;
import android.os.Looper;
import android.util.LruCache;
import android.widget.ImageView;
import org.json.JSONArray;
import org.json.JSONObject;
import java.io.BufferedReader;
import java.io.InputStream;
import java.io.InputStreamReader;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.util.ArrayList;
import java.util.Collections;
import java.util.HashMap;
import java.util.HashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

public final class YtInnertube {
    public static final String UA_WEB = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/134.0.0.0 Safari/537.36";
    public static final String UA_IOS = "com.google.ios.youtube/21.03.1 (iPhone16,2; U; CPU iOS 18_3_2 like Mac OS X;)";
    private static volatile String cachedVisitorData = "";

    public static class VideoItem {
        public String id = "";
        public String title = "";
        public String channel = "";
        public String duration = "";
        public String views = "";
        public String thumbUrl = "";
        public int durationSec = 0;

        public String cachedVideoUrl = "";
        public String cachedAudioUrl = "";
        public String cachedMuxedUrl = "";
        public int cachedQuality = 0;
        public long cacheExpiresAt = 0L;
        public final List<Integer> availQualities = new ArrayList<>();
        public final Map<Integer, String> qualityUrls = new HashMap<>();

        public String metaLine() {
            StringBuilder sb = new StringBuilder();
            if (channel != null && !channel.isEmpty()) sb.append(channel);
            if (views != null && !views.isEmpty()) {
                if (sb.length() > 0) sb.append(" \u2022 ");
                sb.append(views);
            }
            if (duration != null && !duration.isEmpty()) {
                if (sb.length() > 0) sb.append(" \u2022 ");
                sb.append(duration);
            }
            return sb.toString();
        }
    }

    public static class PageResult {
        public final List<VideoItem> items = new ArrayList<>();
        public String continuation = null;
        public String error = null;
    }

    public static final List<VideoItem> activeQueue = new ArrayList<>();
    public static int activeIndex = 0;

    private static final LruCache<String, Bitmap> thumbCache = new LruCache<String, Bitmap>(3 * 1024 * 1024) {
        @Override
        protected int sizeOf(String key, Bitmap value) {
            return value.getByteCount();
        }
    };
    private static final ExecutorService thumbPool = Executors.newFixedThreadPool(3);
    private static final Handler mainH = new Handler(Looper.getMainLooper());

    private YtInnertube() {}

    public static void loadThumb(final ImageView iv, final String url) {
        if (iv == null || url == null || url.isEmpty()) return;
        iv.setTag(url);
        Bitmap cached = thumbCache.get(url);
        if (cached != null) {
            iv.setImageBitmap(cached);
            return;
        }
        iv.setImageBitmap(null);
        thumbPool.submit(new Runnable() {
            @Override
            public void run() {
                try {
                    HttpURLConnection c = (HttpURLConnection) new URL(url).openConnection();
                    c.setConnectTimeout(6000);
                    c.setReadTimeout(8000);
                    c.setRequestProperty("User-Agent", UA_WEB);
                    InputStream is = c.getInputStream();
                    BitmapFactory.Options opts = new BitmapFactory.Options();
                    opts.inPreferredConfig = Bitmap.Config.RGB_565;
                    final Bitmap bmp = BitmapFactory.decodeStream(is, null, opts);
                    is.close();
                    c.disconnect();
                    if (bmp != null) {
                        thumbCache.put(url, bmp);
                        mainH.post(new Runnable() {
                            @Override
                            public void run() {
                                if (url.equals(iv.getTag())) {
                                    iv.setImageBitmap(bmp);
                                }
                            }
                        });
                    }
                } catch (Exception ignored) {}
            }
        });
    }

    private static String httpPostJson(String endpoint, String clientName, String clientVer, String clientId, String ua, boolean isWeb, String jsonBody) throws Exception {
        URL u = new URL("https://www.youtube.com/youtubei/v1/" + endpoint + "?prettyPrint=false");
        HttpURLConnection conn = (HttpURLConnection) u.openConnection();
        conn.setConnectTimeout(12000);
        conn.setReadTimeout(15000);
        conn.setRequestMethod("POST");
        conn.setDoOutput(true);
        conn.setRequestProperty("Content-Type", "application/json; charset=UTF-8");
        conn.setRequestProperty("User-Agent", ua);
        conn.setRequestProperty("X-YouTube-Client-Name", clientId);
        conn.setRequestProperty("X-YouTube-Client-Version", clientVer);
        if (cachedVisitorData != null && !cachedVisitorData.isEmpty()) {
            conn.setRequestProperty("X-Goog-Visitor-Id", cachedVisitorData);
        }
        if (isWeb) {
            conn.setRequestProperty("Origin", "https://www.youtube.com");
            conn.setRequestProperty("Referer", "https://www.youtube.com/");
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

    private static JSONObject makeContext(String clientName, String clientVer, boolean isIos) throws Exception {
        JSONObject client = new JSONObject();
        client.put("clientName", clientName);
        client.put("clientVersion", clientVer);
        client.put("hl", "en");
        client.put("gl", "IN");
        if (cachedVisitorData != null && !cachedVisitorData.isEmpty()) {
            client.put("visitorData", cachedVisitorData);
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

    private static String runsOrSimple(JSONObject o) {
        if (o == null) return "";
        String s = o.optString("simpleText", "");
        if (!s.isEmpty()) return s.trim();
        String c = o.optString("content", "");
        if (!c.isEmpty()) return c.trim();
        JSONArray runs = o.optJSONArray("runs");
        if (runs == null) return "";
        StringBuilder sb = new StringBuilder();
        for (int i = 0; i < runs.length(); i++) {
            JSONObject r = runs.optJSONObject(i);
            if (r != null) sb.append(r.optString("text", ""));
        }
        return sb.toString().trim();
    }

    private static String pickThumbUrl(JSONObject thumbsObj, String videoId) {
        if (thumbsObj != null) {
            JSONArray arr = thumbsObj.optJSONArray("thumbnails");
            if (arr == null) arr = thumbsObj.optJSONArray("sources");
            if (arr != null && arr.length() > 0) {
                for (int i = 0; i < arr.length(); i++) {
                    JSONObject t = arr.optJSONObject(i);
                    if (t == null) continue;
                    String u = t.optString("url", "");
                    int w = t.optInt("width", 0);
                    if (!u.isEmpty() && w >= 280 && w <= 480) return u;
                }
                JSONObject last = arr.optJSONObject(arr.length() - 1);
                if (last != null && !last.optString("url", "").isEmpty()) return last.optString("url", "");
            }
        }
        if (videoId != null && !videoId.isEmpty()) {
            return "https://i.ytimg.com/vi/" + videoId + "/mqdefault.jpg";
        }
        return "";
    }

    private static String findContinuation(Object node) {
        if (node instanceof JSONObject) {
            JSONObject obj = (JSONObject) node;
            if (obj.has("continuationCommand")) {
                JSONObject cc = obj.optJSONObject("continuationCommand");
                if (cc != null) {
                    String tok = cc.optString("token", "");
                    if (!tok.isEmpty()) return tok;
                }
            }
            if (obj.has("nextContinuationData")) {
                JSONObject nc = obj.optJSONObject("nextContinuationData");
                if (nc != null) {
                    String tok = nc.optString("continuation", "");
                    if (!tok.isEmpty()) return tok;
                }
            }
            JSONArray keys = obj.names();
            if (keys != null) {
                for (int i = 0; i < keys.length(); i++) {
                    String found = findContinuation(obj.opt(keys.optString(i)));
                    if (found != null) return found;
                }
            }
        } else if (node instanceof JSONArray) {
            JSONArray arr = (JSONArray) node;
            for (int i = 0; i < arr.length(); i++) {
                String found = findContinuation(arr.opt(i));
                if (found != null) return found;
            }
        }
        return null;
    }

    private static void collectVideos(Object node, List<VideoItem> out, Set<String> seen) {
        if (node instanceof JSONObject) {
            JSONObject obj = (JSONObject) node;
            if (obj.has("videoRenderer")) {
                JSONObject vr = obj.optJSONObject("videoRenderer");
                if (vr != null) {
                    String vid = vr.optString("videoId", "");
                    String title = runsOrSimple(vr.optJSONObject("title"));
                    if (!vid.isEmpty() && !title.isEmpty() && seen.add(vid)) {
                        VideoItem v = new VideoItem();
                        v.id = vid;
                        v.title = title;
                        v.channel = runsOrSimple(vr.optJSONObject("ownerText"));
                        if (v.channel.isEmpty()) v.channel = runsOrSimple(vr.optJSONObject("shortBylineText"));
                        v.duration = runsOrSimple(vr.optJSONObject("lengthText"));
                        v.views = runsOrSimple(vr.optJSONObject("shortViewCountText"));
                        v.thumbUrl = pickThumbUrl(vr.optJSONObject("thumbnail"), vid);
                        out.add(v);
                    }
                }
                return;
            }
            if (obj.has("compactVideoRenderer")) {
                JSONObject cr = obj.optJSONObject("compactVideoRenderer");
                if (cr != null) {
                    String vid = cr.optString("videoId", "");
                    String title = runsOrSimple(cr.optJSONObject("title"));
                    if (!vid.isEmpty() && !title.isEmpty() && seen.add(vid)) {
                        VideoItem v = new VideoItem();
                        v.id = vid;
                        v.title = title;
                        v.channel = runsOrSimple(cr.optJSONObject("shortBylineText"));
                        v.duration = runsOrSimple(cr.optJSONObject("lengthText"));
                        v.views = runsOrSimple(cr.optJSONObject("shortViewCountText"));
                        v.thumbUrl = pickThumbUrl(cr.optJSONObject("thumbnail"), vid);
                        out.add(v);
                    }
                }
                return;
            }
            if (obj.has("lockupViewModel")) {
                JSONObject lm = obj.optJSONObject("lockupViewModel");
                if (lm != null) {
                    String vid = lm.optString("contentId", "");
                    String ctype = lm.optString("contentType", "");
                    if (!vid.isEmpty() && (ctype.isEmpty() || ctype.contains("VIDEO")) && seen.add(vid)) {
                        JSONObject meta = lm.optJSONObject("metadata");
                        JSONObject lmm = meta != null ? meta.optJSONObject("lockupMetadataViewModel") : null;
                        String title = lmm != null ? runsOrSimple(lmm.optJSONObject("title")) : "";
                        if (!title.isEmpty()) {
                            VideoItem v = new VideoItem();
                            v.id = vid;
                            v.title = title;
                            JSONObject cm = lmm.optJSONObject("metadata");
                            JSONObject cmvm = cm != null ? cm.optJSONObject("contentMetadataViewModel") : null;
                            JSONArray rows = cmvm != null ? cmvm.optJSONArray("metadataRows") : null;
                            if (rows != null) {
                                for (int ri = 0; ri < rows.length(); ri++) {
                                    JSONObject r = rows.optJSONObject(ri);
                                    JSONArray parts = r != null ? r.optJSONArray("metadataParts") : null;
                                    if (parts == null) continue;
                                    for (int pi = 0; pi < parts.length(); pi++) {
                                        JSONObject p = parts.optJSONObject(pi);
                                        String txt = p != null ? runsOrSimple(p.optJSONObject("text")) : "";
                                        if (txt.isEmpty()) continue;
                                        if (ri == 0 && v.channel.isEmpty()) v.channel = txt;
                                        else if (v.views.isEmpty() && (txt.contains("view") || txt.contains("watching"))) v.views = txt;
                                    }
                                }
                            }
                            JSONObject ci = lm.optJSONObject("contentImage");
                            JSONObject tvm = ci != null ? ci.optJSONObject("thumbnailViewModel") : null;
                            v.thumbUrl = pickThumbUrl(tvm != null ? tvm.optJSONObject("image") : null, vid);
                            JSONArray ovs = tvm != null ? tvm.optJSONArray("overlays") : null;
                            if (ovs != null) {
                                for (int oi = 0; oi < ovs.length(); oi++) {
                                    JSONObject o = ovs.optJSONObject(oi);
                                    JSONObject bot = o != null ? o.optJSONObject("thumbnailBottomOverlayViewModel") : null;
                                    JSONArray bgs = bot != null ? bot.optJSONArray("badges") : null;
                                    if (bgs != null && bgs.length() > 0) {
                                        JSONObject tb = bgs.optJSONObject(0);
                                        JSONObject tbvm = tb != null ? tb.optJSONObject("thumbnailBadgeViewModel") : null;
                                        if (tbvm != null) v.duration = tbvm.optString("text", "");
                                    }
                                }
                            }
                            out.add(v);
                        }
                    }
                }
                return;
            }
            JSONArray keys = obj.names();
            if (keys != null) {
                for (int i = 0; i < keys.length(); i++) {
                    collectVideos(obj.opt(keys.optString(i)), out, seen);
                }
            }
        } else if (node instanceof JSONArray) {
            JSONArray arr = (JSONArray) node;
            for (int i = 0; i < arr.length(); i++) {
                collectVideos(arr.opt(i), out, seen);
            }
        }
    }

    public static PageResult search(String query, String continuation) {
        PageResult pr = new PageResult();
        try {
            JSONObject req = new JSONObject();
            req.put("context", makeContext("WEB", "2.20260312.01.00", false));
            if (continuation != null && !continuation.isEmpty()) {
                req.put("continuation", continuation);
            } else {
                req.put("query", query);
            }
            String raw = httpPostJson("search", "WEB", "2.20260312.01.00", "1", UA_WEB, true, req.toString());
            JSONObject root = new JSONObject(raw);
            saveVisitorData(root);
            collectVideos(root, pr.items, new HashSet<String>());
            pr.continuation = findContinuation(root);
        } catch (Exception e) {
            pr.error = e.getMessage() != null ? e.getMessage() : e.toString();
        }
        return pr;
    }

    public static PageResult fetchHome(String category, String continuation) {
        String q = "trending videos india today";
        if ("Music".equals(category)) q = "trending latest music video 2026";
        else if ("Tech".equals(category)) q = "smartphone tech review unboxing";
        else if ("Gaming".equals(category)) q = "gaming gameplay highlights trending";
        else if ("Cricket".equals(category)) q = "cricket match highlights india";
        else if ("News".equals(category)) q = "latest breaking news headlines today";
        return search(q, continuation);
    }

    public static PageResult fetchRelated(String videoId, String continuation) {
        PageResult pr = new PageResult();
        try {
            JSONObject req = new JSONObject();
            req.put("context", makeContext("WEB", "2.20260312.01.00", false));
            if (continuation != null && !continuation.isEmpty()) {
                req.put("continuation", continuation);
            } else {
                req.put("videoId", videoId);
            }
            String raw = httpPostJson("next", "WEB", "2.20260312.01.00", "1", UA_WEB, true, req.toString());
            JSONObject root = new JSONObject(raw);
            saveVisitorData(root);
            Set<String> seen = new HashSet<>();
            seen.add(videoId);
            collectVideos(root, pr.items, seen);
            pr.continuation = findContinuation(root);
        } catch (Exception e) {
            pr.error = e.getMessage() != null ? e.getMessage() : e.toString();
        }
        return pr;
    }

    private static int snapQualityHeight(int itag, int w, int h) {
        if (itag == 160) return 144;
        if (itag == 133) return 240;
        if (itag == 134 || itag == 18) return 360;
        if (itag == 135) return 480;
        if (itag == 136 || itag == 22) return 720;
        if (itag == 137) return 1080;
        int m = (w > 0 && h > 0) ? Math.min(w, h) : h;
        if (m <= 0) return 0;
        if (m <= 180) return 144;
        if (m <= 280) return 240;
        if (m <= 400) return 360;
        if (m <= 540) return 480;
        if (m <= 800) return 720;
        return 1080;
    }

    public static void resolveStream(VideoItem v, int prefHeight) throws Exception {
        long now = System.currentTimeMillis();
        if (v.cacheExpiresAt > now && (!v.qualityUrls.isEmpty() || !v.cachedMuxedUrl.isEmpty())) {
            int chosen = prefHeight;
            if (!v.qualityUrls.containsKey(chosen) && !(chosen == 360 && !v.cachedMuxedUrl.isEmpty())) {
                chosen = pickNearestQuality(v.availQualities, prefHeight);
            }
            if (chosen > 0 && v.qualityUrls.containsKey(chosen) && !v.cachedAudioUrl.isEmpty()) {
                v.cachedVideoUrl = v.qualityUrls.get(chosen);
                v.cachedQuality = chosen;
                return;
            }
            if (chosen == 360 && !v.cachedMuxedUrl.isEmpty()) {
                v.cachedVideoUrl = "";
                v.cachedQuality = 360;
                return;
            }
        }
        JSONObject req = new JSONObject();
        req.put("context", makeContext("IOS", "21.03.1", true));
        req.put("videoId", v.id);
        req.put("contentCheckOk", true);
        req.put("racyCheckOk", true);
        String raw = httpPostJson("player", "IOS", "21.03.1", "5", UA_IOS, false, req.toString());
        JSONObject root = new JSONObject(raw);
        JSONObject ps = root.optJSONObject("playabilityStatus");
        String st = ps != null ? ps.optString("status", "") : "";
        if (!"OK".equals(st)) {
            String reason = ps != null ? ps.optString("reason", st) : "Unplayable";
            throw new Exception(reason);
        }
        JSONObject vd = root.optJSONObject("videoDetails");
        if (vd != null) {
            try {
                int len = Integer.parseInt(vd.optString("lengthSeconds", "0"));
                if (len > 0) v.durationSec = len;
            } catch (Exception ignored) {}
        }
        JSONObject sd = root.optJSONObject("streamingData");
        if (sd == null) throw new Exception("No streamingData");

        v.cachedMuxedUrl = "";
        v.cachedVideoUrl = "";
        v.cachedAudioUrl = "";
        v.availQualities.clear();
        v.qualityUrls.clear();

        // Check progressive muxed formats (itag 18 = 360p H.264+AAC)
        JSONArray fmts = sd.optJSONArray("formats");
        if (fmts != null) {
            for (int i = 0; i < fmts.length(); i++) {
                JSONObject f = fmts.optJSONObject(i);
                if (f == null) continue;
                int itag = f.optInt("itag", 0);
                String u = f.optString("url", "");
                String mime = f.optString("mimeType", "");
                if (!u.isEmpty() && (itag == 18 || mime.startsWith("video/mp4"))) {
                    v.cachedMuxedUrl = u;
                    if (itag == 18) break;
                }
            }
        }

        // Resolve all H.264/AVC MP4 streams (144p, 240p, 360p, 480p, 720p, 1080p) + AAC audio (140)
        String u140 = "", uAnyAud = "", uAnyVid = "";
        JSONArray adap = sd.optJSONArray("adaptiveFormats");
        if (adap != null) {
            for (int i = 0; i < adap.length(); i++) {
                JSONObject f = adap.optJSONObject(i);
                if (f == null) continue;
                String u = f.optString("url", "");
                if (u.isEmpty()) continue;
                int itag = f.optInt("itag", 0);
                String mime = f.optString("mimeType", "");
                if (mime.startsWith("video/mp4")) {
                    if (mime.contains("codecs=") && !mime.contains("avc1") && itag != 160 && itag != 133 && itag != 134 && itag != 135 && itag != 136 && itag != 137) {
                        continue;
                    }
                    int q = snapQualityHeight(itag, f.optInt("width", 0), f.optInt("height", 0));
                    if (q > 0 && !v.qualityUrls.containsKey(q)) {
                        v.qualityUrls.put(q, u);
                        v.availQualities.add(q);
                    }
                    if (uAnyVid.isEmpty()) uAnyVid = u;
                } else if (mime.startsWith("audio/mp4")) {
                    if (itag == 140) u140 = u;
                    else if (uAnyAud.isEmpty()) uAnyAud = u;
                }
            }
        }

        String pickedAud = !u140.isEmpty() ? u140 : uAnyAud;
        if (v.availQualities.isEmpty() && !pickedAud.isEmpty() && !uAnyVid.isEmpty()) {
            v.qualityUrls.put(240, uAnyVid);
            v.availQualities.add(240);
        }
        if (pickedAud.isEmpty()) {
            v.availQualities.clear();
            v.qualityUrls.clear();
        }
        if (!v.cachedMuxedUrl.isEmpty() && !v.availQualities.contains(360)) {
            v.availQualities.add(360);
        }
        Collections.sort(v.availQualities, Collections.reverseOrder());

        String chosenHls = sd.optString("hlsManifestUrl", "");
        boolean isLive = (vd != null && (vd.optBoolean("isLiveContent", false) || vd.optBoolean("isLive", false)));
        if (isLive && !chosenHls.isEmpty()) {
            v.cachedMuxedUrl = chosenHls;
            v.availQualities.clear();
            v.availQualities.add(360);
            v.cachedVideoUrl = "";
            v.cachedAudioUrl = "";
            v.cachedQuality = 360;
            v.cacheExpiresAt = now + 120000L;
            return;
        }

        int chosen = pickNearestQuality(v.availQualities, prefHeight);
        String pickedVid = (chosen > 0 && v.qualityUrls.containsKey(chosen)) ? v.qualityUrls.get(chosen) : "";
        String hlsUrl = sd.optString("hlsManifestUrl", "");
        if (v.cachedMuxedUrl.isEmpty() && (pickedVid.isEmpty() || pickedAud.isEmpty())) {
            if (!hlsUrl.isEmpty()) {
                v.cachedMuxedUrl = hlsUrl;
                v.availQualities.clear();
                v.availQualities.add(360);
                chosen = 360;
            } else {
                throw new Exception("No H264/AAC stream found");
            }
        }
        v.cachedVideoUrl = pickedVid;
        v.cachedAudioUrl = pickedAud;
        v.cachedQuality = chosen > 0 ? chosen : 360;
        long expSec = 18000L;
        try { expSec = Long.parseLong(sd.optString("expiresInSeconds", "18000")); } catch (Exception ignored) {}
        v.cacheExpiresAt = now + Math.max(60000L, (expSec - 120L) * 1000L);
    }

    private static int pickNearestQuality(List<Integer> quals, int target) {
        if (quals.isEmpty()) return 0;
        if (quals.contains(target)) return target;
        int best = quals.get(0);
        int bestDiff = Math.abs(best - target);
        for (int q : quals) {
            int d = Math.abs(q - target);
            if (d < bestDiff || (d == bestDiff && q < best)) {
                best = q;
                bestDiff = d;
            }
        }
        return best;
    }

    public static List<VideoItem> loadSaved(Context ctx) {
        List<VideoItem> out = new ArrayList<>();
        try {
            SharedPreferences sp = ctx.getSharedPreferences("yt_saved", Context.MODE_PRIVATE);
            JSONArray arr = new JSONArray(sp.getString("list", "[]"));
            for (int i = 0; i < arr.length(); i++) {
                JSONObject o = arr.optJSONObject(i);
                if (o == null) continue;
                VideoItem v = new VideoItem();
                v.id = o.optString("id", "");
                v.title = o.optString("title", "");
                v.channel = o.optString("channel", "");
                v.duration = o.optString("duration", "");
                v.views = o.optString("views", "");
                v.thumbUrl = o.optString("thumbUrl", "");
                if (!v.id.isEmpty()) out.add(v);
            }
        } catch (Exception ignored) {}
        return out;
    }

    public static boolean isSaved(Context ctx, String vidId) {
        if (vidId == null || vidId.isEmpty()) return false;
        for (VideoItem v : loadSaved(ctx)) {
            if (vidId.equals(v.id)) return true;
        }
        return false;
    }

    public static boolean toggleSaved(Context ctx, VideoItem item) {
        if (item == null || item.id.isEmpty()) return false;
        List<VideoItem> list = loadSaved(ctx);
        int found = -1;
        for (int i = 0; i < list.size(); i++) {
            if (item.id.equals(list.get(i).id)) { found = i; break; }
        }
        boolean added;
        if (found >= 0) {
            list.remove(found);
            added = false;
        } else {
            list.add(0, item);
            if (list.size() > 60) list = list.subList(0, 60);
            added = true;
        }
        saveList(ctx, list);
        return added;
    }

    private static void saveList(Context ctx, List<VideoItem> list) {
        try {
            JSONArray arr = new JSONArray();
            for (VideoItem v : list) {
                JSONObject o = new JSONObject();
                o.put("id", v.id);
                o.put("title", v.title);
                o.put("channel", v.channel);
                o.put("duration", v.duration);
                o.put("views", v.views);
                o.put("thumbUrl", v.thumbUrl);
                arr.put(o);
            }
            ctx.getSharedPreferences("yt_saved", Context.MODE_PRIVATE).edit().putString("list", arr.toString()).commit();
        } catch (Exception ignored) {}
    }
}
"""


YT_PROXY_JAVA = r"""package com.f50y.youtube;

import java.io.BufferedReader;
import java.io.InputStream;
import java.io.InputStreamReader;
import java.io.OutputStream;
import java.net.InetAddress;
import java.net.ServerSocket;
import java.net.Socket;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.atomic.AtomicInteger;

public final class YtProxy {
    private static ServerSocket server;
    private static volatile int port = 0;
    private static final ConcurrentHashMap<String, String> urls = new ConcurrentHashMap<>();
    private static final AtomicInteger seq = new AtomicInteger(1);

    private YtProxy() {}

    public static synchronized int ensureStarted() throws Exception {
        if (server != null && port > 0 && !server.isClosed()) return port;
        server = new ServerSocket(0, 16, InetAddress.getByAddress(new byte[]{127, 0, 0, 1}));
        port = server.getLocalPort();
        Thread t = new Thread(new Runnable() {
            @Override
            public void run() {
                while (server != null && !server.isClosed()) {
                    try {
                        final Socket c = server.accept();
                        new Thread(new Runnable() {
                            @Override
                            public void run() { handleClient(c); }
                        }).start();
                    } catch (Exception e) {
                        if (server == null || server.isClosed()) break;
                    }
                }
            }
        });
        t.setDaemon(true);
        t.start();
        return port;
    }

    public static String register(String remoteUrl) throws Exception {
        int p = ensureStarted();
        String key = "k" + seq.getAndIncrement();
        if (urls.size() > 30) urls.clear();
        urls.put(key, remoteUrl);
        return "http://127.0.0.1:" + p + "/" + key;
    }

    private static void handleClient(Socket client) {
        try {
            client.setSoTimeout(30000);
            BufferedReader br = new BufferedReader(new InputStreamReader(client.getInputStream(), "US-ASCII"));
            String reqLine = br.readLine();
            if (reqLine == null) { client.close(); return; }
            String[] parts = reqLine.split(" ");
            String method = parts.length > 0 ? parts[0] : "GET";
            String path = parts.length > 1 ? parts[1] : "/";
            boolean isHead = "HEAD".equalsIgnoreCase(method);
            String reqRange = null;
            String line;
            while ((line = br.readLine()) != null && !line.isEmpty()) {
                int colon = line.indexOf(':');
                if (colon > 0 && line.substring(0, colon).trim().equalsIgnoreCase("Range")) {
                    reqRange = line.substring(colon + 1).trim();
                }
            }
            String key = path.startsWith("/") ? path.substring(1) : path;
            String target = urls.get(key);
            OutputStream out = client.getOutputStream();
            if (target == null) {
                out.write("HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\nConnection: close\r\n\r\n".getBytes("US-ASCII"));
                out.flush();
                client.close();
                return;
            }

            long totalLen = -1L;
            int qClen = target.indexOf("clen=");
            if (qClen >= 0) {
                int s = qClen + 5;
                int e = target.indexOf('&', s);
                String num = e > s ? target.substring(s, e) : target.substring(s);
                try { totalLen = Long.parseLong(num); } catch (Exception ignored) {}
            }

            long reqStart = 0L;
            long reqEnd = -1L;
            boolean hasRange = false;
            if (reqRange != null && reqRange.startsWith("bytes=")) {
                hasRange = true;
                String spec = reqRange.substring(6).trim();
                int dash = spec.indexOf('-');
                if (dash >= 0) {
                    String s0 = spec.substring(0, dash).trim();
                    String s1 = spec.substring(dash + 1).trim();
                    if (!s0.isEmpty()) reqStart = Long.parseLong(s0);
                    if (!s1.isEmpty()) reqEnd = Long.parseLong(s1);
                }
            }

            long firstEnd = (reqEnd >= reqStart) ? Math.min(reqEnd, reqStart + 524287L) : (reqStart + 524287L);
            if (totalLen > 0 && firstEnd >= totalLen) firstEnd = totalLen - 1L;
            java.net.HttpURLConnection c0 = openUpstream(target, "bytes=" + reqStart + "-" + firstEnd, isHead);
            int code0 = c0.getResponseCode();
            if (code0 >= 400) {
                out.write(("HTTP/1.1 " + code0 + " Error\r\nContent-Length: 0\r\nConnection: close\r\n\r\n").getBytes("US-ASCII"));
                out.flush();
                c0.disconnect();
                client.close();
                return;
            }

            String ctype = c0.getContentType();
            if (ctype == null || ctype.isEmpty()) ctype = "video/mp4";
            String cr = c0.getHeaderField("Content-Range");
            if (cr != null) {
                int sl = cr.indexOf('/');
                if (sl > 0) {
                    try { totalLen = Long.parseLong(cr.substring(sl + 1).trim()); } catch (Exception ignored) {}
                }
            }
            if (totalLen <= 0) totalLen = c0.getContentLength();

            long finalEnd = totalLen > 0
                ? ((reqEnd >= reqStart && reqEnd < totalLen) ? reqEnd : totalLen - 1L)
                : ((reqEnd >= reqStart) ? reqEnd : -1L);
            long outLen = (finalEnd >= reqStart) ? (finalEnd - reqStart + 1L) : -1L;

            StringBuilder hdr = new StringBuilder();
            if (hasRange && totalLen > 0 && finalEnd >= reqStart) {
                hdr.append("HTTP/1.1 206 Partial Content\r\n");
                hdr.append("Content-Range: bytes ").append(reqStart).append("-").append(finalEnd).append("/").append(totalLen).append("\r\n");
            } else {
                hdr.append("HTTP/1.1 200 OK\r\n");
            }
            hdr.append("Content-Type: ").append(ctype).append("\r\n");
            hdr.append("Accept-Ranges: bytes\r\n");
            if (outLen > 0) hdr.append("Content-Length: ").append(outLen).append("\r\n");
            hdr.append("Connection: close\r\n\r\n");
            out.write(hdr.toString().getBytes("US-ASCII"));
            if (isHead) {
                out.flush();
                c0.disconnect();
                client.close();
                return;
            }

            long cursor = reqStart;
            java.net.HttpURLConnection cur = c0;
            while (finalEnd < 0 || cursor <= finalEnd) {
                if (cur == null) {
                    long ce = (finalEnd > 0) ? Math.min(finalEnd, cursor + 524287L) : (cursor + 524287L);
                    cur = openUpstream(target, "bytes=" + cursor + "-" + ce, false);
                    int rcode = cur.getResponseCode();
                    if (rcode >= 400) {
                        cur.disconnect();
                        break;
                    }
                }
                InputStream in = cur.getInputStream();
                byte[] buf = new byte[32768];
                int n;
                long got = 0L;
                while ((n = in.read(buf)) > 0) {
                    int tw = n;
                    if (finalEnd >= 0) {
                        long rem = finalEnd - cursor + 1L;
                        if (rem <= 0) break;
                        tw = (int) Math.min((long) n, rem);
                    }
                    out.write(buf, 0, tw);
                    cursor += tw;
                    got += tw;
                }
                in.close();
                int lastCode = cur.getResponseCode();
                cur.disconnect();
                cur = null;
                if (got == 0L || (finalEnd < 0 && lastCode == 200)) break;
            }
            out.flush();
        } catch (Exception ignored) {
        } finally {
            try { client.close(); } catch (Exception ignored) {}
        }
    }

    private static java.net.HttpURLConnection openUpstream(String target, String byteRange, boolean isHead) throws Exception {
        String curUrl = target;
        java.net.HttpURLConnection conn = null;
        for (int r = 0; r < 4; r++) {
            conn = (java.net.HttpURLConnection) new java.net.URL(curUrl).openConnection();
            conn.setInstanceFollowRedirects(false);
            conn.setConnectTimeout(12000);
            conn.setReadTimeout(20000);
            conn.setRequestMethod(isHead ? "HEAD" : "GET");
            conn.setRequestProperty("User-Agent", YtInnertube.UA_IOS);
            conn.setRequestProperty("Accept", "*/*");
            conn.setRequestProperty("Accept-Encoding", "identity");
            conn.setRequestProperty("Connection", "close");
            if (byteRange != null) conn.setRequestProperty("Range", byteRange);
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
}
"""


YT_MAIN_JAVA = r"""package com.f50y.youtube;

import android.app.Activity;
import android.content.Context;
import android.content.Intent;
import android.graphics.Color;
import android.graphics.Typeface;
import android.graphics.drawable.GradientDrawable;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.text.TextUtils;
import android.view.Gravity;
import android.view.KeyEvent;
import android.view.View;
import android.view.ViewGroup;
import android.view.inputmethod.EditorInfo;
import android.view.inputmethod.InputMethodManager;
import android.widget.AdapterView;
import android.widget.BaseAdapter;
import android.widget.Button;
import android.widget.EditText;
import android.widget.FrameLayout;
import android.widget.HorizontalScrollView;
import android.widget.ImageView;
import android.widget.LinearLayout;
import android.widget.ListView;
import android.widget.TextView;
import android.widget.Toast;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.HashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;

public class MainActivity extends Activity {
    private static final String[] CATS = { "All", "Music", "Tech", "Gaming", "Cricket", "News" };

    private final Handler ui = new Handler(Looper.getMainLooper());
    private int currentTab = 0; // 0=Home, 1=Search, 2=Saved
    private int catIndex = 0;
    private String currentQuery = "";
    private String continuation = null;
    private boolean loading = false;
    private boolean loadingMore = false;

    private final List<YtInnertube.VideoItem> items = new ArrayList<>();
    private final Map<String, List<YtInnertube.VideoItem>> homeCache = new HashMap<>();
    private final Map<String, String> homeContCache = new HashMap<>();

    private TextView tabHome, tabSearch, tabSaved, statusTxt;
    private HorizontalScrollView catScroll;
    private LinearLayout catStrip, searchBox;
    private EditText searchEt;
    private Button searchGo, quickSearchBtn;
    private ListView listView;
    private TextView emptyTxt;
    private VideoAdapter adapter;
    private int selectedRow = 0;
    private final List<TextView> catViews = new ArrayList<>();

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);

        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setBackgroundColor(0xFF0F0F0F);

        // Top Header (ultra-compact so Home video feed gets maximum space)
        LinearLayout top = new LinearLayout(this);
        top.setOrientation(LinearLayout.HORIZONTAL);
        top.setBackgroundColor(0xFF161618);
        top.setPadding(5, 2, 5, 2);
        top.setGravity(Gravity.CENTER_VERTICAL);

        TextView badge = new TextView(this);
        badge.setText(" \u25B6 ");
        badge.setTextColor(Color.WHITE);
        badge.setTextSize(9f);
        badge.setTypeface(Typeface.DEFAULT_BOLD);
        GradientDrawable badgeBg = new GradientDrawable();
        badgeBg.setColor(0xFFFF0000);
        badgeBg.setCornerRadius(3f);
        badge.setBackground(badgeBg);
        top.addView(badge);

        TextView logo = new TextView(this);
        logo.setText(" YouTube");
        logo.setTextColor(Color.WHITE);
        logo.setTextSize(11f);
        logo.setTypeface(Typeface.DEFAULT_BOLD);
        top.addView(logo);

        statusTxt = new TextView(this);
        statusTxt.setTextColor(0xFF94A3B8);
        statusTxt.setTextSize(8.5f);
        statusTxt.setGravity(Gravity.END);
        statusTxt.setPadding(4, 0, 4, 0);
        top.addView(statusTxt, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));

        quickSearchBtn = new Button(this);
        quickSearchBtn.setText("Search");
        quickSearchBtn.setAllCaps(false);
        quickSearchBtn.setTextSize(8.5f);
        quickSearchBtn.setTextColor(Color.WHITE);
        quickSearchBtn.setPadding(5, 0, 5, 0);
        quickSearchBtn.setMinimumWidth(0);
        quickSearchBtn.setMinWidth(0);
        quickSearchBtn.setMinimumHeight(0);
        quickSearchBtn.setMinHeight(0);
        styleFocusBtn(quickSearchBtn, 0xFF27272A, 0xFFFF0000);
        quickSearchBtn.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) { switchTab(1); }
        });
        top.addView(quickSearchBtn, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, 19));
        root.addView(top, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));

        // Tab Strip
        LinearLayout tabs = new LinearLayout(this);
        tabs.setOrientation(LinearLayout.HORIZONTAL);
        tabs.setBackgroundColor(0xFF18181B);
        tabs.setPadding(3, 1, 3, 1);

        tabHome = makeTabBtn("1.Home", 0);
        tabSearch = makeTabBtn("2.Search", 1);
        tabSaved = makeTabBtn("3.Saved", 2);
        tabs.addView(tabHome, new LinearLayout.LayoutParams(0, 20, 1f));
        tabs.addView(tabSearch, new LinearLayout.LayoutParams(0, 20, 1f));
        tabs.addView(tabSaved, new LinearLayout.LayoutParams(0, 20, 1f));
        root.addView(tabs, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));

        // Single-line Horizontal Category Strip (never wraps onto 2 lines)
        catScroll = new HorizontalScrollView(this);
        catScroll.setHorizontalScrollBarEnabled(false);
        catScroll.setBackgroundColor(0xFF121214);
        catStrip = new LinearLayout(this);
        catStrip.setOrientation(LinearLayout.HORIZONTAL);
        catStrip.setPadding(3, 1, 3, 2);
        for (int i = 0; i < CATS.length; i++) {
            final int ci = i;
            TextView cv = new TextView(this);
            cv.setText(CATS[i]);
            cv.setTextSize(8.5f);
            cv.setSingleLine(true);
            cv.setGravity(Gravity.CENTER);
            cv.setPadding(5, 1, 5, 1);
            cv.setFocusable(true);
            cv.setFocusableInTouchMode(true);
            cv.setOnClickListener(new View.OnClickListener() {
                @Override
                public void onClick(View v) {
                    catIndex = ci;
                    updateCatsUi();
                    loadHomeFeed(false);
                }
            });
            cv.setOnFocusChangeListener(new View.OnFocusChangeListener() {
                @Override
                public void onFocusChange(View v, boolean hasFocus) { updateCatsUi(); }
            });
            cv.setOnKeyListener(new View.OnKeyListener() {
                @Override
                public boolean onKey(View v, int kc, KeyEvent ev) {
                    if (ev.getAction() == KeyEvent.ACTION_DOWN) {
                        if (kc == KeyEvent.KEYCODE_DPAD_RIGHT) {
                            catIndex = (catIndex + 1) % CATS.length;
                            catViews.get(catIndex).requestFocus();
                            updateCatsUi();
                            loadHomeFeed(false);
                            return true;
                        }
                        if (kc == KeyEvent.KEYCODE_DPAD_LEFT) {
                            catIndex = (catIndex - 1 + CATS.length) % CATS.length;
                            catViews.get(catIndex).requestFocus();
                            updateCatsUi();
                            loadHomeFeed(false);
                            return true;
                        }
                        if (kc == KeyEvent.KEYCODE_DPAD_DOWN) {
                            listView.requestFocus();
                            return true;
                        }
                    }
                    return false;
                }
            });
            catViews.add(cv);
            LinearLayout.LayoutParams clp = new LinearLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, 18);
            clp.setMargins(0, 0, 3, 0);
            catStrip.addView(cv, clp);
        }
        catScroll.addView(catStrip);
        root.addView(catScroll, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));

        // Search Box (Search tab only)
        searchBox = new LinearLayout(this);
        searchBox.setOrientation(LinearLayout.HORIZONTAL);
        searchBox.setBackgroundColor(0xFF1A1A1E);
        searchBox.setPadding(4, 3, 4, 3);
        searchBox.setGravity(Gravity.CENTER_VERTICAL);
        searchBox.setVisibility(View.GONE);

        searchEt = new EditText(this);
        searchEt.setHint("Search YouTube...");
        searchEt.setHintTextColor(0xFF71717A);
        searchEt.setTextColor(Color.WHITE);
        searchEt.setTextSize(11f);
        searchEt.setSingleLine(true);
        searchEt.setImeOptions(EditorInfo.IME_ACTION_SEARCH);
        searchEt.setPadding(6, 4, 6, 4);
        GradientDrawable etBg = new GradientDrawable();
        etBg.setColor(0xFF27272A);
        etBg.setCornerRadius(4f);
        etBg.setStroke(1, 0xFF3F3F46);
        searchEt.setBackground(etBg);
        searchEt.setOnEditorActionListener(new TextView.OnEditorActionListener() {
            @Override
            public boolean onEditorAction(TextView v, int actionId, KeyEvent event) {
                runSearch();
                return true;
            }
        });
        searchEt.setOnKeyListener(new View.OnKeyListener() {
            @Override
            public boolean onKey(View v, int kc, KeyEvent ev) {
                if (ev.getAction() == KeyEvent.ACTION_DOWN) {
                    if (kc == KeyEvent.KEYCODE_ENTER || kc == KeyEvent.KEYCODE_DPAD_CENTER) {
                        runSearch();
                        return true;
                    }
                    if (kc == KeyEvent.KEYCODE_DPAD_DOWN && !items.isEmpty()) {
                        hideIme();
                        listView.requestFocus();
                        return true;
                    }
                }
                return false;
            }
        });
        searchBox.addView(searchEt, new LinearLayout.LayoutParams(0, 28, 1f));

        searchGo = new Button(this);
        searchGo.setText("Go");
        searchGo.setAllCaps(false);
        searchGo.setTextColor(Color.WHITE);
        searchGo.setTextSize(10f);
        searchGo.setMinimumWidth(0);
        searchGo.setMinWidth(0);
        searchGo.setPadding(8, 0, 8, 0);
        styleFocusBtn(searchGo, 0xFFFF0000, 0xFFFFFFFF);
        searchGo.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) { runSearch(); }
        });
        LinearLayout.LayoutParams goLp = new LinearLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, 28);
        goLp.setMargins(4, 0, 0, 0);
        searchBox.addView(searchGo, goLp);
        root.addView(searchBox, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));

        // Main List Area
        FrameLayout center = new FrameLayout(this);
        listView = new ListView(this);
        listView.setBackgroundColor(0xFF0F0F0F);
        listView.setDivider(new GradientDrawable(GradientDrawable.Orientation.LEFT_RIGHT, new int[]{0xFF1F1F23, 0xFF1F1F23}));
        listView.setDividerHeight(1);
        listView.setFocusable(true);
        listView.setFocusableInTouchMode(true);
        adapter = new VideoAdapter();
        listView.setAdapter(adapter);
        listView.setOnItemSelectedListener(new AdapterView.OnItemSelectedListener() {
            @Override
            public void onItemSelected(AdapterView<?> parent, View view, int pos, long id) {
                selectedRow = pos;
                adapter.notifyDataSetChanged();
                maybeLoadMore(pos);
            }
            @Override
            public void onNothingSelected(AdapterView<?> parent) {}
        });
        listView.setOnItemClickListener(new AdapterView.OnItemClickListener() {
            @Override
            public void onItemClick(AdapterView<?> parent, View view, int pos, long id) {
                openVideo(pos);
            }
        });
        center.addView(listView, new FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));

        emptyTxt = new TextView(this);
        emptyTxt.setTextColor(0xFF94A3B8);
        emptyTxt.setTextSize(11f);
        emptyTxt.setGravity(Gravity.CENTER);
        emptyTxt.setPadding(12, 12, 12, 12);
        center.addView(emptyTxt, new FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));
        root.addView(center, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, 0, 1f));

        // Footer Hint
        TextView foot = new TextView(this);
        foot.setBackgroundColor(0xFF161618);
        foot.setTextColor(0xFF94A3B8);
        foot.setTextSize(8f);
        foot.setGravity(Gravity.CENTER);
        foot.setPadding(2, 1, 2, 1);
        foot.setText("OK:Play  1-3:Tabs  *:Save  Up/Dn:Scroll");
        root.addView(foot, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));

        setContentView(root);
        updateTabsUi();
        updateCatsUi();
        loadHomeFeed(false);
    }

    private TextView makeTabBtn(String label, final int tabIdx) {
        TextView tv = new TextView(this);
        tv.setText(label);
        tv.setTextSize(10f);
        tv.setGravity(Gravity.CENTER);
        tv.setFocusable(true);
        tv.setFocusableInTouchMode(true);
        tv.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) { switchTab(tabIdx); }
        });
        tv.setOnFocusChangeListener(new View.OnFocusChangeListener() {
            @Override
            public void onFocusChange(View v, boolean hasFocus) { updateTabsUi(); }
        });
        return tv;
    }

    private void styleFocusBtn(final Button b, final int normBg, final int strokeClr) {
        final Runnable apply = new Runnable() {
            @Override
            public void run() {
                GradientDrawable gd = new GradientDrawable();
                gd.setCornerRadius(4f);
                gd.setColor(b.hasFocus() ? 0xFFB91C1C : normBg);
                if (b.hasFocus()) gd.setStroke(2, strokeClr);
                b.setBackground(gd);
            }
        };
        apply.run();
        b.setOnFocusChangeListener(new View.OnFocusChangeListener() {
            @Override
            public void onFocusChange(View v, boolean f) { apply.run(); }
        });
    }

    private void updateTabsUi() {
        TextView[] ts = { tabHome, tabSearch, tabSaved };
        for (int i = 0; i < ts.length; i++) {
            boolean act = (i == currentTab);
            boolean foc = ts[i].hasFocus();
            GradientDrawable gd = new GradientDrawable();
            gd.setCornerRadius(4f);
            gd.setColor(act ? 0xFFFF0000 : 0xFF27272A);
            if (foc) gd.setStroke(2, Color.WHITE);
            ts[i].setBackground(gd);
            ts[i].setTextColor(act || foc ? Color.WHITE : 0xFFA1A1AA);
            ts[i].setTypeface(act ? Typeface.DEFAULT_BOLD : Typeface.DEFAULT);
        }
    }

    private void updateCatsUi() {
        for (int i = 0; i < catViews.size(); i++) {
            TextView cv = catViews.get(i);
            boolean act = (i == catIndex);
            boolean foc = cv.hasFocus();
            GradientDrawable gd = new GradientDrawable();
            gd.setCornerRadius(3f);
            gd.setColor(act ? 0xFF3F3F46 : 0xFF18181B);
            if (foc) gd.setStroke(1, 0xFFFF0000);
            cv.setBackground(gd);
            cv.setTextColor(act ? Color.WHITE : 0xFFA1A1AA);
            cv.setTypeface(act ? Typeface.DEFAULT_BOLD : Typeface.DEFAULT);
        }
    }

    private void switchTab(int idx) {
        currentTab = idx;
        updateTabsUi();
        catScroll.setVisibility(idx == 0 ? View.VISIBLE : View.GONE);
        searchBox.setVisibility(idx == 1 ? View.VISIBLE : View.GONE);
        if (idx == 0) {
            hideIme();
            loadHomeFeed(false);
        } else if (idx == 1) {
            items.clear();
            adapter.notifyDataSetChanged();
            if (!currentQuery.isEmpty()) {
                runSearch();
            } else {
                emptyTxt.setText("Type search query & press OK");
                emptyTxt.setVisibility(View.VISIBLE);
            }
            searchEt.requestFocus();
            InputMethodManager imm = (InputMethodManager) getSystemService(Context.INPUT_METHOD_SERVICE);
            if (imm != null) imm.showSoftInput(searchEt, InputMethodManager.SHOW_IMPLICIT);
        } else {
            hideIme();
            loadSavedList();
        }
    }

    private void hideIme() {
        try {
            InputMethodManager imm = (InputMethodManager) getSystemService(Context.INPUT_METHOD_SERVICE);
            if (imm != null) imm.hideSoftInputFromWindow(searchEt.getWindowToken(), 0);
        } catch (Exception ignored) {}
    }

    private void loadHomeFeed(final boolean append) {
        final String cat = CATS[catIndex];
        if (!append && homeCache.containsKey(cat) && !homeCache.get(cat).isEmpty()) {
            items.clear();
            items.addAll(homeCache.get(cat));
            continuation = homeContCache.get(cat);
            selectedRow = 0;
            emptyTxt.setVisibility(View.GONE);
            statusTxt.setText(items.size() + " vids");
            adapter.notifyDataSetChanged();
            listView.requestFocus();
            return;
        }
        final String tok = append ? continuation : null;
        if (append && (tok == null || tok.isEmpty() || loadingMore)) return;
        if (append) loadingMore = true;
        else {
            loading = true;
            items.clear();
            adapter.notifyDataSetChanged();
            emptyTxt.setText("Loading " + cat + "...");
            emptyTxt.setVisibility(View.VISIBLE);
            statusTxt.setText("Loading...");
        }
        new Thread(new Runnable() {
            @Override
            public void run() {
                final YtInnertube.PageResult res = YtInnertube.fetchHome(cat, tok);
                ui.post(new Runnable() {
                    @Override
                    public void run() {
                        loading = false;
                        loadingMore = false;
                        if (currentTab != 0 || !cat.equals(CATS[catIndex])) return;
                        if (!append) items.clear();
                        appendUnique(res.items);
                        continuation = res.continuation;
                        homeCache.put(cat, new ArrayList<>(items));
                        homeContCache.put(cat, continuation);
                        adapter.notifyDataSetChanged();
                        if (items.isEmpty()) {
                            emptyTxt.setText(res.error != null ? "Error: " + res.error : "No videos found");
                            emptyTxt.setVisibility(View.VISIBLE);
                            statusTxt.setText("0 vids");
                        } else {
                            emptyTxt.setVisibility(View.GONE);
                            statusTxt.setText(items.size() + " vids");
                            if (!append) {
                                listView.requestFocus();
                                listView.setSelection(0);
                            }
                        }
                    }
                });
            }
        }).start();
    }

    private void runSearch() {
        final String q = searchEt.getText().toString().trim();
        if (q.isEmpty()) return;
        hideIme();
        currentQuery = q;
        loadSearch(false);
    }

    private void loadSearch(final boolean append) {
        final String q = currentQuery;
        final String tok = append ? continuation : null;
        if (append && (tok == null || tok.isEmpty() || loadingMore)) return;
        if (append) loadingMore = true;
        else {
            loading = true;
            items.clear();
            adapter.notifyDataSetChanged();
            emptyTxt.setText("Searching \"" + q + "\"...");
            emptyTxt.setVisibility(View.VISIBLE);
            statusTxt.setText("Searching...");
        }
        new Thread(new Runnable() {
            @Override
            public void run() {
                final YtInnertube.PageResult res = YtInnertube.search(q, tok);
                ui.post(new Runnable() {
                    @Override
                    public void run() {
                        loading = false;
                        loadingMore = false;
                        if (currentTab != 1 || !q.equals(currentQuery)) return;
                        if (!append) items.clear();
                        appendUnique(res.items);
                        continuation = res.continuation;
                        adapter.notifyDataSetChanged();
                        if (items.isEmpty()) {
                            emptyTxt.setText(res.error != null ? "Error: " + res.error : "No results");
                            emptyTxt.setVisibility(View.VISIBLE);
                            statusTxt.setText("0 vids");
                        } else {
                            emptyTxt.setVisibility(View.GONE);
                            statusTxt.setText(items.size() + " vids");
                            if (!append) {
                                listView.requestFocus();
                                listView.setSelection(0);
                            }
                        }
                    }
                });
            }
        }).start();
    }

    private void loadSavedList() {
        items.clear();
        items.addAll(YtInnertube.loadSaved(this));
        continuation = null;
        selectedRow = 0;
        adapter.notifyDataSetChanged();
        if (items.isEmpty()) {
            emptyTxt.setText("No saved videos yet\nPress * on any video to save");
            emptyTxt.setVisibility(View.VISIBLE);
        } else {
            emptyTxt.setVisibility(View.GONE);
        }
        statusTxt.setText(items.size() + " saved");
    }

    private void appendUnique(List<YtInnertube.VideoItem> fresh) {
        Set<String> existing = new HashSet<>();
        for (YtInnertube.VideoItem v : items) existing.add(v.id);
        for (YtInnertube.VideoItem v : fresh) {
            if (existing.add(v.id)) items.add(v);
        }
    }

    private void maybeLoadMore(int pos) {
        if (currentTab == 2 || loading || loadingMore || continuation == null || continuation.isEmpty()) return;
        if (pos >= items.size() - 4) {
            if (currentTab == 0) loadHomeFeed(true);
            else if (currentTab == 1) loadSearch(true);
        }
    }

    private void openVideo(int pos) {
        if (pos < 0 || pos >= items.size()) return;
        YtInnertube.activeQueue.clear();
        YtInnertube.activeQueue.addAll(items);
        YtInnertube.activeIndex = pos;
        startActivity(new Intent(this, PlayerActivity.class));
    }

    @Override
    protected void onResume() {
        super.onResume();
        if (currentTab == 2) loadSavedList();
    }

    @Override
    public boolean dispatchKeyEvent(KeyEvent event) {
        if (event.getAction() == KeyEvent.ACTION_DOWN && getCurrentFocus() == listView) {
            int kc = event.getKeyCode();
            if (kc == KeyEvent.KEYCODE_DPAD_DOWN) {
                if (selectedRow + 1 < items.size()) {
                    selectedRow++;
                    listView.setSelectionFromTop(selectedRow, 6);
                    adapter.notifyDataSetChanged();
                    maybeLoadMore(selectedRow);
                }
                return true;
            }
            if (kc == KeyEvent.KEYCODE_DPAD_UP) {
                if (selectedRow > 0) {
                    selectedRow--;
                    listView.setSelectionFromTop(selectedRow, 6);
                    adapter.notifyDataSetChanged();
                    return true;
                }
            }
        }
        return super.dispatchKeyEvent(event);
    }

    @Override
    public boolean onKeyDown(int keyCode, KeyEvent event) {
        boolean typing = (getCurrentFocus() == searchEt);
        if (!typing) {
            if (keyCode == KeyEvent.KEYCODE_1) { switchTab(0); return true; }
            if (keyCode == KeyEvent.KEYCODE_2) { switchTab(1); return true; }
            if (keyCode == KeyEvent.KEYCODE_3) { switchTab(2); return true; }
            if (keyCode == KeyEvent.KEYCODE_STAR || keyCode == KeyEvent.KEYCODE_MENU) {
                if (selectedRow >= 0 && selectedRow < items.size()) {
                    boolean added = YtInnertube.toggleSaved(this, items.get(selectedRow));
                    Toast.makeText(this, added ? "Saved to 3.Saved" : "Removed from Saved", Toast.LENGTH_SHORT).show();
                    if (currentTab == 2) loadSavedList();
                }
                return true;
            }
            if (keyCode == KeyEvent.KEYCODE_DPAD_CENTER || keyCode == KeyEvent.KEYCODE_ENTER) {
                if (getCurrentFocus() == listView && selectedRow >= 0 && selectedRow < items.size()) {
                    openVideo(selectedRow);
                    return true;
                }
            }
        }
        return super.onKeyDown(keyCode, event);
    }

    class VideoAdapter extends BaseAdapter {
        @Override public int getCount() { return items.size(); }
        @Override public Object getItem(int p) { return items.get(p); }
        @Override public long getItemId(int p) { return p; }
        @Override
        public View getView(int p, View cv, ViewGroup parent) {
            LinearLayout card;
            ImageView iv;
            TextView durTv, titleTv, metaTv;
            if (cv == null) {
                card = new LinearLayout(MainActivity.this);
                card.setOrientation(LinearLayout.VERTICAL);
                card.setPadding(5, 4, 5, 5);

                FrameLayout thBox = new FrameLayout(MainActivity.this);
                thBox.setBackgroundColor(0xFF1F1F23);
                iv = new ImageView(MainActivity.this);
                iv.setScaleType(ImageView.ScaleType.CENTER_CROP);
                thBox.addView(iv, new FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));

                durTv = new TextView(MainActivity.this);
                durTv.setBackgroundColor(0xDD000000);
                durTv.setTextColor(Color.WHITE);
                durTv.setTextSize(8.5f);
                durTv.setTypeface(Typeface.DEFAULT_BOLD);
                durTv.setPadding(3, 1, 3, 1);
                FrameLayout.LayoutParams dlp = new FrameLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT);
                dlp.gravity = Gravity.BOTTOM | Gravity.END;
                dlp.setMargins(0, 0, 4, 4);
                thBox.addView(durTv, dlp);
                // Big full-width 16:9 thumbnail like official YouTube mobile feed
                card.addView(thBox, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, 126));

                titleTv = new TextView(MainActivity.this);
                titleTv.setTextSize(10.5f);
                titleTv.setTypeface(Typeface.DEFAULT_BOLD);
                titleTv.setMaxLines(2);
                titleTv.setEllipsize(TextUtils.TruncateAt.END);
                titleTv.setPadding(1, 3, 1, 1);
                card.addView(titleTv);

                metaTv = new TextView(MainActivity.this);
                metaTv.setTextColor(0xFFA1A1AA);
                metaTv.setTextSize(8.5f);
                metaTv.setMaxLines(1);
                metaTv.setEllipsize(TextUtils.TruncateAt.END);
                metaTv.setPadding(1, 0, 1, 0);
                card.addView(metaTv);
            } else {
                card = (LinearLayout) cv;
                FrameLayout thBox = (FrameLayout) card.getChildAt(0);
                iv = (ImageView) thBox.getChildAt(0);
                durTv = (TextView) thBox.getChildAt(1);
                titleTv = (TextView) card.getChildAt(1);
                metaTv = (TextView) card.getChildAt(2);
            }
            YtInnertube.VideoItem v = items.get(p);
            titleTv.setText(v.title);
            metaTv.setText(v.metaLine());
            if (v.duration != null && !v.duration.isEmpty()) {
                durTv.setText(v.duration);
                durTv.setVisibility(View.VISIBLE);
            } else {
                durTv.setVisibility(View.GONE);
            }
            YtInnertube.loadThumb(iv, v.thumbUrl);
            boolean sel = (p == selectedRow) && listView.hasFocus();
            GradientDrawable bg = new GradientDrawable();
            bg.setColor(sel ? 0xFF241112 : 0xFF0F0F0F);
            if (sel) bg.setStroke(2, 0xFFFF0000);
            card.setBackground(bg);
            titleTv.setTextColor(sel ? Color.WHITE : 0xFFE4E4E7);
            return card;
        }
    }
}
"""


YT_PLAYER_JAVA = r"""package com.f50y.youtube;

import android.app.Activity;
import android.app.AlertDialog;
import android.content.DialogInterface;
import android.graphics.Color;
import android.graphics.Matrix;
import android.graphics.SurfaceTexture;
import android.graphics.Typeface;
import android.graphics.drawable.GradientDrawable;
import android.hardware.Sensor;
import android.hardware.SensorEvent;
import android.hardware.SensorEventListener;
import android.hardware.SensorManager;
import android.media.AudioManager;
import android.media.MediaPlayer;
import android.media.PlaybackParams;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.os.PowerManager;
import android.text.TextUtils;
import android.util.Log;
import android.view.Gravity;
import android.view.KeyEvent;
import android.view.Surface;
import android.view.TextureView;
import android.view.View;
import android.view.ViewGroup;
import android.widget.AdapterView;
import android.widget.BaseAdapter;
import android.widget.Button;
import android.widget.FrameLayout;
import android.widget.ImageView;
import android.widget.LinearLayout;
import android.widget.ListView;
import android.widget.ProgressBar;
import android.widget.TextView;
import android.widget.Toast;
import java.util.ArrayList;
import java.util.HashSet;
import java.util.List;
import java.util.Locale;
import java.util.Set;

public class PlayerActivity extends Activity implements TextureView.SurfaceTextureListener, SensorEventListener {
    private static final String TAG = "YtPlayer";

    private final Handler ui = new Handler(Looper.getMainLooper());
    private FrameLayout videoFrame;
    private TextureView textureView;
    private LinearLayout hudBar, metaBox;
    private TextView hudTitle, hudStatus, hudTime, hudToast, titleTv, chanTv, footTv;
    private ProgressBar progBar;
    private Button btnPlay, btnFull, btnSave, btnQual, btnNext;
    private ListView relList;
    private RelAdapter relAdapter;

    private final List<YtInnertube.VideoItem> related = new ArrayList<>();
    private String relCont = null;
    private boolean relLoading = false;
    private int selectedRel = 0;

    private MediaPlayer mpVideo, mpAudio;
    private Surface videoSurface;
    private volatile boolean vidPrepared = false;
    private volatile boolean audPrepared = false;
    private volatile boolean muxedMode = false;
    private volatile boolean wantPlay = true;
    private volatile int playGen = 0;
    private long startedAtMs = 0L;
    private long lastSyncSeekAt = 0L;
    private int prefQuality = 240;
    private int resumeSeekMs = 0;
    private int videoW = 16, videoH = 9;

    // fsMode: 0=compact, 1=landscape CCW (-90, keypad right), 2=vertical fullscreen (0), 3=landscape CW (+90, keypad left)
    private int fsMode = 0;
    private long hideHudAt = 0L;
    private PowerManager.WakeLock wakeLock;
    private AudioManager audioMgr;
    private SensorManager sensorMgr;
    private Sensor accelSensor;
    private long lastSensorFlip = 0L;

    private final Runnable tickTask = new Runnable() {
        @Override
        public void run() {
            updatePlaybackTick();
            ui.postDelayed(this, 450);
        }
    };

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);

        audioMgr = (AudioManager) getSystemService(AUDIO_SERVICE);
        sensorMgr = (SensorManager) getSystemService(SENSOR_SERVICE);
        if (sensorMgr != null) accelSensor = sensorMgr.getDefaultSensor(Sensor.TYPE_ACCELEROMETER);

        try {
            PowerManager pm = (PowerManager) getSystemService(POWER_SERVICE);
            if (pm != null) {
                wakeLock = pm.newWakeLock(PowerManager.SCREEN_BRIGHT_WAKE_LOCK | PowerManager.ON_AFTER_RELEASE, "F50YYouTube:Play");
                wakeLock.setReferenceCounted(false);
            }
        } catch (Exception ignored) {}

        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setBackgroundColor(0xFF0F0F0F);

        videoFrame = new FrameLayout(this);
        videoFrame.setBackgroundColor(Color.BLACK);
        videoFrame.setFocusable(true);
        videoFrame.setFocusableInTouchMode(true);
        videoFrame.addOnLayoutChangeListener(new View.OnLayoutChangeListener() {
            @Override
            public void onLayoutChange(View v, int l, int t, int r, int b, int ol, int ot, int or, int ob) {
                if ((r - l) != (or - ol) || (b - t) != (ob - ot)) {
                    fitTexture();
                    updateHudRotation();
                }
            }
        });

        textureView = new TextureView(this);
        textureView.setSurfaceTextureListener(this);
        videoFrame.addView(textureView, new FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));

        // HUD Overlay
        hudBar = new LinearLayout(this);
        hudBar.setOrientation(LinearLayout.VERTICAL);

        LinearLayout topHud = new LinearLayout(this);
        topHud.setBackgroundColor(0xAA000000);
        topHud.setPadding(4, 2, 4, 2);
        hudTitle = new TextView(this);
        hudTitle.setTextColor(Color.WHITE);
        hudTitle.setTextSize(9.5f);
        hudTitle.setMaxLines(1);
        hudTitle.setEllipsize(TextUtils.TruncateAt.END);
        topHud.addView(hudTitle, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));
        hudStatus = new TextView(this);
        hudStatus.setTextColor(0xFFFF4444);
        hudStatus.setTextSize(9f);
        hudStatus.setTypeface(Typeface.DEFAULT_BOLD);
        topHud.addView(hudStatus);
        hudBar.addView(topHud, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));

        hudToast = new TextView(this);
        hudToast.setTextColor(Color.WHITE);
        hudToast.setTextSize(13f);
        hudToast.setTypeface(Typeface.DEFAULT_BOLD);
        hudToast.setGravity(Gravity.CENTER);
        hudToast.setShadowLayer(3f, 0f, 1f, Color.BLACK);
        hudBar.addView(hudToast, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, 0, 1f));

        LinearLayout botHud = new LinearLayout(this);
        botHud.setOrientation(LinearLayout.VERTICAL);
        botHud.setBackgroundColor(0xAA000000);
        botHud.setPadding(4, 1, 4, 2);
        hudTime = new TextView(this);
        hudTime.setTextColor(Color.WHITE);
        hudTime.setTextSize(8.5f);
        botHud.addView(hudTime);
        progBar = new ProgressBar(this, null, android.R.attr.progressBarStyleHorizontal);
        progBar.setMax(1000);
        botHud.addView(progBar, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, 4));
        hudBar.addView(botHud, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));

        FrameLayout.LayoutParams hudLp = new FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT);
        hudLp.gravity = Gravity.CENTER;
        videoFrame.addView(hudBar, hudLp);
        videoFrame.setOnFocusChangeListener(new View.OnFocusChangeListener() {
            @Override
            public void onFocusChange(View v, boolean hasFocus) {
                showHudTemp();
                styleVideoBorder(hasFocus);
            }
        });
        videoFrame.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) { togglePlayPause(); }
        });
        root.addView(videoFrame, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, 132));

        // Details + Action Pills
        metaBox = new LinearLayout(this);
        metaBox.setOrientation(LinearLayout.VERTICAL);
        metaBox.setBackgroundColor(0xFF141416);
        metaBox.setPadding(5, 3, 5, 3);

        titleTv = new TextView(this);
        titleTv.setTextColor(Color.WHITE);
        titleTv.setTextSize(10.5f);
        titleTv.setTypeface(Typeface.DEFAULT_BOLD);
        titleTv.setMaxLines(1);
        titleTv.setEllipsize(TextUtils.TruncateAt.END);
        metaBox.addView(titleTv);

        chanTv = new TextView(this);
        chanTv.setTextColor(0xFFA1A1AA);
        chanTv.setTextSize(8.5f);
        chanTv.setMaxLines(1);
        chanTv.setEllipsize(TextUtils.TruncateAt.END);
        metaBox.addView(chanTv);

        LinearLayout pills = new LinearLayout(this);
        pills.setOrientation(LinearLayout.HORIZONTAL);
        pills.setPadding(0, 3, 0, 1);
        btnPlay = makePill("Pause", new View.OnClickListener() { @Override public void onClick(View v) { togglePlayPause(); } });
        btnFull = makePill("Full", new View.OnClickListener() { @Override public void onClick(View v) { toggleFullscreen(); } });
        btnSave = makePill("Save", new View.OnClickListener() { @Override public void onClick(View v) { doToggleSave(); } });
        btnQual = makePill("240p", new View.OnClickListener() { @Override public void onClick(View v) { cycleQuality(); } });
        btnNext = makePill("Next", new View.OnClickListener() { @Override public void onClick(View v) { playNext(); } });
        Button[] ps = { btnPlay, btnFull, btnSave, btnQual, btnNext };
        for (int i = 0; i < ps.length; i++) {
            LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(0, 22, 1f);
            if (i > 0) lp.setMargins(2, 0, 0, 0);
            pills.addView(ps[i], lp);
        }
        metaBox.addView(pills, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));
        root.addView(metaBox, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));

        // Related / Up Next List
        relList = new ListView(this);
        relList.setBackgroundColor(0xFF0F0F0F);
        relList.setDivider(new GradientDrawable(GradientDrawable.Orientation.LEFT_RIGHT, new int[]{0xFF1E1E22, 0xFF1E1E22}));
        relList.setDividerHeight(1);
        relList.setFocusable(true);
        relList.setFocusableInTouchMode(true);
        relAdapter = new RelAdapter();
        relList.setAdapter(relAdapter);
        relList.setOnItemSelectedListener(new AdapterView.OnItemSelectedListener() {
            @Override
            public void onItemSelected(AdapterView<?> parent, View view, int pos, long id) {
                selectedRel = pos;
                relAdapter.notifyDataSetChanged();
                if (!relLoading && relCont != null && !relCont.isEmpty() && pos >= related.size() - 4) {
                    loadRelated(true);
                }
            }
            @Override
            public void onNothingSelected(AdapterView<?> parent) {}
        });
        relList.setOnItemClickListener(new AdapterView.OnItemClickListener() {
            @Override
            public void onItemClick(AdapterView<?> parent, View view, int pos, long id) {
                playRelatedAt(pos);
            }
        });
        root.addView(relList, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, 0, 1f));

        footTv = new TextView(this);
        footTv.setBackgroundColor(0xFF161618);
        footTv.setTextColor(0xFF94A3B8);
        footTv.setTextSize(8.5f);
        footTv.setGravity(Gravity.CENTER);
        footTv.setPadding(2, 2, 2, 2);
        footTv.setText("OK:Pause  \u25C0\u25B6:\u00B110s  #:Full  1/3:Vol-/+  0:Qual");
        root.addView(footTv, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));

        setContentView(root);
        videoFrame.requestFocus();
        styleVideoBorder(true);
        startCurrentVideo();
        ui.postDelayed(tickTask, 450);
    }

    private Button makePill(String txt, View.OnClickListener oc) {
        final Button b = new Button(this);
        b.setText(txt);
        b.setAllCaps(false);
        b.setTextSize(8.5f);
        b.setTextColor(Color.WHITE);
        b.setPadding(1, 0, 1, 0);
        b.setMinimumWidth(0);
        b.setMinWidth(0);
        b.setMinimumHeight(0);
        b.setMinHeight(0);
        b.setFocusable(true);
        b.setFocusableInTouchMode(true);
        b.setOnClickListener(oc);
        final Runnable st = new Runnable() {
            @Override
            public void run() {
                GradientDrawable gd = new GradientDrawable();
                gd.setCornerRadius(4f);
                gd.setColor(b.hasFocus() ? 0xFFFF0000 : 0xFF27272A);
                if (b.hasFocus()) gd.setStroke(1, Color.WHITE);
                b.setBackground(gd);
            }
        };
        st.run();
        b.setOnFocusChangeListener(new View.OnFocusChangeListener() {
            @Override
            public void onFocusChange(View v, boolean f) { st.run(); }
        });
        return b;
    }

    private void styleVideoBorder(boolean focus) {
        if (fsMode != 0) {
            videoFrame.setPadding(0, 0, 0, 0);
            videoFrame.setBackgroundColor(Color.BLACK);
            return;
        }
        videoFrame.setPadding(focus ? 2 : 0, focus ? 2 : 0, focus ? 2 : 0, focus ? 2 : 0);
        GradientDrawable gd = new GradientDrawable();
        gd.setColor(Color.BLACK);
        if (focus) gd.setStroke(2, 0xFFFF0000);
        videoFrame.setBackground(gd);
    }

    private YtInnertube.VideoItem currentItem() {
        if (YtInnertube.activeQueue.isEmpty()) return null;
        if (YtInnertube.activeIndex < 0 || YtInnertube.activeIndex >= YtInnertube.activeQueue.size()) {
            YtInnertube.activeIndex = 0;
        }
        return YtInnertube.activeQueue.get(YtInnertube.activeIndex);
    }

    private void showHudTemp() {
        hideHudAt = System.currentTimeMillis() + 3000L;
        hudBar.setVisibility(View.VISIBLE);
    }

    private void flashToast(String msg) {
        hudToast.setText(msg);
        showHudTemp();
        ui.postDelayed(new Runnable() {
            @Override
            public void run() {
                if (wantPlay) hudToast.setText("");
            }
        }, 1200);
    }

    private void adjustVol(int dir) {
        if (audioMgr == null) return;
        audioMgr.adjustStreamVolume(AudioManager.STREAM_MUSIC, dir > 0 ? AudioManager.ADJUST_RAISE : AudioManager.ADJUST_LOWER, 0);
        int cur = audioMgr.getStreamVolume(AudioManager.STREAM_MUSIC);
        int max = Math.max(1, audioMgr.getStreamMaxVolume(AudioManager.STREAM_MUSIC));
        int pct = Math.round((cur * 100f) / max);
        flashToast("Vol " + pct + "%");
    }

    private void startCurrentVideo() {
        final YtInnertube.VideoItem v = currentItem();
        if (v == null) { finish(); return; }
        final int gen = ++playGen;
        wantPlay = true;
        vidPrepared = false;
        audPrepared = false;
        muxedMode = false;
        releasePlayersAsync();

        titleTv.setText(v.title);
        chanTv.setText(v.metaLine());
        hudTitle.setText(v.title);
        hudStatus.setText("Loading...");
        hudToast.setText("Loading " + prefQuality + "p...");
        btnPlay.setText("Pause");
        btnSave.setText(YtInnertube.isSaved(this, v.id) ? "Saved" : "Save");
        btnQual.setText(prefQuality + "p");
        showHudTemp();

        related.clear();
        relCont = null;
        relAdapter.notifyDataSetChanged();
        loadRelated(false);

        new Thread(new Runnable() {
            @Override
            public void run() {
                try {
                    YtInnertube.resolveStream(v, prefQuality);
                    if (gen != playGen) return;
                    final String mUrl = !v.cachedMuxedUrl.isEmpty()
                            ? (v.cachedMuxedUrl.contains(".m3u8") ? v.cachedMuxedUrl : YtProxy.register(v.cachedMuxedUrl))
                            : "";
                    final String vUrl = !v.cachedVideoUrl.isEmpty() ? YtProxy.register(v.cachedVideoUrl) : "";
                    final String aUrl = !v.cachedAudioUrl.isEmpty() ? YtProxy.register(v.cachedAudioUrl) : "";
                    ui.post(new Runnable() {
                        @Override
                        public void run() {
                            if (gen != playGen) return;
                            prefQuality = v.cachedQuality > 0 ? v.cachedQuality : prefQuality;
                            btnQual.setText(prefQuality + "p");
                            startMediaPlayers(gen, mUrl, vUrl, aUrl);
                        }
                    });
                } catch (final Exception e) {
                    ui.post(new Runnable() {
                        @Override
                        public void run() {
                            if (gen != playGen) return;
                            hudStatus.setText("Error");
                            hudToast.setText(e.getMessage() != null ? e.getMessage() : "Stream error");
                        }
                    });
                }
            }
        }).start();
    }

    private void startMediaPlayers(final int gen, String muxedUrl, String vidUrl, String audUrl) {
        if (gen != playGen) return;
        try {
            if (!vidUrl.isEmpty() && !audUrl.isEmpty()) {
                muxedMode = false;
                mpVideo = new MediaPlayer();
                mpVideo.setAudioStreamType(AudioManager.STREAM_MUSIC);
                mpVideo.setVolume(0f, 0f);
                if (videoSurface != null) mpVideo.setSurface(videoSurface);
                mpVideo.setDataSource(vidUrl);
                mpVideo.setOnVideoSizeChangedListener(new MediaPlayer.OnVideoSizeChangedListener() {
                    @Override
                    public void onVideoSizeChanged(MediaPlayer mp, int width, int height) {
                        if (width > 0 && height > 0) {
                            videoW = width;
                            videoH = height;
                            fitTexture();
                        }
                    }
                });
                mpVideo.setOnPreparedListener(new MediaPlayer.OnPreparedListener() {
                    @Override
                    public void onPrepared(MediaPlayer mp) {
                        if (gen != playGen) return;
                        vidPrepared = true;
                        maybeStartBoth(gen);
                    }
                });
                mpVideo.setOnInfoListener(new MediaPlayer.OnInfoListener() {
                    @Override
                    public boolean onInfo(MediaPlayer mp, int what, int extra) {
                        if (what == MediaPlayer.MEDIA_INFO_BUFFERING_START) hudStatus.setText("Buffering...");
                        else if (what == MediaPlayer.MEDIA_INFO_BUFFERING_END) hudStatus.setText(prefQuality + "p");
                        return false;
                    }
                });
                mpVideo.setOnCompletionListener(new MediaPlayer.OnCompletionListener() {
                    @Override
                    public void onCompletion(MediaPlayer mp) {
                        if (gen == playGen) playNext();
                    }
                });
                mpVideo.setOnErrorListener(new MediaPlayer.OnErrorListener() {
                    @Override
                    public boolean onError(MediaPlayer mp, int what, int extra) {
                        Log.e(TAG, "Video error " + what + "/" + extra);
                        if (gen == playGen) {
                            vidPrepared = false;
                            hudStatus.setText("VErr " + what);
                            flashToast("Stream error - press Next");
                        }
                        return true;
                    }
                });
                mpVideo.prepareAsync();

                mpAudio = new MediaPlayer();
                mpAudio.setAudioStreamType(AudioManager.STREAM_MUSIC);
                mpAudio.setDataSource(audUrl);
                mpAudio.setOnPreparedListener(new MediaPlayer.OnPreparedListener() {
                    @Override
                    public void onPrepared(MediaPlayer mp) {
                        if (gen != playGen) return;
                        audPrepared = true;
                        maybeStartBoth(gen);
                    }
                });
                mpAudio.setOnErrorListener(new MediaPlayer.OnErrorListener() {
                    @Override
                    public boolean onError(MediaPlayer mp, int what, int extra) {
                        Log.e(TAG, "Audio error " + what + "/" + extra);
                        return true;
                    }
                });
                mpAudio.prepareAsync();
            } else if (!muxedUrl.isEmpty()) {
                muxedMode = true;
                mpVideo = new MediaPlayer();
                mpVideo.setAudioStreamType(AudioManager.STREAM_MUSIC);
                if (videoSurface != null) mpVideo.setSurface(videoSurface);
                mpVideo.setDataSource(muxedUrl);
                mpVideo.setOnVideoSizeChangedListener(new MediaPlayer.OnVideoSizeChangedListener() {
                    @Override
                    public void onVideoSizeChanged(MediaPlayer mp, int width, int height) {
                        if (width > 0 && height > 0) { videoW = width; videoH = height; fitTexture(); }
                    }
                });
                mpVideo.setOnPreparedListener(new MediaPlayer.OnPreparedListener() {
                    @Override
                    public void onPrepared(MediaPlayer mp) {
                        if (gen != playGen) return;
                        vidPrepared = true;
                        audPrepared = true;
                        maybeStartBoth(gen);
                    }
                });
                mpVideo.setOnCompletionListener(new MediaPlayer.OnCompletionListener() {
                    @Override
                    public void onCompletion(MediaPlayer mp) {
                        if (gen == playGen) playNext();
                    }
                });
                mpVideo.setOnErrorListener(new MediaPlayer.OnErrorListener() {
                    @Override
                    public boolean onError(MediaPlayer mp, int what, int extra) {
                        Log.e(TAG, "Muxed error " + what + "/" + extra);
                        if (gen == playGen) {
                            vidPrepared = false;
                            hudStatus.setText("VErr " + what);
                            flashToast("Live/stream error");
                        }
                        return true;
                    }
                });
                mpVideo.prepareAsync();
            }
        } catch (Exception e) {
            hudStatus.setText("Err");
            hudToast.setText(e.getMessage() != null ? e.getMessage() : "Playback error");
        }
    }

    private void maybeStartBoth(int gen) {
        if (gen != playGen || !vidPrepared || (!muxedMode && !audPrepared)) return;
        if (resumeSeekMs > 0) {
            try { mpVideo.seekTo(resumeSeekMs); } catch (Exception ignored) {}
            if (mpAudio != null) try { mpAudio.seekTo(resumeSeekMs); } catch (Exception ignored) {}
            resumeSeekMs = 0;
        }
        startedAtMs = System.currentTimeMillis();
        lastSyncSeekAt = startedAtMs;
        if (wantPlay) {
            if (mpAudio != null) try { mpAudio.start(); } catch (Exception ignored) {}
            try { mpVideo.start(); } catch (Exception ignored) {}
            acquireWake();
            hudStatus.setText(prefQuality + "p");
            hudToast.setText("");
            hideHudAt = System.currentTimeMillis() + 2600L;
            Log.i(TAG, "Playback started cleanly gen=" + gen + " " + videoW + "x" + videoH);
        } else {
            hudStatus.setText("Paused");
        }
    }

    private void togglePlayPause() {
        wantPlay = !wantPlay;
        if (wantPlay) {
            btnPlay.setText("Pause");
            hudToast.setText("");
            hudStatus.setText(prefQuality + "p");
            acquireWake();
            try {
                if (mpAudio != null && audPrepared) mpAudio.start();
                if (mpVideo != null && vidPrepared) mpVideo.start();
            } catch (Exception ignored) {}
            showHudTemp();
        } else {
            btnPlay.setText("Play");
            hudToast.setText("PAUSED");
            hudStatus.setText("Paused");
            releaseWake();
            try { if (mpVideo != null && vidPrepared && mpVideo.isPlaying()) mpVideo.pause(); } catch (Exception ignored) {}
            try { if (mpAudio != null && audPrepared && mpAudio.isPlaying()) mpAudio.pause(); } catch (Exception ignored) {}
            hudBar.setVisibility(View.VISIBLE);
        }
    }

    private void seekBy(int deltaMs) {
        if (mpVideo == null || !vidPrepared) return;
        try {
            int dur = mpVideo.getDuration();
            if (dur <= 0 || dur > 6 * 3600 * 1000) {
                flashToast("Live stream (no seek)");
                return;
            }
            int cur = mpVideo.getCurrentPosition();
            int target = Math.max(0, cur + deltaMs);
            if (dur > 1000) target = Math.min(dur - 500, target);
            lastSyncSeekAt = System.currentTimeMillis();
            mpVideo.seekTo(target);
            if (mpAudio != null && audPrepared) mpAudio.seekTo(target);
            flashToast(deltaMs > 0 ? "+10s" : "-10s");
        } catch (Exception ignored) {}
    }

    private void cycleQuality() {
        final YtInnertube.VideoItem v = currentItem();
        if (v == null || v.availQualities.isEmpty()) {
            try { if (mpVideo != null && vidPrepared) resumeSeekMs = mpVideo.getCurrentPosition(); } catch (Exception ignored) {}
            if (prefQuality == 240) prefQuality = 360;
            else if (prefQuality == 360) prefQuality = 480;
            else if (prefQuality == 480) prefQuality = 720;
            else if (prefQuality == 720) prefQuality = 144;
            else prefQuality = 240;
            Toast.makeText(this, "Quality: " + prefQuality + "p", Toast.LENGTH_SHORT).show();
            startCurrentVideo();
            return;
        }
        final Integer[] qs = v.availQualities.toArray(new Integer[0]);
        final CharSequence[] labels = new CharSequence[qs.length];
        int checked = 0;
        for (int i = 0; i < qs.length; i++) {
            int q = qs[i];
            String tag = (q >= 720) ? " (HD)" : (q <= 144 ? " (Saver)" : "");
            labels[i] = q + "p" + tag;
            if (q == prefQuality) checked = i;
        }
        AlertDialog.Builder b = new AlertDialog.Builder(this, AlertDialog.THEME_DEVICE_DEFAULT_DARK);
        b.setTitle("Select Video Quality");
        b.setSingleChoiceItems(labels, checked, new DialogInterface.OnClickListener() {
            @Override
            public void onClick(DialogInterface dialog, int which) {
                dialog.dismiss();
                int picked = qs[which];
                if (picked == prefQuality) return;
                try {
                    if (mpVideo != null && vidPrepared) resumeSeekMs = mpVideo.getCurrentPosition();
                } catch (Exception ignored) {}
                prefQuality = picked;
                Toast.makeText(PlayerActivity.this, "Switching to " + prefQuality + "p", Toast.LENGTH_SHORT).show();
                startCurrentVideo();
            }
        });
        b.setNegativeButton("Cancel", null);
        b.show();
    }

    private void applyFullscreenMode(int mode) {
        fsMode = mode;
        boolean full = (fsMode != 0);
        metaBox.setVisibility(full ? View.GONE : View.VISIBLE);
        relList.setVisibility(full ? View.GONE : View.VISIBLE);
        footTv.setVisibility(full ? View.GONE : View.VISIBLE);

        View decor = getWindow().getDecorView();
        if (full) {
            decor.setSystemUiVisibility(
                View.SYSTEM_UI_FLAG_LAYOUT_STABLE
                | View.SYSTEM_UI_FLAG_LAYOUT_HIDE_NAVIGATION
                | View.SYSTEM_UI_FLAG_LAYOUT_FULLSCREEN
                | View.SYSTEM_UI_FLAG_HIDE_NAVIGATION
                | View.SYSTEM_UI_FLAG_FULLSCREEN
                | View.SYSTEM_UI_FLAG_IMMERSIVE_STICKY
            );
            videoFrame.setLayoutParams(new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, 0, 1f));
            videoFrame.requestFocus();
        } else {
            decor.setSystemUiVisibility(View.SYSTEM_UI_FLAG_VISIBLE);
            videoFrame.setLayoutParams(new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, 132));
        }
        styleVideoBorder(!full && videoFrame.hasFocus());
        btnFull.setText(full ? "Exit" : "Full");
        ui.post(new Runnable() {
            @Override
            public void run() {
                fitTexture();
                updateHudRotation();
            }
        });

        if (fsMode == 1) flashToast("Full Land (-90) | 2:Flip");
        else if (fsMode == 3) flashToast("Full Land (+90) | 2:Flip");
        else if (fsMode == 2) flashToast("Full Vert | 2:Rotate");
        else flashToast("Compact View");
    }

    private void toggleFullscreen() {
        if (fsMode != 0) {
            applyFullscreenMode(0);
        } else {
            // Auto pick landscape for widescreen 16:9 videos, vertical for 9:16 portrait videos
            applyFullscreenMode(videoW >= videoH ? 1 : 2);
        }
    }

    private void rotateFullscreen() {
        if (fsMode == 0) {
            applyFullscreenMode(1);
        } else if (fsMode == 1) {
            applyFullscreenMode(3);
        } else if (fsMode == 3) {
            applyFullscreenMode(2);
        } else {
            applyFullscreenMode(1);
        }
    }

    private void updateHudRotation() {
        int bw = videoFrame.getWidth();
        int bh = videoFrame.getHeight();
        if (bw <= 0) bw = 240;
        if (bh <= 0) bh = (fsMode != 0) ? 320 : 136;
        if (fsMode == 1 || fsMode == 3) {
            FrameLayout.LayoutParams lp = new FrameLayout.LayoutParams(bh, bw);
            lp.gravity = Gravity.CENTER;
            hudBar.setLayoutParams(lp);
            hudBar.setRotation(fsMode == 1 ? -90f : 90f);
        } else {
            FrameLayout.LayoutParams lp = new FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT);
            lp.gravity = Gravity.CENTER;
            hudBar.setLayoutParams(lp);
            hudBar.setRotation(0f);
        }
    }

    private void fitTexture() {
        int vw = videoFrame.getWidth();
        int vh = videoFrame.getHeight();
        if (vw <= 0 || vh <= 0) {
            vw = textureView.getWidth();
            vh = textureView.getHeight();
        }
        if (vw <= 0 || vh <= 0) return;
        float deg = (fsMode == 1) ? -90f : (fsMode == 3 ? 90f : 0f);
        int availW = (fsMode == 1 || fsMode == 3) ? vh : vw;
        int availH = (fsMode == 1 || fsMode == 3) ? vw : vh;
        float scale = Math.min((float) availW / (float) Math.max(1, videoW), (float) availH / (float) Math.max(1, videoH));
        float drawW = videoW * scale;
        float drawH = videoH * scale;
        Matrix m = new Matrix();
        m.setScale(drawW / vw, drawH / vh, vw / 2f, vh / 2f);
        if (deg != 0f) {
            m.postRotate(deg, vw / 2f, vh / 2f);
        }
        textureView.setTransform(m);
        textureView.invalidate();
    }

    private void doToggleSave() {
        YtInnertube.VideoItem v = currentItem();
        if (v == null) return;
        boolean added = YtInnertube.toggleSaved(this, v);
        btnSave.setText(added ? "Saved" : "Save");
        Toast.makeText(this, added ? "Saved" : "Removed", Toast.LENGTH_SHORT).show();
    }

    private void playPrev() {
        if (YtInnertube.activeIndex > 0) {
            YtInnertube.activeIndex--;
            resumeSeekMs = 0;
            startCurrentVideo();
        } else {
            seekBy(-999999);
        }
    }

    private void playNext() {
        if (YtInnertube.activeIndex + 1 < YtInnertube.activeQueue.size()) {
            YtInnertube.activeIndex++;
            resumeSeekMs = 0;
            startCurrentVideo();
        } else if (!related.isEmpty()) {
            playRelatedAt(0);
        }
    }

    private void playRelatedAt(int pos) {
        if (pos < 0 || pos >= related.size()) return;
        YtInnertube.activeQueue.clear();
        YtInnertube.activeQueue.addAll(related);
        YtInnertube.activeIndex = pos;
        resumeSeekMs = 0;
        videoFrame.requestFocus();
        startCurrentVideo();
    }

    private void loadRelated(final boolean append) {
        final YtInnertube.VideoItem cur = currentItem();
        if (cur == null) return;
        final String vid = cur.id;
        final String tok = append ? relCont : null;
        if (append && (tok == null || tok.isEmpty())) return;
        relLoading = true;
        final int gen = playGen;
        new Thread(new Runnable() {
            @Override
            public void run() {
                final YtInnertube.PageResult pr = YtInnertube.fetchRelated(vid, tok);
                ui.post(new Runnable() {
                    @Override
                    public void run() {
                        relLoading = false;
                        if (gen != playGen) return;
                        if (!append) related.clear();
                        Set<String> seen = new HashSet<>();
                        for (YtInnertube.VideoItem x : related) seen.add(x.id);
                        for (YtInnertube.VideoItem x : pr.items) {
                            if (seen.add(x.id)) related.add(x);
                        }
                        relCont = pr.continuation;
                        relAdapter.notifyDataSetChanged();
                    }
                });
            }
        }).start();
    }

    private void updatePlaybackTick() {
        if (mpVideo == null || !vidPrepared) return;
        try {
            int pos = mpVideo.getCurrentPosition();
            int dur = mpVideo.getDuration();
            if (dur > 0) {
                progBar.setProgress((int) Math.min(1000L, Math.max(0L, (pos * 1000L) / dur)));
                hudTime.setText(fmtMs(pos) + " / " + fmtMs(dur));
            }
            long now = System.currentTimeMillis();
            if (!muxedMode && mpAudio != null && audPrepared && wantPlay && mpVideo.isPlaying() && (now - lastSyncSeekAt) > 3500L) {
                int ap = mpAudio.getCurrentPosition();
                int drift = pos - ap;
                if (Math.abs(drift) > 2500 && (now - lastSyncSeekAt) > 8000L) {
                    lastSyncSeekAt = now;
                    mpAudio.seekTo(pos);
                    Log.i(TAG, "Large drift sync seekTo=" + pos + " ap=" + ap);
                } else if (Build.VERSION.SDK_INT >= 23) {
                    try {
                        float targetSpd = 1.0f;
                        if (drift > 450) targetSpd = 1.04f;
                        else if (drift < -450) targetSpd = 0.96f;
                        PlaybackParams pp = mpAudio.getPlaybackParams();
                        if (pp != null && Math.abs(pp.getSpeed() - targetSpd) > 0.01f) {
                            pp.setSpeed(targetSpd);
                            mpAudio.setPlaybackParams(pp);
                        }
                    } catch (Exception ignored) {}
                }
            }
            if (wantPlay && now > hideHudAt && hudToast.getText().length() == 0) {
                hudBar.setVisibility(View.GONE);
            }
        } catch (Exception ignored) {}
    }

    private String fmtMs(int ms) {
        int s = Math.max(0, ms / 1000);
        int m = s / 60;
        int sec = s % 60;
        return String.format(Locale.US, "%d:%02d", m, sec);
    }

    private void acquireWake() {
        try { if (wakeLock != null && !wakeLock.isHeld()) wakeLock.acquire(); } catch (Exception ignored) {}
    }

    private void releaseWake() {
        try { if (wakeLock != null && wakeLock.isHeld()) wakeLock.release(); } catch (Exception ignored) {}
    }

    private void releasePlayersAsync() {
        final MediaPlayer oldV = mpVideo;
        final MediaPlayer oldA = mpAudio;
        mpVideo = null;
        mpAudio = null;
        releaseWake();
        if (oldV == null && oldA == null) return;
        new Thread(new Runnable() {
            @Override
            public void run() {
                if (oldV != null) { try { oldV.stop(); } catch (Exception ignored) {} try { oldV.release(); } catch (Exception ignored) {} }
                if (oldA != null) { try { oldA.stop(); } catch (Exception ignored) {} try { oldA.release(); } catch (Exception ignored) {} }
            }
        }).start();
    }

    @Override
    public void onSurfaceTextureAvailable(SurfaceTexture surface, int width, int height) {
        if (videoSurface != null) videoSurface.release();
        videoSurface = new Surface(surface);
        if (mpVideo != null) {
            try { mpVideo.setSurface(videoSurface); } catch (Exception ignored) {}
        }
        fitTexture();
        updateHudRotation();
    }

    @Override
    public void onSurfaceTextureSizeChanged(SurfaceTexture surface, int width, int height) {
        fitTexture();
        updateHudRotation();
    }

    @Override
    public boolean onSurfaceTextureDestroyed(SurfaceTexture surface) {
        if (mpVideo != null) {
            try { mpVideo.setSurface(null); } catch (Exception ignored) {}
        }
        if (videoSurface != null) {
            videoSurface.release();
            videoSurface = null;
        }
        return true;
    }

    @Override
    public void onSurfaceTextureUpdated(SurfaceTexture surface) {}

    @Override
    public void onSensorChanged(SensorEvent event) {
        if (event == null || event.sensor.getType() != Sensor.TYPE_ACCELEROMETER) return;
        long now = System.currentTimeMillis();
        if (now - lastSensorFlip < 1200L) return;
        float ax = event.values[0];
        float ay = event.values[1];
        if (Math.abs(ax) > 6.5f && Math.abs(ay) < 4.0f) {
            int wantMode = (ax > 0) ? 1 : 3;
            if (fsMode != wantMode) {
                lastSensorFlip = now;
                applyFullscreenMode(wantMode);
            }
        } else if (fsMode != 0 && ay > 7.5f && Math.abs(ax) < 3.5f) {
            lastSensorFlip = now;
            applyFullscreenMode(0);
        }
    }

    @Override
    public void onAccuracyChanged(Sensor sensor, int accuracy) {}

    @Override
    public boolean dispatchKeyEvent(KeyEvent ev) {
        if (ev.getAction() == KeyEvent.ACTION_DOWN) {
            int kc = ev.getKeyCode();
            // Always handle 1 = Volume Down, 3 = Volume Up during video playback
            if (kc == KeyEvent.KEYCODE_1) { adjustVol(-1); return true; }
            if (kc == KeyEvent.KEYCODE_3) { adjustVol(1); return true; }
            if (kc == KeyEvent.KEYCODE_POUND) { toggleFullscreen(); return true; }
            if (kc == KeyEvent.KEYCODE_0) { cycleQuality(); return true; }
            if (kc == KeyEvent.KEYCODE_7) { playPrev(); return true; }
            if (kc == KeyEvent.KEYCODE_9) { playNext(); return true; }
            if (kc == KeyEvent.KEYCODE_STAR) { doToggleSave(); return true; }

            if (fsMode != 0) {
                if (kc == KeyEvent.KEYCODE_BACK) {
                    applyFullscreenMode(0);
                    return true;
                }
                if (kc == KeyEvent.KEYCODE_2) {
                    rotateFullscreen();
                    return true;
                }
                if (kc == KeyEvent.KEYCODE_DPAD_CENTER || kc == KeyEvent.KEYCODE_ENTER) {
                    togglePlayPause();
                    return true;
                }
                if (fsMode == 2) {
                    // Vertical Fullscreen: Up/Down = Volume, Left/Right = Seek
                    if (kc == KeyEvent.KEYCODE_DPAD_UP) { adjustVol(1); return true; }
                    if (kc == KeyEvent.KEYCODE_DPAD_DOWN) { adjustVol(-1); return true; }
                    if (kc == KeyEvent.KEYCODE_DPAD_LEFT) { seekBy(-10000); return true; }
                    if (kc == KeyEvent.KEYCODE_DPAD_RIGHT) { seekBy(10000); return true; }
                } else if (fsMode == 1) {
                    // Landscape CCW (-90, keypad right): Up/Down = Seek -/+10s, Right/Left = Vol Up/Down
                    if (kc == KeyEvent.KEYCODE_DPAD_UP) { seekBy(-10000); return true; }
                    if (kc == KeyEvent.KEYCODE_DPAD_DOWN) { seekBy(10000); return true; }
                    if (kc == KeyEvent.KEYCODE_DPAD_RIGHT) { adjustVol(1); return true; }
                    if (kc == KeyEvent.KEYCODE_DPAD_LEFT) { adjustVol(-1); return true; }
                } else if (fsMode == 3) {
                    // Landscape CW (+90, keypad left): Down/Up = Seek -/+10s, Left/Right = Vol Up/Down
                    if (kc == KeyEvent.KEYCODE_DPAD_DOWN) { seekBy(-10000); return true; }
                    if (kc == KeyEvent.KEYCODE_DPAD_UP) { seekBy(10000); return true; }
                    if (kc == KeyEvent.KEYCODE_DPAD_LEFT) { adjustVol(1); return true; }
                    if (kc == KeyEvent.KEYCODE_DPAD_RIGHT) { adjustVol(-1); return true; }
                }
            }

            if (getCurrentFocus() == videoFrame) {
                if (kc == KeyEvent.KEYCODE_DPAD_CENTER || kc == KeyEvent.KEYCODE_ENTER) {
                    togglePlayPause();
                    return true;
                }
                if (kc == KeyEvent.KEYCODE_DPAD_LEFT) {
                    seekBy(-10000);
                    return true;
                }
                if (kc == KeyEvent.KEYCODE_DPAD_RIGHT) {
                    seekBy(10000);
                    return true;
                }
            }
            if (kc == KeyEvent.KEYCODE_MENU) { showHudTemp(); btnPlay.requestFocus(); return true; }
        }
        return super.dispatchKeyEvent(ev);
    }

    @Override
    protected void onResume() {
        super.onResume();
        if (sensorMgr != null && accelSensor != null) {
            sensorMgr.registerListener(this, accelSensor, SensorManager.SENSOR_DELAY_UI);
        }
    }

    @Override
    protected void onPause() {
        super.onPause();
        if (sensorMgr != null) sensorMgr.unregisterListener(this);
        if (wantPlay) togglePlayPause();
    }

    @Override
    protected void onDestroy() {
        super.onDestroy();
        playGen++;
        ui.removeCallbacks(tickTask);
        releasePlayersAsync();
    }

    class RelAdapter extends BaseAdapter {
        @Override public int getCount() { return related.size(); }
        @Override public Object getItem(int p) { return related.get(p); }
        @Override public long getItemId(int p) { return p; }
        @Override
        public View getView(int p, View cv, ViewGroup parent) {
            LinearLayout row;
            ImageView iv;
            TextView tv1, tv2;
            if (cv == null) {
                row = new LinearLayout(PlayerActivity.this);
                row.setOrientation(LinearLayout.HORIZONTAL);
                row.setPadding(4, 3, 4, 3);
                row.setGravity(Gravity.CENTER_VERTICAL);
                iv = new ImageView(PlayerActivity.this);
                iv.setScaleType(ImageView.ScaleType.CENTER_CROP);
                iv.setBackgroundColor(0xFF1F1F23);
                row.addView(iv, new LinearLayout.LayoutParams(54, 32));

                LinearLayout inf = new LinearLayout(PlayerActivity.this);
                inf.setOrientation(LinearLayout.VERTICAL);
                inf.setPadding(4, 0, 2, 0);
                tv1 = new TextView(PlayerActivity.this);
                tv1.setTextSize(9.5f);
                tv1.setTypeface(Typeface.DEFAULT_BOLD);
                tv1.setMaxLines(1);
                tv1.setEllipsize(TextUtils.TruncateAt.END);
                inf.addView(tv1);
                tv2 = new TextView(PlayerActivity.this);
                tv2.setTextColor(0xFFA1A1AA);
                tv2.setTextSize(8f);
                tv2.setMaxLines(1);
                tv2.setEllipsize(TextUtils.TruncateAt.END);
                inf.addView(tv2);
                row.addView(inf, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));
            } else {
                row = (LinearLayout) cv;
                iv = (ImageView) row.getChildAt(0);
                LinearLayout inf = (LinearLayout) row.getChildAt(1);
                tv1 = (TextView) inf.getChildAt(0);
                tv2 = (TextView) inf.getChildAt(1);
            }
            YtInnertube.VideoItem v = related.get(p);
            tv1.setText(v.title);
            tv2.setText(v.metaLine());
            YtInnertube.loadThumb(iv, v.thumbUrl);
            boolean sel = (p == selectedRel) && relList.hasFocus();
            GradientDrawable bg = new GradientDrawable();
            bg.setColor(sel ? 0xFF281214 : 0xFF0F0F0F);
            if (sel) bg.setStroke(2, 0xFFFF0000);
            row.setBackground(bg);
            tv1.setTextColor(sel ? Color.WHITE : 0xFFE4E4E7);
            return row;
        }
    }
}
"""


def build_youtube_apk(compile_fn: Callable) -> str:
    res = {"mipmap-xhdpi/ic_launcher.png": _gen_youtube_icon_png(96)}
    return compile_fn(
        "YouTube",
        os.path.join("com", "f50y", "youtube"),
        YOUTUBE_MANIFEST,
        {
            "YtInnertube.java": YT_INNERTUBE_JAVA,
            "YtProxy.java": YT_PROXY_JAVA,
            "MainActivity.java": YT_MAIN_JAVA,
            "PlayerActivity.java": YT_PLAYER_JAVA,
        },
        res_files=res,
    )


if __name__ == "__main__":
    import f50y_android_apps as apps_builder
    build_youtube_apk(apps_builder.compile_apk)
