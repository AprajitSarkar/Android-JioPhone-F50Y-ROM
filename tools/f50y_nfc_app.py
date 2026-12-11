"""
Builds F50Y NFC Studio APK (com.f50y.nfc) powered by /system/xbin/f50y_nfcd (NXP NQ330 HAL).
Supports RX tag reading & dumping, saving to /sdcard/F50Y_NFC/*.json, 1-click OK RF TX emulation
of saved tags or custom NDEF text/URL/UID, and Type-2 NDEF tag writing.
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
    android:versionCode="1"
    android:versionName="1.0">
    <uses-sdk android:minSdkVersion="21" android:targetSdkVersion="22" />
    <uses-permission android:name="android.permission.INTERNET" />
    <uses-permission android:name="android.permission.WRITE_EXTERNAL_STORAGE" />
    <uses-permission android:name="android.permission.READ_EXTERNAL_STORAGE" />

    <application
        android:label="NFC Studio"
        android:icon="@mipmap/ic_launcher"
        android:theme="@android:style/Theme.Material.NoActionBar">
        <activity
            android:name=".NfcActivity"
            android:label="NFC Studio"
            android:exported="true"
            android:windowSoftInputMode="adjustPan">
            <intent-filter>
                <action android:name="android.intent.action.MAIN" />
                <category android:name="android.intent.category.LAUNCHER" />
            </intent-filter>
        </activity>
    </application>
</manifest>
"""


NFC_ACTIVITY_JAVA = r"""package com.f50y.nfc;

import android.app.Activity;
import android.app.AlertDialog;
import android.content.Context;
import android.content.DialogInterface;
import android.graphics.Color;
import android.graphics.Typeface;
import android.graphics.drawable.GradientDrawable;
import android.os.Bundle;
import android.os.Environment;
import android.os.Handler;
import android.os.Looper;
import android.text.TextUtils;
import android.view.Gravity;
import android.view.KeyEvent;
import android.view.View;
import android.view.ViewGroup;
import android.view.inputmethod.InputMethodManager;
import android.widget.AdapterView;
import android.widget.BaseAdapter;
import android.widget.Button;
import android.widget.EditText;
import android.widget.FrameLayout;
import android.widget.LinearLayout;
import android.widget.ListView;
import android.widget.ScrollView;
import android.widget.TextView;
import android.widget.Toast;
import org.json.JSONObject;
import java.io.BufferedReader;
import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.InputStreamReader;
import java.io.OutputStream;
import java.net.Socket;
import java.text.SimpleDateFormat;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Comparator;
import java.util.Date;
import java.util.List;
import java.util.Locale;

public class NfcActivity extends Activity {
    private static final int NFCD_PORT = 18820;

    static class TagRecord {
        String filename = "";
        String name = "";
        String uid = "";
        String atqa = "";
        String sak = "20";
        String tech = "Type4";
        int pages = 0;
        String ndefText = "";
        String ndefHex = "";
        String pagesHex = "";
        String savedAt = "";
    }

    private final Handler ui = new Handler(Looper.getMainLooper());
    private int curTab = 0; // 0=RX Read, 1=Saved TX, 2=Custom TX
    private String rfMode = "IDLE"; // IDLE, RX, TX, WRITE
    private String chipInfo = "NQ330 NFC";
    private int txHits = 0;

    private TextView tabRx, tabSaved, tabCustom, statusPill, footTv;
    private LinearLayout viewRx, viewSaved, viewCustom;

    // Tab 0 (RX)
    private Button btnScan, btnSaveLast, btnTxLast;
    private TextView rxUidTv, rxMetaTv, rxDataTv;
    private TagRecord lastScanned = null;

    // Tab 1 (Saved)
    private ListView savedList;
    private SavedAdapter savedAdapter;
    private final List<TagRecord> savedItems = new ArrayList<>();
    private int selSaved = 0;
    private TextView savedEmptyTv;

    // Tab 2 (Custom TX / Write)
    private EditText customTextEt, customUidEt;
    private Button btnCustomTx, btnCustomWrite, btnCustomSave;
    private TextView customInfoTv;

    private volatile Socket sock;
    private volatile OutputStream sockOut;
    private volatile boolean running = true;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);

        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setBackgroundColor(0xFF0B0E14);

        // Top Bar
        LinearLayout top = new LinearLayout(this);
        top.setOrientation(LinearLayout.HORIZONTAL);
        top.setBackgroundColor(0xFF131822);
        top.setPadding(6, 4, 6, 4);
        top.setGravity(Gravity.CENTER_VERTICAL);

        TextView logo = new TextView(this);
        logo.setText("NFC Studio");
        logo.setTextColor(Color.WHITE);
        logo.setTextSize(12f);
        logo.setTypeface(Typeface.DEFAULT_BOLD);
        top.addView(logo, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));

        statusPill = new TextView(this);
        statusPill.setText("IDLE");
        statusPill.setTextSize(9f);
        statusPill.setTypeface(Typeface.DEFAULT_BOLD);
        statusPill.setPadding(6, 2, 6, 2);
        top.addView(statusPill);
        root.addView(top, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));

        // 3 Keypad Tabs
        LinearLayout tabs = new LinearLayout(this);
        tabs.setOrientation(LinearLayout.HORIZONTAL);
        tabs.setBackgroundColor(0xFF161C28);
        tabs.setPadding(3, 2, 3, 2);
        tabRx = makeTab("1.RX Read", 0);
        tabSaved = makeTab("2.Saved TX", 1);
        tabCustom = makeTab("3.Custom", 2);
        tabs.addView(tabRx, new LinearLayout.LayoutParams(0, 22, 1f));
        tabs.addView(tabSaved, new LinearLayout.LayoutParams(0, 22, 1f));
        tabs.addView(tabCustom, new LinearLayout.LayoutParams(0, 22, 1f));
        root.addView(tabs, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));

        // Center Frame
        FrameLayout center = new FrameLayout(this);

        // --- VIEW 0: RX READ ---
        viewRx = new LinearLayout(this);
        viewRx.setOrientation(LinearLayout.VERTICAL);
        viewRx.setPadding(6, 5, 6, 4);

        LinearLayout rxBtns = new LinearLayout(this);
        rxBtns.setOrientation(LinearLayout.HORIZONTAL);
        btnScan = makeBtn("Start RX Scan", 0xFF0D9488, new View.OnClickListener() {
            @Override public void onClick(View v) { toggleRxScan(); }
        });
        btnSaveLast = makeBtn("Save", 0xFF2563EB, new View.OnClickListener() {
            @Override public void onClick(View v) { promptSaveLast(); }
        });
        btnTxLast = makeBtn("TX Now", 0xFF7C3AED, new View.OnClickListener() {
            @Override public void onClick(View v) {
                if (lastScanned != null) startTxEmulate(lastScanned);
                else toast("Scan a tag first");
            }
        });
        rxBtns.addView(btnScan, new LinearLayout.LayoutParams(0, 26, 1.4f));
        LinearLayout.LayoutParams sp1 = new LinearLayout.LayoutParams(0, 26, 0.8f); sp1.setMargins(3, 0, 0, 0);
        rxBtns.addView(btnSaveLast, sp1);
        LinearLayout.LayoutParams sp2 = new LinearLayout.LayoutParams(0, 26, 0.9f); sp2.setMargins(3, 0, 0, 0);
        rxBtns.addView(btnTxLast, sp2);
        viewRx.addView(rxBtns);

        ScrollView rxSc = new ScrollView(this);
        LinearLayout rxCard = new LinearLayout(this);
        rxCard.setOrientation(LinearLayout.VERTICAL);
        rxCard.setPadding(7, 6, 7, 6);
        GradientDrawable rxCardBg = new GradientDrawable();
        rxCardBg.setColor(0xFF151B26);
        rxCardBg.setCornerRadius(6f);
        rxCardBg.setStroke(1, 0xFF263144);
        rxCard.setBackground(rxCardBg);

        rxUidTv = new TextView(this);
        rxUidTv.setTextColor(0xFF2DD4BF);
        rxUidTv.setTextSize(12f);
        rxUidTv.setTypeface(Typeface.MONOSPACE, Typeface.BOLD);
        rxUidTv.setText("Press Start RX Scan\nHold NFC tag on back");
        rxCard.addView(rxUidTv);

        rxMetaTv = new TextView(this);
        rxMetaTv.setTextColor(0xFF94A3B8);
        rxMetaTv.setTextSize(9.5f);
        rxMetaTv.setPadding(0, 4, 0, 4);
        rxMetaTv.setText("Hardware: NXP NQ330 (/dev/nq-nci)");
        rxCard.addView(rxMetaTv);

        rxDataTv = new TextView(this);
        rxDataTv.setTextColor(Color.WHITE);
        rxDataTv.setTextSize(10f);
        rxDataTv.setText("Ready to read Type-A/B/F, NTAG, ISO-DEP & MIFARE UIDs.");
        rxCard.addView(rxDataTv);
        rxSc.addView(rxCard);
        LinearLayout.LayoutParams sclp = new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, 0, 1f);
        sclp.setMargins(0, 5, 0, 0);
        viewRx.addView(rxSc, sclp);
        center.addView(viewRx);

        // --- VIEW 1: SAVED TX LIBRARY ---
        viewSaved = new LinearLayout(this);
        viewSaved.setOrientation(LinearLayout.VERTICAL);
        viewSaved.setVisibility(View.GONE);
        FrameLayout svWrap = new FrameLayout(this);
        savedList = new ListView(this);
        savedList.setBackgroundColor(0xFF0B0E14);
        savedList.setDivider(new GradientDrawable(GradientDrawable.Orientation.LEFT_RIGHT, new int[]{0xFF1E293B, 0xFF1E293B}));
        savedList.setDividerHeight(1);
        savedList.setFocusable(true);
        savedAdapter = new SavedAdapter();
        savedList.setAdapter(savedAdapter);
        savedList.setOnItemClickListener(new AdapterView.OnItemClickListener() {
            @Override
            public void onItemClick(AdapterView<?> parent, View view, int pos, long id) {
                if (pos >= 0 && pos < savedItems.size()) {
                    toggleOrTxSaved(savedItems.get(pos));
                }
            }
        });
        savedList.setOnItemSelectedListener(new AdapterView.OnItemSelectedListener() {
            @Override
            public void onItemSelected(AdapterView<?> parent, View view, int pos, long id) {
                selSaved = pos;
                savedAdapter.notifyDataSetChanged();
            }
            @Override public void onNothingSelected(AdapterView<?> parent) {}
        });
        svWrap.addView(savedList);
        savedEmptyTv = new TextView(this);
        savedEmptyTv.setTextColor(0xFF94A3B8);
        savedEmptyTv.setTextSize(10f);
        savedEmptyTv.setGravity(Gravity.CENTER);
        savedEmptyTv.setText("No saved NFC files yet.\nScan a tag in 1.RX or save in 3.Custom.");
        svWrap.addView(savedEmptyTv);
        viewSaved.addView(svWrap, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, 0, 1f));
        center.addView(viewSaved);

        // --- VIEW 2: CUSTOM TX / WRITE ---
        viewCustom = new LinearLayout(this);
        viewCustom.setOrientation(LinearLayout.VERTICAL);
        viewCustom.setPadding(6, 5, 6, 4);
        viewCustom.setVisibility(View.GONE);

        TextView l1 = new TextView(this);
        l1.setText("Custom Text or URL (NDEF Payload):");
        l1.setTextColor(0xFF94A3B8);
        l1.setTextSize(9f);
        viewCustom.addView(l1);

        customTextEt = new EditText(this);
        customTextEt.setText("Hello from F50Y!");
        customTextEt.setTextColor(Color.WHITE);
        customTextEt.setTextSize(11f);
        customTextEt.setSingleLine(true);
        customTextEt.setPadding(6, 4, 6, 4);
        styleInput(customTextEt);
        LinearLayout.LayoutParams etlp = new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, 28);
        etlp.setMargins(0, 2, 0, 4);
        viewCustom.addView(customTextEt, etlp);

        TextView l2 = new TextView(this);
        l2.setText("Emulate UID Hex (4 or 7 bytes, optional):");
        l2.setTextColor(0xFF94A3B8);
        l2.setTextSize(9f);
        viewCustom.addView(l2);

        customUidEt = new EditText(this);
        customUidEt.setText("04F50A01223344");
        customUidEt.setTextColor(0xFF2DD4BF);
        customUidEt.setTypeface(Typeface.MONOSPACE);
        customUidEt.setTextSize(10.5f);
        customUidEt.setSingleLine(true);
        customUidEt.setPadding(6, 4, 6, 4);
        styleInput(customUidEt);
        LinearLayout.LayoutParams ulp = new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, 26);
        ulp.setMargins(0, 2, 0, 6);
        viewCustom.addView(customUidEt, ulp);

        LinearLayout cBtns = new LinearLayout(this);
        cBtns.setOrientation(LinearLayout.HORIZONTAL);
        btnCustomTx = makeBtn("TX Transmit", 0xFF7C3AED, new View.OnClickListener() {
            @Override public void onClick(View v) { startCustomTx(); }
        });
        btnCustomWrite = makeBtn("Write Tag", 0xFFD97706, new View.OnClickListener() {
            @Override public void onClick(View v) { startCustomWrite(); }
        });
        btnCustomSave = makeBtn("Save", 0xFF2563EB, new View.OnClickListener() {
            @Override public void onClick(View v) { saveCustomFile(); }
        });
        cBtns.addView(btnCustomTx, new LinearLayout.LayoutParams(0, 26, 1.1f));
        LinearLayout.LayoutParams cp1 = new LinearLayout.LayoutParams(0, 26, 1f); cp1.setMargins(3, 0, 0, 0);
        cBtns.addView(btnCustomWrite, cp1);
        LinearLayout.LayoutParams cp2 = new LinearLayout.LayoutParams(0, 26, 0.7f); cp2.setMargins(3, 0, 0, 0);
        cBtns.addView(btnCustomSave, cp2);
        viewCustom.addView(cBtns);

        customInfoTv = new TextView(this);
        customInfoTv.setTextColor(0xFFA1A1AA);
        customInfoTv.setTextSize(9.5f);
        customInfoTv.setPadding(2, 6, 2, 2);
        customInfoTv.setText("TX broadcasts ISO-DEP Type-4 NDEF + UID over RF.\nWrite burns NDEF TLV onto Type-2 NTAG/UL stickers.");
        viewCustom.addView(customInfoTv);
        center.addView(viewCustom);

        root.addView(center, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, 0, 1f));

        footTv = new TextView(this);
        footTv.setBackgroundColor(0xFF131822);
        footTv.setTextColor(0xFF94A3B8);
        footTv.setTextSize(8.5f);
        footTv.setGravity(Gravity.CENTER);
        footTv.setPadding(2, 2, 2, 2);
        footTv.setText("1-3:Tabs  OK:Scan/TX  *:Save/Options  0:Stop");
        root.addView(footTv, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));

        setContentView(root);
        updateStatusBadge();
        updateTabsUi();
        reloadSavedList();
        connectDaemonLoop();
        btnScan.requestFocus();
    }

    private void styleInput(EditText et) {
        GradientDrawable gd = new GradientDrawable();
        gd.setColor(0xFF161C28);
        gd.setCornerRadius(4f);
        gd.setStroke(1, 0xFF334155);
        et.setBackground(gd);
    }

    private TextView makeTab(String t, final int idx) {
        TextView tv = new TextView(this);
        tv.setText(t);
        tv.setTextSize(9.5f);
        tv.setGravity(Gravity.CENTER);
        tv.setFocusable(false);
        tv.setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View v) { switchTab(idx); }
        });
        return tv;
    }

    private Button makeBtn(String txt, final int bgCol, View.OnClickListener oc) {
        final Button b = new Button(this);
        b.setText(txt);
        b.setAllCaps(false);
        b.setTextColor(Color.WHITE);
        b.setTextSize(9.5f);
        b.setTypeface(Typeface.DEFAULT_BOLD);
        b.setPadding(3, 0, 3, 0);
        b.setMinimumWidth(0);
        b.setMinWidth(0);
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

    private void updateTabsUi() {
        TextView[] ts = { tabRx, tabSaved, tabCustom };
        for (int i = 0; i < ts.length; i++) {
            boolean act = (i == curTab);
            GradientDrawable gd = new GradientDrawable();
            gd.setCornerRadius(4f);
            gd.setColor(act ? 0xFF0D9488 : 0xFF1E293B);
            ts[i].setBackground(gd);
            ts[i].setTextColor(act ? Color.WHITE : 0xFF94A3B8);
            ts[i].setTypeface(act ? Typeface.DEFAULT_BOLD : Typeface.DEFAULT);
        }
    }

    private void updateStatusBadge() {
        int col = 0xFF334155;
        String label = rfMode;
        if ("RX".equals(rfMode)) { col = 0xFF0D9488; label = "RX SCAN"; }
        else if ("TX".equals(rfMode)) { col = 0xFF7C3AED; label = "TX RF" + (txHits > 0 ? " (" + txHits + ")" : ""); }
        else if ("WRITE".equals(rfMode)) { col = 0xFFD97706; label = "WRITING"; }
        GradientDrawable gd = new GradientDrawable();
        gd.setCornerRadius(4f);
        gd.setColor(col);
        statusPill.setBackground(gd);
        statusPill.setTextColor(Color.WHITE);
        statusPill.setText(label);
        btnScan.setText("RX".equals(rfMode) ? "Stop Scan" : "Start RX Scan");
    }

    private void switchTab(int idx) {
        curTab = idx;
        updateTabsUi();
        viewRx.setVisibility(idx == 0 ? View.VISIBLE : View.GONE);
        viewSaved.setVisibility(idx == 1 ? View.VISIBLE : View.GONE);
        viewCustom.setVisibility(idx == 2 ? View.VISIBLE : View.GONE);
        try {
            InputMethodManager imm = (InputMethodManager) getSystemService(Context.INPUT_METHOD_SERVICE);
            if (imm != null && idx != 2) imm.hideSoftInputFromWindow(customTextEt.getWindowToken(), 0);
        } catch (Exception ignored) {}
        if (idx == 0) btnScan.requestFocus();
        else if (idx == 1) { reloadSavedList(); savedList.requestFocus(); }
        else btnCustomTx.requestFocus();
    }

    private File getStorageDir() {
        File ext = new File(Environment.getExternalStorageDirectory(), "F50Y_NFC");
        if ((ext.exists() || ext.mkdirs()) && ext.canWrite()) return ext;
        File priv = new File(getFilesDir(), "F50Y_NFC");
        if (!priv.exists()) priv.mkdirs();
        return priv;
    }

    private void reloadSavedList() {
        savedItems.clear();
        File[] fs = getStorageDir().listFiles();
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
                        JSONObject o = new JSONObject(new String(buf, 0, r, "UTF-8"));
                        TagRecord tr = new TagRecord();
                        tr.filename = f.getName();
                        tr.name = o.optString("name", f.getName().replace(".json", ""));
                        tr.uid = o.optString("uid", "");
                        tr.atqa = o.optString("atqa", "");
                        tr.sak = o.optString("sak", "20");
                        tr.tech = o.optString("tech", "ISO-DEP");
                        tr.pages = o.optInt("pages", 0);
                        tr.ndefText = o.optString("ndef_text", "");
                        tr.ndefHex = o.optString("ndef_hex", "");
                        tr.pagesHex = o.optString("pages_hex", "");
                        tr.savedAt = o.optString("saved_at", "");
                        savedItems.add(tr);
                    }
                } catch (Exception ignored) {}
            }
        }
        savedAdapter.notifyDataSetChanged();
        savedEmptyTv.setVisibility(savedItems.isEmpty() ? View.VISIBLE : View.GONE);
    }

    private void writeRecordToFile(TagRecord tr) {
        try {
            String safe = tr.name.replaceAll("[^a-zA-Z0-9._-]", "_");
            if (safe.isEmpty()) safe = "tag_" + System.currentTimeMillis();
            if (!safe.endsWith(".json")) safe += ".json";
            tr.filename = safe;
            JSONObject o = new JSONObject();
            o.put("name", tr.name);
            o.put("uid", tr.uid);
            o.put("atqa", tr.atqa);
            o.put("sak", tr.sak);
            o.put("tech", tr.tech);
            o.put("pages", tr.pages);
            o.put("ndef_text", tr.ndefText);
            o.put("ndef_hex", tr.ndefHex);
            o.put("pages_hex", tr.pagesHex);
            o.put("saved_at", new SimpleDateFormat("yyyy-MM-dd HH:mm", Locale.US).format(new Date()));
            File f = new File(getStorageDir(), safe);
            try (FileOutputStream fos = new FileOutputStream(f)) {
                fos.write(o.toString(2).getBytes("UTF-8"));
            }
            toast("Saved: " + safe);
            reloadSavedList();
        } catch (Exception e) {
            toast("Save err: " + e.getMessage());
        }
    }

    private void promptSaveLast() {
        if (lastScanned == null) { toast("Scan a tag first"); return; }
        final EditText et = new EditText(this);
        String defName = "NFC_" + (lastScanned.uid.isEmpty() ? "tag" : lastScanned.uid);
        et.setText(defName);
        et.setSingleLine(true);
        new AlertDialog.Builder(this, AlertDialog.THEME_DEVICE_DEFAULT_DARK)
            .setTitle("Save NFC Dump")
            .setView(et)
            .setPositiveButton("Save", new DialogInterface.OnClickListener() {
                @Override public void onClick(DialogInterface d, int w) {
                    lastScanned.name = et.getText().toString().trim();
                    writeRecordToFile(lastScanned);
                }
            })
            .setNegativeButton("Cancel", null)
            .show();
    }

    private byte[] buildNdefPayload(String input) {
        try {
            String s = input == null ? "" : input.trim();
            if (s.isEmpty()) s = "F50Y NFC";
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
                rec.write('U');
                rec.write(code);
                rec.write(rb);
            } else {
                byte[] tb = s.getBytes("UTF-8");
                int plen = 3 + tb.length; // 0x02, 'e', 'n', text
                rec.write((plen < 256) ? 0xD1 : 0xC1);
                rec.write(0x01);
                if (plen < 256) rec.write(plen);
                else { rec.write((plen>>24)&0xFF); rec.write((plen>>16)&0xFF); rec.write((plen>>8)&0xFF); rec.write(plen&0xFF); }
                rec.write('T');
                rec.write(0x02); rec.write('e'); rec.write('n');
                rec.write(tb);
            }
            return rec.toByteArray();
        } catch (Exception e) {
            return new byte[0];
        }
    }

    private String toHex(byte[] b) {
        StringBuilder sb = new StringBuilder();
        for (byte x : b) sb.append(String.format(Locale.US, "%02X", x));
        return sb.toString();
    }

    private TagRecord buildCustomRecord() {
        String txt = customTextEt.getText().toString().trim();
        String uid = customUidEt.getText().toString().replaceAll("[^0-9A-Fa-f]", "").toUpperCase(Locale.US);
        if (uid.length() != 8 && uid.length() != 14) uid = "04F50A01223344";
        TagRecord tr = new TagRecord();
        tr.name = txt.length() > 16 ? txt.substring(0, 16) : (txt.isEmpty() ? "CustomTag" : txt);
        tr.uid = uid;
        tr.sak = "20";
        tr.tech = "Custom-NDEF";
        tr.ndefText = txt;
        tr.ndefHex = toHex(buildNdefPayload(txt));
        return tr;
    }

    private void startCustomTx() {
        startTxEmulate(buildCustomRecord());
    }

    private void startCustomWrite() {
        TagRecord tr = buildCustomRecord();
        sendCmd("WRITE_START " + tr.ndefHex);
        customInfoTv.setText("WRITE MODE ACTIVE: Hold blank NTAG/Ultralight sticker against back cover...");
    }

    private void saveCustomFile() {
        TagRecord tr = buildCustomRecord();
        tr.name = "Custom_" + tr.name;
        writeRecordToFile(tr);
    }

    private void toggleRxScan() {
        if ("RX".equals(rfMode)) {
            sendCmd("STOP");
        } else {
            sendCmd("RX_START");
            rxUidTv.setText("Scanning RF field...\nHold card/tag/phone on back");
        }
    }

    private void toggleOrTxSaved(TagRecord tr) {
        if ("TX".equals(rfMode)) {
            sendCmd("STOP");
        } else {
            startTxEmulate(tr);
        }
    }

    private void startTxEmulate(TagRecord tr) {
        txHits = 0;
        String uid = tr.uid.replaceAll("[^0-9A-Fa-f]", "");
        if (uid.length() != 8 && uid.length() != 14) uid = "04F50A01223344";
        String nhex = tr.ndefHex;
        if (nhex == null || nhex.isEmpty()) nhex = toHex(buildNdefPayload(tr.ndefText));
        if (nhex.isEmpty()) nhex = "00";
        // Use ISO-DEP SAK 20 when serving NDEF Type-4 payload so phones/readers read NDEF + UID cleanly
        sendCmd("TX_START 20 " + uid + " " + nhex);
        if (curTab == 0) {
            rxDataTv.setText("TX ACTIVE (" + uid + ")\nPayload: " + tr.ndefText + "\nHold back cover to another phone/reader!");
        } else if (curTab == 2) {
            customInfoTv.setText("TX ACTIVE (" + uid + ")\nHold back cover to another NFC phone/reader!");
        } else {
            toast("TX Active: " + tr.name + " (" + uid + ")");
        }
    }

    private void showSavedOptions(final TagRecord tr) {
        String[] opts = { "Transmit RF (OK)", "Write to Blank Tag", "View Details", "Delete File" };
        new AlertDialog.Builder(this, AlertDialog.THEME_DEVICE_DEFAULT_DARK)
            .setTitle(tr.name + " (" + tr.uid + ")")
            .setItems(opts, new DialogInterface.OnClickListener() {
                @Override public void onClick(DialogInterface d, int which) {
                    if (which == 0) startTxEmulate(tr);
                    else if (which == 1) {
                        String nhex = (tr.ndefHex == null || tr.ndefHex.isEmpty()) ? toHex(buildNdefPayload(tr.ndefText)) : tr.ndefHex;
                        sendCmd("WRITE_START " + nhex);
                        toast("Hold blank Type-2 tag to back...");
                    } else if (which == 2) {
                        new AlertDialog.Builder(NfcActivity.this, AlertDialog.THEME_DEVICE_DEFAULT_DARK)
                            .setTitle(tr.name)
                            .setMessage("UID: " + tr.uid + "\nTech: " + tr.tech + "\nATQA: " + tr.atqa + "  SAK: " + tr.sak
                                + "\nPages: " + tr.pages + "\nData: " + tr.ndefText + "\n\nHex: " + tr.ndefHex)
                            .setPositiveButton("TX Now", new DialogInterface.OnClickListener() {
                                @Override public void onClick(DialogInterface dd, int ww) { startTxEmulate(tr); }
                            })
                            .setNegativeButton("Close", null).show();
                    } else if (which == 3) {
                        new File(getStorageDir(), tr.filename).delete();
                        reloadSavedList();
                        toast("Deleted");
                    }
                }
            }).show();
    }

    private void sendCmd(final String cmd) {
        new Thread(new Runnable() {
            @Override public void run() {
                try {
                    OutputStream os = sockOut;
                    if (os != null) {
                        synchronized (NfcActivity.this) {
                            if (sockOut != null) {
                                sockOut.write((cmd + "\n").getBytes("UTF-8"));
                                sockOut.flush();
                            }
                        }
                    } else if (running) {
                        ui.post(new Runnable() { @Override public void run() { if (running) toast("Starting NFC daemon..."); } });
                    }
                } catch (Exception e) {
                    if (running) {
                        ui.post(new Runnable() { @Override public void run() { if (running) toast("NFC link err: " + e.getMessage()); } });
                    }
                }
            }
        }).start();
    }

    private void connectDaemonLoop() {
        new Thread(new Runnable() {
            @Override public void run() {
                int attempts = 0;
                while (running) {
                    Socket s = null;
                    try {
                        s = new Socket("127.0.0.1", NFCD_PORT);
                        synchronized (NfcActivity.this) {
                            sock = s;
                            sockOut = s.getOutputStream();
                            sockOut.write("STATUS\n".getBytes("UTF-8"));
                            sockOut.flush();
                        }
                        BufferedReader br = new BufferedReader(new InputStreamReader(s.getInputStream(), "UTF-8"));
                        String line;
                        while (running && (line = br.readLine()) != null) {
                            final String ln = line;
                            ui.post(new Runnable() { @Override public void run() { handleDaemonLine(ln); } });
                        }
                    } catch (Exception e) {
                        attempts++;
                        if (attempts == 1 && running) {
                            try {
                                Runtime.getRuntime().exec(new String[]{"su", "-c", "/system/xbin/f50y_nfcd --daemon"});
                            } catch (Exception ignored) {}
                        }
                        try { Thread.sleep(1000); } catch (InterruptedException ignored) {}
                    } finally {
                        synchronized (NfcActivity.this) {
                            sockOut = null;
                            sock = null;
                        }
                        if (s != null) { try { s.close(); } catch (Exception ignored) {} }
                    }
                }
            }
        }).start();
    }

    private void handleDaemonLine(String line) {
        if (line.startsWith("STATE|")) {
            String st = line.substring(6);
            if (st.startsWith("RX_")) rfMode = "RX";
            else if (st.startsWith("TX_")) rfMode = "TX";
            else if (st.startsWith("WRITE_")) rfMode = "WRITE";
            else rfMode = "IDLE";
            updateStatusBadge();
            if ("IDLE".equals(rfMode) && curTab == 2) customInfoTv.setText("RF Stopped (0 mA Idle)");
        } else if (line.startsWith("STATUS|")) {
            chipInfo = line;
            if (lastScanned == null) rxMetaTv.setText(chipInfo);
        } else if (line.startsWith("TAG|")) {
            try {
                JSONObject o = new JSONObject(line.substring(4));
                TagRecord tr = new TagRecord();
                tr.uid = o.optString("uid", "");
                tr.atqa = o.optString("atqa", "");
                tr.sak = o.optString("sak", "20");
                tr.tech = o.optString("tech", "NFC");
                tr.pages = o.optInt("pages", 0);
                tr.ndefText = o.optString("ndef_text", "");
                tr.ndefHex = o.optString("ndef_hex", "");
                tr.pagesHex = o.optString("pages_hex", "");
                lastScanned = tr;
                rxUidTv.setText("UID: " + tr.uid);
                rxMetaTv.setText(tr.tech + "  ATQA:" + tr.atqa + "  SAK:" + tr.sak + "  Pages:" + tr.pages);
                String body = !tr.ndefText.isEmpty() ? ("Text/URL:\n" + tr.ndefText) : "(UID / Raw tag — no NDEF message)";
                if (!tr.pagesHex.isEmpty()) body += "\n\nBlocks:\n" + tr.pagesHex;
                rxDataTv.setText(body);
                toast("Tag Read: " + tr.uid);
            } catch (Exception ignored) {}
        } else if (line.startsWith("TX_HIT|")) {
            txHits++;
            updateStatusBadge();
            String msg = line.substring(7);
            toast(msg);
            if (curTab == 2) customInfoTv.setText("TX Hits=" + txHits + ": " + msg);
        } else if (line.startsWith("WRITE_OK|")) {
            rfMode = "IDLE"; updateStatusBadge();
            String m = line.substring(9);
            toast(m);
            customInfoTv.setText(m);
        } else if (line.startsWith("WRITE_ERR|") || line.startsWith("ERR|")) {
            rfMode = "IDLE"; updateStatusBadge();
            String m = line.substring(line.indexOf('|') + 1);
            toast(m);
            if (curTab == 0) rxDataTv.setText(m);
            else if (curTab == 2) customInfoTv.setText(m);
        }
    }

    private void toast(String s) {
        Toast.makeText(this, s, Toast.LENGTH_SHORT).show();
    }

    @Override
    public boolean dispatchKeyEvent(KeyEvent ev) {
        if (ev.getAction() == KeyEvent.ACTION_DOWN) {
            int kc = ev.getKeyCode();
            boolean typing = (getCurrentFocus() == customTextEt || getCurrentFocus() == customUidEt);
            if (!typing) {
                if (kc == KeyEvent.KEYCODE_1) { switchTab(0); return true; }
                if (kc == KeyEvent.KEYCODE_2) { switchTab(1); return true; }
                if (kc == KeyEvent.KEYCODE_3) { switchTab(2); return true; }
                if (kc == KeyEvent.KEYCODE_0) { sendCmd("STOP"); toast("RF Stopped"); return true; }
                if (kc == KeyEvent.KEYCODE_STAR || kc == KeyEvent.KEYCODE_MENU) {
                    if (curTab == 0) { promptSaveLast(); return true; }
                    if (curTab == 1 && selSaved >= 0 && selSaved < savedItems.size()) {
                        showSavedOptions(savedItems.get(selSaved));
                        return true;
                    }
                    if (curTab == 2) { saveCustomFile(); return true; }
                }
            }
            if (kc == KeyEvent.KEYCODE_BACK && !"IDLE".equals(rfMode)) {
                sendCmd("STOP");
                toast("Stopped RF (" + rfMode + ")");
                return true;
            }
        }
        return super.dispatchKeyEvent(ev);
    }

    @Override
    protected void onDestroy() {
        super.onDestroy();
        running = false;
        new Thread(new Runnable() {
            @Override public void run() {
                synchronized (NfcActivity.this) {
                    try {
                        if (sockOut != null) {
                            sockOut.write("STOP\n".getBytes("UTF-8"));
                            sockOut.flush();
                        }
                    } catch (Exception ignored) {}
                    sockOut = null;
                    try { if (sock != null) sock.close(); } catch (Exception ignored) {}
                    sock = null;
                }
            }
        }).start();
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
                t1.setTextSize(10.5f);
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
            bg.setColor(sel ? 0xFF1E1B4B : 0xFF0F172A);
            if (sel) bg.setStroke(2, 0xFF7C3AED);
            row.setBackground(bg);
            t1.setTextColor(Color.WHITE);
            t2.setTextColor(sel ? 0xFF2DD4BF : 0xFF94A3B8);
            t1.setText(tr.name + "  [" + tr.uid + "]");
            t2.setText(tr.tech + " | " + (tr.ndefText.isEmpty() ? "(UID only)" : tr.ndefText));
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
                row.extend((13, 148, 136, 255))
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
    res = {"mipmap-xhdpi/ic_launcher.png": _gen_nfc_icon_png(96)}
    return compile_fn(
        "F50YNfc",
        os.path.join("com", "f50y", "nfc"),
        NFC_MANIFEST,
        {"NfcActivity.java": NFC_ACTIVITY_JAVA},
        res_files=res,
    )


if __name__ == "__main__":
    import f50y_android_apps as apps_builder
    build_nfc_apk(apps_builder.compile_apk)
