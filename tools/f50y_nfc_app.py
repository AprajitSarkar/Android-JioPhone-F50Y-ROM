# -*- coding: utf-8 -*-
"""
Builds F50Y Flipper NFC APK (com.f50y.nfc) powered by /system/xbin/f50y_nfcd (NXP NQ330 HAL)
plus NfcBtService (Bluetooth SPP RFCOMM server UUID 00001101-0000-1000-8000-00805F9B34FB + LAN :18825 fallback).

Features:
  - Flipper Zero Cyber-Orange UI tuned for 240x320 keypad + D-pad
  - Minimal clean "Scanning..." view during RX scan (no extra text until a tag is found)
  - Full NTAG213/215/216 dumps, ISO-DEP NDEF + EMV PPSE detection, MIFARE ID, Detect Reader, Clone UID, Raw APDU
  - Dual storage in Flipper .nfc + .json under /sdcard/F50Y_NFC/
  - Bidirectional Bluetooth sync & remote control with Android Companion app (e.g. Poco F5)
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

NFC_MANIFEST = """<?xml version="1.0" encoding="utf-8"?>
<manifest xmlns:android="http://schemas.android.com/apk/res/android"
    package="com.f50y.nfc"
    android:versionCode="2"
    android:versionName="2.0">
    <uses-sdk android:minSdkVersion="21" android:targetSdkVersion="22" />
    <uses-permission android:name="android.permission.INTERNET" />
    <uses-permission android:name="android.permission.BLUETOOTH" />
    <uses-permission android:name="android.permission.BLUETOOTH_ADMIN" />
    <uses-permission android:name="android.permission.RECEIVE_BOOT_COMPLETED" />
    <uses-permission android:name="android.permission.WRITE_EXTERNAL_STORAGE" />
    <uses-permission android:name="android.permission.READ_EXTERNAL_STORAGE" />

    <application
        android:label="F50Y Flipper"
        android:icon="@mipmap/ic_launcher"
        android:theme="@android:style/Theme.Material.NoActionBar">
        <activity
            android:name=".NfcActivity"
            android:label="F50Y Flipper"
            android:exported="true"
            android:launchMode="singleTop"
            android:windowSoftInputMode="adjustPan">
            <intent-filter>
                <action android:name="android.intent.action.MAIN" />
                <category android:name="android.intent.category.LAUNCHER" />
            </intent-filter>
        </activity>
        <service
            android:name=".NfcBtService"
            android:exported="true" />
        <receiver
            android:name=".BootReceiver"
            android:exported="true">
            <intent-filter>
                <action android:name="android.intent.action.BOOT_COMPLETED" />
            </intent-filter>
        </receiver>
    </application>
</manifest>
"""

BOOT_RECEIVER_JAVA = r"""package com.f50y.nfc;

import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;

public class BootReceiver extends BroadcastReceiver {
    @Override
    public void onReceive(Context context, Intent intent) {
        try {
            context.startService(new Intent(context, NfcBtService.class));
        } catch (Exception ignored) {}
    }
}
"""

NFC_BT_SERVICE_JAVA = r"""package com.f50y.nfc;

import android.app.Notification;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.bluetooth.BluetoothAdapter;
import android.bluetooth.BluetoothDevice;
import android.bluetooth.BluetoothServerSocket;
import android.bluetooth.BluetoothSocket;
import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.content.IntentFilter;
import android.content.SharedPreferences;
import android.os.BatteryManager;
import android.os.Environment;
import android.os.Handler;
import android.os.IBinder;
import android.os.Looper;
import org.json.JSONArray;
import org.json.JSONObject;
import java.io.BufferedReader;
import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.InputStreamReader;
import java.io.OutputStream;
import java.net.ServerSocket;
import java.net.Socket;
import java.text.SimpleDateFormat;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Comparator;
import java.util.Date;
import java.util.List;
import java.util.Locale;
import java.util.UUID;

public class NfcBtService extends Service {
    public static final String ACTION_EVENT = "com.f50y.nfc.EVENT";
    public static final String ACTION_BT_STATE = "com.f50y.nfc.BT_STATE";
    public static final String ACTION_FILES_CHANGED = "com.f50y.nfc.FILES_CHANGED";
    public static final String ACTION_NFC_STATE = "com.f50y.nfc.NFC_STATE";
    public static final String ACTION_TOGGLE = "com.f50y.nfc.TOGGLE";
    public static final String ACTION_SET = "com.f50y.nfc.SET";
    private static final int NFCD_PORT = 18820;
    private static final int LAN_PORT = 18825;
    private static final int NOTIF_ID = 101;
    private static final UUID SPP_UUID = UUID.fromString("00001101-0000-1000-8000-00805F9B34FB");

    private static volatile NfcBtService instance;
    private static volatile String lastBtPeer = "";
    private static volatile boolean btListening = false;
    private static volatile boolean nfcdConnected = false;
    private static volatile boolean nfcEnabled = true;
    private static volatile String activeRfState = "IDLE";
    private static volatile int lastBatPct = -1;
    private static volatile int lastBatChg = 0;

    private final BroadcastReceiver sysRx = new BroadcastReceiver() {
        @Override
        public void onReceive(Context context, Intent intent) {
            if (intent == null) return;
            String act = intent.getAction();
            if (Intent.ACTION_BATTERY_CHANGED.equals(act)) {
                int lv = intent.getIntExtra(BatteryManager.EXTRA_LEVEL, -1);
                int sc = intent.getIntExtra(BatteryManager.EXTRA_SCALE, 100);
                int st = intent.getIntExtra(BatteryManager.EXTRA_STATUS, 0);
                int pct = (lv >= 0 && sc > 0) ? (lv * 100) / sc : readSysBattery();
                int chg = (st == BatteryManager.BATTERY_STATUS_CHARGING || st == BatteryManager.BATTERY_STATUS_FULL) ? 1 : 0;
                if (pct != lastBatPct || chg != lastBatChg) {
                    lastBatPct = pct;
                    lastBatChg = chg;
                    sendBatteryTelemetry();
                }
            } else if (BluetoothAdapter.ACTION_STATE_CHANGED.equals(act)) {
                int state = intent.getIntExtra(BluetoothAdapter.EXTRA_STATE, -1);
                if (state == BluetoothAdapter.STATE_ON && nfcEnabled) {
                    restartBtServer();
                } else if (state == BluetoothAdapter.STATE_OFF && nfcEnabled) {
                    try {
                        BluetoothAdapter ba = BluetoothAdapter.getDefaultAdapter();
                        if (ba != null) ba.enable();
                    } catch (Exception ignored) {}
                }
            }
        }
    };

    private final Handler mainHandler = new Handler(Looper.getMainLooper());
    private volatile boolean running = true;

    private final Object nfcdLock = new Object();
    private volatile Socket nfcdSock;
    private volatile OutputStream nfcdOut;

    private final Object peerLock = new Object();
    private BluetoothServerSocket btServerSock;
    private volatile OutputStream btClientOut;
    private ServerSocket lanServerSock;
    private volatile OutputStream lanClientOut;

    public static NfcBtService getInstance() {
        return instance;
    }

    public static boolean isBtConnected() {
        return lastBtPeer != null && lastBtPeer.length() > 0;
    }

    public static String getConnectedPeerName() {
        return lastBtPeer;
    }

    public static boolean isBtListening() {
        return btListening;
    }

    public static boolean isNfcdConnected() {
        return nfcdConnected;
    }

    public static boolean isNfcEnabled() {
        return nfcEnabled;
    }

    public static String getActiveRfState() {
        return activeRfState;
    }

    @Override
    public IBinder onBind(Intent intent) {
        return null;
    }

    @Override
    public void onCreate() {
        super.onCreate();
        instance = this;
        running = true;
        SharedPreferences sp = getSharedPreferences("f50y_nfc_prefs", MODE_PRIVATE);
        nfcEnabled = sp.getBoolean("nfc_enabled", true);
        if (nfcEnabled) {
            try {
                BluetoothAdapter ba = BluetoothAdapter.getDefaultAdapter();
                if (ba != null && !ba.isEnabled()) ba.enable();
            } catch (Exception ignored) {}
        }
        IntentFilter sf = new IntentFilter();
        sf.addAction(Intent.ACTION_BATTERY_CHANGED);
        sf.addAction(BluetoothAdapter.ACTION_STATE_CHANGED);
        registerReceiver(sysRx, sf);
        startNfcdLoop();
        startBtAcceptLoop();
        startLanAcceptLoop();
        updateStatusBarNfcIcon();
    }

    @Override
    public int onStartCommand(Intent intent, int flags, int startId) {
        instance = this;
        if (intent != null) {
            String act = intent.getAction();
            if ("RESTART_BT".equals(act)) {
                setNfcEnabled(true);
                restartBtServer();
            } else if (ACTION_TOGGLE.equals(act)) {
                setNfcEnabled(!nfcEnabled);
            } else if (ACTION_SET.equals(act)) {
                setNfcEnabled(intent.getBooleanExtra("enabled", true));
            }
        }
        updateStatusBarNfcIcon();
        return START_STICKY;
    }

    public synchronized void setNfcEnabled(boolean enable) {
        nfcEnabled = enable;
        getSharedPreferences("f50y_nfc_prefs", MODE_PRIVATE).edit().putBoolean("nfc_enabled", enable).apply();
        if (enable) {
            try {
                BluetoothAdapter ba = BluetoothAdapter.getDefaultAdapter();
                if (ba != null && !ba.isEnabled()) ba.enable();
            } catch (Exception ignored) {}
            restartBtServer();
        } else {
            activeRfState = "IDLE";
            sendRawNfcd("STOP");
            closeBtPeersOnly();
        }
        updateStatusBarNfcIcon();
    }

    private void updateStatusBarNfcIcon() {
        try {
            File sf = new File(getStorageDir(this), ".nfc_state");
            String stVal = (nfcEnabled ? "1" : "0") + "|" + activeRfState + "|" + lastBtPeer;
            try (FileOutputStream fos = new FileOutputStream(sf)) {
                fos.write(stVal.getBytes("UTF-8"));
            } catch (Exception ignored) {}
        } catch (Exception ignored) {}

        try {
            NotificationManager nm = (NotificationManager) getSystemService(NOTIFICATION_SERVICE);
            if (nfcEnabled) {
                Intent openI = new Intent(this, NfcActivity.class);
                openI.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK | Intent.FLAG_ACTIVITY_SINGLE_TOP);
                PendingIntent pi = PendingIntent.getActivity(this, 0, openI, PendingIntent.FLAG_UPDATE_CURRENT);
                String title;
                if ("SCAN".equals(activeRfState)) title = "NFC Scanning...";
                else if ("TX".equals(activeRfState)) title = "NFC Emulating Card";
                else if ("SNIFF".equals(activeRfState)) title = "NFC Detecting Reader";
                else if ("WRITE".equals(activeRfState) || "CLONE".equals(activeRfState) || "APDU".equals(activeRfState)) {
                    title = "NFC " + activeRfState + " Active";
                } else if (lastBtPeer.length() > 0) {
                    title = "NFC BT: " + lastBtPeer;
                } else {
                    title = "NFC On (Ready)";
                }
                String sub = (lastBtPeer.length() > 0)
                    ? "Bluetooth Bridge active - Control from Phone"
                    : "Tap to open F50Y Flipper or connect Bluetooth";
                Notification n = new Notification.Builder(this)
                    .setSmallIcon(R.drawable.ic_stat_nfc)
                    .setContentTitle(title)
                    .setContentText(sub)
                    .setOngoing(true)
                    .setPriority(Notification.PRIORITY_LOW)
                    .setContentIntent(pi)
                    .build();
                startForeground(NOTIF_ID, n);
            } else {
                stopForeground(true);
                if (nm != null) nm.cancel(NOTIF_ID);
            }
        } catch (Exception ignored) {}

        try {
            Intent bc = new Intent(ACTION_NFC_STATE);
            bc.putExtra("enabled", nfcEnabled);
            bc.putExtra("mode", activeRfState);
            bc.putExtra("peer", lastBtPeer);
            sendBroadcast(bc);
        } catch (Exception ignored) {}
    }

    private void closeBtPeersOnly() {
        btListening = false;
        lastBtPeer = "";
        synchronized (peerLock) {
            try { if (btServerSock != null) btServerSock.close(); } catch (Exception ignored) {}
            try { if (btClientOut != null) btClientOut.close(); } catch (Exception ignored) {}
            btServerSock = null;
            btClientOut = null;
        }
        broadcastBtState();
    }

    private void sendRawNfcd(final String cmd) {
        new Thread(new Runnable() {
            @Override public void run() {
                try {
                    OutputStream out;
                    synchronized (nfcdLock) { out = nfcdOut; }
                    if (out != null) {
                        out.write((cmd + "\n").getBytes("UTF-8"));
                        out.flush();
                    }
                } catch (Exception ignored) {}
            }
        }).start();
    }

    @Override
    public void onDestroy() {
        running = false;
        try { unregisterReceiver(sysRx); } catch (Exception ignored) {}
        closePeers();
        synchronized (nfcdLock) {
            try { if (nfcdSock != null) nfcdSock.close(); } catch (Exception ignored) {}
            nfcdSock = null;
            nfcdOut = null;
        }
        if (instance == this) instance = null;
        super.onDestroy();
    }

    public static File getStorageDir(Context ctx) {
        File ext = new File(Environment.getExternalStorageDirectory(), "F50Y_NFC");
        if ((ext.exists() || ext.mkdirs()) && ext.canWrite()) return ext;
        File priv = new File(ctx.getFilesDir(), "F50Y_NFC");
        if (!priv.exists()) priv.mkdirs();
        return priv;
    }

    public static String formatFlipperNfc(JSONObject o) {
        StringBuilder sb = new StringBuilder();
        sb.append("Filetype: Flipper NFC device\n");
        sb.append("Version: 4\n");
        sb.append("# Generated by F50Y Flipper NQ330\n");
        sb.append("Device type: ").append(o.optString("tech", "ISO14443-3A")).append("\n");
        sb.append("UID: ").append(spacedHex(o.optString("uid", ""))).append("\n");
        sb.append("ATQA: ").append(spacedHex(o.optString("atqa", "0400"))).append("\n");
        sb.append("SAK: ").append(o.optString("sak", "20")).append("\n");
        String ndefText = o.optString("ndef_text", "");
        if (ndefText.length() > 0) sb.append("Data format version: 2\nNDEF Text: ").append(ndefText).append("\n");
        String ndefHex = o.optString("ndef_hex", "");
        if (ndefHex.length() > 0) sb.append("NDEF Hex: ").append(spacedHex(ndefHex)).append("\n");
        String pages = o.optString("pages_hex", "");
        if (pages.length() > 0) {
            String[] pArr = pages.split(",");
            sb.append("Pages total: ").append(pArr.length).append("\n");
            for (int i = 0; i < pArr.length; i++) {
                sb.append("Page ").append(i).append(": ").append(spacedHex(pArr[i])).append("\n");
            }
        }
        return sb.toString();
    }

    private static String spacedHex(String h) {
        String clean = h == null ? "" : h.replaceAll("[^0-9A-Fa-f]", "").toUpperCase(Locale.US);
        StringBuilder out = new StringBuilder();
        for (int i = 0; i + 1 < clean.length(); i += 2) {
            if (out.length() > 0) out.append(' ');
            out.append(clean.substring(i, i + 2));
        }
        return out.length() > 0 ? out.toString() : clean;
    }

    public File saveTagJson(JSONObject o) {
        try {
            String rawName = o.optString("name", "").trim();
            if (rawName.length() == 0) {
                rawName = "NFC_" + (o.optString("uid", "").length() > 0 ? o.optString("uid", "") : String.valueOf(System.currentTimeMillis()));
            }
            String safe = rawName.replaceAll("[^a-zA-Z0-9._-]", "_");
            if (safe.length() == 0) safe = "tag_" + System.currentTimeMillis();
            if (safe.endsWith(".json")) safe = safe.substring(0, safe.length() - 5);
            String jsonName = safe + ".json";
            String nfcName = safe + ".nfc";
            o.put("name", rawName);
            o.put("filename", jsonName);
            if (!o.has("saved_at") || o.optString("saved_at", "").length() == 0) {
                o.put("saved_at", new SimpleDateFormat("yyyy-MM-dd HH:mm", Locale.US).format(new Date()));
            }
            File dir = getStorageDir(this);
            File jf = new File(dir, jsonName);
            File nf = new File(dir, nfcName);
            try (FileOutputStream fos = new FileOutputStream(jf)) {
                fos.write(o.toString(2).getBytes("UTF-8"));
            }
            try (FileOutputStream fos = new FileOutputStream(nf)) {
                fos.write(formatFlipperNfc(o).getBytes("UTF-8"));
            }
            Intent fc = new Intent(ACTION_FILES_CHANGED);
            sendBroadcast(fc);
            return jf;
        } catch (Exception ignored) {
            return null;
        }
    }

    public JSONArray listSavedJson() {
        JSONArray arr = new JSONArray();
        File[] fs = getStorageDir(this).listFiles();
        if (fs == null) return arr;
        Arrays.sort(fs, new Comparator<File>() {
            @Override public int compare(File a, File b) { return Long.compare(b.lastModified(), a.lastModified()); }
        });
        for (File f : fs) {
            if (!f.getName().endsWith(".json")) continue;
            try (FileInputStream fis = new FileInputStream(f)) {
                byte[] buf = new byte[(int) Math.min(65536, f.length())];
                int r = fis.read(buf);
                if (r > 0) {
                    JSONObject o = new JSONObject(new String(buf, 0, r, "UTF-8"));
                    o.put("filename", f.getName());
                    arr.put(o);
                }
            } catch (Exception ignored) {}
        }
        return arr;
    }

    public boolean deleteSavedFile(String filename) {
        if (filename == null || filename.length() == 0) return false;
        File dir = getStorageDir(this);
        File jf = new File(dir, filename);
        String base = filename.endsWith(".json") ? filename.substring(0, filename.length() - 5) : filename;
        File nf = new File(dir, base + ".nfc");
        boolean ok = jf.delete();
        nf.delete();
        sendBroadcast(new Intent(ACTION_FILES_CHANGED));
        return ok;
    }

    public void pushToPhone(JSONObject tagObj) {
        sendToRemotePeers("PUSH_FILE|" + tagObj.toString());
    }

    private int readSysBattery() {
        try {
            BatteryManager bm = (BatteryManager) getSystemService(BATTERY_SERVICE);
            if (bm != null) {
                int p = bm.getIntProperty(BatteryManager.BATTERY_PROPERTY_CAPACITY);
                if (p >= 0 && p <= 100) return p;
            }
        } catch (Exception ignored) {}
        return lastBatPct;
    }

    private void sendBatteryTelemetry() {
        int pct = readSysBattery();
        if (pct < 0) pct = lastBatPct;
        if (pct >= 0) {
            sendToRemotePeers("BAT|" + pct + "|" + lastBatChg);
        }
    }

    public void sendCommand(final String cmd) {
        if (cmd == null) return;
        String t = cmd.trim();
        if ("PING".equals(t)) {
            BluetoothAdapter ba = BluetoothAdapter.getDefaultAdapter();
            String bname = ba != null && ba.getName() != null ? ba.getName() : "F50Y";
            int pct = readSysBattery();
            sendToRemotePeers("PONG|chip=NQ330|bt=" + bname + "|bat=" + pct);
            sendBatteryTelemetry();
            return;
        }
        if ("LIST_FILES".equals(t)) {
            sendToRemotePeers("FILES|" + listSavedJson().toString());
            return;
        }
        if (t.startsWith("SAVE_FILE|")) {
            try {
                JSONObject o = new JSONObject(t.substring(10));
                saveTagJson(o);
                sendToRemotePeers("FILES|" + listSavedJson().toString());
                sendToRemotePeers("INFO|Saved to JioPhone F50Y: " + o.optString("name", "tag"));
            } catch (Exception e) {
                sendToRemotePeers("ERR|Save failed: " + e.getMessage());
            }
            return;
        }
        if (t.startsWith("DELETE_FILE|")) {
            deleteSavedFile(t.substring(12).trim());
            sendToRemotePeers("FILES|" + listSavedJson().toString());
            return;
        }
        if (!nfcEnabled && (t.startsWith("RX_") || t.startsWith("TX_") || t.startsWith("WRITE_") || t.startsWith("DETECT_") || t.startsWith("CLONE_") || t.startsWith("APDU_"))) {
            setNfcEnabled(true);
        }
        new Thread(new Runnable() {
            @Override
            public void run() {
                try {
                    OutputStream out;
                    synchronized (nfcdLock) { out = nfcdOut; }
                    if (out == null) {
                        ensureNfcdRunning();
                        Thread.sleep(500);
                        synchronized (nfcdLock) { out = nfcdOut; }
                    }
                    if (out != null) {
                        out.write((cmd + "\n").getBytes("UTF-8"));
                        out.flush();
                    } else {
                        dispatchEventLine("ERR|NFC hardware daemon unavailable");
                    }
                } catch (Exception e) {
                    dispatchEventLine("ERR|NFC link err: " + e.getMessage());
                }
            }
        }).start();
    }

    private void ensureNfcdRunning() {
        try {
            Runtime.getRuntime().exec(new String[]{"su", "-c", "/system/xbin/f50y_nfcd --daemon >/dev/null 2>&1"});
        } catch (Exception ignored) {}
    }

    private void startNfcdLoop() {
        new Thread(new Runnable() {
            @Override
            public void run() {
                while (running) {
                    try {
                        Socket s = new Socket("127.0.0.1", NFCD_PORT);
                        synchronized (nfcdLock) {
                            nfcdSock = s;
                            nfcdOut = s.getOutputStream();
                        }
                        nfcdConnected = true;
                        nfcdOut.write("STATUS\n".getBytes("UTF-8"));
                        nfcdOut.flush();
                        BufferedReader br = new BufferedReader(new InputStreamReader(s.getInputStream(), "UTF-8"));
                        String ln;
                        while (running && (ln = br.readLine()) != null) {
                            dispatchEventLine(ln);
                        }
                    } catch (Exception ignored) {
                        nfcdConnected = false;
                        ensureNfcdRunning();
                        try { Thread.sleep(900); } catch (Exception ig2) {}
                    } finally {
                        nfcdConnected = false;
                        synchronized (nfcdLock) {
                            try { if (nfcdSock != null) nfcdSock.close(); } catch (Exception ignored) {}
                            nfcdSock = null;
                            nfcdOut = null;
                        }
                    }
                }
            }
        }, "NfcdClient").start();
    }

    private void dispatchEventLine(String line) {
        if (line != null && line.startsWith("STATE|")) {
            String st = line.substring(6);
            if (st.startsWith("RX_")) activeRfState = "SCAN";
            else if (st.startsWith("TX_")) activeRfState = "TX";
            else if (st.startsWith("DETECT_")) activeRfState = "SNIFF";
            else if (st.startsWith("WRITE_")) activeRfState = "WRITE";
            else if (st.startsWith("CLONE_")) activeRfState = "CLONE";
            else if (st.startsWith("APDU_")) activeRfState = "APDU";
            else activeRfState = "IDLE";
            mainHandler.post(new Runnable() {
                @Override public void run() { updateStatusBarNfcIcon(); }
            });
        }
        Intent i = new Intent(ACTION_EVENT);
        i.putExtra("line", line);
        sendBroadcast(i);
        sendToRemotePeers(line);
    }

    private void sendToRemotePeers(final String line) {
        synchronized (peerLock) {
            if (btClientOut != null) {
                try {
                    btClientOut.write((line + "\n").getBytes("UTF-8"));
                    btClientOut.flush();
                } catch (Exception e) {
                    btClientOut = null;
                    lastBtPeer = "";
                    broadcastBtState();
                }
            }
            if (lanClientOut != null) {
                try {
                    lanClientOut.write((line + "\n").getBytes("UTF-8"));
                    lanClientOut.flush();
                } catch (Exception e) {
                    lanClientOut = null;
                }
            }
        }
    }

    public void restartBtServer() {
        synchronized (peerLock) {
            try { if (btServerSock != null) btServerSock.close(); } catch (Exception ignored) {}
            btServerSock = null;
        }
    }

    private void closePeers() {
        synchronized (peerLock) {
            try { if (btServerSock != null) btServerSock.close(); } catch (Exception ignored) {}
            try { if (lanServerSock != null) lanServerSock.close(); } catch (Exception ignored) {}
            btServerSock = null;
            lanServerSock = null;
            btClientOut = null;
            lanClientOut = null;
            lastBtPeer = "";
        }
    }

    private void broadcastBtState() {
        Intent i = new Intent(ACTION_BT_STATE);
        i.putExtra("peer", lastBtPeer);
        i.putExtra("listening", btListening);
        sendBroadcast(i);
        mainHandler.post(new Runnable() {
            @Override public void run() { updateStatusBarNfcIcon(); }
        });
    }

    private void startBtAcceptLoop() {
        new Thread(new Runnable() {
            @Override
            public void run() {
                while (running) {
                    if (!nfcEnabled) {
                        btListening = false;
                        lastBtPeer = "";
                        try { Thread.sleep(1500); } catch (Exception ignored) {}
                        continue;
                    }
                    BluetoothAdapter ba = BluetoothAdapter.getDefaultAdapter();
                    if (ba == null || !ba.isEnabled()) {
                        btListening = false;
                        lastBtPeer = "";
                        broadcastBtState();
                        try { Thread.sleep(2000); } catch (Exception ignored) {}
                        continue;
                    }
                    try {
                        String curName = ba.getName();
                        if (curName == null || "YU4711".equals(curName) || curName.length() == 0) {
                            ba.setName("JioPhone F50Y");
                        }
                    } catch (Exception ignored) {}

                    BluetoothServerSocket srv = null;
                    try {
                        srv = ba.listenUsingRfcommWithServiceRecord("F50Y-NFC-Flipper", SPP_UUID);
                        synchronized (peerLock) { btServerSock = srv; }
                        btListening = true;
                        broadcastBtState();

                        BluetoothSocket cli = srv.accept();
                        try { srv.close(); } catch (Exception ignored) {}
                        synchronized (peerLock) { btServerSock = null; }

                        BluetoothDevice dev = cli.getRemoteDevice();
                        String pname = (dev != null && dev.getName() != null) ? dev.getName() : (dev != null ? dev.getAddress() : "Android Phone");
                        lastBtPeer = pname;
                        synchronized (peerLock) { btClientOut = cli.getOutputStream(); }
                        broadcastBtState();

                        sendToRemotePeers("PONG|chip=NQ330|bt=JioPhone F50Y|bat=" + readSysBattery());
                        sendBatteryTelemetry();
                        sendCommand("STATUS");
                        sendToRemotePeers("FILES|" + listSavedJson().toString());

                        BufferedReader br = new BufferedReader(new InputStreamReader(cli.getInputStream(), "UTF-8"));
                        String line;
                        while (running && (line = br.readLine()) != null) {
                            if (line.trim().length() > 0) sendCommand(line.trim());
                        }
                    } catch (Exception ignored) {
                        try { Thread.sleep(1000); } catch (Exception ig2) {}
                    } finally {
                        if (srv != null) {
                            try { srv.close(); } catch (Exception ignored) {}
                        }
                        synchronized (peerLock) { btClientOut = null; }
                        if (lastBtPeer.length() > 0) {
                            lastBtPeer = "";
                            broadcastBtState();
                        }
                    }
                }
            }
        }, "BtSppServer").start();
    }

    private void startLanAcceptLoop() {
        new Thread(new Runnable() {
            @Override
            public void run() {
                while (running) {
                    try {
                        ServerSocket srv = new ServerSocket(LAN_PORT);
                        synchronized (peerLock) { lanServerSock = srv; }
                        while (running) {
                            Socket cli = srv.accept();
                            synchronized (peerLock) { lanClientOut = cli.getOutputStream(); }
                            sendToRemotePeers("PONG|chip=NQ330|bt=JioPhone F50Y|bat=" + readSysBattery());
                            sendBatteryTelemetry();
                            sendCommand("STATUS");
                            sendToRemotePeers("FILES|" + listSavedJson().toString());
                            BufferedReader br = new BufferedReader(new InputStreamReader(cli.getInputStream(), "UTF-8"));
                            String line;
                            while (running && (line = br.readLine()) != null) {
                                if (line.trim().length() > 0) sendCommand(line.trim());
                            }
                            synchronized (peerLock) { lanClientOut = null; }
                            try { cli.close(); } catch (Exception ignored) {}
                        }
                    } catch (Exception ignored) {
                        try { Thread.sleep(1500); } catch (Exception ig2) {}
                    }
                }
            }
        }, "LanBridgeServer").start();
    }
}
"""

NFC_ACTIVITY_JAVA = r"""package com.f50y.nfc;

import android.app.Activity;
import android.app.AlertDialog;
import android.bluetooth.BluetoothAdapter;
import android.bluetooth.BluetoothDevice;
import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.DialogInterface;
import android.content.Intent;
import android.content.IntentFilter;
import android.graphics.Bitmap;
import android.graphics.Canvas;
import android.graphics.Color;
import android.graphics.Paint;
import android.graphics.RectF;
import android.graphics.Typeface;
import android.graphics.drawable.BitmapDrawable;
import android.graphics.drawable.Drawable;
import android.graphics.drawable.GradientDrawable;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.provider.Settings;
import android.text.TextUtils;
import android.view.Gravity;
import android.view.KeyEvent;
import android.view.View;
import android.view.ViewGroup;
import android.widget.AdapterView;
import android.widget.BaseAdapter;
import android.widget.Button;
import android.widget.EditText;
import android.widget.FrameLayout;
import android.widget.ImageView;
import android.widget.LinearLayout;
import android.widget.ListView;
import android.widget.ScrollView;
import android.widget.TextView;
import android.widget.Toast;
import org.json.JSONArray;
import org.json.JSONObject;
import java.io.ByteArrayOutputStream;
import java.util.ArrayList;
import java.util.List;
import java.util.Locale;
import java.util.Random;
import java.util.Set;

public class NfcActivity extends Activity {
    private static final int C_BG = 0xFF090D14;
    private static final int C_SURFACE = 0xFF111827;
    private static final int C_ORANGE = 0xFFFF8200;
    private static final int C_CYAN = 0xFF22D3EE;
    private static final int C_GREEN = 0xFF10B981;
    private static final int C_MUTED = 0xFF94A3B8;

    static class TagRecord {
        String filename = "";
        String name = "";
        String uid = "";
        String atqa = "0400";
        String sak = "20";
        String ats = "";
        String tech = "ISO-DEP";
        String appHint = "";
        int pages = 0;
        String ndefText = "";
        String ndefHex = "";
        String pagesHex = "";
        String savedAt = "";

        JSONObject toJson() {
            JSONObject o = new JSONObject();
            try {
                o.put("filename", filename);
                o.put("name", name);
                o.put("uid", uid);
                o.put("atqa", atqa);
                o.put("sak", sak);
                o.put("ats", ats);
                o.put("tech", tech);
                o.put("app_hint", appHint);
                o.put("pages", pages);
                o.put("ndef_text", ndefText);
                o.put("ndef_hex", ndefHex);
                o.put("pages_hex", pagesHex);
                o.put("saved_at", savedAt);
            } catch (Exception ignored) {}
            return o;
        }

        static TagRecord fromJson(JSONObject o) {
            TagRecord tr = new TagRecord();
            tr.filename = o.optString("filename", "");
            tr.name = o.optString("name", "");
            tr.uid = o.optString("uid", "");
            tr.atqa = o.optString("atqa", "0400");
            tr.sak = o.optString("sak", "20");
            tr.ats = o.optString("ats", "");
            tr.tech = o.optString("tech", "NFC");
            tr.appHint = o.optString("app_hint", "");
            tr.pages = o.optInt("pages", 0);
            tr.ndefText = o.optString("ndef_text", "");
            tr.ndefHex = o.optString("ndef_hex", "");
            tr.pagesHex = o.optString("pages_hex", "");
            tr.savedAt = o.optString("saved_at", "");
            return tr;
        }
    }

    private final Handler ui = new Handler(Looper.getMainLooper());
    private int curTab = 0; // 0=Read, 1=Saved, 2=Tools, 3=BT Link
    private String rfMode = "IDLE"; // IDLE, RX, TX, WRITE, DETECT, CLONE, APDU
    private int txHits = 0;
    private int scanDots = 0;

    private TextView tabRead, tabSaved, tabTools, tabBt, statusPill, footTv;
    private LinearLayout viewRead, viewSaved, viewTools, viewBt;

    // Tab 0 (Read - Flipper Clean)
    private LinearLayout readIdleBox, readScanningBox, readResultWrap;
    private TextView scanPulseTv, resTechTv, resUidTv, resMetaTv, resDataTv;
    private Button btnScanAgain, btnSaveLast, btnTxLast, btnSendPhone;
    private TagRecord lastScanned = null;

    // Tab 1 (Saved)
    private ListView savedList;
    private SavedAdapter savedAdapter;
    private final List<TagRecord> savedItems = new ArrayList<TagRecord>();
    private int selSaved = 0;
    private TextView savedEmptyTv;

    // Tab 2 (Tools: Custom Emulate, Write, Clone UID, Detect Reader, Raw APDU)
    private EditText customTextEt, customUidEt, apduEt;
    private Button btnToolTx, btnToolWrite, btnToolClone, btnToolDetect, btnToolApdu, btnToolRandUid;
    private TextView toolOutTv;

    // Tab 3 (Bluetooth Link)
    private TextView btStatusTv, btPeersTv;
    private Button btnBtEnable, btnBtDiscoverable, btnBtRestart;

    private final Runnable scanAnimTask = new Runnable() {
        @Override
        public void run() {
            if ("RX".equals(rfMode)) {
                scanDots = (scanDots + 1) % 4;
                String d = scanDots == 0 ? "" : (scanDots == 1 ? "." : (scanDots == 2 ? ".." : "..."));
                if (scanPulseTv != null) scanPulseTv.setText("Scanning" + d);
                ui.postDelayed(this, 420L);
            }
        }
    };

    private final BroadcastReceiver svcRx = new BroadcastReceiver() {
        @Override
        public void onReceive(Context context, Intent intent) {
            if (intent == null) return;
            String act = intent.getAction();
            if (NfcBtService.ACTION_EVENT.equals(act)) {
                String line = intent.getStringExtra("line");
                if (line != null) handleDaemonLine(line);
            } else if (NfcBtService.ACTION_BT_STATE.equals(act)) {
                refreshBtView();
            } else if (NfcBtService.ACTION_FILES_CHANGED.equals(act)) {
                reloadSavedList();
            }
        }
    };

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        try { startService(new Intent(this, NfcBtService.class)); } catch (Exception ignored) {}

        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setBackgroundColor(C_BG);

        // Top Flipper header bar
        LinearLayout top = new LinearLayout(this);
        top.setOrientation(LinearLayout.HORIZONTAL);
        top.setBackgroundColor(0xFF0F1623);
        top.setPadding(6, 4, 6, 4);
        top.setGravity(Gravity.CENTER_VERTICAL);

        TextView brand = new TextView(this);
        brand.setText("FLIPPER NFC");
        brand.setTextColor(C_ORANGE);
        brand.setTextSize(11.5f);
        brand.setTypeface(Typeface.DEFAULT_BOLD);
        top.addView(brand, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));

        statusPill = new TextView(this);
        statusPill.setText("IDLE");
        statusPill.setTextSize(8.5f);
        statusPill.setTypeface(Typeface.DEFAULT_BOLD);
        statusPill.setPadding(6, 2, 6, 2);
        top.addView(statusPill);
        root.addView(top, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));

        // 4 Tabs
        LinearLayout tabs = new LinearLayout(this);
        tabs.setOrientation(LinearLayout.HORIZONTAL);
        tabs.setBackgroundColor(0xFF141D2D);
        tabs.setPadding(2, 2, 2, 2);
        tabRead = makeTab("1.Read", 0);
        tabSaved = makeTab("2.Saved", 1);
        tabTools = makeTab("3.Tools", 2);
        tabBt = makeTab("4.BT", 3);
        tabs.addView(tabRead, new LinearLayout.LayoutParams(0, 21, 1f));
        tabs.addView(tabSaved, new LinearLayout.LayoutParams(0, 21, 1f));
        tabs.addView(tabTools, new LinearLayout.LayoutParams(0, 21, 1f));
        tabs.addView(tabBt, new LinearLayout.LayoutParams(0, 21, 1f));
        root.addView(tabs, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));

        FrameLayout center = new FrameLayout(this);

        // --- TAB 0: CLEAN SCANNER & TAG SHEET ---
        viewRead = new LinearLayout(this);
        viewRead.setOrientation(LinearLayout.VERTICAL);
        viewRead.setPadding(8, 8, 8, 6);

        // State A: Idle launcher (NO verbose text)
        readIdleBox = new LinearLayout(this);
        readIdleBox.setOrientation(LinearLayout.VERTICAL);
        readIdleBox.setGravity(Gravity.CENTER);
        ImageView waveIv = new ImageView(this);
        waveIv.setImageDrawable(drawFlipperBadge());
        LinearLayout.LayoutParams wlp = new LinearLayout.LayoutParams(62, 62);
        wlp.setMargins(0, 0, 0, 10);
        readIdleBox.addView(waveIv, wlp);

        Button btnBigScan = makeBtn("Scan NFC", C_ORANGE, new View.OnClickListener() {
            @Override public void onClick(View v) { startScan(); }
        });
        readIdleBox.addView(btnBigScan, new LinearLayout.LayoutParams(132, 32));
        viewRead.addView(readIdleBox, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));

        // State B: Active Scanning (ONLY "Scanning..." text per requirement!)
        readScanningBox = new LinearLayout(this);
        readScanningBox.setOrientation(LinearLayout.VERTICAL);
        readScanningBox.setGravity(Gravity.CENTER);
        readScanningBox.setVisibility(View.GONE);
        scanPulseTv = new TextView(this);
        scanPulseTv.setText("Scanning...");
        scanPulseTv.setTextColor(C_ORANGE);
        scanPulseTv.setTextSize(17f);
        scanPulseTv.setTypeface(Typeface.DEFAULT_BOLD);
        scanPulseTv.setGravity(Gravity.CENTER);
        readScanningBox.addView(scanPulseTv);
        viewRead.addView(readScanningBox, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));

        // State C: Tag Found Sheet (revealed ONLY once a tag is found)
        readResultWrap = new LinearLayout(this);
        readResultWrap.setOrientation(LinearLayout.VERTICAL);
        readResultWrap.setVisibility(View.GONE);

        ScrollView resSc = new ScrollView(this);
        LinearLayout card = new LinearLayout(this);
        card.setOrientation(LinearLayout.VERTICAL);
        card.setPadding(7, 6, 7, 6);
        GradientDrawable cBg = new GradientDrawable();
        cBg.setColor(C_SURFACE);
        cBg.setCornerRadius(7f);
        cBg.setStroke(2, C_ORANGE);
        card.setBackground(cBg);

        resTechTv = new TextView(this);
        resTechTv.setTextColor(C_ORANGE);
        resTechTv.setTextSize(10f);
        resTechTv.setTypeface(Typeface.DEFAULT_BOLD);
        card.addView(resTechTv);

        resUidTv = new TextView(this);
        resUidTv.setTextColor(Color.WHITE);
        resUidTv.setTextSize(12f);
        resUidTv.setTypeface(Typeface.MONOSPACE, Typeface.BOLD);
        resUidTv.setPadding(0, 2, 0, 2);
        card.addView(resUidTv);

        resMetaTv = new TextView(this);
        resMetaTv.setTextColor(C_CYAN);
        resMetaTv.setTextSize(9f);
        resMetaTv.setPadding(0, 1, 0, 4);
        card.addView(resMetaTv);

        resDataTv = new TextView(this);
        resDataTv.setTextColor(0xFFE2E8F0);
        resDataTv.setTextSize(9.5f);
        resDataTv.setTypeface(Typeface.MONOSPACE);
        card.addView(resDataTv);

        resSc.addView(card);
        readResultWrap.addView(resSc, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, 0, 1f));

        LinearLayout rowA = new LinearLayout(this);
        rowA.setOrientation(LinearLayout.HORIZONTAL);
        rowA.setPadding(0, 5, 0, 0);
        btnTxLast = makeBtn("Emulate", C_ORANGE, new View.OnClickListener() {
            @Override public void onClick(View v) { if (lastScanned != null) startTxEmulate(lastScanned); }
        });
        btnSaveLast = makeBtn("Save", 0xFF2563EB, new View.OnClickListener() {
            @Override public void onClick(View v) { promptSaveLast(); }
        });
        btnSendPhone = makeBtn("To Phone", 0xFF0D9488, new View.OnClickListener() {
            @Override public void onClick(View v) { sendLastToPhone(); }
        });
        btnScanAgain = makeBtn("Scan", 0xFF334155, new View.OnClickListener() {
            @Override public void onClick(View v) { startScan(); }
        });
        rowA.addView(btnTxLast, new LinearLayout.LayoutParams(0, 24, 1f));
        LinearLayout.LayoutParams rp1 = new LinearLayout.LayoutParams(0, 24, 0.8f); rp1.setMargins(2, 0, 0, 0);
        rowA.addView(btnSaveLast, rp1);
        LinearLayout.LayoutParams rp2 = new LinearLayout.LayoutParams(0, 24, 1f); rp2.setMargins(2, 0, 0, 0);
        rowA.addView(btnSendPhone, rp2);
        LinearLayout.LayoutParams rp3 = new LinearLayout.LayoutParams(0, 24, 0.8f); rp3.setMargins(2, 0, 0, 0);
        rowA.addView(btnScanAgain, rp3);
        readResultWrap.addView(rowA);
        viewRead.addView(readResultWrap, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));
        center.addView(viewRead);

        // --- TAB 1: SAVED CARDS ---
        viewSaved = new LinearLayout(this);
        viewSaved.setOrientation(LinearLayout.VERTICAL);
        viewSaved.setVisibility(View.GONE);
        FrameLayout svWrap = new FrameLayout(this);
        savedList = new ListView(this);
        savedList.setBackgroundColor(C_BG);
        savedList.setDivider(new GradientDrawable(GradientDrawable.Orientation.LEFT_RIGHT, new int[]{0xFF1F2937, 0xFF1F2937}));
        savedList.setDividerHeight(1);
        savedList.setFocusable(true);
        savedAdapter = new SavedAdapter();
        savedList.setAdapter(savedAdapter);
        savedList.setOnItemClickListener(new AdapterView.OnItemClickListener() {
            @Override public void onItemClick(AdapterView<?> p, View v, int pos, long id) {
                if (pos >= 0 && pos < savedItems.size()) toggleOrTxSaved(savedItems.get(pos));
            }
        });
        savedList.setOnItemSelectedListener(new AdapterView.OnItemSelectedListener() {
            @Override public void onItemSelected(AdapterView<?> p, View v, int pos, long id) {
                selSaved = pos;
                savedAdapter.notifyDataSetChanged();
            }
            @Override public void onNothingSelected(AdapterView<?> p) {}
        });
        svWrap.addView(savedList);
        savedEmptyTv = new TextView(this);
        savedEmptyTv.setTextColor(C_MUTED);
        savedEmptyTv.setTextSize(10f);
        savedEmptyTv.setGravity(Gravity.CENTER);
        savedEmptyTv.setText("No saved .nfc cards");
        svWrap.addView(savedEmptyTv);
        viewSaved.addView(svWrap, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, 0, 1f));
        center.addView(viewSaved);

        // --- TAB 2: POWER TOOLS ---
        viewTools = new LinearLayout(this);
        viewTools.setOrientation(LinearLayout.VERTICAL);
        viewTools.setVisibility(View.GONE);
        ScrollView toolSc = new ScrollView(this);
        LinearLayout tIn = new LinearLayout(this);
        tIn.setOrientation(LinearLayout.VERTICAL);
        tIn.setPadding(6, 5, 6, 5);

        TextView tl1 = new TextView(this);
        tl1.setText("NDEF Text / URL:");
        tl1.setTextColor(C_MUTED);
        tl1.setTextSize(9f);
        tIn.addView(tl1);

        customTextEt = new EditText(this);
        customTextEt.setText("https://github.com/AprajitSarkar");
        customTextEt.setTextColor(Color.WHITE);
        customTextEt.setTextSize(10f);
        customTextEt.setBackgroundColor(C_SURFACE);
        customTextEt.setPadding(6, 4, 6, 4);
        customTextEt.setSingleLine(true);
        tIn.addView(customTextEt, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));

        TextView tl2 = new TextView(this);
        tl2.setText("UID Hex (4 or 7 bytes):");
        tl2.setTextColor(C_MUTED);
        tl2.setTextSize(9f);
        tl2.setPadding(0, 4, 0, 1);
        tIn.addView(tl2);

        LinearLayout uidRow = new LinearLayout(this);
        uidRow.setOrientation(LinearLayout.HORIZONTAL);
        customUidEt = new EditText(this);
        customUidEt.setText("04F50A01223344");
        customUidEt.setTextColor(C_CYAN);
        customUidEt.setTextSize(10.5f);
        customUidEt.setTypeface(Typeface.MONOSPACE);
        customUidEt.setBackgroundColor(C_SURFACE);
        customUidEt.setPadding(6, 4, 6, 4);
        customUidEt.setSingleLine(true);
        btnToolRandUid = makeBtn("Rand", 0xFF334155, new View.OnClickListener() {
            @Override public void onClick(View v) { randomizeUid(); }
        });
        uidRow.addView(customUidEt, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));
        LinearLayout.LayoutParams rlp = new LinearLayout.LayoutParams(44, 25); rlp.setMargins(3, 0, 0, 0);
        uidRow.addView(btnToolRandUid, rlp);
        tIn.addView(uidRow);

        LinearLayout tr1 = new LinearLayout(this);
        tr1.setOrientation(LinearLayout.HORIZONTAL);
        tr1.setPadding(0, 5, 0, 0);
        btnToolTx = makeBtn("Emulate", C_ORANGE, new View.OnClickListener() {
            @Override public void onClick(View v) { startTxEmulate(buildCustomRecord()); }
        });
        btnToolWrite = makeBtn("Write T2T", 0xFF0D9488, new View.OnClickListener() {
            @Override public void onClick(View v) { startCustomWrite(); }
        });
        btnToolClone = makeBtn("Clone UID", 0xFF7C3AED, new View.OnClickListener() {
            @Override public void onClick(View v) { startCloneUid(customUidEt.getText().toString()); }
        });
        tr1.addView(btnToolTx, new LinearLayout.LayoutParams(0, 24, 1f));
        LinearLayout.LayoutParams p2 = new LinearLayout.LayoutParams(0, 24, 1f); p2.setMargins(2, 0, 0, 0);
        tr1.addView(btnToolWrite, p2);
        LinearLayout.LayoutParams p3 = new LinearLayout.LayoutParams(0, 24, 1f); p3.setMargins(2, 0, 0, 0);
        tr1.addView(btnToolClone, p3);
        tIn.addView(tr1);

        TextView tl3 = new TextView(this);
        tl3.setText("Raw APDU Hex / Sniffer:");
        tl3.setTextColor(C_MUTED);
        tl3.setTextSize(9f);
        tl3.setPadding(0, 5, 0, 1);
        tIn.addView(tl3);

        LinearLayout apRow = new LinearLayout(this);
        apRow.setOrientation(LinearLayout.HORIZONTAL);
        apduEt = new EditText(this);
        apduEt.setText("00A404000E325041592E5359532E444446303100");
        apduEt.setTextColor(Color.WHITE);
        apduEt.setTextSize(9.5f);
        apduEt.setTypeface(Typeface.MONOSPACE);
        apduEt.setBackgroundColor(C_SURFACE);
        apduEt.setPadding(5, 4, 5, 4);
        apduEt.setSingleLine(true);
        apRow.addView(apduEt, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));
        tIn.addView(apRow);

        LinearLayout tr2 = new LinearLayout(this);
        tr2.setOrientation(LinearLayout.HORIZONTAL);
        tr2.setPadding(0, 4, 0, 0);
        btnToolApdu = makeBtn("Send APDU", 0xFF2563EB, new View.OnClickListener() {
            @Override public void onClick(View v) { sendRawApdu(); }
        });
        btnToolDetect = makeBtn("Detect Reader", 0xFFDB2777, new View.OnClickListener() {
            @Override public void onClick(View v) { toggleDetectReader(); }
        });
        tr2.addView(btnToolApdu, new LinearLayout.LayoutParams(0, 24, 1f));
        LinearLayout.LayoutParams p4 = new LinearLayout.LayoutParams(0, 24, 1.1f); p4.setMargins(3, 0, 0, 0);
        tr2.addView(btnToolDetect, p4);
        tIn.addView(tr2);

        toolOutTv = new TextView(this);
        toolOutTv.setTextColor(C_CYAN);
        toolOutTv.setTextSize(9f);
        toolOutTv.setTypeface(Typeface.MONOSPACE);
        toolOutTv.setPadding(2, 5, 2, 2);
        toolOutTv.setText("");
        tIn.addView(toolOutTv);

        toolSc.addView(tIn);
        viewTools.addView(toolSc, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));
        center.addView(viewTools);

        // --- TAB 3: BLUETOOTH COMPANION LINK ---
        viewBt = new LinearLayout(this);
        viewBt.setOrientation(LinearLayout.VERTICAL);
        viewBt.setVisibility(View.GONE);
        viewBt.setPadding(7, 6, 7, 6);

        btStatusTv = new TextView(this);
        btStatusTv.setTextColor(C_ORANGE);
        btStatusTv.setTextSize(10f);
        btStatusTv.setTypeface(Typeface.DEFAULT_BOLD);
        viewBt.addView(btStatusTv);

        LinearLayout btBtns = new LinearLayout(this);
        btBtns.setOrientation(LinearLayout.HORIZONTAL);
        btBtns.setPadding(0, 6, 0, 6);
        btnBtDiscoverable = makeBtn("Pair Phone", C_ORANGE, new View.OnClickListener() {
            @Override public void onClick(View v) { makeBtDiscoverable(); }
        });
        btnBtEnable = makeBtn("BT Settings", 0xFF2563EB, new View.OnClickListener() {
            @Override public void onClick(View v) { openBtSettings(); }
        });
        btnBtRestart = makeBtn("Restart Link", 0xFF0D9488, new View.OnClickListener() {
            @Override public void onClick(View v) { restartBtService(); }
        });
        btBtns.addView(btnBtDiscoverable, new LinearLayout.LayoutParams(0, 25, 1f));
        LinearLayout.LayoutParams bp1 = new LinearLayout.LayoutParams(0, 25, 1f); bp1.setMargins(3, 0, 0, 0);
        btBtns.addView(btnBtEnable, bp1);
        LinearLayout.LayoutParams bp2 = new LinearLayout.LayoutParams(0, 25, 1f); bp2.setMargins(3, 0, 0, 0);
        btBtns.addView(btnBtRestart, bp2);
        viewBt.addView(btBtns);

        ScrollView btSc = new ScrollView(this);
        btPeersTv = new TextView(this);
        btPeersTv.setTextColor(0xFFE2E8F0);
        btPeersTv.setTextSize(9.5f);
        btPeersTv.setBackgroundColor(C_SURFACE);
        btPeersTv.setPadding(7, 6, 7, 6);
        btSc.addView(btPeersTv);
        viewBt.addView(btSc, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, 0, 1f));
        center.addView(viewBt);

        root.addView(center, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, 0, 1f));

        footTv = new TextView(this);
        footTv.setBackgroundColor(0xFF0F1623);
        footTv.setTextColor(C_MUTED);
        footTv.setTextSize(8.5f);
        footTv.setGravity(Gravity.CENTER);
        footTv.setPadding(4, 3, 4, 3);
        footTv.setText("1-4:Tab  OK:Scan  0:StopRF  *:Opt");
        root.addView(footTv, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));

        setContentView(root);
        switchTab(0);
        updateStatusBadge();
    }

    @Override
    protected void onResume() {
        super.onResume();
        IntentFilter f = new IntentFilter();
        f.addAction(NfcBtService.ACTION_EVENT);
        f.addAction(NfcBtService.ACTION_BT_STATE);
        f.addAction(NfcBtService.ACTION_FILES_CHANGED);
        registerReceiver(svcRx, f);
        reloadSavedList();
        refreshBtView();
    }

    @Override
    protected void onPause() {
        super.onPause();
        try { unregisterReceiver(svcRx); } catch (Exception ignored) {}
    }

    private Drawable drawFlipperBadge() {
        Bitmap bmp = Bitmap.createBitmap(72, 72, Bitmap.Config.ARGB_8888);
        Canvas c = new Canvas(bmp);
        Paint p = new Paint(Paint.ANTI_ALIAS_FLAG);
        p.setColor(0xFF1A2234);
        p.setStyle(Paint.Style.FILL);
        c.drawCircle(36, 36, 33, p);
        p.setColor(C_ORANGE);
        p.setStyle(Paint.Style.STROKE);
        p.setStrokeWidth(3f);
        c.drawCircle(36, 36, 32, p);
        p.setStrokeCap(Paint.Cap.ROUND);
        c.drawArc(new RectF(20, 20, 52, 52), -45, 90, false, p);
        c.drawArc(new RectF(12, 12, 60, 60), -45, 90, false, p);
        p.setStyle(Paint.Style.FILL);
        c.drawRoundRect(new RectF(17, 25, 29, 47), 3, 3, p);
        return new BitmapDrawable(getResources(), bmp);
    }

    private TextView makeTab(String label, final int idx) {
        TextView tv = new TextView(this);
        tv.setText(label);
        tv.setTextSize(9f);
        tv.setTypeface(Typeface.DEFAULT_BOLD);
        tv.setGravity(Gravity.CENTER);
        tv.setClickable(true);
        tv.setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View v) { switchTab(idx); }
        });
        return tv;
    }

    private Button makeBtn(String txt, final int bgCol, View.OnClickListener oc) {
        final Button b = new Button(this);
        b.setText(txt);
        b.setTextSize(9f);
        b.setTextColor(Color.WHITE);
        b.setTypeface(Typeface.DEFAULT_BOLD);
        b.setAllCaps(false);
        b.setPadding(3, 1, 3, 1);
        b.setFocusable(true);
        final Runnable paint = new Runnable() {
            @Override public void run() {
                GradientDrawable gd = new GradientDrawable();
                gd.setColor(bgCol);
                gd.setCornerRadius(5f);
                gd.setStroke(b.hasFocus() ? 2 : 1, b.hasFocus() ? Color.WHITE : 0x44FFFFFF);
                b.setBackground(gd);
            }
        };
        paint.run();
        b.setOnFocusChangeListener(new View.OnFocusChangeListener() {
            @Override public void onFocusChange(View v, boolean f) { paint.run(); }
        });
        b.setOnClickListener(oc);
        return b;
    }

    private void switchTab(int idx) {
        curTab = idx;
        viewRead.setVisibility(idx == 0 ? View.VISIBLE : View.GONE);
        viewSaved.setVisibility(idx == 1 ? View.VISIBLE : View.GONE);
        viewTools.setVisibility(idx == 2 ? View.VISIBLE : View.GONE);
        viewBt.setVisibility(idx == 3 ? View.VISIBLE : View.GONE);

        TextView[] ts = { tabRead, tabSaved, tabTools, tabBt };
        for (int i = 0; i < ts.length; i++) {
            GradientDrawable gd = new GradientDrawable();
            gd.setCornerRadius(4f);
            gd.setColor(i == idx ? C_ORANGE : 0xFF1E293B);
            ts[i].setBackground(gd);
            ts[i].setTextColor(i == idx ? 0xFF090D14 : 0xFFCBD5E1);
        }
        if (idx == 0) updateReadPaneState();
        else if (idx == 1) { reloadSavedList(); savedList.requestFocus(); }
        else if (idx == 2) btnToolTx.requestFocus();
        else { refreshBtView(); btnBtDiscoverable.requestFocus(); }
    }

    private void updateReadPaneState() {
        ui.removeCallbacks(scanAnimTask);
        if ("RX".equals(rfMode)) {
            readIdleBox.setVisibility(View.GONE);
            readResultWrap.setVisibility(View.GONE);
            readScanningBox.setVisibility(View.VISIBLE);
            scanPulseTv.setText("Scanning...");
            footTv.setText("Back / 0: Stop");
            ui.postDelayed(scanAnimTask, 420L);
        } else if (lastScanned != null) {
            readIdleBox.setVisibility(View.GONE);
            readScanningBox.setVisibility(View.GONE);
            readResultWrap.setVisibility(View.VISIBLE);
            footTv.setText("OK:Emulate  *:Save  1-4:Tab  0:StopRF");
            btnTxLast.requestFocus();
        } else {
            readScanningBox.setVisibility(View.GONE);
            readResultWrap.setVisibility(View.GONE);
            readIdleBox.setVisibility(View.VISIBLE);
            footTv.setText("OK:Scan  1-4:Tab  0:StopRF");
        }
    }

    private void updateStatusBadge() {
        int bg = 0xFF1F2937;
        String txt = "IDLE";
        if ("RX".equals(rfMode)) { bg = C_ORANGE; txt = "SCAN"; }
        else if ("TX".equals(rfMode)) { bg = 0xFF7C3AED; txt = txHits > 0 ? ("TX:" + txHits) : "TX ON"; }
        else if ("WRITE".equals(rfMode)) { bg = 0xFF0D9488; txt = "WRITE"; }
        else if ("DETECT".equals(rfMode)) { bg = 0xFFDB2777; txt = "SNIFF"; }
        else if ("CLONE".equals(rfMode)) { bg = 0xFF2563EB; txt = "CLONE"; }
        else if ("APDU".equals(rfMode)) { bg = 0xFF2563EB; txt = "APDU"; }
        else if (NfcBtService.isBtConnected()) { bg = 0xFF059669; txt = "BT LINK"; }
        GradientDrawable gd = new GradientDrawable();
        gd.setColor(bg);
        gd.setCornerRadius(4f);
        statusPill.setBackground(gd);
        statusPill.setTextColor("RX".equals(rfMode) ? 0xFF090D14 : Color.WHITE);
        statusPill.setText(txt);
    }

    private void startScan() {
        lastScanned = null;
        rfMode = "RX";
        updateStatusBadge();
        updateReadPaneState();
        sendCmd("RX_START");
    }

    private void sendCmd(String cmd) {
        NfcBtService svc = NfcBtService.getInstance();
        if (svc != null) {
            svc.sendCommand(cmd);
        } else {
            try { startService(new Intent(this, NfcBtService.class)); } catch (Exception ignored) {}
        }
    }

    private void handleDaemonLine(String line) {
        if (line.startsWith("STATE|")) {
            String st = line.substring(6);
            if (st.startsWith("RX_")) rfMode = "RX";
            else if (st.startsWith("TX_")) rfMode = "TX";
            else if (st.startsWith("WRITE_")) rfMode = "WRITE";
            else if (st.startsWith("DETECT_")) rfMode = "DETECT";
            else if (st.startsWith("CLONE_")) rfMode = "CLONE";
            else if (st.startsWith("APDU_")) rfMode = "APDU";
            else rfMode = "IDLE";
            updateStatusBadge();
            if (curTab == 0) updateReadPaneState();
            if ("IDLE".equals(rfMode) && curTab == 2) toolOutTv.setText("RF Idle (0 mA)");
        } else if (line.startsWith("TAG|")) {
            try {
                JSONObject o = new JSONObject(line.substring(4));
                TagRecord tr = TagRecord.fromJson(o);
                lastScanned = tr;
                rfMode = "IDLE";
                sendCmd("STOP");
                updateStatusBadge();
                String techHead = tr.tech + (tr.appHint.length() > 0 ? (" [" + tr.appHint + "]") : "");
                resTechTv.setText(techHead);
                resUidTv.setText("UID: " + spaced(tr.uid));
                StringBuilder meta = new StringBuilder();
                meta.append("ATQA:").append(tr.atqa).append("  SAK:").append(tr.sak);
                if (tr.pages > 0) meta.append("  Pages:").append(tr.pages);
                if (tr.ats.length() > 0) meta.append("\nATS:").append(tr.ats);
                resMetaTv.setText(meta.toString());

                StringBuilder data = new StringBuilder();
                if (tr.ndefText.length() > 0) data.append("NDEF:\n").append(tr.ndefText).append("\n\n");
                if (tr.pagesHex.length() > 0) {
                    String[] p = tr.pagesHex.split(",");
                    data.append("Dump (").append(p.length).append(" pages):\n");
                    int lim = Math.min(p.length, 24);
                    for (int k = 0; k < lim; k++) {
                        data.append(String.format(Locale.US, "%02d: %s\n", k, p[k]));
                    }
                    if (p.length > lim) data.append("... +").append(p.length - lim).append(" pages");
                } else if (tr.ndefText.length() == 0) {
                    data.append("Protocol/UID tag captured.\nReady to Save, Emulate, or Push to Phone.");
                }
                resDataTv.setText(data.toString());
                if (curTab == 0) updateReadPaneState();
            } catch (Exception ignored) {}
        } else if (line.startsWith("TX_HIT|")) {
            txHits++;
            updateStatusBadge();
            String msg = line.substring(7);
            toast(msg);
            if (curTab == 2) toolOutTv.setText("TX Hit #" + txHits + ":\n" + msg);
        } else if (line.startsWith("READER_HIT|")) {
            String msg = line.substring(11);
            toast(msg);
            toolOutTv.setText(msg + "\n" + toolOutTv.getText());
        } else if (line.startsWith("APDU_RSP|")) {
            rfMode = "IDLE"; updateStatusBadge();
            toolOutTv.setText("APDU RX:\n" + line.substring(9));
        } else if (line.startsWith("WRITE_OK|") || line.startsWith("WRITE_ERR|") || line.startsWith("ERR|")) {
            rfMode = "IDLE"; updateStatusBadge();
            String m = line.substring(line.indexOf('|') + 1);
            toast(m);
            if (curTab == 0) updateReadPaneState();
            if (curTab == 2) toolOutTv.setText(m);
        }
    }

    private String spaced(String hex) {
        String h = hex == null ? "" : hex;
        StringBuilder sb = new StringBuilder();
        for (int i = 0; i < h.length(); i += 2) {
            if (sb.length() > 0) sb.append(':');
            sb.append(h.substring(i, Math.min(i + 2, h.length())));
        }
        return sb.toString();
    }

    private void reloadSavedList() {
        savedItems.clear();
        NfcBtService svc = NfcBtService.getInstance();
        JSONArray arr = svc != null ? svc.listSavedJson() : new JSONArray();
        for (int i = 0; i < arr.length(); i++) {
            JSONObject o = arr.optJSONObject(i);
            if (o != null) savedItems.add(TagRecord.fromJson(o));
        }
        savedAdapter.notifyDataSetChanged();
        savedEmptyTv.setVisibility(savedItems.isEmpty() ? View.VISIBLE : View.GONE);
    }

    private void promptSaveLast() {
        if (lastScanned == null) return;
        final EditText et = new EditText(this);
        et.setText("NFC_" + (lastScanned.uid.length() > 0 ? lastScanned.uid : "card"));
        et.setSingleLine(true);
        new AlertDialog.Builder(this, AlertDialog.THEME_DEVICE_DEFAULT_DARK)
            .setTitle("Save .nfc Card")
            .setView(et)
            .setPositiveButton("Save Both", new DialogInterface.OnClickListener() {
                @Override public void onClick(DialogInterface d, int w) {
                    lastScanned.name = et.getText().toString().trim();
                    NfcBtService svc = NfcBtService.getInstance();
                    if (svc != null) {
                        svc.saveTagJson(lastScanned.toJson());
                        if (NfcBtService.isBtConnected()) svc.pushToPhone(lastScanned.toJson());
                        toast("Saved .nfc" + (NfcBtService.isBtConnected() ? " + Sent Phone" : ""));
                        reloadSavedList();
                    }
                }
            })
            .setNegativeButton("Cancel", null)
            .show();
    }

    private void sendLastToPhone() {
        if (lastScanned == null) return;
        if (!NfcBtService.isBtConnected()) {
            toast("Connect Poco F5 in 4.BT tab first");
            switchTab(3);
            return;
        }
        NfcBtService svc = NfcBtService.getInstance();
        if (svc != null) {
            svc.pushToPhone(lastScanned.toJson());
            toast("Sent " + lastScanned.uid + " to " + NfcBtService.getConnectedPeerName());
        }
    }

    private byte[] buildNdefPayload(String input) {
        try {
            String s = input == null ? "" : input.trim();
            if (s.length() == 0) s = "F50Y NFC";
            ByteArrayOutputStream rec = new ByteArrayOutputStream();
            if (s.startsWith("http://www.") || s.startsWith("https://www.") || s.startsWith("http://") || s.startsWith("https://")) {
                byte code = 0x03; String rest = s;
                if (s.startsWith("http://www.")) { code = 0x01; rest = s.substring(11); }
                else if (s.startsWith("https://www.")) { code = 0x02; rest = s.substring(12); }
                else if (s.startsWith("http://")) { code = 0x03; rest = s.substring(7); }
                else if (s.startsWith("https://")) { code = 0x04; rest = s.substring(8); }
                byte[] rb = rest.getBytes("UTF-8");
                int plen = 1 + rb.length;
                rec.write((plen < 256) ? 0xD1 : 0xC1);
                rec.write(0x01);
                if (plen < 256) rec.write(plen);
                else { rec.write((plen>>24)&0xFF); rec.write((plen>>16)&0xFF); rec.write((plen>>8)&0xFF); rec.write(plen&0xFF); }
                rec.write('U'); rec.write(code); rec.write(rb);
            } else {
                byte[] tb = s.getBytes("UTF-8");
                int plen = 3 + tb.length;
                rec.write((plen < 256) ? 0xD1 : 0xC1);
                rec.write(0x01);
                if (plen < 256) rec.write(plen);
                else { rec.write((plen>>24)&0xFF); rec.write((plen>>16)&0xFF); rec.write((plen>>8)&0xFF); rec.write(plen&0xFF); }
                rec.write('T'); rec.write(0x02); rec.write('e'); rec.write('n'); rec.write(tb);
            }
            return rec.toByteArray();
        } catch (Exception e) { return new byte[0]; }
    }

    private String toHex(byte[] b) {
        StringBuilder sb = new StringBuilder();
        for (byte x : b) sb.append(String.format(Locale.US, "%02X", x));
        return sb.toString();
    }

    private void randomizeUid() {
        Random rnd = new Random();
        byte[] u = new byte[7];
        rnd.nextBytes(u);
        u[0] = 0x04;
        customUidEt.setText(toHex(u));
    }

    private TagRecord buildCustomRecord() {
        String txt = customTextEt.getText().toString().trim();
        String uid = customUidEt.getText().toString().replaceAll("[^0-9A-Fa-f]", "").toUpperCase(Locale.US);
        if (uid.length() != 8 && uid.length() != 14) uid = "04F50A01223344";
        TagRecord tr = new TagRecord();
        tr.name = txt.length() > 16 ? txt.substring(0, 16) : (txt.length() == 0 ? "CustomTag" : txt);
        tr.uid = uid;
        tr.sak = "20";
        tr.tech = "Custom-NDEF";
        tr.ndefText = txt;
        tr.ndefHex = toHex(buildNdefPayload(txt));
        return tr;
    }

    private void startCustomWrite() {
        TagRecord tr = buildCustomRecord();
        sendCmd("WRITE_START " + tr.ndefHex);
        toolOutTv.setText("Hold Type-2 tag to write NDEF...");
    }

    private void startCloneUid(String rawUid) {
        String uid = rawUid == null ? "" : rawUid.replaceAll("[^0-9A-Fa-f]", "").toUpperCase(Locale.US);
        if (uid.length() != 8 && uid.length() != 14) { toast("Need 4B (8 hex) or 7B (14 hex) UID"); return; }
        sendCmd("CLONE_UID " + uid);
        toolOutTv.setText("Hold Magic Gen2/Ultralight card to clone " + uid);
    }

    private void sendRawApdu() {
        String hex = apduEt.getText().toString().replaceAll("[^0-9A-Fa-f]", "").toUpperCase(Locale.US);
        if (hex.length() < 4) { toast("Enter valid APDU hex"); return; }
        sendCmd("APDU_START " + hex);
        toolOutTv.setText("Hold ISO-DEP / Type-2 card to send APDU...");
    }

    private void toggleDetectReader() {
        if ("DETECT".equals(rfMode)) {
            sendCmd("STOP");
        } else {
            sendCmd("DETECT_START");
            toolOutTv.setText("Reader Sniffer active!\nTap F50Y to any terminal...");
        }
    }

    private void toggleOrTxSaved(TagRecord tr) {
        if ("TX".equals(rfMode)) sendCmd("STOP");
        else startTxEmulate(tr);
    }

    private void startTxEmulate(TagRecord tr) {
        txHits = 0;
        String uid = tr.uid.replaceAll("[^0-9A-Fa-f]", "");
        if (uid.length() != 8 && uid.length() != 14) uid = "04F50A01223344";
        String nhex = tr.ndefHex;
        if (nhex == null || nhex.length() == 0) nhex = toHex(buildNdefPayload(tr.ndefText));
        if (nhex.length() == 0) nhex = "00";
        sendCmd("TX_START 20 " + uid + " " + nhex);
        toast("Emulating UID " + uid);
    }

    private void showSavedOptions(final TagRecord tr) {
        String[] opts = {
            "Emulate Card (TX)",
            "Write NDEF to Tag",
            "Clone UID (" + tr.uid + ")",
            "Send to Phone (Bluetooth)",
            "Delete"
        };
        new AlertDialog.Builder(this, AlertDialog.THEME_DEVICE_DEFAULT_DARK)
            .setTitle(tr.name)
            .setItems(opts, new DialogInterface.OnClickListener() {
                @Override public void onClick(DialogInterface d, int which) {
                    if (which == 0) startTxEmulate(tr);
                    else if (which == 1) {
                        String nh = tr.ndefHex.length() > 0 ? tr.ndefHex : toHex(buildNdefPayload(tr.ndefText));
                        if (nh.length() > 0) { sendCmd("WRITE_START " + nh); switchTab(2); }
                        else toast("No NDEF data to write");
                    } else if (which == 2) {
                        switchTab(2);
                        startCloneUid(tr.uid);
                    } else if (which == 3) {
                        NfcBtService svc = NfcBtService.getInstance();
                        if (svc != null && NfcBtService.isBtConnected()) {
                            svc.pushToPhone(tr.toJson());
                            toast("Sent to phone!");
                        } else {
                            toast("Connect companion phone in 4.BT");
                            switchTab(3);
                        }
                    } else if (which == 4) {
                        NfcBtService svc = NfcBtService.getInstance();
                        if (svc != null) { svc.deleteSavedFile(tr.filename); reloadSavedList(); }
                    }
                }
            })
            .show();
    }

    private void makeBtDiscoverable() {
        try {
            BluetoothAdapter ba = BluetoothAdapter.getDefaultAdapter();
            if (ba != null && !ba.isEnabled()) ba.enable();
            Intent i = new Intent(BluetoothAdapter.ACTION_REQUEST_DISCOVERABLE);
            i.putExtra(BluetoothAdapter.EXTRA_DISCOVERABLE_DURATION, 300);
            startActivity(i);
        } catch (Exception e) { toast("BT pair err: " + e.getMessage()); }
    }

    private void openBtSettings() {
        try { startActivity(new Intent(Settings.ACTION_BLUETOOTH_SETTINGS)); } catch (Exception ignored) {}
    }

    private void restartBtService() {
        BluetoothAdapter ba = BluetoothAdapter.getDefaultAdapter();
        if (ba != null && !ba.isEnabled()) { try { ba.enable(); } catch (Exception ignored) {} }
        Intent i = new Intent(this, NfcBtService.class);
        i.setAction("RESTART_BT");
        startService(i);
        ui.postDelayed(new Runnable() { @Override public void run() { refreshBtView(); } }, 600L);
        toast("Bluetooth NFC server restarted");
    }

    private void refreshBtView() {
        if (btStatusTv == null) return;
        BluetoothAdapter ba = BluetoothAdapter.getDefaultAdapter();
        if (ba == null) {
            btStatusTv.setText("Bluetooth unavailable");
            btPeersTv.setText("");
            return;
        }
        String name = ba.getName() != null ? ba.getName() : "F50Y";
        String addr = ba.getAddress() != null ? ba.getAddress() : "";
        StringBuilder sb = new StringBuilder();
        sb.append("Device: ").append(name).append("\n");
        if (addr.length() > 0 && !"02:00:00:00:00:00".equals(addr)) sb.append("MAC: ").append(addr).append("\n");
        sb.append("Service: SPP RFCOMM (F50Y-NFC)\n");
        if (!ba.isEnabled()) {
            btStatusTv.setText("BT OFF - Press 'Pair Phone' to enable");
            btStatusTv.setTextColor(0xFFF87171);
        } else if (NfcBtService.isBtConnected()) {
            btStatusTv.setText("LINKED: " + NfcBtService.getConnectedPeerName());
            btStatusTv.setTextColor(C_GREEN);
        } else {
            btStatusTv.setText(NfcBtService.isBtListening() ? "BT SPP Ready (Waiting for Poco F5)" : "Starting BT Server...");
            btStatusTv.setTextColor(C_ORANGE);
        }

        sb.append("\nPaired Android Devices:\n");
        try {
            Set<BluetoothDevice> devs = ba.getBondedDevices();
            if (devs == null || devs.isEmpty()) {
                sb.append("  (None - press 'Pair Phone' and connect from Poco F5)");
            } else {
            if (devs != null) {
                for (BluetoothDevice d : devs) {
                    String dn = d.getName() != null ? d.getName() : "Unknown";
                    sb.append("  \u2022 ").append(dn).append(" [").append(d.getAddress()).append("]\n");
                }
            }
            }
        } catch (Exception ignored) {}
        btPeersTv.setText(sb.toString());
    }

    private void toast(String s) {
        Toast.makeText(this, s, Toast.LENGTH_SHORT).show();
    }

    @Override
    public boolean dispatchKeyEvent(KeyEvent ev) {
        if (ev.getAction() == KeyEvent.ACTION_DOWN) {
            int kc = ev.getKeyCode();
            View cf = getCurrentFocus();
            boolean typing = (cf == customTextEt || cf == customUidEt || cf == apduEt);
            if (!typing) {
                if (kc == KeyEvent.KEYCODE_1) { switchTab(0); return true; }
                if (kc == KeyEvent.KEYCODE_2) { switchTab(1); return true; }
                if (kc == KeyEvent.KEYCODE_3) { switchTab(2); return true; }
                if (kc == KeyEvent.KEYCODE_4) { switchTab(3); return true; }
                if (kc == KeyEvent.KEYCODE_0) {
                    sendCmd("STOP");
                    rfMode = "IDLE";
                    updateStatusBadge();
                    updateReadPaneState();
                    toast("RF Stopped");
                    return true;
                }
                if (kc == KeyEvent.KEYCODE_STAR || kc == KeyEvent.KEYCODE_MENU) {
                    if (curTab == 0 && lastScanned != null) { promptSaveLast(); return true; }
                    if (curTab == 1 && selSaved >= 0 && selSaved < savedItems.size()) {
                        showSavedOptions(savedItems.get(selSaved));
                        return true;
                    }
                }
                if (curTab == 0 && (kc == KeyEvent.KEYCODE_DPAD_CENTER || kc == KeyEvent.KEYCODE_ENTER)) {
                    if ("IDLE".equals(rfMode) && lastScanned == null) { startScan(); return true; }
                }
            }
            if (kc == KeyEvent.KEYCODE_BACK && !"IDLE".equals(rfMode)) {
                sendCmd("STOP");
                rfMode = "IDLE";
                updateStatusBadge();
                if (curTab == 0) updateReadPaneState();
                return true;
            }
        }
        return super.dispatchKeyEvent(ev);
    }

    class SavedAdapter extends BaseAdapter {
        @Override public int getCount() { return savedItems.size(); }
        @Override public Object getItem(int p) { return savedItems.get(p); }
        @Override public long getItemId(int p) { return p; }
        @Override
        public View getView(int p, View cv, ViewGroup parent) {
            LinearLayout row;
            TextView t1, t2;
            if (cv == null) {
                row = new LinearLayout(NfcActivity.this);
                row.setOrientation(LinearLayout.VERTICAL);
                row.setPadding(6, 5, 6, 5);
                t1 = new TextView(NfcActivity.this);
                t1.setTextSize(10f);
                t1.setTypeface(Typeface.DEFAULT_BOLD);
                t1.setMaxLines(1);
                t1.setEllipsize(TextUtils.TruncateAt.END);
                row.addView(t1);
                t2 = new TextView(NfcActivity.this);
                t2.setTextSize(8.5f);
                t2.setMaxLines(1);
                t2.setEllipsize(TextUtils.TruncateAt.END);
                row.addView(t2);
            } else {
                row = (LinearLayout) cv;
                t1 = (TextView) row.getChildAt(0);
                t2 = (TextView) row.getChildAt(1);
            }
            TagRecord tr = savedItems.get(p);
            boolean sel = (p == selSaved) && savedList.hasFocus();
            GradientDrawable bg = new GradientDrawable();
            bg.setColor(sel ? 0xFF281808 : C_SURFACE);
            if (sel) bg.setStroke(2, C_ORANGE);
            row.setBackground(bg);
            t1.setTextColor(Color.WHITE);
            t2.setTextColor(sel ? C_ORANGE : C_MUTED);
            t1.setText(tr.name + "  [" + tr.uid + "]");
            t2.setText(tr.tech + (tr.ndefText.length() > 0 ? (" | " + tr.ndefText) : (" | SAK:" + tr.sak)));
            return row;
        }
    }
}
"""


def _gen_nfc_icon_png(size: int = 96) -> bytes:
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
            rx = x - cx
            ry = y - cy
            d = math.hypot(rx, ry)
            arc = (rx > -4) and (
                (abs(d - w * 0.14) < 3.0)
                or (abs(d - w * 0.24) < 3.0)
                or (abs(d - w * 0.34) < 3.0)
            ) and abs(ry) < abs(rx) * 1.1 + 4
            chip = (abs(x - (cx - w * 0.14)) < w * 0.08) and (abs(ry) < w * 0.13)
            if arc or chip:
                row.extend((255, 255, 255, 255))
            else:
                row.extend((255, 130, 0, 255))  # Flipper Zero signature orange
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


def _gen_nfc_stat_icon_png(size: int = 48) -> bytes:
    """Monochrome white-on-transparent bold 'N' + NFC wave status bar icon."""
    w = h = size
    rows = []
    for y in range(h):
        row = bytearray([0])
        for x in range(w):
            # Left vertical stem + right vertical stem + diagonal forming clear 'N'
            nx0, nx1 = w * 0.14, w * 0.50
            ny0, ny1 = h * 0.20, h * 0.80
            in_y = (ny0 <= y <= ny1)
            stem_l = in_y and (abs(x - nx0) <= w * 0.065)
            stem_r = in_y and (abs(x - nx1) <= w * 0.065)
            t = (y - ny0) / max(1.0, (ny1 - ny0))
            diag_x = nx0 + t * (nx1 - nx0)
            diag = in_y and (abs(x - diag_x) <= w * 0.065)
            # Two NFC waves to the right of the N
            dx, dy = x - w * 0.52, y - h * 0.50
            d = math.hypot(dx, dy)
            waves = (dx > 0) and abs(dy) <= dx * 1.15 and (
                abs(d - w * 0.19) <= 2.3 or abs(d - w * 0.34) <= 2.3
            )
            if stem_l or stem_r or diag or waves:
                row.extend((255, 255, 255, 255))
            else:
                row.extend((0, 0, 0, 0))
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


def build_nfc_apk(compile_fn: Callable) -> str:
    res = {
        "mipmap-xhdpi/ic_launcher.png": _gen_nfc_icon_png(96),
        "drawable-xhdpi/ic_stat_nfc.png": _gen_nfc_stat_icon_png(48),
    }
    return compile_fn(
        "F50YNfc",
        os.path.join("com", "f50y", "nfc"),
        NFC_MANIFEST,
        {
            "NfcActivity.java": NFC_ACTIVITY_JAVA,
            "NfcBtService.java": NFC_BT_SERVICE_JAVA,
            "BootReceiver.java": BOOT_RECEIVER_JAVA,
        },
        res_files=res,
    )


if __name__ == "__main__":
    import f50y_android_apps as apps_builder
    print(build_nfc_apk(apps_builder.compile_apk))
