"""
Builds F50Y Cloud Cast APK (com.f50y.cloud) powered by /system/xbin/f50y_cloudd.
Turns the F50Y into a self-hosted Wi-Fi Cloud Phone:
  - Open on F50Y, pick display mode (Phone 360x480 / Mega 480x640 / Tall 300x640 / Native), press Start.
  - Shows LAN URL (http://<F50Y-IP>:8080) to open in Chrome on Poco F5 / any phone.
  - Fullscreen browser remote control with native phone soft keyboard, zero clutter,
    dynamic resolution fit matching the viewer phone, and automatic 240x320 reset on Stop.
"""

import math
import os
import struct
import sys
import zlib
from typing import Callable

ROOT = os.path.dirname(os.path.abspath(__file__))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

CLOUD_MANIFEST = """<?xml version="1.0" encoding="utf-8"?>
<manifest xmlns:android="http://schemas.android.com/apk/res/android"
    package="com.f50y.cloud"
    android:versionCode="1"
    android:versionName="1.0">
    <uses-sdk android:minSdkVersion="21" android:targetSdkVersion="22" />
    <uses-permission android:name="android.permission.INTERNET" />
    <uses-permission android:name="android.permission.ACCESS_WIFI_STATE" />
    <uses-permission android:name="android.permission.ACCESS_NETWORK_STATE" />

    <application
        android:label="Cloud Cast"
        android:icon="@mipmap/ic_launcher"
        android:theme="@android:style/Theme.Material.NoActionBar">
        <activity
            android:name=".CloudActivity"
            android:label="Cloud Cast"
            android:exported="true">
            <intent-filter>
                <action android:name="android.intent.action.MAIN" />
                <category android:name="android.intent.category.LAUNCHER" />
            </intent-filter>
        </activity>
    </application>
</manifest>
"""


CLOUD_ACTIVITY_JAVA = r"""package com.f50y.cloud;

import android.app.Activity;
import android.graphics.Color;
import android.graphics.Typeface;
import android.graphics.drawable.GradientDrawable;
import android.net.wifi.WifiManager;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.view.Gravity;
import android.view.KeyEvent;
import android.view.View;
import android.view.ViewGroup;
import android.widget.Button;
import android.widget.LinearLayout;
import android.widget.TextView;
import android.widget.Toast;
import java.io.BufferedReader;
import java.io.InputStreamReader;
import java.io.OutputStream;
import java.net.Inet4Address;
import java.net.InetAddress;
import java.net.NetworkInterface;
import java.net.Socket;
import java.util.Enumeration;
import java.util.Locale;

public class CloudActivity extends Activity {
    private static final int CTRL_PORT = 18830;

    private static final String[] MODE_NAMES = {
        "6\" Phone Fit (360x480)",
        "Mega Phone (480x640)",
        "Tall 20:9 (300x640)",
        "Native F50Y (240x320)"
    };
    private static final int[] MODE_W = { 360, 480, 300, 240 };
    private static final int[] MODE_H = { 480, 640, 640, 320 };

    private final Handler ui = new Handler(Looper.getMainLooper());
    private int selMode = 0;
    private boolean isRunning = false;
    private int curW = 240, curH = 320, clients = 0;

    private TextView statusPill, urlTv, metaTv, modeTv;
    private Button btnToggle, btnMode, btnReset;

    private final Runnable pollTask = new Runnable() {
        @Override public void run() {
            refreshStatus();
            ui.postDelayed(this, 2500);
        }
    };

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);

        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setBackgroundColor(0xFF0A0E17);
        root.setPadding(8, 6, 8, 6);

        // Top Bar
        LinearLayout top = new LinearLayout(this);
        top.setOrientation(LinearLayout.HORIZONTAL);
        top.setGravity(Gravity.CENTER_VERTICAL);
        TextView title = new TextView(this);
        title.setText("Cloud Cast");
        title.setTextColor(Color.WHITE);
        title.setTextSize(13f);
        title.setTypeface(Typeface.DEFAULT_BOLD);
        top.addView(title, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));

        statusPill = new TextView(this);
        statusPill.setText("STOPPED");
        statusPill.setTextSize(9f);
        statusPill.setTypeface(Typeface.DEFAULT_BOLD);
        statusPill.setPadding(7, 2, 7, 2);
        top.addView(statusPill);
        root.addView(top);

        // URL Card
        LinearLayout card = new LinearLayout(this);
        card.setOrientation(LinearLayout.VERTICAL);
        card.setPadding(8, 8, 8, 8);
        GradientDrawable cbg = new GradientDrawable();
        cbg.setColor(0xFF131B2B);
        cbg.setCornerRadius(6f);
        cbg.setStroke(1, 0xFF26334D);
        card.setBackground(cbg);

        TextView uLbl = new TextView(this);
        uLbl.setText("Open this URL on Poco F5 / Browser:");
        uLbl.setTextColor(0xFF94A3B8);
        uLbl.setTextSize(9f);
        card.addView(uLbl);

        urlTv = new TextView(this);
        urlTv.setTextColor(0xFF38BDF8);
        urlTv.setTextSize(12.5f);
        urlTv.setTypeface(Typeface.MONOSPACE, Typeface.BOLD);
        urlTv.setPadding(0, 3, 0, 3);
        card.addView(urlTv);

        metaTv = new TextView(this);
        metaTv.setTextColor(0xFFCBD5E1);
        metaTv.setTextSize(9.5f);
        metaTv.setText("Self-hosted cloud phone over Wi-Fi.\nNo PC/USB needed. Resets display on Stop.");
        card.addView(metaTv);

        LinearLayout.LayoutParams clp = new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        clp.setMargins(0, 6, 0, 6);
        root.addView(card, clp);

        // Screen Size Mode
        modeTv = new TextView(this);
        modeTv.setTextColor(0xFF2DD4BF);
        modeTv.setTextSize(10f);
        modeTv.setTypeface(Typeface.DEFAULT_BOLD);
        modeTv.setPadding(2, 2, 2, 4);
        root.addView(modeTv);

        btnToggle = makeBtn("Start Cloud Phone", 0xFF0D9488, new View.OnClickListener() {
            @Override public void onClick(View v) { toggleCloud(); }
        });
        root.addView(btnToggle, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, 30));

        LinearLayout row2 = new LinearLayout(this);
        row2.setOrientation(LinearLayout.HORIZONTAL);
        btnMode = makeBtn("Cycle Size (\u25C0 \u25B6)", 0xFF2563EB, new View.OnClickListener() {
            @Override public void onClick(View v) { cycleMode(1); }
        });
        btnReset = makeBtn("Reset 240x320", 0xFF334155, new View.OnClickListener() {
            @Override public void onClick(View v) {
                sendCtrl("STOP", true);
                selMode = 3;
                updateUi();
            }
        });
        row2.addView(btnMode, new LinearLayout.LayoutParams(0, 28, 1f));
        LinearLayout.LayoutParams rp = new LinearLayout.LayoutParams(0, 28, 1f); rp.setMargins(4, 0, 0, 0);
        row2.addView(btnReset, rp);
        LinearLayout.LayoutParams r2lp = new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        r2lp.setMargins(0, 5, 0, 0);
        root.addView(row2, r2lp);

        root.addView(new View(this), new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, 0, 1f));

        TextView foot = new TextView(this);
        foot.setTextColor(0xFF94A3B8);
        foot.setTextSize(8.5f);
        foot.setGravity(Gravity.CENTER);
        foot.setText("OK:Start/Stop  \u25C0\u25B6:Display Size  0:Reset");
        root.addView(foot);

        setContentView(root);
        updateUi();
        refreshStatus();
        ui.postDelayed(pollTask, 2500);
        btnToggle.requestFocus();
    }

    private Button makeBtn(String txt, final int bgCol, View.OnClickListener oc) {
        final Button b = new Button(this);
        b.setText(txt);
        b.setAllCaps(false);
        b.setTextColor(Color.WHITE);
        b.setTextSize(10f);
        b.setTypeface(Typeface.DEFAULT_BOLD);
        b.setPadding(4, 0, 4, 0);
        b.setMinimumHeight(0);
        b.setMinHeight(0);
        b.setFocusable(true);
        b.setOnClickListener(oc);
        final Runnable paint = new Runnable() {
            @Override public void run() {
                GradientDrawable gd = new GradientDrawable();
                gd.setCornerRadius(5f);
                gd.setColor(bgCol);
                if (b.hasFocus()) gd.setStroke(2, Color.WHITE);
                b.setBackground(gd);
            }
        };
        paint.run();
        b.setOnFocusChangeListener(new View.OnFocusChangeListener() {
            @Override public void onFocusChange(View v, boolean f) { paint.run(); }
        });
        return b;
    }

    private String getDeviceIp() {
        try {
            WifiManager wm = (WifiManager) getApplicationContext().getSystemService(WIFI_SERVICE);
            if (wm != null) {
                int ip = wm.getConnectionInfo().getIpAddress();
                if (ip != 0) {
                    return String.format(Locale.US, "%d.%d.%d.%d",
                        ip & 0xFF, (ip >> 8) & 0xFF, (ip >> 16) & 0xFF, (ip >> 24) & 0xFF);
                }
            }
        } catch (Exception ignored) {}
        try {
            Enumeration<NetworkInterface> nis = NetworkInterface.getNetworkInterfaces();
            while (nis != null && nis.hasMoreElements()) {
                NetworkInterface ni = nis.nextElement();
                Enumeration<InetAddress> addrs = ni.getInetAddresses();
                while (addrs.hasMoreElements()) {
                    InetAddress a = addrs.nextElement();
                    if (!a.isLoopbackAddress() && a instanceof Inet4Address) {
                        return a.getHostAddress();
                    }
                }
            }
        } catch (Exception ignored) {}
        return "192.168.43.1";
    }

    private void updateUi() {
        String ip = getDeviceIp();
        urlTv.setText("http://" + ip + ":8080");
        modeTv.setText("Client Size: " + MODE_NAMES[selMode]);

        GradientDrawable pg = new GradientDrawable();
        pg.setCornerRadius(4f);
        pg.setColor(isRunning ? 0xFF16A34A : 0xFF334155);
        statusPill.setBackground(pg);
        statusPill.setTextColor(Color.WHITE);
        statusPill.setText(isRunning ? ("LIVE :" + clients) : "STOPPED");

        btnToggle.setText(isRunning ? "Stop Cloud & Reset Display" : "Start Cloud Phone");
        GradientDrawable tb = new GradientDrawable();
        tb.setCornerRadius(5f);
        tb.setColor(isRunning ? 0xFFDC2626 : 0xFF0D9488);
        if (btnToggle.hasFocus()) tb.setStroke(2, Color.WHITE);
        btnToggle.setBackground(tb);

        if (isRunning) {
            metaTv.setText("Active at " + curW + "x" + curH + " (" + clients + " connected).\nBrowser uses full screen + native keyboard.");
        } else {
            metaTv.setText("Self-hosted cloud phone over Wi-Fi.\nNo PC/USB needed. Resets display on Stop.");
        }
    }

    private void cycleMode(int delta) {
        selMode = (selMode + delta + MODE_NAMES.length) % MODE_NAMES.length;
        updateUi();
        if (isRunning) {
            sendCtrl("RESIZE " + MODE_W[selMode] + " " + MODE_H[selMode], true);
        }
    }

    private void toggleCloud() {
        if (isRunning) {
            sendCtrl("STOP", true);
        } else {
            sendCtrl("START " + MODE_W[selMode] + " " + MODE_H[selMode], true);
        }
    }

    private void refreshStatus() {
        sendCtrl("STATUS", false);
    }

    private void sendCtrl(final String cmd, final boolean showToast) {
        new Thread(new Runnable() {
            @Override public void run() {
                Socket s = null;
                try {
                    try {
                        s = new Socket("127.0.0.1", CTRL_PORT);
                    } catch (Exception first) {
                        Runtime.getRuntime().exec(new String[]{"su", "-c", "/system/xbin/f50y_cloudd --daemon"});
                        Thread.sleep(450);
                        s = new Socket("127.0.0.1", CTRL_PORT);
                    }
                    OutputStream os = s.getOutputStream();
                    os.write((cmd + "\n").getBytes("UTF-8"));
                    os.flush();
                    BufferedReader br = new BufferedReader(new InputStreamReader(s.getInputStream(), "UTF-8"));
                    final String rsp = br.readLine();
                    ui.post(new Runnable() {
                        @Override public void run() {
                            if (rsp != null) parseRsp(rsp, showToast);
                        }
                    });
                } catch (final Exception e) {
                    if (showToast) {
                        ui.post(new Runnable() {
                            @Override public void run() {
                                Toast.makeText(CloudActivity.this, "Cloud daemon err: " + e.getMessage(), Toast.LENGTH_SHORT).show();
                            }
                        });
                    }
                } finally {
                    if (s != null) { try { s.close(); } catch (Exception ignored) {} }
                }
            }
        }).start();
    }

    private void parseRsp(String rsp, boolean showToast) {
        if (rsp.startsWith("STATUS|")) {
            String[] parts = rsp.split("\\|");
            for (String p : parts) {
                if (p.startsWith("active=")) isRunning = "1".equals(p.substring(7));
                else if (p.startsWith("w=")) try { curW = Integer.parseInt(p.substring(2)); } catch (Exception ignored) {}
                else if (p.startsWith("h=")) try { curH = Integer.parseInt(p.substring(2)); } catch (Exception ignored) {}
                else if (p.startsWith("clients=")) try { clients = Integer.parseInt(p.substring(8)); } catch (Exception ignored) {}
            }
            updateUi();
        } else if (rsp.startsWith("OK|STARTED")) {
            isRunning = true;
            curW = MODE_W[selMode]; curH = MODE_H[selMode];
            updateUi();
            if (showToast) Toast.makeText(this, "Open http://" + getDeviceIp() + ":8080", Toast.LENGTH_LONG).show();
        } else if (rsp.startsWith("OK|RESIZED")) {
            curW = MODE_W[selMode]; curH = MODE_H[selMode];
            updateUi();
        } else if (rsp.startsWith("OK|STOPPED")) {
            isRunning = false; curW = 240; curH = 320; clients = 0;
            updateUi();
            if (showToast) Toast.makeText(this, "Stopped & reset to 240x320", Toast.LENGTH_SHORT).show();
        } else if (showToast) {
            Toast.makeText(this, rsp, Toast.LENGTH_SHORT).show();
        }
    }

    @Override
    public boolean dispatchKeyEvent(KeyEvent ev) {
        if (ev.getAction() == KeyEvent.ACTION_DOWN) {
            int kc = ev.getKeyCode();
            if (kc == KeyEvent.KEYCODE_DPAD_LEFT) { cycleMode(-1); return true; }
            if (kc == KeyEvent.KEYCODE_DPAD_RIGHT) { cycleMode(1); return true; }
            if (kc == KeyEvent.KEYCODE_0) {
                sendCtrl("STOP", true);
                return true;
            }
        }
        return super.dispatchKeyEvent(ev);
    }

    @Override
    protected void onDestroy() {
        super.onDestroy();
        ui.removeCallbacks(pollTask);
    }
}
"""


def _gen_cloud_icon_png(size: int = 96) -> bytes:
    w = h = size
    rows = []
    cx = cy = (w - 1) / 2.0
    for y in range(h):
        row = bytearray([0])
        for x in range(w):
            dx, dy = abs(x - cx), abs(y - cy)
            lim = w * 0.30
            inside = True
            if dx > lim and dy > lim:
                if math.hypot(dx - lim, dy - lim) > w * 0.14:
                    inside = False
            if not inside:
                row.extend((0, 0, 0, 0))
                continue
            # Cloud silhouette inside cobalt badge
            nx = (x - cx) / w
            ny = (y - cy) / w
            in_cloud = (
                (math.hypot(nx + 0.13, ny - 0.05) < 0.14)
                or (math.hypot(nx - 0.01, ny + 0.05) < 0.18)
                or (math.hypot(nx - 0.15, ny - 0.05) < 0.13)
                or (-0.15 <= nx <= 0.15 and 0.0 <= ny <= 0.19)
            )
            if in_cloud:
                row.extend((255, 255, 255, 255))
            else:
                row.extend((37, 99, 235, 255))
        rows.append(bytes(row))
    raw = b"".join(rows)

    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(raw, 9))
        + chunk(b"IEND", b"")
    )


def build_cloud_apk(compile_fn: Callable) -> str:
    res = {"mipmap-xhdpi/ic_launcher.png": _gen_cloud_icon_png(96)}
    return compile_fn(
        "F50YCloud",
        os.path.join("com", "f50y", "cloud"),
        CLOUD_MANIFEST,
        {"CloudActivity.java": CLOUD_ACTIVITY_JAVA},
        res_files=res,
    )


if __name__ == "__main__":
    import f50y_android_apps as apps_builder
    build_cloud_apk(apps_builder.compile_apk)
