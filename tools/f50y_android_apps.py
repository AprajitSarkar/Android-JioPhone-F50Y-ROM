#!/usr/bin/env python3
"""
Builds native F50Y Android 6.0.1 (API 23) system APKs tuned for 240x320 T9 keypad + D-pad + touch/mouse:
  1) F50YLauncher.apk (com.f50y.launcher) - D-pad/number-key/touch HOME launcher
  2) F50YKeyIME.apk   (com.f50y.ime)      - T9 multi-tap + PC keyboard InputMethodService
"""

import os
import shutil
import subprocess

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SDK_DIR = r"C:\Users\Aprajit\tools\android-sdk"
BT_DIR = os.path.join(SDK_DIR, "build-tools", "34.0.0")
ANDROID_JAR = os.path.join(SDK_DIR, "platforms", "android-34", "android.jar")
JDK_BIN = r"C:\Users\Aprajit\tools\jdk-17\jdk-17.0.20.1+1\bin"
JAVAC = os.path.join(JDK_BIN, "javac.exe")
KEYTOOL = os.path.join(JDK_BIN, "keytool.exe")
AAPT2 = os.path.join(BT_DIR, "aapt2.exe")
D8 = os.path.join(BT_DIR, "d8.bat")
ZIPALIGN = os.path.join(BT_DIR, "zipalign.exe")
APKSIGNER = os.path.join(BT_DIR, "apksigner.bat")

BUILD_ROOT = os.path.join(ROOT_DIR, "custom", "android_apps_build")
KEYSTORE = os.path.join(BUILD_ROOT, "f50y_dev.jks")


def ensure_keystore() -> str:
    os.makedirs(BUILD_ROOT, exist_ok=True)
    if not os.path.exists(KEYSTORE):
        subprocess.run(
            [
                KEYTOOL, "-genkeypair", "-v",
                "-keystore", KEYSTORE,
                "-storepass", "f50yandroid",
                "-keypass", "f50yandroid",
                "-alias", "f50y",
                "-keyalg", "RSA", "-keysize", "2048", "-validity", "10000",
                "-dname", "CN=F50Y,O=F50Y,C=IN",
            ],
            check=True, capture_output=True, text=True,
        )
    return KEYSTORE


LAUNCHER_MANIFEST = """<?xml version="1.0" encoding="utf-8"?>
<manifest xmlns:android="http://schemas.android.com/apk/res/android"
    package="com.f50y.launcher"
    android:versionCode="3"
    android:versionName="3.0">
    <uses-sdk android:minSdkVersion="23" android:targetSdkVersion="23" />
    <uses-permission android:name="android.permission.CALL_PHONE" />
    <uses-permission android:name="android.permission.READ_CONTACTS" />
    <uses-permission android:name="android.permission.ACCESS_WIFI_STATE" />
    <application
        android:label="F50Y Home"
        android:allowBackup="false">
        <activity
            android:name=".LauncherActivity"
            android:label="F50Y Home"
            android:launchMode="singleTask"
            android:clearTaskOnLaunch="true"
            android:stateNotNeeded="true"
            android:theme="@android:style/Theme.Material.NoActionBar"
            android:exported="true">
            <intent-filter>
                <action android:name="android.intent.action.MAIN" />
                <category android:name="android.intent.category.HOME" />
                <category android:name="android.intent.category.DEFAULT" />
                <category android:name="android.intent.category.MONKEY" />
            </intent-filter>
        </activity>
        <activity
            android:name=".DialpadActivity"
            android:label="Dialpad"
            android:taskAffinity="com.f50y.dialpad"
            android:launchMode="singleTop"
            android:theme="@android:style/Theme.Material.NoActionBar"
            android:exported="true">
            <intent-filter>
                <action android:name="android.intent.action.MAIN" />
                <category android:name="android.intent.category.LAUNCHER" />
            </intent-filter>
        </activity>
    </application>
</manifest>
"""

LAUNCHER_JAVA = r"""package com.f50y.launcher;

import android.app.Activity;
import android.content.BroadcastReceiver;
import android.content.ComponentName;
import android.content.Context;
import android.content.Intent;
import android.content.IntentFilter;
import android.content.pm.PackageManager;
import android.content.pm.ResolveInfo;
import android.graphics.Color;
import android.graphics.Typeface;
import android.graphics.drawable.Drawable;
import android.graphics.drawable.GradientDrawable;
import android.net.wifi.WifiInfo;
import android.net.wifi.WifiManager;
import android.os.BatteryManager;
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
import android.widget.FrameLayout;
import android.widget.GridView;
import android.widget.ImageView;
import android.widget.LinearLayout;
import android.widget.TextView;
import java.text.SimpleDateFormat;
import java.util.ArrayList;
import java.util.Collections;
import java.util.Comparator;
import java.util.Date;
import java.util.List;
import java.util.Locale;

public class LauncherActivity extends Activity {
    static class AppItem {
        String label;
        String pkg;
        String cls;
        Drawable icon;
    }

    private final List<AppItem> apps = new ArrayList<>();
    private FrameLayout rootDeck;
    private LinearLayout homePane;
    private LinearLayout menuPane;
    private GridView grid;
    private TextView hdrLeft;
    private TextView hdrRight;
    private TextView homeStatusLeft;
    private TextView homeStatusRight;
    private TextView homeClock;
    private TextView homeSec;
    private TextView homeDate;
    private TextView homeWifiInfo;
    private final LinearLayout[] dockCards = new LinearLayout[4];
    private final TextView[] dockLabels = new TextView[4];
    private AppAdapter adapter;
    private int selectedPos = 0;
    private int homeDockIdx = 0;
    private boolean inMenu = false;

    private final Handler clockHandler = new Handler(Looper.getMainLooper());
    private final Runnable clockTask = new Runnable() {
        @Override
        public void run() {
            updateClockAndStatus();
            clockHandler.postDelayed(this, 1000L);
        }
    };

    private final BroadcastReceiver tickRx = new BroadcastReceiver() {
        @Override
        public void onReceive(Context c, Intent i) {
            updateClockAndStatus();
        }
    };

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);

        rootDeck = new FrameLayout(this);
        rootDeck.setBackgroundColor(0xFF070D19);

        buildHomePane();
        buildMenuPane();

        rootDeck.addView(homePane, new FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));
        rootDeck.addView(menuPane, new FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));

        setContentView(rootDeck);
        loadApps();
        showHome();
        updateClockAndStatus();
    }

    private void buildHomePane() {
        homePane = new LinearLayout(this);
        homePane.setOrientation(LinearLayout.VERTICAL);
        GradientDrawable bgGrad = new GradientDrawable(
            GradientDrawable.Orientation.TOP_BOTTOM,
            new int[] { 0xFF0A1628, 0xFF070E1A, 0xFF040914 }
        );
        homePane.setBackground(bgGrad);

        LinearLayout top = new LinearLayout(this);
        top.setOrientation(LinearLayout.HORIZONTAL);
        top.setBackgroundColor(0x66132238);
        top.setPadding(8, 4, 8, 4);
        homeStatusLeft = new TextView(this);
        homeStatusLeft.setTextColor(0xFF38BDF8);
        homeStatusLeft.setTextSize(10.5f);
        homeStatusLeft.setTypeface(Typeface.DEFAULT_BOLD);
        homeStatusLeft.setText("F50Y Home");
        top.addView(homeStatusLeft, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));

        homeStatusRight = new TextView(this);
        homeStatusRight.setTextColor(0xFFE2E8F0);
        homeStatusRight.setTextSize(10.5f);
        homeStatusRight.setTypeface(Typeface.DEFAULT_BOLD);
        top.addView(homeStatusRight);
        homePane.addView(top, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));

        LinearLayout hero = new LinearLayout(this);
        hero.setOrientation(LinearLayout.VERTICAL);
        hero.setGravity(Gravity.CENTER);
        hero.setPadding(8, 12, 8, 8);

        LinearLayout timeRow = new LinearLayout(this);
        timeRow.setOrientation(LinearLayout.HORIZONTAL);
        timeRow.setGravity(Gravity.CENTER_HORIZONTAL | Gravity.BOTTOM);

        homeClock = new TextView(this);
        homeClock.setTextColor(Color.WHITE);
        homeClock.setTextSize(38f);
        homeClock.setTypeface(Typeface.create("sans-serif-light", Typeface.BOLD));
        homeClock.setIncludeFontPadding(false);
        timeRow.addView(homeClock);

        homeSec = new TextView(this);
        homeSec.setTextColor(0xFF38BDF8);
        homeSec.setTextSize(14f);
        homeSec.setTypeface(Typeface.MONOSPACE, Typeface.BOLD);
        homeSec.setPadding(4, 0, 0, 5);
        timeRow.addView(homeSec);
        hero.addView(timeRow);

        homeDate = new TextView(this);
        homeDate.setTextColor(0xFF94A3B8);
        homeDate.setTextSize(12f);
        homeDate.setGravity(Gravity.CENTER);
        homeDate.setPadding(0, 2, 0, 8);
        hero.addView(homeDate);

        homeWifiInfo = new TextView(this);
        homeWifiInfo.setTextColor(0xFFCBD5E1);
        homeWifiInfo.setTextSize(10f);
        homeWifiInfo.setGravity(Gravity.CENTER);
        homeWifiInfo.setPadding(10, 5, 10, 5);
        GradientDrawable pill = new GradientDrawable();
        pill.setColor(0x441E293B);
        pill.setCornerRadius(14f);
        pill.setStroke(1, 0x66334155);
        homeWifiInfo.setBackground(pill);
        hero.addView(homeWifiInfo, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT));

        homePane.addView(hero, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, 0, 1f));

        LinearLayout dockRow = new LinearLayout(this);
        dockRow.setOrientation(LinearLayout.HORIZONTAL);
        dockRow.setPadding(6, 4, 6, 8);

        final String[] icons = { "\u229e", "\u266b", "\u260e", "\u2699" };
        final String[] names = { "Menu", "Convx", "Dial", "Setup" };
        for (int i = 0; i < 4; i++) {
            final int idx = i;
            LinearLayout card = new LinearLayout(this);
            card.setOrientation(LinearLayout.VERTICAL);
            card.setGravity(Gravity.CENTER);
            card.setPadding(2, 8, 2, 8);
            card.setClickable(true);
            card.setOnClickListener(new View.OnClickListener() {
                @Override
                public void onClick(View v) {
                    homeDockIdx = idx;
                    renderHomeDock();
                    activateHomeDock(idx);
                }
            });

            TextView ic = new TextView(this);
            ic.setText(icons[i]);
            ic.setTextSize(18f);
            ic.setTextColor(i == 1 ? 0xFFFA2D48 : 0xFFE2E8F0);
            ic.setGravity(Gravity.CENTER);
            card.addView(ic);

            TextView lb = new TextView(this);
            lb.setText(names[i]);
            lb.setTextSize(9.5f);
            lb.setTextColor(0xFFE2E8F0);
            lb.setGravity(Gravity.CENTER);
            lb.setPadding(0, 2, 0, 0);
            card.addView(lb);

            LinearLayout.LayoutParams clp = new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f);
            clp.setMargins(2, 0, 2, 0);
            dockRow.addView(card, clp);
            dockCards[i] = card;
            dockLabels[i] = lb;
        }
        homePane.addView(dockRow, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));

        LinearLayout skBar = new LinearLayout(this);
        skBar.setOrientation(LinearLayout.HORIZONTAL);
        skBar.setBackgroundColor(0xFF0F172A);
        skBar.setPadding(6, 4, 6, 4);

        TextView skL = new TextView(this);
        skL.setText("Bar");
        skL.setTextColor(0xFF94A3B8);
        skL.setTextSize(10f);
        skL.setGravity(Gravity.START);
        skBar.addView(skL, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));

        TextView skC = new TextView(this);
        skC.setText("MENU");
        skC.setTextColor(0xFF38BDF8);
        skC.setTextSize(10.5f);
        skC.setTypeface(Typeface.DEFAULT_BOLD);
        skC.setGravity(Gravity.CENTER);
        skC.setClickable(true);
        skC.setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View v) { showMenu(); }
        });
        skBar.addView(skC, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));

        TextView skR = new TextView(this);
        skR.setText("Dialer");
        skR.setTextColor(0xFF94A3B8);
        skR.setTextSize(10f);
        skR.setGravity(Gravity.END);
        skR.setClickable(true);
        skR.setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View v) { openDialer(null); }
        });
        skBar.addView(skR, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));

        homePane.addView(skBar, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));
    }

    private void buildMenuPane() {
        menuPane = new LinearLayout(this);
        menuPane.setOrientation(LinearLayout.VERTICAL);
        menuPane.setBackgroundColor(0xFF0B1220);

        LinearLayout hdr = new LinearLayout(this);
        hdr.setOrientation(LinearLayout.HORIZONTAL);
        hdr.setBackgroundColor(0xFF132238);
        hdr.setPadding(6, 3, 6, 3);
        hdr.setGravity(Gravity.CENTER_VERTICAL);

        hdrLeft = new TextView(this);
        hdrLeft.setTextColor(0xFF38BDF8);
        hdrLeft.setTextSize(11f);
        hdrLeft.setTypeface(Typeface.DEFAULT_BOLD);
        hdr.addView(hdrLeft, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));

        hdrRight = new TextView(this);
        hdrRight.setTextColor(0xFFE2E8F0);
        hdrRight.setTextSize(11f);
        hdrRight.setTypeface(Typeface.DEFAULT_BOLD);
        hdr.addView(hdrRight);
        menuPane.addView(hdr, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));

        grid = new GridView(this);
        grid.setNumColumns(3);
        grid.setVerticalSpacing(4);
        grid.setHorizontalSpacing(4);
        grid.setPadding(4, 4, 4, 4);
        grid.setStretchMode(GridView.STRETCH_COLUMN_WIDTH);
        grid.setSelector(android.R.color.transparent);
        grid.setFocusable(true);
        grid.setFocusableInTouchMode(true);
        adapter = new AppAdapter();
        grid.setAdapter(adapter);

        grid.setOnItemSelectedListener(new AdapterView.OnItemSelectedListener() {
            @Override
            public void onItemSelected(AdapterView<?> parent, View v, int pos, long id) {
                selectedPos = pos;
                adapter.notifyDataSetChanged();
            }
            @Override
            public void onNothingSelected(AdapterView<?> parent) {}
        });
        grid.setOnItemClickListener(new AdapterView.OnItemClickListener() {
            @Override
            public void onItemClick(AdapterView<?> parent, View v, int pos, long id) {
                selectedPos = pos;
                adapter.notifyDataSetChanged();
                launchAt(pos);
            }
        });

        menuPane.addView(grid, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, 0, 1f));

        TextView foot = new TextView(this);
        foot.setBackgroundColor(0xFF0F172A);
        foot.setTextColor(0xFF94A3B8);
        foot.setTextSize(9.5f);
        foot.setGravity(Gravity.CENTER);
        foot.setPadding(2, 2, 2, 2);
        foot.setText("OK:Open  1-9:App  Back:Home  *H:Vol #H:Mouse");
        menuPane.addView(foot, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));
    }

    private void renderHomeDock() {
        for (int i = 0; i < 4; i++) {
            GradientDrawable bg = new GradientDrawable();
            bg.setCornerRadius(8f);
            if (i == homeDockIdx) {
                bg.setColor(i == 1 ? 0xFF4C0D19 : 0xFF0E7490);
                bg.setStroke(2, i == 1 ? 0xFFFA2D48 : 0xFF38BDF8);
                dockLabels[i].setTextColor(Color.WHITE);
                dockLabels[i].setTypeface(Typeface.DEFAULT_BOLD);
            } else {
                bg.setColor(0xCC132238);
                bg.setStroke(1, 0xFF334155);
                dockLabels[i].setTextColor(0xFFCBD5E1);
                dockLabels[i].setTypeface(Typeface.DEFAULT);
            }
            dockCards[i].setBackground(bg);
        }
    }

    private void showHome() {
        inMenu = false;
        homePane.setVisibility(View.VISIBLE);
        menuPane.setVisibility(View.GONE);
        renderHomeDock();
        homePane.requestFocus();
    }

    private void showMenu() {
        inMenu = true;
        loadApps();
        homePane.setVisibility(View.GONE);
        menuPane.setVisibility(View.VISIBLE);
        grid.requestFocus();
        grid.setSelection(selectedPos);
        adapter.notifyDataSetChanged();
    }

    private void activateHomeDock(int idx) {
        if (idx == 0) {
            showMenu();
        } else if (idx == 1) {
            Intent c = getPackageManager().getLaunchIntentForPackage("com.convx.music");
            if (c != null) {
                c.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
                startActivity(c);
            } else {
                showMenu();
            }
        } else if (idx == 2) {
            openDialer(null);
        } else if (idx == 3) {
            try { startActivity(new Intent(Settings.ACTION_SETTINGS).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)); } catch (Exception ignored) {}
        }
    }

    private void openDialer(String digit) {
        try {
            Intent i = new Intent(this, DialpadActivity.class);
            if (digit != null) i.putExtra("digit", digit);
            startActivity(i);
        } catch (Exception ignored) {}
    }

    @Override
    protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        setIntent(intent);
        showHome();
    }

    @Override
    protected void onResume() {
        super.onResume();
        loadApps();
        updateClockAndStatus();
        IntentFilter f = new IntentFilter();
        f.addAction(Intent.ACTION_TIME_TICK);
        f.addAction(Intent.ACTION_BATTERY_CHANGED);
        registerReceiver(tickRx, f);
        clockHandler.removeCallbacks(clockTask);
        clockHandler.postDelayed(clockTask, 1000L);
        if (inMenu) {
            grid.requestFocus();
        } else {
            showHome();
        }
    }

    @Override
    protected void onPause() {
        super.onPause();
        clockHandler.removeCallbacks(clockTask);
        try { unregisterReceiver(tickRx); } catch (Exception ignored) {}
    }

    private void updateClockAndStatus() {
        Date now = new Date();
        String hm = new SimpleDateFormat("HH:mm", Locale.US).format(now);
        String ss = new SimpleDateFormat("ss", Locale.US).format(now);
        String dt = new SimpleDateFormat("EEE, MMM d", Locale.US).format(now);
        int bat = -1;
        try {
            BatteryManager bm = (BatteryManager) getSystemService(BATTERY_SERVICE);
            if (bm != null) bat = bm.getIntProperty(BatteryManager.BATTERY_PROPERTY_CAPACITY);
        } catch (Exception ignored) {}
        String wifi = "WiFi:OFF";
        String ssid = "No Wi-Fi";
        try {
            WifiManager wm = (WifiManager) getApplicationContext().getSystemService(WIFI_SERVICE);
            if (wm != null && wm.isWifiEnabled()) {
                wifi = "WiFi:ON";
                WifiInfo wi = wm.getConnectionInfo();
                if (wi != null && wi.getSSID() != null && !wi.getSSID().equals("<unknown ssid>")) {
                    ssid = wi.getSSID().replace("\"", "");
                } else {
                    ssid = "Wi-Fi Ready";
                }
            }
        } catch (Exception ignored) {}
        homeClock.setText(hm);
        homeSec.setText(":" + ss);
        homeDate.setText(dt);
        homeWifiInfo.setText(ssid + (bat >= 0 ? "  \u2022  " + bat + "%" : ""));
        homeStatusLeft.setText("F50Y Home");
        homeStatusRight.setText((bat >= 0 ? bat + "% " : "") + wifi);
        hdrLeft.setText("Apps (" + apps.size() + ")");
        hdrRight.setText((bat >= 0 ? bat + "% " : "") + hm);
    }

    private void loadApps() {
        PackageManager pm = getPackageManager();
        Intent q = new Intent(Intent.ACTION_MAIN, null);
        q.addCategory(Intent.CATEGORY_LAUNCHER);
        List<ResolveInfo> ris = pm.queryIntentActivities(q, 0);
        apps.clear();
        for (ResolveInfo ri : ris) {
            if (ri.activityInfo == null) continue;
            if (getPackageName().equals(ri.activityInfo.packageName)) continue;
            AppItem it = new AppItem();
            CharSequence lbl = ri.loadLabel(pm);
            it.label = lbl != null ? lbl.toString() : ri.activityInfo.packageName;
            it.pkg = ri.activityInfo.packageName;
            it.cls = ri.activityInfo.name;
            it.icon = ri.loadIcon(pm);
            apps.add(it);
        }
        Collections.sort(apps, new Comparator<AppItem>() {
            @Override
            public int compare(AppItem a, AppItem b) {
                return a.label.compareToIgnoreCase(b.label);
            }
        });
        if (selectedPos >= apps.size()) selectedPos = Math.max(0, apps.size() - 1);
        adapter.notifyDataSetChanged();
    }

    private void launchAt(int pos) {
        if (pos < 0 || pos >= apps.size()) return;
        AppItem it = apps.get(pos);
        try {
            Intent i = new Intent(Intent.ACTION_MAIN);
            i.addCategory(Intent.CATEGORY_LAUNCHER);
            i.setComponent(new ComponentName(it.pkg, it.cls));
            i.setFlags(Intent.FLAG_ACTIVITY_NEW_TASK | Intent.FLAG_ACTIVITY_RESET_TASK_IF_NEEDED);
            startActivity(i);
        } catch (Exception ignored) {}
    }

    @Override
    public boolean onKeyDown(int keyCode, KeyEvent event) {
        if (!inMenu) {
            if (keyCode == KeyEvent.KEYCODE_DPAD_LEFT) {
                homeDockIdx = (homeDockIdx + 3) % 4;
                renderHomeDock();
                return true;
            }
            if (keyCode == KeyEvent.KEYCODE_DPAD_RIGHT) {
                homeDockIdx = (homeDockIdx + 1) % 4;
                renderHomeDock();
                return true;
            }
            if (keyCode == KeyEvent.KEYCODE_DPAD_UP || keyCode == KeyEvent.KEYCODE_DPAD_DOWN) {
                showMenu();
                return true;
            }
            if (keyCode == KeyEvent.KEYCODE_DPAD_CENTER || keyCode == KeyEvent.KEYCODE_ENTER) {
                activateHomeDock(homeDockIdx);
                return true;
            }
            if (keyCode >= KeyEvent.KEYCODE_0 && keyCode <= KeyEvent.KEYCODE_9) {
                openDialer(String.valueOf(keyCode - KeyEvent.KEYCODE_0));
                return true;
            }
            if (keyCode == KeyEvent.KEYCODE_STAR) {
                openDialer("*");
                return true;
            }
            if (keyCode == KeyEvent.KEYCODE_POUND) {
                openDialer("#");
                return true;
            }
            if (keyCode == KeyEvent.KEYCODE_CALL) {
                openDialer(null);
                return true;
            }
            if (keyCode == KeyEvent.KEYCODE_MENU) {
                showMenu();
                return true;
            }
            if (keyCode == KeyEvent.KEYCODE_BACK || keyCode == KeyEvent.KEYCODE_HOME) {
                return true;
            }
            return super.onKeyDown(keyCode, event);
        }

        if (keyCode >= KeyEvent.KEYCODE_1 && keyCode <= KeyEvent.KEYCODE_9) {
            launchAt(keyCode - KeyEvent.KEYCODE_1);
            return true;
        }
        if (keyCode == KeyEvent.KEYCODE_CALL) {
            openDialer(null);
            return true;
        }
        if (keyCode == KeyEvent.KEYCODE_0) {
            try { startActivity(new Intent(Settings.ACTION_SETTINGS).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)); } catch (Exception ignored) {}
            return true;
        }
        if (keyCode == KeyEvent.KEYCODE_STAR) {
            try { startActivity(new Intent(Settings.ACTION_WIFI_SETTINGS).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)); } catch (Exception ignored) {}
            return true;
        }
        if (keyCode == KeyEvent.KEYCODE_MENU) {
            showHome();
            return true;
        }
        if (keyCode == KeyEvent.KEYCODE_DPAD_CENTER || keyCode == KeyEvent.KEYCODE_ENTER) {
            launchAt(selectedPos);
            return true;
        }
        if (keyCode == KeyEvent.KEYCODE_BACK || keyCode == KeyEvent.KEYCODE_HOME) {
            showHome();
            return true;
        }
        return super.onKeyDown(keyCode, event);
    }

    class AppAdapter extends BaseAdapter {
        @Override public int getCount() { return apps.size(); }
        @Override public Object getItem(int p) { return apps.get(p); }
        @Override public long getItemId(int p) { return p; }
        @Override
        public View getView(int p, View convertView, ViewGroup parent) {
            LinearLayout cell;
            ImageView iv;
            TextView tv;
            if (convertView == null) {
                cell = new LinearLayout(LauncherActivity.this);
                cell.setOrientation(LinearLayout.VERTICAL);
                cell.setGravity(Gravity.CENTER);
                cell.setPadding(3, 5, 3, 5);
                iv = new ImageView(LauncherActivity.this);
                iv.setScaleType(ImageView.ScaleType.FIT_CENTER);
                LinearLayout.LayoutParams ilp = new LinearLayout.LayoutParams(34, 34);
                cell.addView(iv, ilp);
                tv = new TextView(LauncherActivity.this);
                tv.setTextSize(10f);
                tv.setTextColor(Color.WHITE);
                tv.setGravity(Gravity.CENTER);
                tv.setMaxLines(1);
                tv.setEllipsize(TextUtils.TruncateAt.END);
                cell.addView(tv, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));
            } else {
                cell = (LinearLayout) convertView;
                iv = (ImageView) cell.getChildAt(0);
                tv = (TextView) cell.getChildAt(1);
            }
            AppItem it = apps.get(p);
            iv.setImageDrawable(it.icon);
            String prefix = (p < 9) ? ((p + 1) + ".") : "";
            tv.setText(prefix + it.label);
            GradientDrawable bg = new GradientDrawable();
            bg.setCornerRadius(6f);
            if (p == selectedPos) {
                bg.setColor(0xFF0E7490);
                bg.setStroke(2, 0xFF38BDF8);
            } else {
                bg.setColor(0xFF1E293B);
                bg.setStroke(1, 0xFF334155);
            }
            cell.setBackground(bg);
            return cell;
        }
    }
}
"""

DIALPAD_JAVA = r"""package com.f50y.launcher;

import android.app.Activity;
import android.content.Intent;
import android.database.Cursor;
import android.graphics.Color;
import android.graphics.Typeface;
import android.net.Uri;
import android.os.Bundle;
import android.provider.ContactsContract;
import android.view.Gravity;
import android.view.KeyEvent;
import android.view.View;
import android.view.ViewGroup;
import android.widget.AdapterView;
import android.widget.BaseAdapter;
import android.widget.LinearLayout;
import android.widget.ListView;
import android.widget.TextView;
import java.util.ArrayList;
import java.util.List;

public class DialpadActivity extends Activity {
    static class ContactRow {
        String name;
        String number;
    }

    private final StringBuilder numBuf = new StringBuilder();
    private final List<ContactRow> matches = new ArrayList<>();
    private TextView numView;
    private ListView listView;
    private MatchAdapter adapter;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);

        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setBackgroundColor(0xFF0B1220);

        TextView hdr = new TextView(this);
        hdr.setBackgroundColor(0xFF132238);
        hdr.setTextColor(0xFF38BDF8);
        hdr.setTextSize(11.5f);
        hdr.setTypeface(Typeface.DEFAULT_BOLD);
        hdr.setPadding(8, 4, 8, 4);
        hdr.setText("F50Y Dialpad (0-9, *, #)");
        root.addView(hdr, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));

        numView = new TextView(this);
        numView.setBackgroundColor(0xFF111827);
        numView.setTextColor(0xFF34D399);
        numView.setTextSize(22f);
        numView.setTypeface(Typeface.MONOSPACE, Typeface.BOLD);
        numView.setGravity(Gravity.CENTER_VERTICAL | Gravity.END);
        numView.setPadding(8, 10, 8, 10);
        numView.setSingleLine(true);
        numView.setHint("Type number...");
        numView.setHintTextColor(0xFF475569);
        numView.setText("");
        root.setFocusable(true);
        root.setFocusableInTouchMode(true);
        root.addView(numView, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));

        listView = new ListView(this);
        listView.setFocusable(true);
        listView.setDividerHeight(1);
        adapter = new MatchAdapter();
        listView.setAdapter(adapter);
        listView.setOnItemClickListener(new AdapterView.OnItemClickListener() {
            @Override
            public void onItemClick(AdapterView<?> parent, View v, int pos, long id) {
                if (pos >= 0 && pos < matches.size()) {
                    placeCall(matches.get(pos).number);
                }
            }
        });
        root.addView(listView, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, 0, 1f));

        TextView foot = new TextView(this);
        foot.setBackgroundColor(0xFF0F172A);
        foot.setTextColor(0xFF94A3B8);
        foot.setTextSize(9.5f);
        foot.setGravity(Gravity.CENTER);
        foot.setPadding(2, 3, 2, 3);
        foot.setText("CALL/OK:Dial  SoftR:Del  SoftL:Save");
        root.addView(foot, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));

        setContentView(root);
        root.requestFocus();
        String initDigit = getIntent() != null ? getIntent().getStringExtra("digit") : null;
        if (initDigit != null && !initDigit.isEmpty()) {
            numBuf.append(initDigit);
        }
        refreshMatches();
    }

    @Override
    protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        setIntent(intent);
        String d = intent != null ? intent.getStringExtra("digit") : null;
        if (d != null && !d.isEmpty()) {
            numBuf.setLength(0);
            numBuf.append(d);
            refreshMatches();
        }
    }

    private void refreshMatches() {
        String q = numBuf.toString();
        numView.setText(q);
        matches.clear();
        try {
            Cursor c = getContentResolver().query(
                ContactsContract.CommonDataKinds.Phone.CONTENT_URI,
                new String[] {
                    ContactsContract.CommonDataKinds.Phone.DISPLAY_NAME,
                    ContactsContract.CommonDataKinds.Phone.NUMBER
                },
                null, null,
                ContactsContract.CommonDataKinds.Phone.DISPLAY_NAME + " ASC"
            );
            if (c != null) {
                try {
                    String ql = q.toLowerCase();
                    while (c.moveToNext() && matches.size() < 25) {
                        String nm = c.getString(0);
                        String ph = c.getString(1);
                        if (ph == null) continue;
                        String clean = ph.replaceAll("[^0-9+*#]", "");
                        if (q.isEmpty() || clean.contains(q) || (nm != null && nm.toLowerCase().contains(ql))) {
                            ContactRow r = new ContactRow();
                            r.name = nm != null ? nm : ph;
                            r.number = ph;
                            matches.add(r);
                        }
                    }
                } finally {
                    c.close();
                }
            }
        } catch (Exception ignored) {}
        adapter.notifyDataSetChanged();
    }

    private void placeCall(String target) {
        if (target == null || target.trim().isEmpty()) {
            try {
                startActivity(new Intent(Intent.ACTION_VIEW, Uri.parse("content://call_log/calls")).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK));
            } catch (Exception ignored) {}
            return;
        }
        try {
            Intent i = new Intent(Intent.ACTION_CALL, Uri.parse("tel:" + Uri.encode(target.trim())));
            i.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
            startActivity(i);
        } catch (Exception e) {
            try {
                Intent i = new Intent(Intent.ACTION_DIAL, Uri.parse("tel:" + Uri.encode(target.trim())));
                i.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
                startActivity(i);
            } catch (Exception ignored) {}
        }
    }

    private void appendChar(char ch) {
        if (numBuf.length() < 24) {
            numBuf.append(ch);
            refreshMatches();
        }
    }

    @Override
    public boolean dispatchKeyEvent(KeyEvent event) {
        if (event.getAction() == KeyEvent.ACTION_DOWN) {
            int keyCode = event.getKeyCode();
            android.util.Log.i("F50YDial", "key=" + keyCode + " buf=" + numBuf.toString());
            if (keyCode >= KeyEvent.KEYCODE_0 && keyCode <= KeyEvent.KEYCODE_9) {
                appendChar((char) ('0' + (keyCode - KeyEvent.KEYCODE_0)));
                return true;
            }
            if (keyCode == KeyEvent.KEYCODE_STAR) {
                appendChar('*');
                return true;
            }
            if (keyCode == KeyEvent.KEYCODE_POUND) {
                appendChar('#');
                return true;
            }
            if (keyCode == KeyEvent.KEYCODE_DEL) {
                if (numBuf.length() > 0) {
                    numBuf.deleteCharAt(numBuf.length() - 1);
                    refreshMatches();
                }
                return true;
            }
            if (keyCode == KeyEvent.KEYCODE_BACK) {
                if (numBuf.length() > 0) {
                    numBuf.deleteCharAt(numBuf.length() - 1);
                    refreshMatches();
                    return true;
                }
                finish();
                return true;
            }
            if (keyCode == KeyEvent.KEYCODE_CALL || keyCode == KeyEvent.KEYCODE_DPAD_CENTER || keyCode == KeyEvent.KEYCODE_ENTER) {
                int pos = listView.getSelectedItemPosition();
                if (listView.hasFocus() && pos >= 0 && pos < matches.size()) {
                    placeCall(matches.get(pos).number);
                } else {
                    placeCall(numBuf.toString());
                }
                return true;
            }
            if (keyCode == KeyEvent.KEYCODE_MENU) {
                Intent ins = new Intent(ContactsContract.Intents.Insert.ACTION);
                ins.setType(ContactsContract.RawContacts.CONTENT_TYPE);
                if (numBuf.length() > 0) {
                    ins.putExtra(ContactsContract.Intents.Insert.PHONE, numBuf.toString());
                }
                try { startActivity(ins); } catch (Exception ignored) {}
                return true;
            }
        }
        return super.dispatchKeyEvent(event);
    }

    class MatchAdapter extends BaseAdapter {
        @Override public int getCount() { return matches.size(); }
        @Override public Object getItem(int p) { return matches.get(p); }
        @Override public long getItemId(int p) { return p; }
        @Override
        public View getView(int p, View cv, ViewGroup parent) {
            TextView tv = (cv instanceof TextView) ? (TextView) cv : new TextView(DialpadActivity.this);
            tv.setTextColor(Color.WHITE);
            tv.setTextSize(12f);
            tv.setPadding(8, 6, 8, 6);
            ContactRow r = matches.get(p);
            tv.setText(r.name + " (" + r.number + ")");
            return tv;
        }
    }
}
"""


IME_MANIFEST = """<?xml version="1.0" encoding="utf-8"?>
<manifest xmlns:android="http://schemas.android.com/apk/res/android"
    package="com.f50y.ime"
    android:versionCode="1"
    android:versionName="1.0">
    <uses-sdk android:minSdkVersion="23" android:targetSdkVersion="23" />
    <application android:label="F50Y Keypad IME" android:allowBackup="false">
        <service
            android:name=".F50YKeyIME"
            android:label="F50Y T9 Keypad"
            android:permission="android.permission.BIND_INPUT_METHOD"
            android:exported="true">
            <intent-filter>
                <action android:name="android.view.InputMethod" />
            </intent-filter>
            <meta-data android:name="android.view.im" android:resource="@xml/method" />
        </service>
    </application>
</manifest>
"""

IME_METHOD_XML = """<?xml version="1.0" encoding="utf-8"?>
<input-method xmlns:android="http://schemas.android.com/apk/res/android" />
"""

IME_JAVA = r"""package com.f50y.ime;

import android.inputmethodservice.InputMethodService;
import android.os.Handler;
import android.view.Gravity;
import android.view.KeyEvent;
import android.view.View;
import android.view.ViewGroup;
import android.view.inputmethod.EditorInfo;
import android.view.inputmethod.InputConnection;
import android.widget.LinearLayout;
import android.widget.TextView;

public class F50YKeyIME extends InputMethodService {
    private static final String[] T9 = {
        " 0",
        ".,?!@1-:/",
        "abc2",
        "def3",
        "ghi4",
        "jkl5",
        "mno6",
        "pqrs7",
        "tuv8",
        "wxyz9",
    };

    private int mode = 0; // 0=abc, 1=ABC, 2=123
    private boolean inTextEditor = false;
    private int pendingDigit = -1;
    private int pendingIdx = 0;
    private long lastTapMs = 0L;
    private final Handler handler = new Handler();
    private TextView badge;
    private final Runnable commitTimer = new Runnable() {
        @Override public void run() { commitPending(); }
    };

    @Override
    public View onCreateInputView() {
        LinearLayout bar = new LinearLayout(this);
        bar.setOrientation(LinearLayout.HORIZONTAL);
        bar.setBackgroundColor(0xFF0F172A);
        bar.setPadding(6, 2, 6, 2);
        bar.setGravity(Gravity.CENTER_VERTICAL);

        badge = new TextView(this);
        badge.setTextColor(0xFF38BDF8);
        badge.setTextSize(11f);
        bar.addView(badge, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));

        bar.addView(makeBtn("[#Mode]", new View.OnClickListener() {
            @Override public void onClick(View v) { cycleMode(); }
        }));
        bar.addView(makeBtn(" DEL ", new View.OnClickListener() {
            @Override public void onClick(View v) { doBackspace(); }
        }));
        bar.addView(makeBtn(" OK ", new View.OnClickListener() {
            @Override public void onClick(View v) {
                commitPending();
                sendDefaultEditorAction(true);
            }
        }));
        refreshBadge();
        return bar;
    }

    private TextView makeBtn(String txt, View.OnClickListener l) {
        TextView b = new TextView(this);
        b.setText(txt);
        b.setTextColor(0xFFE2E8F0);
        b.setBackgroundColor(0xFF1E293B);
        b.setTextSize(10f);
        b.setPadding(6, 2, 6, 2);
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        lp.leftMargin = 4;
        b.setLayoutParams(lp);
        b.setOnClickListener(l);
        return b;
    }

    private void refreshBadge() {
        if (badge == null) return;
        String m = (mode == 0) ? "abc" : (mode == 1 ? "ABC" : "123");
        badge.setText("T9 [" + m + "] (# switch)");
    }

    private void cycleMode() {
        commitPending();
        mode = (mode + 1) % 3;
        refreshBadge();
    }

    private void commitPending() {
        handler.removeCallbacks(commitTimer);
        if (pendingDigit < 0) return;
        InputConnection ic = getCurrentInputConnection();
        if (ic != null) ic.finishComposingText();
        pendingDigit = -1;
        pendingIdx = 0;
    }

    private void doBackspace() {
        if (pendingDigit >= 0) {
            commitPending();
        }
        InputConnection ic = getCurrentInputConnection();
        if (ic != null) ic.deleteSurroundingText(1, 0);
    }

    @Override
    public void onStartInput(EditorInfo info, boolean restarting) {
        super.onStartInput(info, restarting);
        commitPending();
        if (info == null || info.inputType == EditorInfo.TYPE_NULL) {
            inTextEditor = false;
        } else {
            inTextEditor = true;
            int cls = info.inputType & EditorInfo.TYPE_MASK_CLASS;
            if (cls == EditorInfo.TYPE_CLASS_NUMBER || cls == EditorInfo.TYPE_CLASS_PHONE || cls == EditorInfo.TYPE_CLASS_DATETIME) {
                mode = 2;
            }
        }
        refreshBadge();
    }

    @Override
    public void onStartInputView(EditorInfo info, boolean restarting) {
        super.onStartInputView(info, restarting);
        onStartInput(info, restarting);
    }

    @Override
    public void onFinishInput() {
        super.onFinishInput();
        commitPending();
        inTextEditor = false;
    }

    @Override
    public boolean onEvaluateFullscreenMode() {
        return false;
    }

    @Override
    public boolean onKeyDown(int keyCode, KeyEvent event) {
        if (!inTextEditor) {
            return super.onKeyDown(keyCode, event);
        }
        if (keyCode >= KeyEvent.KEYCODE_0 && keyCode <= KeyEvent.KEYCODE_9 && !event.isCtrlPressed()) {
            int digit = keyCode - KeyEvent.KEYCODE_0;
            InputConnection ic = getCurrentInputConnection();
            if (ic == null) return super.onKeyDown(keyCode, event);
            if (mode == 2) {
                commitPending();
                ic.commitText(String.valueOf(digit), 1);
                return true;
            }
            long now = System.currentTimeMillis();
            String table = T9[digit];
            if (digit == pendingDigit && (now - lastTapMs) < 950L) {
                pendingIdx = (pendingIdx + 1) % table.length();
            } else {
                commitPending();
                pendingDigit = digit;
                pendingIdx = 0;
            }
            lastTapMs = now;
            char ch = table.charAt(pendingIdx);
            if (mode == 1 && Character.isLetter(ch)) ch = Character.toUpperCase(ch);
            ic.setComposingText(String.valueOf(ch), 1);
            handler.removeCallbacks(commitTimer);
            handler.postDelayed(commitTimer, 950L);
            return true;
        }
        if (keyCode == KeyEvent.KEYCODE_POUND) {
            cycleMode();
            return true;
        }
        if (keyCode == KeyEvent.KEYCODE_BACK && pendingDigit >= 0) {
            commitPending();
            return true;
        }
        if (keyCode == KeyEvent.KEYCODE_DEL) {
            InputConnection ic = getCurrentInputConnection();
            if (ic != null) {
                doBackspace();
                return true;
            }
        }
        if (pendingDigit >= 0 && (keyCode == KeyEvent.KEYCODE_DPAD_LEFT || keyCode == KeyEvent.KEYCODE_DPAD_RIGHT
                || keyCode == KeyEvent.KEYCODE_ENTER || keyCode == KeyEvent.KEYCODE_DPAD_CENTER)) {
            commitPending();
        }
        return super.onKeyDown(keyCode, event);
    }
}
"""


def compile_apk(
    name: str,
    pkg_path: str,
    manifest: str,
    java_files: dict[str, str],
    res_files: dict[str, str | bytes] | None = None,
) -> str:
    ks = ensure_keystore()
    wdir = os.path.join(BUILD_ROOT, name)
    if os.path.exists(wdir):
        shutil.rmtree(wdir)
    os.makedirs(wdir, exist_ok=True)

    man_p = os.path.join(wdir, "AndroidManifest.xml")
    open(man_p, "w", encoding="utf-8").write(manifest)

    res_dir = os.path.join(wdir, "res")
    os.makedirs(res_dir, exist_ok=True)
    if res_files:
        for rel, content in res_files.items():
            rp = os.path.join(res_dir, rel.replace("/", os.sep))
            os.makedirs(os.path.dirname(rp), exist_ok=True)
            if isinstance(content, (bytes, bytearray)):
                open(rp, "wb").write(content)
            else:
                open(rp, "w", encoding="utf-8").write(content)

    src_dir = os.path.join(wdir, "src")
    cls_dir = os.path.join(wdir, "classes")
    dex_dir = os.path.join(wdir, "dex")
    os.makedirs(cls_dir, exist_ok=True)
    os.makedirs(dex_dir, exist_ok=True)
    java_paths = []
    for rel, code in java_files.items():
        jp = os.path.join(src_dir, pkg_path, rel)
        os.makedirs(os.path.dirname(jp), exist_ok=True)
        open(jp, "w", encoding="utf-8").write(code)
        java_paths.append(jp)

    # Compile resources with aapt2 -> R.java + res.apk
    flat_zip = os.path.join(wdir, "res.zip")
    if res_files:
        subprocess.run([AAPT2, "compile", "--dir", res_dir, "-o", flat_zip], check=True)
    res_apk = os.path.join(wdir, "res.apk")
    gen_dir = os.path.join(wdir, "gen")
    os.makedirs(gen_dir, exist_ok=True)
    link_cmd = [AAPT2, "link", "-o", res_apk, "--manifest", man_p, "-I", ANDROID_JAR, "--java", gen_dir]
    if res_files:
        link_cmd.append(flat_zip)
    subprocess.run(link_cmd, check=True)

    # Collect generated R.java if any
    for rroot, _, fns in os.walk(gen_dir):
        for fn in fns:
            if fn.endswith(".java"):
                java_paths.append(os.path.join(rroot, fn))

    # Compile Java sources targeting Java 8 bytecode (compatible with Android 6.0 API 23 dx/dex2oat)
    subprocess.run(
        [JAVAC, "--release", "8", "-classpath", ANDROID_JAR, "-d", cls_dir] + java_paths,
        check=True,
    )

    # Convert class files -> classes.dex via d8 (--min-api 23)
    cls_list = []
    for rroot, _, fns in os.walk(cls_dir):
        for fn in fns:
            if fn.endswith(".class"):
                cls_list.append(os.path.join(rroot, fn))
    subprocess.run(
        [D8, "--min-api", "23", "--lib", ANDROID_JAR, "--output", dex_dir] + cls_list,
        check=True,
    )

    # Inject classes.dex into res.apk
    import zipfile
    unaligned = os.path.join(wdir, f"{name}_unaligned.apk")
    shutil.copyfile(res_apk, unaligned)
    with zipfile.ZipFile(unaligned, "a") as zf:
        zf.write(os.path.join(dex_dir, "classes.dex"), "classes.dex", compress_type=zipfile.ZIP_DEFLATED)

    aligned = os.path.join(wdir, f"{name}_aligned.apk")
    subprocess.run([ZIPALIGN, "-f", "4", unaligned, aligned], check=True)

    out_apk = os.path.join(BUILD_ROOT, f"{name}.apk")
    subprocess.run(
        [
            APKSIGNER, "sign",
            "--ks", ks, "--ks-pass", "pass:f50yandroid",
            "--key-pass", "pass:f50yandroid", "--ks-key-alias", "f50y",
            "--v1-signing-enabled", "true", "--v2-signing-enabled", "false",
            "--out", out_apk, aligned,
        ],
        check=True,
    )
    subprocess.run([APKSIGNER, "verify", out_apk], check=True)
    print(f"[APK OK] {out_apk} ({os.path.getsize(out_apk):,} B)")
    return out_apk


def build_convx() -> str:
    import f50y_convx_app
    return f50y_convx_app.build_convx_apk(compile_apk)


def build_all() -> tuple[str, str]:
    l_apk = compile_apk(
        "F50YLauncher",
        os.path.join("com", "f50y", "launcher"),
        LAUNCHER_MANIFEST,
        {"LauncherActivity.java": LAUNCHER_JAVA, "DialpadActivity.java": DIALPAD_JAVA},
    )
    i_apk = compile_apk(
        "F50YKeyIME",
        os.path.join("com", "f50y", "ime"),
        IME_MANIFEST,
        {"F50YKeyIME.java": IME_JAVA},
        res_files={"xml/method.xml": IME_METHOD_XML},
    )
    build_convx()
    return l_apk, i_apk


if __name__ == "__main__":
    build_all()
