# -*- coding: utf-8 -*-
"""
Builds F50Y Flipper Companion APK (com.f50y.nfc.companion) for modern Android phones (e.g. Poco F5).
Connects over Bluetooth RFCOMM SPP (with optional Wi-Fi LAN fallback) to JioPhone F50Y's NfcBtService
to remotely operate F50Y's NXP NQ330 NFC chip (Scan, Emulate, Write, Clone UID, Detect Reader, Raw APDU)
and sync/save Flipper Zero .nfc + .json files directly on the Android phone.
"""

import os
import sys
from typing import Callable

ROOT = os.path.dirname(os.path.abspath(__file__))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
import f50y_nfc_app

COMPANION_MANIFEST = """<?xml version="1.0" encoding="utf-8"?>
<manifest xmlns:android="http://schemas.android.com/apk/res/android"
    package="com.f50y.nfc.companion"
    android:versionCode="1"
    android:versionName="1.0">
    <uses-sdk android:minSdkVersion="21" android:targetSdkVersion="33" />
    <uses-permission android:name="android.permission.INTERNET" />
    <uses-permission android:name="android.permission.VIBRATE" />
    <uses-permission android:name="android.permission.BLUETOOTH" />
    <uses-permission android:name="android.permission.BLUETOOTH_ADMIN" />
    <uses-permission android:name="android.permission.BLUETOOTH_CONNECT" />
    <uses-permission
        android:name="android.permission.BLUETOOTH_SCAN"
        android:usesPermissionFlags="neverForLocation" />
    <uses-permission android:name="android.permission.ACCESS_FINE_LOCATION" android:maxSdkVersion="30" />
    <uses-permission android:name="android.permission.ACCESS_COARSE_LOCATION" android:maxSdkVersion="30" />
    <uses-permission android:name="android.permission.WRITE_EXTERNAL_STORAGE" android:maxSdkVersion="32" />
    <uses-permission android:name="android.permission.READ_EXTERNAL_STORAGE" android:maxSdkVersion="32" />

    <application
        android:label="F50Y Flipper"
        android:icon="@mipmap/ic_launcher"
        android:theme="@android:style/Theme.Material.NoActionBar">
        <activity
            android:name=".CompanionActivity"
            android:label="F50Y Flipper"
            android:exported="true"
            android:windowSoftInputMode="adjustResize">
            <intent-filter>
                <action android:name="android.intent.action.MAIN" />
                <category android:name="android.intent.category.LAUNCHER" />
            </intent-filter>
        </activity>
    </application>
</manifest>
"""

COMPANION_ACTIVITY_JAVA = r"""package com.f50y.nfc.companion;

import android.Manifest;
import android.app.Activity;
import android.app.AlertDialog;
import android.bluetooth.BluetoothAdapter;
import android.bluetooth.BluetoothDevice;
import android.bluetooth.BluetoothSocket;
import android.content.BroadcastReceiver;
import android.content.ClipData;
import android.content.ClipboardManager;
import android.content.ContentResolver;
import android.content.ContentValues;
import android.content.Context;
import android.content.DialogInterface;
import android.content.Intent;
import android.content.IntentFilter;
import android.content.pm.PackageManager;
import android.graphics.Bitmap;
import android.graphics.Canvas;
import android.graphics.Color;
import android.graphics.Paint;
import android.graphics.RectF;
import android.graphics.Typeface;
import android.graphics.drawable.BitmapDrawable;
import android.graphics.drawable.Drawable;
import android.graphics.drawable.GradientDrawable;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.Environment;
import android.os.Handler;
import android.os.Looper;
import android.os.Vibrator;
import android.provider.MediaStore;
import android.provider.Settings;
import android.text.TextUtils;
import android.view.Gravity;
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
import java.io.BufferedReader;
import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.InputStreamReader;
import java.io.OutputStream;
import java.net.InetSocketAddress;
import java.net.Socket;
import java.text.SimpleDateFormat;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Comparator;
import java.util.Date;
import java.util.List;
import java.util.Locale;
import java.util.Random;
import java.util.Set;
import java.util.UUID;

public class CompanionActivity extends Activity {
    private static final UUID SPP_UUID = UUID.fromString("00001101-0000-1000-8000-00805F9B34FB");
    private static final String F50Y_DEFAULT_MAC = "00:02:00:7A:0E:9A";

    private static final int C_BG = 0xFF090D14;
    private static final int C_SURFACE = 0xFF111827;
    private static final int C_CARD = 0xFF162032;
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
    private int curTab = 0; // 0=Scan, 1=Emulate, 2=Files, 3=Tools
    private String rfMode = "IDLE";
    private int scanDots = 0;
    private int txHits = 0;

    // Transport state (Bluetooth primary + LAN optional)
    private volatile boolean connected = false;
    private volatile boolean btConnecting = false;
    private volatile String peerLabel = "Not Linked";
    private volatile int f50yBattery = -1;
    private volatile int f50yCharging = 0;
    private volatile BluetoothSocket btSock;
    private volatile Socket lanSock;
    private volatile OutputStream linkOut;
    private volatile boolean closing = false;
    private String lastLanIp = "192.168.1.137";

    // Header UI
    private TextView linkPillTv, batPillTv, chipInfoTv;
    private Button btnPairLink;

    // Bottom Navigation Tabs
    private final TextView[] navTabs = new TextView[4];
    private LinearLayout pageScan, pageEmulate, pageFiles, pageTools;

    // Page 0: Clean Scanner
    private LinearLayout scanIdleBox, scanActiveBox, scanResultBox;
    private TextView scanPulseTv, resTechTv, resUidTv, resMetaTv, resDataTv;
    private TagRecord lastScanned = null;

    // Page 1: Emulate
    private EditText emuNameEt, emuUidEt, emuTextEt;
    private String selectedSak = "20";
    private final Button[] sakPills = new Button[3];
    private Button btnEmuToggle;
    private TextView emuLogTv;

    // Page 2: Saved Library (Phone vs F50Y)
    private int fileSource = 0; // 0 = This Phone, 1 = JioPhone F50Y
    private Button btnSrcPhone, btnSrcF50Y;
    private ListView fileListView;
    private FilesAdapter filesAdapter;
    private final List<TagRecord> phoneFiles = new ArrayList<TagRecord>();
    private final List<TagRecord> remoteFiles = new ArrayList<TagRecord>();
    private TextView fileEmptyTv;

    // Page 3: Lab Tools
    private EditText labWriteEt, labCloneUidEt, labApduEt;
    private Button btnLabDetect;
    private TextView labOutTv;

    // Discovery dialog state
    private final List<BluetoothDevice> foundDevices = new ArrayList<BluetoothDevice>();
    private Runnable onBtFoundHook = null;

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

    private final Runnable autoReconnectTask = new Runnable() {
        @Override
        public void run() {
            if (!closing) {
                if (!connected && !btConnecting) {
                    autoConnectPreferredF50Y();
                } else if (connected) {
                    // Lightweight keepalive & live battery sync
                    OutputStream out = linkOut;
                    if (out != null) {
                        new Thread(new Runnable() {
                            @Override public void run() {
                                try {
                                    OutputStream o = linkOut;
                                    if (o != null) { o.write("PING\n".getBytes("UTF-8")); o.flush(); }
                                } catch (Exception ignored) {}
                            }
                        }).start();
                    }
                }
                ui.postDelayed(this, connected ? 12000L : 4000L);
            }
        }
    };

    private final BroadcastReceiver btRx = new BroadcastReceiver() {
        @Override
        public void onReceive(Context context, Intent intent) {
            if (intent == null) return;
            String act = intent.getAction();
            if (BluetoothAdapter.ACTION_STATE_CHANGED.equals(act)) {
                int st = intent.getIntExtra(BluetoothAdapter.EXTRA_STATE, -1);
                if (st == BluetoothAdapter.STATE_ON && !connected && !btConnecting) {
                    ui.postDelayed(new Runnable() {
                        @Override public void run() { autoConnectPreferredF50Y(); }
                    }, 500L);
                } else if (st == BluetoothAdapter.STATE_OFF) {
                    disconnectLink();
                    peerLabel = "Bluetooth OFF";
                    updateLinkBadge();
                }
            } else if (BluetoothDevice.ACTION_FOUND.equals(act)) {
                BluetoothDevice dev = intent.getParcelableExtra(BluetoothDevice.EXTRA_DEVICE);
                if (dev != null) {
                    boolean exists = false;
                    for (BluetoothDevice x : foundDevices) {
                        if (x.getAddress().equals(dev.getAddress())) { exists = true; break; }
                    }
                    if (!exists) {
                        foundDevices.add(dev);
                        if (onBtFoundHook != null) onBtFoundHook.run();
                    }
                }
            } else if (BluetoothDevice.ACTION_BOND_STATE_CHANGED.equals(act)) {
                BluetoothDevice dev = intent.getParcelableExtra(BluetoothDevice.EXTRA_DEVICE);
                int state = intent.getIntExtra(BluetoothDevice.EXTRA_BOND_STATE, -1);
                if (dev != null && state == BluetoothDevice.BOND_BONDED) {
                    toast("Paired with " + safeBtName(dev));
                    connectBluetooth(dev);
                }
            }
        }
    };

    private int dp(int v) {
        return Math.round(v * getResources().getDisplayMetrics().density);
    }

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        if (Build.VERSION.SDK_INT >= 21) {
            getWindow().setStatusBarColor(0xFF090D14);
            getWindow().setNavigationBarColor(0xFF0F1623);
        }

        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setBackgroundColor(C_BG);
        root.setFitsSystemWindows(true);

        // --- Header Card ---
        LinearLayout header = new LinearLayout(this);
        header.setOrientation(LinearLayout.VERTICAL);
        header.setBackgroundColor(0xFF0F1623);
        header.setPadding(dp(14), dp(12), dp(14), dp(10));

        LinearLayout hRow = new LinearLayout(this);
        hRow.setOrientation(LinearLayout.HORIZONTAL);
        hRow.setGravity(Gravity.CENTER_VERTICAL);

        ImageView icon = new ImageView(this);
        icon.setImageDrawable(drawFlipperLogo());
        LinearLayout.LayoutParams ilp = new LinearLayout.LayoutParams(dp(36), dp(36));
        ilp.setMargins(0, 0, dp(12), 0);
        hRow.addView(icon, ilp);

        LinearLayout titles = new LinearLayout(this);
        titles.setOrientation(LinearLayout.VERTICAL);
        TextView brand = new TextView(this);
        brand.setText("F50Y FLIPPER");
        brand.setTextColor(C_ORANGE);
        brand.setTextSize(15.5f);
        brand.setTypeface(Typeface.DEFAULT_BOLD);
        titles.addView(brand);

        chipInfoTv = new TextView(this);
        chipInfoTv.setText("NQ330 NFC Companion");
        chipInfoTv.setTextColor(C_MUTED);
        chipInfoTv.setTextSize(11.5f);
        titles.addView(chipInfoTv);
        hRow.addView(titles, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));

        btnPairLink = makeBtn("Bluetooth", C_ORANGE, 12f, new View.OnClickListener() {
            @Override public void onClick(View v) { showConnectSheet(); }
        });
        hRow.addView(btnPairLink, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, dp(38)));
        header.addView(hRow);

        // Live link + remote battery badge row
        LinearLayout sRow = new LinearLayout(this);
        sRow.setOrientation(LinearLayout.HORIZONTAL);
        sRow.setGravity(Gravity.CENTER_VERTICAL);
        sRow.setPadding(0, dp(10), 0, 0);
        linkPillTv = new TextView(this);
        linkPillTv.setTextSize(12f);
        linkPillTv.setTypeface(Typeface.DEFAULT_BOLD);
        linkPillTv.setPadding(dp(10), dp(5), dp(10), dp(5));
        sRow.addView(linkPillTv, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));

        batPillTv = new TextView(this);
        batPillTv.setTextSize(12f);
        batPillTv.setTypeface(Typeface.DEFAULT_BOLD);
        batPillTv.setPadding(dp(10), dp(5), dp(10), dp(5));
        batPillTv.setVisibility(View.GONE);
        LinearLayout.LayoutParams blp = new LinearLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        blp.setMargins(dp(8), 0, 0, 0);
        sRow.addView(batPillTv, blp);

        header.addView(sRow);

        root.addView(header);

        // --- Center Viewport ---
        FrameLayout center = new FrameLayout(this);
        buildScanPage();
        buildEmulatePage();
        buildFilesPage();
        buildToolsPage();
        center.addView(pageScan);
        center.addView(pageEmulate);
        center.addView(pageFiles);
        center.addView(pageTools);
        root.addView(center, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, 0, 1f));

        // --- Bottom Nav Bar ---
        LinearLayout navBar = new LinearLayout(this);
        navBar.setOrientation(LinearLayout.HORIZONTAL);
        navBar.setBackgroundColor(0xFF0F1623);
        navBar.setPadding(dp(8), dp(8), dp(8), dp(10));
        String[] labels = { "Scan", "Emulate", "Files", "Tools" };
        for (int i = 0; i < 4; i++) {
            final int idx = i;
            TextView tv = new TextView(this);
            tv.setText(labels[i]);
            tv.setTextSize(13f);
            tv.setTypeface(Typeface.DEFAULT_BOLD);
            tv.setGravity(Gravity.CENTER);
            tv.setPadding(dp(4), dp(10), dp(4), dp(10));
            tv.setOnClickListener(new View.OnClickListener() {
                @Override public void onClick(View v) { switchTab(idx); }
            });
            LinearLayout.LayoutParams nlp = new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f);
            nlp.setMargins(dp(3), 0, dp(3), 0);
            navBar.addView(tv, nlp);
            navTabs[i] = tv;
        }
        root.addView(navBar);

        setContentView(root);
        switchTab(0);
        updateLinkBadge();
        reloadPhoneFiles();
        tryEnableBtAndAutoConnect();
        ui.postDelayed(autoReconnectTask, 1500L);
    }

    @Override
    protected void onResume() {
        super.onResume();
        IntentFilter f = new IntentFilter();
        f.addAction(BluetoothDevice.ACTION_FOUND);
        f.addAction(BluetoothDevice.ACTION_BOND_STATE_CHANGED);
        f.addAction(BluetoothAdapter.ACTION_STATE_CHANGED);
        registerReceiver(btRx, f);
        if (!connected && !btConnecting) autoConnectPreferredF50Y();
    }

    @Override
    protected void onPause() {
        super.onPause();
        try { unregisterReceiver(btRx); } catch (Exception ignored) {}
    }

    @Override
    protected void onDestroy() {
        closing = true;
        ui.removeCallbacks(autoReconnectTask);
        disconnectLink();
        super.onDestroy();
    }

    private void buildScanPage() {
        pageScan = new LinearLayout(this);
        pageScan.setOrientation(LinearLayout.VERTICAL);
        pageScan.setPadding(dp(16), dp(16), dp(16), dp(16));

        // State 1: Idle launcher (zero noise)
        scanIdleBox = new LinearLayout(this);
        scanIdleBox.setOrientation(LinearLayout.VERTICAL);
        scanIdleBox.setGravity(Gravity.CENTER);
        ImageView bigWave = new ImageView(this);
        bigWave.setImageDrawable(drawFlipperLogo());
        LinearLayout.LayoutParams wlp = new LinearLayout.LayoutParams(dp(96), dp(96));
        wlp.setMargins(0, 0, 0, dp(24));
        scanIdleBox.addView(bigWave, wlp);

        Button btnScan = makeBtn("SCAN NFC ON F50Y", C_ORANGE, 15f, new View.OnClickListener() {
            @Override public void onClick(View v) { startRemoteScan(); }
        });
        scanIdleBox.addView(btnScan, new LinearLayout.LayoutParams(dp(240), dp(54)));
        pageScan.addView(scanIdleBox, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));

        // State 2: Active Scanning -> ONLY clean "Scanning..." text!
        scanActiveBox = new LinearLayout(this);
        scanActiveBox.setOrientation(LinearLayout.VERTICAL);
        scanActiveBox.setGravity(Gravity.CENTER);
        scanActiveBox.setVisibility(View.GONE);
        scanPulseTv = new TextView(this);
        scanPulseTv.setText("Scanning...");
        scanPulseTv.setTextColor(C_ORANGE);
        scanPulseTv.setTextSize(26f);
        scanPulseTv.setTypeface(Typeface.DEFAULT_BOLD);
        scanPulseTv.setGravity(Gravity.CENTER);
        scanActiveBox.addView(scanPulseTv);

        Button btnStopScan = makeBtn("Stop", 0xFF334155, 13f, new View.OnClickListener() {
            @Override public void onClick(View v) { stopRemoteRf(); }
        });
        LinearLayout.LayoutParams slp = new LinearLayout.LayoutParams(dp(130), dp(42));
        slp.setMargins(0, dp(28), 0, 0);
        scanActiveBox.addView(btnStopScan, slp);
        pageScan.addView(scanActiveBox, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));

        // State 3: Result Sheet
        scanResultBox = new LinearLayout(this);
        scanResultBox.setOrientation(LinearLayout.VERTICAL);
        scanResultBox.setVisibility(View.GONE);

        ScrollView sc = new ScrollView(this);
        LinearLayout card = new LinearLayout(this);
        card.setOrientation(LinearLayout.VERTICAL);
        card.setPadding(dp(16), dp(14), dp(16), dp(14));
        GradientDrawable cBg = new GradientDrawable();
        cBg.setColor(C_SURFACE);
        cBg.setCornerRadius(dp(14));
        cBg.setStroke(dp(2), C_ORANGE);
        card.setBackground(cBg);

        resTechTv = new TextView(this);
        resTechTv.setTextColor(C_ORANGE);
        resTechTv.setTextSize(14f);
        resTechTv.setTypeface(Typeface.DEFAULT_BOLD);
        card.addView(resTechTv);

        resUidTv = new TextView(this);
        resUidTv.setTextColor(Color.WHITE);
        resUidTv.setTextSize(20f);
        resUidTv.setTypeface(Typeface.MONOSPACE, Typeface.BOLD);
        resUidTv.setPadding(0, dp(6), 0, dp(4));
        card.addView(resUidTv);

        resMetaTv = new TextView(this);
        resMetaTv.setTextColor(C_CYAN);
        resMetaTv.setTextSize(13f);
        resMetaTv.setPadding(0, dp(2), 0, dp(10));
        card.addView(resMetaTv);

        resDataTv = new TextView(this);
        resDataTv.setTextColor(0xFFE2E8F0);
        resDataTv.setTextSize(12.5f);
        resDataTv.setTypeface(Typeface.MONOSPACE);
        card.addView(resDataTv);

        sc.addView(card);
        scanResultBox.addView(sc, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, 0, 1f));

        LinearLayout aRow1 = new LinearLayout(this);
        aRow1.setOrientation(LinearLayout.HORIZONTAL);
        aRow1.setPadding(0, dp(10), 0, 0);
        Button bSavePhone = makeBtn("Save on Phone", 0xFF0D9488, 13f, new View.OnClickListener() {
            @Override public void onClick(View v) { promptSaveTag(lastScanned, true, false); }
        });
        Button bSaveF50Y = makeBtn("Save on F50Y", 0xFF2563EB, 13f, new View.OnClickListener() {
            @Override public void onClick(View v) { promptSaveTag(lastScanned, false, true); }
        });
        aRow1.addView(bSavePhone, new LinearLayout.LayoutParams(0, dp(46), 1f));
        LinearLayout.LayoutParams p1 = new LinearLayout.LayoutParams(0, dp(46), 1f); p1.setMargins(dp(8), 0, 0, 0);
        aRow1.addView(bSaveF50Y, p1);
        scanResultBox.addView(aRow1);

        LinearLayout aRow2 = new LinearLayout(this);
        aRow2.setOrientation(LinearLayout.HORIZONTAL);
        aRow2.setPadding(0, dp(8), 0, 0);
        Button bEmu = makeBtn("Emulate on F50Y", C_ORANGE, 13f, new View.OnClickListener() {
            @Override public void onClick(View v) { if (lastScanned != null) startEmulateOnF50y(lastScanned); }
        });
        Button bRescan = makeBtn("Scan Again", 0xFF334155, 13f, new View.OnClickListener() {
            @Override public void onClick(View v) { startRemoteScan(); }
        });
        aRow2.addView(bEmu, new LinearLayout.LayoutParams(0, dp(46), 1.3f));
        LinearLayout.LayoutParams p2 = new LinearLayout.LayoutParams(0, dp(46), 1f); p2.setMargins(dp(8), 0, 0, 0);
        aRow2.addView(bRescan, p2);
        scanResultBox.addView(aRow2);

        pageScan.addView(scanResultBox, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));
    }

    private void buildEmulatePage() {
        pageEmulate = new LinearLayout(this);
        pageEmulate.setOrientation(LinearLayout.VERTICAL);
        pageEmulate.setVisibility(View.GONE);
        ScrollView sc = new ScrollView(this);
        LinearLayout box = new LinearLayout(this);
        box.setOrientation(LinearLayout.VERTICAL);
        box.setPadding(dp(16), dp(14), dp(16), dp(16));

        box.addView(label("Card Label"));
        emuNameEt = input("F50Y Pass");
        box.addView(emuNameEt);

        box.addView(label("Custom UID (4B / 7B Hex)"));
        LinearLayout uRow = new LinearLayout(this);
        uRow.setOrientation(LinearLayout.HORIZONTAL);
        emuUidEt = input("04F50A01223344");
        emuUidEt.setTypeface(Typeface.MONOSPACE);
        Button bRand = makeBtn("Random", 0xFF334155, 12f, new View.OnClickListener() {
            @Override public void onClick(View v) {
                byte[] u = new byte[7];
                new Random().nextBytes(u);
                u[0] = 0x04;
                emuUidEt.setText(toHex(u));
            }
        });
        uRow.addView(emuUidEt, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));
        LinearLayout.LayoutParams rlp = new LinearLayout.LayoutParams(dp(92), dp(44)); rlp.setMargins(dp(8), 0, 0, 0);
        uRow.addView(bRand, rlp);
        box.addView(uRow);

        box.addView(label("Tag Profile (SAK)"));
        LinearLayout sakRow = new LinearLayout(this);
        sakRow.setOrientation(LinearLayout.HORIZONTAL);
        final String[] saks = { "20", "08", "00" };
        final String[] sakNames = { "20 ISO-DEP", "08 MIFARE", "00 NTAG" };
        for (int i = 0; i < 3; i++) {
            final int k = i;
            sakPills[i] = makeBtn(sakNames[i], i == 0 ? C_ORANGE : C_CARD, 12f, new View.OnClickListener() {
                @Override public void onClick(View v) {
                    selectedSak = saks[k];
                    refreshSakPills();
                }
            });
            LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(0, dp(40), 1f);
            if (i > 0) lp.setMargins(dp(6), 0, 0, 0);
            sakRow.addView(sakPills[i], lp);
        }
        box.addView(sakRow);

        box.addView(label("NDEF Payload (Text or https:// URL)"));
        emuTextEt = input("https://github.com/AprajitSarkar");
        box.addView(emuTextEt);

        btnEmuToggle = makeBtn("START EMULATION ON F50Y", C_ORANGE, 14f, new View.OnClickListener() {
            @Override public void onClick(View v) {
                if ("TX".equals(rfMode)) stopRemoteRf();
                else startEmulateOnF50y(buildCustomEmuRecord());
            }
        });
        LinearLayout.LayoutParams elp = new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, dp(52));
        elp.setMargins(0, dp(14), 0, dp(10));
        box.addView(btnEmuToggle, elp);

        emuLogTv = new TextView(this);
        emuLogTv.setBackgroundColor(C_SURFACE);
        emuLogTv.setTextColor(C_CYAN);
        emuLogTv.setTextSize(12.5f);
        emuLogTv.setTypeface(Typeface.MONOSPACE);
        emuLogTv.setPadding(dp(12), dp(12), dp(12), dp(12));
        emuLogTv.setText("Ready for hardware RF emulation.");
        box.addView(emuLogTv);

        sc.addView(box);
        pageEmulate.addView(sc, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));
        refreshSakPills();
    }

    private void buildFilesPage() {
        pageFiles = new LinearLayout(this);
        pageFiles.setOrientation(LinearLayout.VERTICAL);
        pageFiles.setVisibility(View.GONE);
        pageFiles.setPadding(dp(12), dp(12), dp(12), dp(8));

        LinearLayout srcRow = new LinearLayout(this);
        srcRow.setOrientation(LinearLayout.HORIZONTAL);
        btnSrcPhone = makeBtn("Saved on This Phone", C_ORANGE, 13f, new View.OnClickListener() {
            @Override public void onClick(View v) { fileSource = 0; refreshFilesUi(); }
        });
        btnSrcF50Y = makeBtn("Saved on JioPhone F50Y", C_CARD, 13f, new View.OnClickListener() {
            @Override public void onClick(View v) {
                fileSource = 1;
                refreshFilesUi();
                if (connected) sendRemoteCmd("LIST_FILES");
            }
        });
        srcRow.addView(btnSrcPhone, new LinearLayout.LayoutParams(0, dp(42), 1f));
        LinearLayout.LayoutParams p1 = new LinearLayout.LayoutParams(0, dp(42), 1f); p1.setMargins(dp(8), 0, 0, 0);
        srcRow.addView(btnSrcF50Y, p1);
        pageFiles.addView(srcRow);

        FrameLayout wrap = new FrameLayout(this);
        fileListView = new ListView(this);
        fileListView.setBackgroundColor(C_BG);
        fileListView.setDividerHeight(dp(6));
        fileListView.setDivider(null);
        filesAdapter = new FilesAdapter();
        fileListView.setAdapter(filesAdapter);
        fileListView.setOnItemClickListener(new AdapterView.OnItemClickListener() {
            @Override public void onItemClick(AdapterView<?> p, View v, int pos, long id) {
                List<TagRecord> active = (fileSource == 0) ? phoneFiles : remoteFiles;
                if (pos >= 0 && pos < active.size()) showFileActions(active.get(pos), fileSource == 0);
            }
        });
        wrap.addView(fileListView);

        fileEmptyTv = new TextView(this);
        fileEmptyTv.setTextColor(C_MUTED);
        fileEmptyTv.setTextSize(14f);
        fileEmptyTv.setGravity(Gravity.CENTER);
        fileEmptyTv.setText("No saved .nfc cards yet.\nScan a card via F50Y and tap Save.");
        wrap.addView(fileEmptyTv);

        LinearLayout.LayoutParams wlp = new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, 0, 1f);
        wlp.setMargins(0, dp(10), 0, 0);
        pageFiles.addView(wrap, wlp);
    }

    private void buildToolsPage() {
        pageTools = new LinearLayout(this);
        pageTools.setOrientation(LinearLayout.VERTICAL);
        pageTools.setVisibility(View.GONE);
        ScrollView sc = new ScrollView(this);
        LinearLayout box = new LinearLayout(this);
        box.setOrientation(LinearLayout.VERTICAL);
        box.setPadding(dp(16), dp(14), dp(16), dp(16));

        box.addView(label("1. Reader Sniffer (Detect Terminal)"));
        btnLabDetect = makeBtn("START DETECT READER ON F50Y", 0xFFDB2777, 13.5f, new View.OnClickListener() {
            @Override public void onClick(View v) {
                if ("DETECT".equals(rfMode)) stopRemoteRf();
                else {
                    sendRemoteCmd("DETECT_START");
                    labOutTv.setText("Detect Reader active on F50Y — hold F50Y near reader...");
                }
            }
        });
        box.addView(btnLabDetect, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, dp(46)));

        box.addView(label("2. Write NDEF onto Type-2 Tag"));
        labWriteEt = input("https://github.com/AprajitSarkar");
        box.addView(labWriteEt);
        Button btnW = makeBtn("Write to Tag (F50Y)", 0xFF0D9488, 13.5f, new View.OnClickListener() {
            @Override public void onClick(View v) {
                String hex = toHex(buildNdefPayload(labWriteEt.getText().toString()));
                sendRemoteCmd("WRITE_START " + hex);
                labOutTv.setText("Hold blank NTAG/Ultralight tag on F50Y back...");
            }
        });
        LinearLayout.LayoutParams wlp = new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, dp(44));
        wlp.setMargins(0, dp(6), 0, 0);
        box.addView(btnW, wlp);

        box.addView(label("3. Clone UID (Gen2 / Magic Tag)"));
        labCloneUidEt = input("04F50A01223344");
        labCloneUidEt.setTypeface(Typeface.MONOSPACE);
        box.addView(labCloneUidEt);
        Button btnC = makeBtn("Clone UID onto Tag (F50Y)", 0xFF7C3AED, 13.5f, new View.OnClickListener() {
            @Override public void onClick(View v) {
                String uid = labCloneUidEt.getText().toString().replaceAll("[^0-9A-Fa-f]", "").toUpperCase(Locale.US);
                if (uid.length() != 8 && uid.length() != 14) { toast("Enter 4B (8 hex) or 7B (14 hex) UID"); return; }
                sendRemoteCmd("CLONE_UID " + uid);
                labOutTv.setText("Hold writable Magic/UID card on F50Y...");
            }
        });
        LinearLayout.LayoutParams clp = new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, dp(44));
        clp.setMargins(0, dp(6), 0, 0);
        box.addView(btnC, clp);

        box.addView(label("4. Raw APDU Console"));
        labApduEt = input("00A404000E325041592E5359532E444446303100");
        labApduEt.setTypeface(Typeface.MONOSPACE);
        box.addView(labApduEt);
        LinearLayout aRow = new LinearLayout(this);
        aRow.setOrientation(LinearLayout.HORIZONTAL);
        aRow.setPadding(0, dp(6), 0, 0);
        Button bSendA = makeBtn("Send APDU (F50Y)", 0xFF2563EB, 13f, new View.OnClickListener() {
            @Override public void onClick(View v) {
                String hex = labApduEt.getText().toString().replaceAll("[^0-9A-Fa-f]", "").toUpperCase(Locale.US);
                sendRemoteCmd("APDU_START " + hex);
                labOutTv.setText("Hold ISO-DEP card on F50Y to transmit APDU...");
            }
        });
        Button bPp = makeBtn("EMV PPSE", 0xFF334155, 12f, new View.OnClickListener() {
            @Override public void onClick(View v) { labApduEt.setText("00A404000E325041592E5359532E444446303100"); }
        });
        Button bNd = makeBtn("NDEF AID", 0xFF334155, 12f, new View.OnClickListener() {
            @Override public void onClick(View v) { labApduEt.setText("00A4040007D276000085010100"); }
        });
        aRow.addView(bSendA, new LinearLayout.LayoutParams(0, dp(44), 1.4f));
        LinearLayout.LayoutParams ap1 = new LinearLayout.LayoutParams(0, dp(44), 0.9f); ap1.setMargins(dp(6), 0, 0, 0);
        aRow.addView(bPp, ap1);
        LinearLayout.LayoutParams ap2 = new LinearLayout.LayoutParams(0, dp(44), 0.9f); ap2.setMargins(dp(6), 0, 0, 0);
        aRow.addView(bNd, ap2);
        box.addView(aRow);

        labOutTv = new TextView(this);
        labOutTv.setBackgroundColor(C_SURFACE);
        labOutTv.setTextColor(C_CYAN);
        labOutTv.setTextSize(12.5f);
        labOutTv.setTypeface(Typeface.MONOSPACE);
        labOutTv.setPadding(dp(12), dp(12), dp(12), dp(12));
        labOutTv.setText("Lab output will appear here.");
        LinearLayout.LayoutParams llp = new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        llp.setMargins(0, dp(12), 0, 0);
        box.addView(labOutTv, llp);

        sc.addView(box);
        pageTools.addView(sc, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));
    }

    private TextView label(String t) {
        TextView tv = new TextView(this);
        tv.setText(t);
        tv.setTextColor(C_MUTED);
        tv.setTextSize(12.5f);
        tv.setTypeface(Typeface.DEFAULT_BOLD);
        tv.setPadding(0, dp(10), 0, dp(4));
        return tv;
    }

    private EditText input(String def) {
        EditText et = new EditText(this);
        et.setText(def);
        et.setTextColor(Color.WHITE);
        et.setTextSize(14f);
        et.setPadding(dp(12), dp(10), dp(12), dp(10));
        GradientDrawable gd = new GradientDrawable();
        gd.setColor(C_SURFACE);
        gd.setCornerRadius(dp(8));
        gd.setStroke(dp(1), 0xFF283548);
        et.setBackground(gd);
        et.setSingleLine(true);
        return et;
    }

    private Button makeBtn(String txt, int bg, float sp, View.OnClickListener oc) {
        Button b = new Button(this);
        b.setText(txt);
        b.setTextColor(bg == C_ORANGE ? 0xFF090D14 : Color.WHITE);
        b.setTextSize(sp);
        b.setTypeface(Typeface.DEFAULT_BOLD);
        b.setAllCaps(false);
        GradientDrawable gd = new GradientDrawable();
        gd.setColor(bg);
        gd.setCornerRadius(dp(10));
        b.setBackground(gd);
        b.setPadding(dp(10), dp(4), dp(10), dp(4));
        b.setOnClickListener(oc);
        return b;
    }

    private void refreshSakPills() {
        String[] saks = { "20", "08", "00" };
        for (int i = 0; i < 3; i++) {
            boolean act = saks[i].equals(selectedSak);
            GradientDrawable gd = new GradientDrawable();
            gd.setColor(act ? C_ORANGE : C_CARD);
            gd.setCornerRadius(dp(8));
            sakPills[i].setBackground(gd);
            sakPills[i].setTextColor(act ? 0xFF090D14 : Color.WHITE);
        }
    }

    private void switchTab(int idx) {
        curTab = idx;
        pageScan.setVisibility(idx == 0 ? View.VISIBLE : View.GONE);
        pageEmulate.setVisibility(idx == 1 ? View.VISIBLE : View.GONE);
        pageFiles.setVisibility(idx == 2 ? View.VISIBLE : View.GONE);
        pageTools.setVisibility(idx == 3 ? View.VISIBLE : View.GONE);
        for (int i = 0; i < 4; i++) {
            GradientDrawable gd = new GradientDrawable();
            gd.setCornerRadius(dp(8));
            gd.setColor(i == idx ? C_ORANGE : C_CARD);
            navTabs[i].setBackground(gd);
            navTabs[i].setTextColor(i == idx ? 0xFF090D14 : C_MUTED);
        }
        if (idx == 0) updateScanUi();
        if (idx == 2) refreshFilesUi();
    }

    private void updateScanUi() {
        ui.removeCallbacks(scanAnimTask);
        if ("RX".equals(rfMode)) {
            scanIdleBox.setVisibility(View.GONE);
            scanResultBox.setVisibility(View.GONE);
            scanActiveBox.setVisibility(View.VISIBLE);
            scanPulseTv.setText("Scanning...");
            ui.postDelayed(scanAnimTask, 420L);
        } else if (lastScanned != null) {
            scanIdleBox.setVisibility(View.GONE);
            scanActiveBox.setVisibility(View.GONE);
            scanResultBox.setVisibility(View.VISIBLE);
        } else {
            scanActiveBox.setVisibility(View.GONE);
            scanResultBox.setVisibility(View.GONE);
            scanIdleBox.setVisibility(View.VISIBLE);
        }
    }

    private void updateLinkBadge() {
        GradientDrawable gd = new GradientDrawable();
        gd.setCornerRadius(dp(8));
        if (connected) {
            gd.setColor(0xFF064E3B);
            gd.setStroke(dp(1), C_GREEN);
            linkPillTv.setText("BT: " + peerLabel + (rfMode.equals("IDLE") ? "" : (" [" + rfMode + "]")));
            linkPillTv.setTextColor(C_GREEN);
        } else {
            gd.setColor(0xFF1E293B);
            gd.setStroke(dp(1), 0xFF334155);
            linkPillTv.setText(btConnecting ? "Auto-connecting F50Y..." : "Waiting BT - Auto linking F50Y");
            linkPillTv.setTextColor(0xFFFACC15);
        }
        linkPillTv.setBackground(gd);

        if (batPillTv != null) {
            if (connected && f50yBattery >= 0) {
                batPillTv.setVisibility(View.VISIBLE);
                int bCol = (f50yBattery <= 20) ? 0xFFF87171 : (f50yBattery <= 50 ? 0xFFFACC15 : C_GREEN);
                GradientDrawable bgd = new GradientDrawable();
                bgd.setColor(0xFF162235);
                bgd.setCornerRadius(dp(8));
                bgd.setStroke(dp(1), bCol);
                batPillTv.setBackground(bgd);
                batPillTv.setTextColor(bCol);
                batPillTv.setText("F50Y " + f50yBattery + "%" + (f50yCharging == 1 ? "+" : ""));
            } else {
                batPillTv.setVisibility(View.GONE);
            }
        }
    }

    private void requestRuntimePermissions() {
        if (Build.VERSION.SDK_INT < 23) return;
        List<String> req = new ArrayList<String>();
        if (Build.VERSION.SDK_INT >= 31) {
            if (checkSelfPermission(Manifest.permission.BLUETOOTH_CONNECT) != PackageManager.PERMISSION_GRANTED) {
                req.add(Manifest.permission.BLUETOOTH_CONNECT);
            }
            if (checkSelfPermission(Manifest.permission.BLUETOOTH_SCAN) != PackageManager.PERMISSION_GRANTED) {
                req.add(Manifest.permission.BLUETOOTH_SCAN);
            }
        }
        if (Build.VERSION.SDK_INT < 31 && checkSelfPermission(Manifest.permission.ACCESS_FINE_LOCATION) != PackageManager.PERMISSION_GRANTED) {
            req.add(Manifest.permission.ACCESS_FINE_LOCATION);
        }
        if (Build.VERSION.SDK_INT <= 32) {
            if (checkSelfPermission(Manifest.permission.WRITE_EXTERNAL_STORAGE) != PackageManager.PERMISSION_GRANTED) {
                req.add(Manifest.permission.WRITE_EXTERNAL_STORAGE);
            }
        }
        if (!req.isEmpty()) {
            requestPermissions(req.toArray(new String[0]), 101);
        }
    }

    @Override
    public void onRequestPermissionsResult(int requestCode, String[] permissions, int[] grantResults) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults);
        if (requestCode == 101 && hasBtPerm()) {
            showConnectSheet();
        }
    }

    private boolean hasBtPerm() {
        if (Build.VERSION.SDK_INT >= 31) {
            return checkSelfPermission(Manifest.permission.BLUETOOTH_CONNECT) == PackageManager.PERMISSION_GRANTED;
        }
        return true;
    }

    private String safeBtName(BluetoothDevice dev) {
        if (dev == null) return "Unknown";
        try {
            String n = dev.getName();
            if (n != null && n.length() > 0) return n;
        } catch (SecurityException ignored) {}
        return dev.getAddress();
    }

    private void tryEnableBtAndAutoConnect() {
        try {
            BluetoothAdapter ba = BluetoothAdapter.getDefaultAdapter();
            if (ba != null && hasBtPerm() && !ba.isEnabled()) {
                ba.enable();
            }
        } catch (Exception ignored) {}
        autoConnectPreferredF50Y();
    }

    private void autoConnectPreferredF50Y() {
        if (connected || btConnecting) return;
        BluetoothAdapter ba = BluetoothAdapter.getDefaultAdapter();
        if (ba == null || !ba.isEnabled() || !hasBtPerm()) return;
        try {
            Set<BluetoothDevice> bonded = ba.getBondedDevices();
            if (bonded == null) return;
            for (BluetoothDevice d : bonded) {
                String n = safeBtName(d).toLowerCase(Locale.US);
                if (F50Y_DEFAULT_MAC.equalsIgnoreCase(d.getAddress()) || n.contains("f50y") || n.contains("jiophone") || n.contains("yu4711")) {
                    connectBluetooth(d);
                    return;
                }
            }
        } catch (Exception ignored) {}
    }

    private void showConnectSheet() {
        if (!hasBtPerm()) {
            requestRuntimePermissions();
            return;
        }
        final BluetoothAdapter ba = BluetoothAdapter.getDefaultAdapter();
        final List<BluetoothDevice> paired = new ArrayList<BluetoothDevice>();
        if (ba != null && hasBtPerm()) {
            try {
                if (!ba.isEnabled()) startActivity(new Intent(BluetoothAdapter.ACTION_REQUEST_ENABLE));
                Set<BluetoothDevice> set = ba.getBondedDevices();
                if (set != null) paired.addAll(set);
            } catch (Exception ignored) {}
        }

        LinearLayout sheet = new LinearLayout(this);
        sheet.setOrientation(LinearLayout.VERTICAL);
        sheet.setPadding(dp(16), dp(12), dp(16), dp(12));

        TextView hint = new TextView(this);
        hint.setText("1) Turn on 'Pair Phone' inside F50Y Flipper -> 4.BT\n2) Tap JioPhone F50Y below (MAC " + F50Y_DEFAULT_MAC + ")");
        hint.setTextColor(C_MUTED);
        hint.setTextSize(12.5f);
        sheet.addView(hint);

        final LinearLayout listBox = new LinearLayout(this);
        listBox.setOrientation(LinearLayout.VERTICAL);
        listBox.setPadding(0, dp(10), 0, dp(6));
        sheet.addView(listBox);

        final AlertDialog dlg = new AlertDialog.Builder(this, AlertDialog.THEME_DEVICE_DEFAULT_DARK)
            .setTitle("Pair & Connect JioPhone F50Y")
            .setView(sheet)
            .setNeutralButton("LAN Fallback", new DialogInterface.OnClickListener() {
                @Override public void onClick(DialogInterface d, int w) { promptLanConnect(); }
            })
            .setNegativeButton("BT Settings", new DialogInterface.OnClickListener() {
                @Override public void onClick(DialogInterface d, int w) {
                    try { startActivity(new Intent(Settings.ACTION_BLUETOOTH_SETTINGS)); } catch (Exception ignored) {}
                }
            })
            .setPositiveButton("Close", null)
            .create();

        final Runnable rebuildRows = new Runnable() {
            @Override public void run() {
                listBox.removeAllViews();
                List<BluetoothDevice> all = new ArrayList<BluetoothDevice>(paired);
                for (BluetoothDevice fd : foundDevices) {
                    boolean dup = false;
                    for (BluetoothDevice x : all) if (x.getAddress().equals(fd.getAddress())) { dup = true; break; }
                    if (!dup) all.add(fd);
                }
                if (all.isEmpty()) {
                    TextView empty = new TextView(CompanionActivity.this);
                    empty.setText("No paired devices visible. Tap 'Scan Nearby' or 'BT Settings'.");
                    empty.setTextColor(C_MUTED);
                    empty.setTextSize(12f);
                    listBox.addView(empty);
                }
                for (final BluetoothDevice dev : all) {
                    boolean isF50Y = F50Y_DEFAULT_MAC.equalsIgnoreCase(dev.getAddress())
                        || safeBtName(dev).toLowerCase(Locale.US).contains("f50y")
                        || safeBtName(dev).toLowerCase(Locale.US).contains("jiophone");
                    String bState = "";
                    try {
                        bState = (dev.getBondState() == BluetoothDevice.BOND_BONDED) ? "Paired" : "Tap to Pair & Connect";
                    } catch (Exception ignored) {}
                    Button b = makeBtn(
                        safeBtName(dev) + " [" + dev.getAddress() + "]\n" + bState,
                        isF50Y ? C_ORANGE : C_CARD,
                        12.5f,
                        new View.OnClickListener() {
                            @Override public void onClick(View v) {
                                dlg.dismiss();
                                connectOrPairDevice(dev);
                            }
                        }
                    );
                    LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
                    lp.setMargins(0, 0, 0, dp(8));
                    listBox.addView(b, lp);
                }
            }
        };
        rebuildRows.run();

        Button scanBtn = makeBtn("Scan Nearby Bluetooth Devices", 0xFF2563EB, 13f, new View.OnClickListener() {
            @Override public void onClick(View v) {
                foundDevices.clear();
                onBtFoundHook = rebuildRows;
                if (ba != null) {
                    try {
                        ba.cancelDiscovery();
                        ba.startDiscovery();
                        toast("Scanning Bluetooth...");
                    } catch (Exception e) { toast("BT scan err: " + e.getMessage()); }
                }
            }
        });
        sheet.addView(scanBtn);

        dlg.setOnDismissListener(new DialogInterface.OnDismissListener() {
            @Override public void onDismiss(DialogInterface d) { onBtFoundHook = null; }
        });
        dlg.show();
    }

    private void connectOrPairDevice(BluetoothDevice dev) {
        try {
            if (dev.getBondState() != BluetoothDevice.BOND_BONDED) {
                toast("Pairing with " + safeBtName(dev) + "...");
                dev.createBond();
                return;
            }
        } catch (Exception ignored) {}
        connectBluetooth(dev);
    }

    private void promptLanConnect() {
        final EditText et = input(lastLanIp);
        new AlertDialog.Builder(this, AlertDialog.THEME_DEVICE_DEFAULT_DARK)
            .setTitle("Wi-Fi LAN Bridge (Port 18825)")
            .setView(et)
            .setPositiveButton("Connect", new DialogInterface.OnClickListener() {
                @Override public void onClick(DialogInterface d, int w) {
                    lastLanIp = et.getText().toString().trim();
                    connectLan(lastLanIp);
                }
            })
            .setNegativeButton("Cancel", null)
            .show();
    }

    private void disconnectLink() {
        connected = false;
        linkOut = null;
        try { if (btSock != null) btSock.close(); } catch (Exception ignored) {}
        try { if (lanSock != null) lanSock.close(); } catch (Exception ignored) {}
        btSock = null;
        lanSock = null;
    }

    private void connectBluetooth(final BluetoothDevice dev) {
        if (btConnecting) return;
        btConnecting = true;
        disconnectLink();
        peerLabel = "Connecting BT...";
        updateLinkBadge();
        new Thread(new Runnable() {
            @Override public void run() {
                BluetoothAdapter ba = BluetoothAdapter.getDefaultAdapter();
                if (ba != null) { try { ba.cancelDiscovery(); } catch (Exception ignored) {} }
                BluetoothSocket s = null;
                try {
                    s = dev.createRfcommSocketToServiceRecord(SPP_UUID);
                    s.connect();
                } catch (Exception first) {
                    try { if (s != null) s.close(); } catch (Exception ignored) {}
                    try {
                        s = dev.createInsecureRfcommSocketToServiceRecord(SPP_UUID);
                        s.connect();
                    } catch (final Exception second) {
                        btConnecting = false;
                        ui.post(new Runnable() {
                            @Override public void run() {
                                peerLabel = "BT Retrying...";
                                updateLinkBadge();
                            }
                        });
                        return;
                    }
                }
                btConnecting = false;
                btSock = s;
                try {
                    linkOut = s.getOutputStream();
                    connected = true;
                    peerLabel = safeBtName(dev);
                    ui.post(new Runnable() {
                        @Override public void run() {
                            updateLinkBadge();
                            toast("Linked to " + safeBtName(dev));
                        }
                    });
                    sendRemoteCmd("PING");
                    sendRemoteCmd("LIST_FILES");
                    BufferedReader br = new BufferedReader(new InputStreamReader(s.getInputStream(), "UTF-8"));
                    String ln;
                    while (!closing && (ln = br.readLine()) != null) {
                        final String msg = ln;
                        ui.post(new Runnable() { @Override public void run() { handleRemoteLine(msg); } });
                    }
                } catch (Exception ignored) {
                } finally {
                    btConnecting = false;
                    connected = false;
                    f50yBattery = -1;
                    peerLabel = "Disconnected";
                    ui.post(new Runnable() { @Override public void run() { updateLinkBadge(); } });
                }
            }
        }, "BtLinkClient").start();
    }

    private void connectLan(final String host) {
        disconnectLink();
        peerLabel = "Connecting LAN...";
        updateLinkBadge();
        new Thread(new Runnable() {
            @Override public void run() {
                try {
                    Socket s = new Socket();
                    s.connect(new InetSocketAddress(host, 18825), 4000);
                    lanSock = s;
                    linkOut = s.getOutputStream();
                    connected = true;
                    peerLabel = host + " (Wi-Fi)";
                    ui.post(new Runnable() {
                        @Override public void run() { updateLinkBadge(); toast("Linked via Wi-Fi LAN!"); }
                    });
                    sendRemoteCmd("PING");
                    sendRemoteCmd("LIST_FILES");
                    BufferedReader br = new BufferedReader(new InputStreamReader(s.getInputStream(), "UTF-8"));
                    String ln;
                    while (!closing && (ln = br.readLine()) != null) {
                        final String msg = ln;
                        ui.post(new Runnable() { @Override public void run() { handleRemoteLine(msg); } });
                    }
                } catch (final Exception e) {
                    ui.post(new Runnable() {
                        @Override public void run() {
                            connected = false;
                            peerLabel = "LAN Failed";
                            updateLinkBadge();
                            toast("LAN err: " + e.getMessage());
                        }
                    });
                }
            }
        }, "LanLinkClient").start();
    }

    private void sendRemoteCmd(final String cmd) {
        if (!connected || linkOut == null) {
            toast("Connect to JioPhone F50Y first");
            showConnectSheet();
            return;
        }
        new Thread(new Runnable() {
            @Override public void run() {
                try {
                    OutputStream out = linkOut;
                    if (out != null) {
                        out.write((cmd + "\n").getBytes("UTF-8"));
                        out.flush();
                    }
                } catch (Exception e) {
                    ui.post(new Runnable() {
                        @Override public void run() {
                            connected = false;
                            updateLinkBadge();
                            toast("Link lost");
                        }
                    });
                }
            }
        }).start();
    }

    private void startRemoteScan() {
        lastScanned = null;
        rfMode = "RX";
        updateScanUi();
        updateLinkBadge();
        sendRemoteCmd("RX_START");
    }

    private void stopRemoteRf() {
        sendRemoteCmd("STOP");
        rfMode = "IDLE";
        updateScanUi();
        updateLinkBadge();
        btnEmuToggle.setText("START EMULATION ON F50Y");
    }

    private void handleRemoteLine(String line) {
        if (line.startsWith("BAT|")) {
            String[] p = line.split("\\|");
            if (p.length >= 2) {
                try { f50yBattery = Integer.parseInt(p[1].trim()); } catch (Exception ignored) {}
            }
            if (p.length >= 3) {
                try { f50yCharging = Integer.parseInt(p[2].trim()); } catch (Exception ignored) {}
            }
            updateLinkBadge();
        } else if (line.startsWith("PONG|") || line.startsWith("STATUS|")) {
            if (line.contains("bat=")) {
                try {
                    String after = line.substring(line.indexOf("bat=") + 4);
                    int bar = after.indexOf('|');
                    String num = bar >= 0 ? after.substring(0, bar) : after;
                    int bv = Integer.parseInt(num.trim());
                    if (bv >= 0 && bv <= 100) f50yBattery = bv;
                } catch (Exception ignored) {}
            }
            chipInfoTv.setText(line.replace('|', ' '));
            updateLinkBadge();
        } else if (line.startsWith("STATE|")) {
            String st = line.substring(6);
            if (st.startsWith("RX_")) rfMode = "RX";
            else if (st.startsWith("TX_")) rfMode = "TX";
            else if (st.startsWith("WRITE_")) rfMode = "WRITE";
            else if (st.startsWith("DETECT_")) rfMode = "DETECT";
            else if (st.startsWith("CLONE_")) rfMode = "CLONE";
            else if (st.startsWith("APDU_")) rfMode = "APDU";
            else rfMode = "IDLE";
            updateLinkBadge();
            if (curTab == 0) updateScanUi();
            btnEmuToggle.setText("TX".equals(rfMode) ? "STOP EMULATION" : "START EMULATION ON F50Y");
        } else if (line.startsWith("TAG|")) {
            try {
                TagRecord tr = TagRecord.fromJson(new JSONObject(line.substring(4)));
                lastScanned = tr;
                rfMode = "IDLE";
                sendRemoteCmd("STOP");
                vibrateShort();

                resTechTv.setText(tr.tech + (tr.appHint.length() > 0 ? ("  •  " + tr.appHint) : ""));
                resUidTv.setText("UID: " + spaced(tr.uid));
                StringBuilder meta = new StringBuilder();
                meta.append("ATQA: ").append(tr.atqa).append("   SAK: ").append(tr.sak);
                if (tr.pages > 0) meta.append("   Pages: ").append(tr.pages);
                if (tr.ats.length() > 0) meta.append("\nATS: ").append(tr.ats);
                resMetaTv.setText(meta.toString());

                StringBuilder data = new StringBuilder();
                if (tr.ndefText.length() > 0) data.append("NDEF Payload:\n").append(tr.ndefText).append("\n\n");
                if (tr.pagesHex.length() > 0) {
                    String[] p = tr.pagesHex.split(",");
                    data.append("Memory Dump (").append(p.length).append(" pages):\n");
                    for (int i = 0; i < p.length; i++) {
                        data.append(String.format(Locale.US, "%03d: %s\n", i, p[i]));
                    }
                } else if (tr.ndefText.length() == 0) {
                    data.append("UID & Protocol signature captured cleanly.");
                }
                resDataTv.setText(data.toString());
                updateLinkBadge();
                updateScanUi();
            } catch (Exception ignored) {}
        } else if (line.startsWith("TX_HIT|")) {
            txHits++;
            vibrateShort();
            String msg = line.substring(7);
            emuLogTv.setText("Hit #" + txHits + ": " + msg + "\n" + emuLogTv.getText());
        } else if (line.startsWith("READER_HIT|")) {
            vibrateShort();
            labOutTv.setText(line.substring(11) + "\n" + labOutTv.getText());
        } else if (line.startsWith("APDU_RSP|")) {
            rfMode = "IDLE";
            updateLinkBadge();
            labOutTv.setText("Response:\n" + line.substring(9));
        } else if (line.startsWith("WRITE_OK|") || line.startsWith("WRITE_ERR|") || line.startsWith("ERR|") || line.startsWith("INFO|")) {
            if (!line.startsWith("INFO|")) {
                rfMode = "IDLE";
                updateLinkBadge();
            }
            String m = line.substring(line.indexOf('|') + 1);
            toast(m);
            labOutTv.setText(m);
        } else if (line.startsWith("FILES|")) {
            try {
                JSONArray arr = new JSONArray(line.substring(6));
                remoteFiles.clear();
                for (int i = 0; i < arr.length(); i++) {
                    JSONObject o = arr.optJSONObject(i);
                    if (o != null) remoteFiles.add(TagRecord.fromJson(o));
                }
                if (curTab == 2 && fileSource == 1) refreshFilesUi();
            } catch (Exception ignored) {}
        } else if (line.startsWith("PUSH_FILE|")) {
            try {
                TagRecord tr = TagRecord.fromJson(new JSONObject(line.substring(10)));
                saveToPhone(tr);
                vibrateShort();
                toast("Received & saved from F50Y: " + tr.name);
            } catch (Exception ignored) {}
        }
    }

    private void startEmulateOnF50y(TagRecord tr) {
        txHits = 0;
        String uid = tr.uid.replaceAll("[^0-9A-Fa-f]", "").toUpperCase(Locale.US);
        if (uid.length() != 8 && uid.length() != 14) uid = "04F50A01223344";
        String nhex = tr.ndefHex;
        if (nhex == null || nhex.length() == 0) nhex = toHex(buildNdefPayload(tr.ndefText));
        if (nhex.length() == 0) nhex = "00";
        String sak = (tr.sak != null && tr.sak.length() == 2) ? tr.sak : selectedSak;
        sendRemoteCmd("TX_START " + sak + " " + uid + " " + nhex);
        emuLogTv.setText("F50Y Emulating UID " + uid + " (SAK " + sak + ")...");
        switchTab(1);
    }

    private TagRecord buildCustomEmuRecord() {
        TagRecord tr = new TagRecord();
        tr.name = emuNameEt.getText().toString().trim();
        tr.uid = emuUidEt.getText().toString().replaceAll("[^0-9A-Fa-f]", "").toUpperCase(Locale.US);
        tr.sak = selectedSak;
        tr.tech = "Custom";
        tr.ndefText = emuTextEt.getText().toString().trim();
        tr.ndefHex = toHex(buildNdefPayload(tr.ndefText));
        return tr;
    }

    private File getPhoneStorageDir() {
        File d = new File(getExternalFilesDir(null), "F50Y_NFC");
        if (!d.exists()) d.mkdirs();
        return d;
    }

    private void saveToPhone(TagRecord tr) {
        if (tr == null) return;
        try {
            if (tr.name == null || tr.name.trim().length() == 0) {
                tr.name = "NFC_" + (tr.uid.length() > 0 ? tr.uid : String.valueOf(System.currentTimeMillis()));
            }
            if (tr.savedAt == null || tr.savedAt.length() == 0) {
                tr.savedAt = new SimpleDateFormat("yyyy-MM-dd HH:mm", Locale.US).format(new Date());
            }
            String safe = tr.name.replaceAll("[^a-zA-Z0-9._-]", "_");
            if (safe.length() == 0) safe = "card_" + System.currentTimeMillis();
            if (safe.endsWith(".json")) safe = safe.substring(0, safe.length() - 5);
            tr.filename = safe + ".json";

            File dir = getPhoneStorageDir();
            try (FileOutputStream fos = new FileOutputStream(new File(dir, safe + ".json"))) {
                fos.write(tr.toJson().toString(2).getBytes("UTF-8"));
            }
            String nfcText = formatFlipperNfc(tr);
            try (FileOutputStream fos = new FileOutputStream(new File(dir, safe + ".nfc"))) {
                fos.write(nfcText.getBytes("UTF-8"));
            }

            // Also save user-visible Flipper .nfc file in Poco F5 Downloads/F50Y_NFC!
            exportToDownloads(safe + ".nfc", nfcText.getBytes("UTF-8"));
            reloadPhoneFiles();
            toast("Saved " + safe + ".nfc on Phone (Downloads/F50Y_NFC)");
        } catch (Exception e) {
            toast("Phone save err: " + e.getMessage());
        }
    }

    private void exportToDownloads(String fileName, byte[] data) {
        try {
            if (Build.VERSION.SDK_INT >= 29) {
                ContentResolver cr = getContentResolver();
                ContentValues cv = new ContentValues();
                cv.put(MediaStore.MediaColumns.DISPLAY_NAME, fileName);
                cv.put(MediaStore.MediaColumns.MIME_TYPE, "application/octet-stream");
                cv.put(MediaStore.MediaColumns.RELATIVE_PATH, Environment.DIRECTORY_DOWNLOADS + "/F50Y_NFC");
                Uri uri = cr.insert(MediaStore.Downloads.EXTERNAL_CONTENT_URI, cv);
                if (uri != null) {
                    try (OutputStream os = cr.openOutputStream(uri)) {
                        if (os != null) os.write(data);
                    }
                }
            } else {
                File pub = new File(Environment.getExternalStoragePublicDirectory(Environment.DIRECTORY_DOWNLOADS), "F50Y_NFC");
                if (!pub.exists()) pub.mkdirs();
                try (FileOutputStream fos = new FileOutputStream(new File(pub, fileName))) {
                    fos.write(data);
                }
            }
        } catch (Exception ignored) {}
    }

    private void reloadPhoneFiles() {
        phoneFiles.clear();
        File[] fs = getPhoneStorageDir().listFiles();
        if (fs != null) {
            Arrays.sort(fs, new Comparator<File>() {
                @Override public int compare(File a, File b) { return Long.compare(b.lastModified(), a.lastModified()); }
            });
            for (File f : fs) {
                if (!f.getName().endsWith(".json")) continue;
                try (FileInputStream fis = new FileInputStream(f)) {
                    byte[] buf = new byte[(int) Math.min(65536, f.length())];
                    int r = fis.read(buf);
                    if (r > 0) {
                        TagRecord tr = TagRecord.fromJson(new JSONObject(new String(buf, 0, r, "UTF-8")));
                        tr.filename = f.getName();
                        phoneFiles.add(tr);
                    }
                } catch (Exception ignored) {}
            }
        }
        refreshFilesUi();
    }

    private void refreshFilesUi() {
        GradientDrawable gdP = new GradientDrawable(); gdP.setCornerRadius(dp(8));
        gdP.setColor(fileSource == 0 ? C_ORANGE : C_CARD);
        btnSrcPhone.setBackground(gdP);
        btnSrcPhone.setTextColor(fileSource == 0 ? 0xFF090D14 : Color.WHITE);

        GradientDrawable gdF = new GradientDrawable(); gdF.setCornerRadius(dp(8));
        gdF.setColor(fileSource == 1 ? C_ORANGE : C_CARD);
        btnSrcF50Y.setBackground(gdF);
        btnSrcF50Y.setTextColor(fileSource == 1 ? 0xFF090D14 : Color.WHITE);

        filesAdapter.notifyDataSetChanged();
        List<TagRecord> active = (fileSource == 0) ? phoneFiles : remoteFiles;
        fileEmptyTv.setVisibility(active.isEmpty() ? View.VISIBLE : View.GONE);
    }

    private void promptSaveTag(final TagRecord tr, final boolean onPhone, final boolean onF50y) {
        if (tr == null) return;
        final EditText et = input("NFC_" + tr.uid);
        new AlertDialog.Builder(this, AlertDialog.THEME_DEVICE_DEFAULT_DARK)
            .setTitle("Name This Card (.nfc)")
            .setView(et)
            .setPositiveButton("Save", new DialogInterface.OnClickListener() {
                @Override public void onClick(DialogInterface d, int w) {
                    tr.name = et.getText().toString().trim();
                    if (onPhone) saveToPhone(tr);
                    if (onF50y) sendRemoteCmd("SAVE_FILE|" + tr.toJson().toString());
                }
            })
            .setNegativeButton("Cancel", null)
            .show();
    }

    private void showFileActions(final TagRecord tr, final boolean local) {
        String[] items = {
            "Emulate via JioPhone F50Y",
            "Write NDEF to Tag (F50Y)",
            "Clone UID to Magic Card (F50Y)",
            local ? "Copy to JioPhone F50Y" : "Save Copy to This Phone (.nfc)",
            "View Flipper .nfc Raw Dump",
            "Copy UID",
            "Delete"
        };
        new AlertDialog.Builder(this, AlertDialog.THEME_DEVICE_DEFAULT_DARK)
            .setTitle(tr.name + " [" + tr.uid + "]")
            .setItems(items, new DialogInterface.OnClickListener() {
                @Override public void onClick(DialogInterface d, int which) {
                    if (which == 0) startEmulateOnF50y(tr);
                    else if (which == 1) {
                        String nh = tr.ndefHex.length() > 0 ? tr.ndefHex : toHex(buildNdefPayload(tr.ndefText));
                        sendRemoteCmd("WRITE_START " + nh);
                        switchTab(3);
                    } else if (which == 2) {
                        sendRemoteCmd("CLONE_UID " + tr.uid);
                        switchTab(3);
                    } else if (which == 3) {
                        if (local) sendRemoteCmd("SAVE_FILE|" + tr.toJson().toString());
                        else saveToPhone(tr);
                    } else if (which == 4) {
                        new AlertDialog.Builder(CompanionActivity.this, AlertDialog.THEME_DEVICE_DEFAULT_DARK)
                            .setTitle(tr.name + ".nfc")
                            .setMessage(formatFlipperNfc(tr))
                            .setPositiveButton("OK", null)
                            .show();
                    } else if (which == 5) {
                        ClipboardManager cm = (ClipboardManager) getSystemService(CLIPBOARD_SERVICE);
                        if (cm != null) cm.setPrimaryClip(ClipData.newPlainText("UID", tr.uid));
                        toast("Copied " + tr.uid);
                    } else if (which == 6) {
                        if (local) {
                            File dir = getPhoneStorageDir();
                            new File(dir, tr.filename).delete();
                            String b = tr.filename.endsWith(".json") ? tr.filename.substring(0, tr.filename.length() - 5) : tr.filename;
                            new File(dir, b + ".nfc").delete();
                            reloadPhoneFiles();
                        } else {
                            sendRemoteCmd("DELETE_FILE|" + tr.filename);
                        }
                    }
                }
            })
            .show();
    }

    private String formatFlipperNfc(TagRecord tr) {
        StringBuilder sb = new StringBuilder();
        sb.append("Filetype: Flipper NFC device\nVersion: 4\n");
        sb.append("Device type: ").append(tr.tech).append("\n");
        sb.append("UID: ").append(spaced(tr.uid).replace(':', ' ')).append("\n");
        sb.append("ATQA: ").append(spaced(tr.atqa).replace(':', ' ')).append("\n");
        sb.append("SAK: ").append(tr.sak).append("\n");
        if (tr.ndefText.length() > 0) sb.append("NDEF Text: ").append(tr.ndefText).append("\n");
        if (tr.pagesHex.length() > 0) {
            String[] p = tr.pagesHex.split(",");
            sb.append("Pages total: ").append(p.length).append("\n");
            for (int i = 0; i < p.length; i++) {
                sb.append("Page ").append(i).append(": ").append(spaced(p[i]).replace(':', ' ')).append("\n");
            }
        }
        return sb.toString();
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
                rec.write((plen < 256) ? 0xD1 : 0xC1); rec.write(0x01);
                if (plen < 256) rec.write(plen);
                else { rec.write((plen>>24)&0xFF); rec.write((plen>>16)&0xFF); rec.write((plen>>8)&0xFF); rec.write(plen&0xFF); }
                rec.write('U'); rec.write(code); rec.write(rb);
            } else {
                byte[] tb = s.getBytes("UTF-8");
                int plen = 3 + tb.length;
                rec.write((plen < 256) ? 0xD1 : 0xC1); rec.write(0x01);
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

    private String spaced(String hex) {
        String h = hex == null ? "" : hex;
        StringBuilder sb = new StringBuilder();
        for (int i = 0; i < h.length(); i += 2) {
            if (sb.length() > 0) sb.append(':');
            sb.append(h.substring(i, Math.min(i + 2, h.length())));
        }
        return sb.toString();
    }

    private void vibrateShort() {
        try {
            Vibrator v = (Vibrator) getSystemService(VIBRATOR_SERVICE);
            if (v != null) v.vibrate(45);
        } catch (Exception ignored) {}
    }

    private Drawable drawFlipperLogo() {
        Bitmap bmp = Bitmap.createBitmap(96, 96, Bitmap.Config.ARGB_8888);
        Canvas c = new Canvas(bmp);
        Paint p = new Paint(Paint.ANTI_ALIAS_FLAG);
        p.setColor(0xFF1A2234);
        c.drawCircle(48, 48, 44, p);
        p.setColor(C_ORANGE);
        p.setStyle(Paint.Style.STROKE);
        p.setStrokeWidth(4f);
        c.drawCircle(48, 48, 43, p);
        p.setStrokeCap(Paint.Cap.ROUND);
        c.drawArc(new RectF(28, 28, 68, 68), -45, 90, false, p);
        c.drawArc(new RectF(18, 18, 78, 78), -45, 90, false, p);
        p.setStyle(Paint.Style.FILL);
        c.drawRoundRect(new RectF(23, 33, 39, 63), 4, 4, p);
        return new BitmapDrawable(getResources(), bmp);
    }

    private void toast(String s) {
        Toast.makeText(this, s, Toast.LENGTH_SHORT).show();
    }

    class FilesAdapter extends BaseAdapter {
        @Override public int getCount() { return (fileSource == 0 ? phoneFiles : remoteFiles).size(); }
        @Override public Object getItem(int p) { return (fileSource == 0 ? phoneFiles : remoteFiles).get(p); }
        @Override public long getItemId(int p) { return p; }
        @Override
        public View getView(int p, View cv, ViewGroup parent) {
            LinearLayout card = (cv instanceof LinearLayout) ? (LinearLayout) cv : new LinearLayout(CompanionActivity.this);
            if (card.getChildCount() == 0) {
                card.setOrientation(LinearLayout.VERTICAL);
                card.setPadding(dp(14), dp(12), dp(14), dp(12));
                GradientDrawable bg = new GradientDrawable();
                bg.setColor(C_SURFACE);
                bg.setCornerRadius(dp(10));
                bg.setStroke(dp(1), 0xFF233248);
                card.setBackground(bg);

                TextView t1 = new TextView(CompanionActivity.this);
                t1.setTextColor(Color.WHITE);
                t1.setTextSize(15f);
                t1.setTypeface(Typeface.DEFAULT_BOLD);
                t1.setMaxLines(1);
                t1.setEllipsize(TextUtils.TruncateAt.END);
                card.addView(t1);

                TextView t2 = new TextView(CompanionActivity.this);
                t2.setTextColor(C_ORANGE);
                t2.setTextSize(12.5f);
                t2.setTypeface(Typeface.MONOSPACE);
                t2.setPadding(0, dp(3), 0, 0);
                t2.setMaxLines(1);
                t2.setEllipsize(TextUtils.TruncateAt.END);
                card.addView(t2);
            }
            TagRecord tr = (TagRecord) getItem(p);
            TextView t1 = (TextView) card.getChildAt(0);
            TextView t2 = (TextView) card.getChildAt(1);
            t1.setText(tr.name + "  [" + tr.tech + "]");
            t2.setText("UID: " + spaced(tr.uid) + (tr.ndefText.length() > 0 ? ("  •  " + tr.ndefText) : ""));
            return card;
        }
    }
}
"""


def build_companion_apk(compile_fn: Callable) -> str:
    res = {"mipmap-xhdpi/ic_launcher.png": f50y_nfc_app._gen_nfc_icon_png(144)}
    return compile_fn(
        "F50YNfcCompanion",
        os.path.join("com", "f50y", "nfc", "companion"),
        COMPANION_MANIFEST,
        {"CompanionActivity.java": COMPANION_ACTIVITY_JAVA},
        res_files=res,
    )


if __name__ == "__main__":
    import f50y_android_apps as apps_builder
    print(build_companion_apk(apps_builder.compile_apk))
