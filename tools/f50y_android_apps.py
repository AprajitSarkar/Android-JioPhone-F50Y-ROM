#!/usr/bin/env python3
"""
Builds native F50Y Android 6.0.1 (API 23) system APKs tuned for 240x320 T9 keypad + D-pad + touch/mouse:
  1) F50YLauncher.apk (com.f50y.launcher) - D-pad/number-key/touch HOME launcher
  2) F50YKeyIME.apk   (com.f50y.ime)      - T9 multi-tap + PC keyboard InputMethodService
"""

import os
import shutil
import subprocess
import sys

_TOOLS_DIR = os.path.dirname(os.path.abspath(__file__))
if _TOOLS_DIR not in sys.path:
    sys.path.insert(0, _TOOLS_DIR)
import f50y_panel_app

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
    android:versionCode="4"
    android:versionName="4.0">
    <uses-sdk android:minSdkVersion="23" android:targetSdkVersion="23" />
    <uses-permission android:name="android.permission.CALL_PHONE" />
    <uses-permission android:name="android.permission.READ_CONTACTS" />
    <uses-permission android:name="android.permission.ACCESS_WIFI_STATE" />
    <uses-permission android:name="android.permission.CHANGE_WIFI_STATE" />
    <uses-permission android:name="android.permission.ACCESS_NETWORK_STATE" />
    <uses-permission android:name="android.permission.CHANGE_NETWORK_STATE" />
    <uses-permission android:name="android.permission.BLUETOOTH" />
    <uses-permission android:name="android.permission.BLUETOOTH_ADMIN" />
    <uses-permission android:name="android.permission.INTERNET" />
    <uses-permission android:name="android.permission.WRITE_SETTINGS" />
    <uses-permission android:name="android.permission.WRITE_SECURE_SETTINGS" />
    <uses-permission android:name="android.permission.MODIFY_PHONE_STATE" />
    <uses-permission android:name="android.permission.READ_EXTERNAL_STORAGE" />
    <uses-permission android:name="android.permission.REAL_GET_TASKS" />
    <uses-permission android:name="android.permission.REMOVE_TASKS" />
    <uses-permission android:name="android.permission.FORCE_STOP_PACKAGES" />
    <uses-permission android:name="android.permission.KILL_BACKGROUND_PROCESSES" />
    <uses-permission android:name="android.permission.DELETE_PACKAGES" />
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
            android:name=".MenuActivity"
            android:label="Apps"
            android:taskAffinity="com.f50y.menu"
            android:launchMode="singleTask"
            android:theme="@android:style/Theme.Material.NoActionBar"
            android:exported="true" />
        <activity
            android:name=".RecentsActivity"
            android:label="Recent Apps"
            android:taskAffinity="com.f50y.recents"
            android:launchMode="singleTask"
            android:excludeFromRecents="true"
            android:theme="@android:style/Theme.Material.NoActionBar"
            android:exported="true" />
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
        <activity
            android:name=".PanelActivity"
            android:label="JioPhone Panel"
            android:taskAffinity="com.f50y.panel"
            android:launchMode="singleTop"
            android:theme="@android:style/Theme.Translucent.NoTitleBar"
            android:exported="true" />
        <service
            android:name=".F50YNotifService"
            android:label="F50Y Panel &amp; Alerts"
            android:permission="android.permission.BIND_NOTIFICATION_LISTENER_SERVICE"
            android:exported="true">
            <intent-filter>
                <action android:name="android.service.notification.NotificationListenerService" />
            </intent-filter>
        </service>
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
import android.graphics.Bitmap;
import android.graphics.Canvas;
import android.graphics.Color;
import android.graphics.Paint;
import android.graphics.Typeface;
import android.graphics.drawable.BitmapDrawable;
import android.graphics.drawable.Drawable;
import android.graphics.drawable.GradientDrawable;
import android.media.AudioManager;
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
import android.widget.ImageView;
import android.widget.LinearLayout;
import android.widget.TextView;
import java.text.SimpleDateFormat;
import java.util.Date;
import java.util.Locale;

public class LauncherActivity extends Activity {
    private LinearLayout homePane;
    private TextView homeStatusLeft;
    private TextView homeStatusRight;
    private TextView homeSoftLeft;
    private TextView homeClock;
    private TextView homeSec;
    private TextView homeDate;
    private TextView homeWifiInfo;
    private LinearLayout musicBox;
    private TextView musicTitle;
    private final TextView[] musicBtns = new TextView[3];
    private final LinearLayout[] dockCards = new LinearLayout[4];
    private final ImageView[] dockIcons = new ImageView[4];
    private final TextView[] dockLabels = new TextView[4];
    private final View[] dockBars = new View[4];

    private int homeDockIdx = 0;
    private int focusZone = 0; // 0 = Dock icons, 1 = Music bar controls
    private int musicBtnIdx = 1; // 0 = Prev, 1 = Play/Pause, 2 = Next
    private boolean musicHasTrack = false;
    private boolean musicPlaying = false;
    private String musicTrackText = "";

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
            if (i == null) return;
            String act = i.getAction();
            if ("com.convx.music.STATE".equals(act)) {
                musicHasTrack = i.getBooleanExtra("hasTrack", false);
                musicPlaying = i.getBooleanExtra("playing", false);
                String t = i.getStringExtra("title");
                String a = i.getStringExtra("artist");
                if (t == null) t = "";
                musicTrackText = (a != null && a.length() > 0) ? (t + " \u2022 " + a) : t;
                renderMusicBar();
                return;
            }
            if ("com.android.music.metachanged".equals(act) || "com.android.music.playstatechanged".equals(act)) {
                String t = i.getStringExtra("track");
                String a = i.getStringExtra("artist");
                if (t != null && t.length() > 0) {
                    musicHasTrack = true;
                    musicTrackText = (a != null && a.length() > 0) ? (t + " \u2022 " + a) : t;
                }
                if (i.hasExtra("playing")) {
                    musicPlaying = i.getBooleanExtra("playing", false);
                }
                renderMusicBar();
                return;
            }
            updateClockAndStatus();
        }
    };

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        try {
            startService(new Intent(this, F50YNotifService.class));
        } catch (Exception ignored) {}
        buildHomePane();
        setContentView(homePane);
        refreshDockIcons();
        updateClockAndStatus();
        renderMusicBar();
        renderFocus();
    }

    private Drawable makeMenuGridIcon() {
        Bitmap bmp = Bitmap.createBitmap(48, 48, Bitmap.Config.ARGB_8888);
        Canvas cv = new Canvas(bmp);
        Paint p = new Paint(Paint.ANTI_ALIAS_FLAG);
        p.setColor(0xFF38BDF8);
        for (int r = 0; r < 3; r++) {
            for (int c = 0; c < 3; c++) {
                float cx = 12f + c * 12f;
                float cy = 12f + r * 12f;
                cv.drawCircle(cx, cy, 3.6f, p);
            }
        }
        return new BitmapDrawable(getResources(), bmp);
    }

    private Drawable loadAppIconOrFallback(String pkg, Drawable fallback) {
        try {
            return getPackageManager().getApplicationIcon(pkg);
        } catch (Exception ignored) {
            return fallback;
        }
    }

    private void refreshDockIcons() {
        Drawable defIcon = getApplicationInfo().loadIcon(getPackageManager());
        dockIcons[0].setImageDrawable(makeMenuGridIcon());
        dockIcons[1].setImageDrawable(loadAppIconOrFallback("com.convx.music", defIcon));
        dockIcons[2].setImageDrawable(loadAppIconOrFallback("com.android.dialer", defIcon));
        dockIcons[3].setImageDrawable(loadAppIconOrFallback("com.android.settings", defIcon));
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
        top.setBackgroundColor(0x55132238);
        top.setPadding(8, 3, 8, 3);
        homeStatusLeft = new TextView(this);
        homeStatusLeft.setTextColor(0xFF38BDF8);
        homeStatusLeft.setTextSize(10f);
        homeStatusLeft.setTypeface(Typeface.DEFAULT_BOLD);
        homeStatusLeft.setText("F50Y");
        top.addView(homeStatusLeft, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));

        homeStatusRight = new TextView(this);
        homeStatusRight.setTextColor(0xFFE2E8F0);
        homeStatusRight.setTextSize(10f);
        homeStatusRight.setTypeface(Typeface.DEFAULT_BOLD);
        top.addView(homeStatusRight);
        homePane.addView(top, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));

        LinearLayout hero = new LinearLayout(this);
        hero.setOrientation(LinearLayout.VERTICAL);
        hero.setGravity(Gravity.CENTER);
        hero.setPadding(8, 6, 8, 4);

        LinearLayout timeRow = new LinearLayout(this);
        timeRow.setOrientation(LinearLayout.HORIZONTAL);
        timeRow.setGravity(Gravity.CENTER_HORIZONTAL | Gravity.BOTTOM);

        homeClock = new TextView(this);
        homeClock.setTextColor(Color.WHITE);
        homeClock.setTextSize(34f);
        homeClock.setTypeface(Typeface.create("sans-serif-light", Typeface.BOLD));
        homeClock.setIncludeFontPadding(false);
        timeRow.addView(homeClock);

        homeSec = new TextView(this);
        homeSec.setTextColor(0xFF38BDF8);
        homeSec.setTextSize(13f);
        homeSec.setTypeface(Typeface.MONOSPACE, Typeface.BOLD);
        homeSec.setPadding(4, 0, 0, 4);
        timeRow.addView(homeSec);
        hero.addView(timeRow);

        homeDate = new TextView(this);
        homeDate.setTextColor(0xFF94A3B8);
        homeDate.setTextSize(11f);
        homeDate.setGravity(Gravity.CENTER);
        homeDate.setPadding(0, 1, 0, 2);
        hero.addView(homeDate);

        homeWifiInfo = new TextView(this);
        homeWifiInfo.setTextColor(0xFF94A3B8);
        homeWifiInfo.setTextSize(10f);
        homeWifiInfo.setGravity(Gravity.CENTER);
        homeWifiInfo.setPadding(4, 1, 4, 4);
        hero.addView(homeWifiInfo, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT));

        musicBox = new LinearLayout(this);
        musicBox.setOrientation(LinearLayout.VERTICAL);
        musicBox.setGravity(Gravity.CENTER);
        musicBox.setPadding(6, 4, 6, 4);
        musicBox.setBackgroundColor(Color.TRANSPARENT);
        musicBox.setVisibility(View.GONE);

        musicTitle = new TextView(this);
        musicTitle.setTextColor(0xFFF8FAFC);
        musicTitle.setTextSize(10f);
        musicTitle.setTypeface(Typeface.DEFAULT_BOLD);
        musicTitle.setGravity(Gravity.CENTER);
        musicTitle.setMaxLines(1);
        musicTitle.setEllipsize(TextUtils.TruncateAt.END);
        musicTitle.setPadding(2, 0, 2, 4);
        musicBox.addView(musicTitle, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));

        LinearLayout ctrlRow = new LinearLayout(this);
        ctrlRow.setOrientation(LinearLayout.HORIZONTAL);
        ctrlRow.setGravity(Gravity.CENTER);
        final String[] labels = { "<< Prev", "Play", "Next >>" };
        for (int i = 0; i < 3; i++) {
            final int bIdx = i;
            TextView b = new TextView(this);
            b.setText(labels[i]);
            b.setTextSize(10f);
            b.setTypeface(Typeface.DEFAULT_BOLD);
            b.setGravity(Gravity.CENTER);
            b.setPadding(8, 4, 8, 4);
            b.setClickable(true);
            b.setOnClickListener(new View.OnClickListener() {
                @Override
                public void onClick(View v) {
                    focusZone = 1;
                    musicBtnIdx = bIdx;
                    renderFocus();
                    triggerMusicBtn(bIdx);
                }
            });
            LinearLayout.LayoutParams blp = new LinearLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT);
            blp.setMargins(3, 0, 3, 0);
            ctrlRow.addView(b, blp);
            musicBtns[i] = b;
        }
        musicBox.addView(ctrlRow, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));

        LinearLayout.LayoutParams mbLp = new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        mbLp.setMargins(6, 4, 6, 2);
        hero.addView(musicBox, mbLp);

        homePane.addView(hero, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, 0, 1f));

        LinearLayout dockRow = new LinearLayout(this);
        dockRow.setOrientation(LinearLayout.HORIZONTAL);
        dockRow.setPadding(6, 2, 6, 4);

        final String[] names = { "Apps", "Convx", "Dial", "Setup" };
        for (int i = 0; i < 4; i++) {
            final int idx = i;
            LinearLayout card = new LinearLayout(this);
            card.setOrientation(LinearLayout.VERTICAL);
            card.setGravity(Gravity.CENTER);
            card.setPadding(2, 4, 2, 4);
            card.setClickable(true);
            card.setOnClickListener(new View.OnClickListener() {
                @Override
                public void onClick(View v) {
                    focusZone = 0;
                    homeDockIdx = idx;
                    renderFocus();
                    activateHomeDock(idx);
                }
            });

            ImageView iv = new ImageView(this);
            iv.setScaleType(ImageView.ScaleType.FIT_CENTER);
            card.addView(iv, new LinearLayout.LayoutParams(28, 28));

            TextView lb = new TextView(this);
            lb.setText(names[i]);
            lb.setTextSize(9.5f);
            lb.setGravity(Gravity.CENTER);
            lb.setPadding(0, 2, 0, 2);
            card.addView(lb);

            View bar = new View(this);
            LinearLayout.LayoutParams blp = new LinearLayout.LayoutParams(24, 3);
            card.addView(bar, blp);

            LinearLayout.LayoutParams clp = new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f);
            clp.setMargins(2, 0, 2, 0);
            dockRow.addView(card, clp);
            dockCards[i] = card;
            dockIcons[i] = iv;
            dockLabels[i] = lb;
            dockBars[i] = bar;
        }
        homePane.addView(dockRow, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));

        LinearLayout skBar = new LinearLayout(this);
        skBar.setOrientation(LinearLayout.HORIZONTAL);
        skBar.setBackgroundColor(0xFF0F172A);
        skBar.setPadding(6, 3, 6, 3);

        homeSoftLeft = new TextView(this);
        homeSoftLeft.setText("Quick");
        homeSoftLeft.setTextColor(0xFF94A3B8);
        homeSoftLeft.setTextSize(9.5f);
        homeSoftLeft.setTypeface(Typeface.DEFAULT_BOLD);
        homeSoftLeft.setGravity(Gravity.START);
        homeSoftLeft.setClickable(true);
        homeSoftLeft.setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View v) { openPanel(0); }
        });
        skBar.addView(homeSoftLeft, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));

        TextView skC = new TextView(this);
        skC.setText("APPS");
        skC.setTextColor(0xFF38BDF8);
        skC.setTextSize(10f);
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
        skR.setTextSize(9.5f);
        skR.setGravity(Gravity.END);
        skR.setClickable(true);
        skR.setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View v) { openDialer(null); }
        });
        skBar.addView(skR, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));

        homePane.addView(skBar, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));
    }

    private void renderFocus() {
        for (int i = 0; i < 4; i++) {
            dockCards[i].setBackgroundColor(Color.TRANSPARENT);
            if (focusZone == 0 && i == homeDockIdx) {
                GradientDrawable barBg = new GradientDrawable();
                barBg.setColor(i == 1 ? 0xFFFA2D48 : 0xFF38BDF8);
                barBg.setCornerRadius(2f);
                dockBars[i].setBackground(barBg);
                dockLabels[i].setTextColor(Color.WHITE);
                dockLabels[i].setTypeface(Typeface.DEFAULT_BOLD);
            } else {
                dockBars[i].setBackgroundColor(Color.TRANSPARENT);
                dockLabels[i].setTextColor(0xFFCBD5E1);
                dockLabels[i].setTypeface(Typeface.DEFAULT);
            }
        }
        for (int i = 0; i < 3; i++) {
            GradientDrawable b = new GradientDrawable();
            b.setCornerRadius(8f);
            if (focusZone == 1 && i == musicBtnIdx) {
                b.setColor(i == 1 ? 0xFFFA2D48 : 0xFF0284C7);
                musicBtns[i].setTextColor(Color.WHITE);
            } else {
                b.setColor(i == 1 ? 0x55FA2D48 : 0x44334155);
                musicBtns[i].setTextColor(0xFFE2E8F0);
            }
            musicBtns[i].setBackground(b);
        }
    }

    private void renderMusicBar() {
        boolean audioActive = false;
        try {
            AudioManager am = (AudioManager) getSystemService(AUDIO_SERVICE);
            if (am != null) audioActive = am.isMusicActive();
        } catch (Exception ignored) {}
        if (!musicHasTrack && audioActive) {
            musicHasTrack = true;
            musicPlaying = true;
            if (musicTrackText.length() == 0) musicTrackText = "Now Playing";
        }
        if (musicHasTrack) {
            musicBox.setVisibility(View.VISIBLE);
            String label = musicTrackText.length() > 0 ? musicTrackText : "Convx Music";
            musicTitle.setText("\u266b " + label);
            musicBtns[1].setText(musicPlaying ? "Pause" : "Play");
        } else {
            musicBox.setVisibility(View.GONE);
            if (focusZone == 1) focusZone = 0;
        }
        renderFocus();
    }

    private void triggerMusicBtn(int bIdx) {
        String action = (bIdx == 0) ? "com.convx.music.PREV"
                      : (bIdx == 2) ? "com.convx.music.NEXT"
                      : "com.convx.music.TOGGLE";
        try {
            Intent svc = new Intent(action);
            svc.setComponent(new ComponentName("com.convx.music", "com.convx.music.ConvxService"));
            startService(svc);
        } catch (Exception ignored) {}
        try {
            sendBroadcast(new Intent(action));
        } catch (Exception ignored) {}
        if (bIdx == 1) {
            musicPlaying = !musicPlaying;
            renderMusicBar();
        }
        clockHandler.postDelayed(new Runnable() {
            @Override public void run() { queryConvxState(); }
        }, 250L);
    }

    private void queryConvxState() {
        try {
            Intent svc = new Intent("com.convx.music.QUERY");
            svc.setComponent(new ComponentName("com.convx.music", "com.convx.music.ConvxService"));
            startService(svc);
        } catch (Exception ignored) {}
        try {
            sendBroadcast(new Intent("com.convx.music.QUERY"));
        } catch (Exception ignored) {}
    }

    private void showMenu() {
        try {
            startActivity(new Intent(this, MenuActivity.class));
        } catch (Exception ignored) {}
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
        focusZone = 0;
        renderFocus();
        queryConvxState();
    }

    @Override
    protected void onResume() {
        super.onResume();
        refreshDockIcons();
        updateClockAndStatus();
        IntentFilter f = new IntentFilter();
        f.addAction(Intent.ACTION_TIME_TICK);
        f.addAction(Intent.ACTION_BATTERY_CHANGED);
        f.addAction("com.convx.music.STATE");
        f.addAction("com.android.music.metachanged");
        f.addAction("com.android.music.playstatechanged");
        f.addAction(F50YNotifService.ACTION_ALERTS_CHANGED);
        f.addAction(F50YNotifService.ACTION_TORCH_SYNC);
        f.addAction("com.f50y.nfc.NFC_STATE");
        registerReceiver(tickRx, f);
        clockHandler.removeCallbacks(clockTask);
        clockHandler.postDelayed(clockTask, 1000L);
        queryConvxState();
        renderMusicBar();
        homePane.requestFocus();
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
                boolean maskSsid = false;
                try {
                    maskSsid = Settings.System.getInt(getContentResolver(), "f50y_mask_ssid", 0) == 1;
                } catch (Exception ignored) {}
                WifiInfo wi = wm.getConnectionInfo();
                if (maskSsid) {
                    ssid = "Wi-Fi Connected";
                } else if (wi != null && wi.getSSID() != null && !wi.getSSID().equals("<unknown ssid>")) {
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
        boolean torchOn = PanelActivity.isTorchOn();
        boolean nfcOn = "1".equals(PanelActivity.readNfcState()[0]);
        int alertCount = F50YNotifService.getAlertCount();
        StringBuilder sbLeft = new StringBuilder("F50Y");
        if (nfcOn) sbLeft.append(" \u2022 NFC");
        if (torchOn) sbLeft.append(" \u2022 TORCH");
        if (alertCount > 0) sbLeft.append(" \u2022 ").append(alertCount).append(alertCount == 1 ? " alert" : " alerts");
        homeStatusLeft.setText(sbLeft.toString());
        homeStatusLeft.setTextColor(torchOn ? 0xFFFACC15 : (nfcOn ? 0xFFFF8200 : 0xFF38BDF8));
        if (homeSoftLeft != null) {
            homeSoftLeft.setText(alertCount > 0 ? ("Alerts(" + alertCount + ")") : "Quick");
            homeSoftLeft.setTextColor(alertCount > 0 ? 0xFFFACC15 : 0xFFCBD5E1);
        }
        homeStatusRight.setText((bat >= 0 ? bat + "% " : "") + wifi);
    }

    private void openPanel(int tab) {
        try {
            Intent i = new Intent(this, PanelActivity.class);
            i.addFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP | Intent.FLAG_ACTIVITY_NO_ANIMATION);
            i.putExtra("tab", tab);
            startActivity(i);
            overridePendingTransition(0, 0);
        } catch (Exception ignored) {}
    }

    @Override
    public boolean onKeyDown(int keyCode, KeyEvent event) {
        if (keyCode == KeyEvent.KEYCODE_DPAD_LEFT) {
            if (focusZone == 1 && musicHasTrack) {
                musicBtnIdx = (musicBtnIdx + 2) % 3;
            } else {
                homeDockIdx = (homeDockIdx + 3) % 4;
            }
            renderFocus();
            return true;
        }
        if (keyCode == KeyEvent.KEYCODE_DPAD_RIGHT) {
            if (focusZone == 1 && musicHasTrack) {
                musicBtnIdx = (musicBtnIdx + 1) % 3;
            } else {
                homeDockIdx = (homeDockIdx + 1) % 4;
            }
            renderFocus();
            return true;
        }
        if (keyCode == KeyEvent.KEYCODE_DPAD_UP) {
            if (musicHasTrack && focusZone == 0) {
                focusZone = 1;
                renderFocus();
            } else {
                openPanel(0);
            }
            return true;
        }
        if (keyCode == KeyEvent.KEYCODE_DPAD_DOWN) {
            if (focusZone == 1) {
                focusZone = 0;
                renderFocus();
            } else {
                showMenu();
            }
            return true;
        }
        if (keyCode == KeyEvent.KEYCODE_DPAD_CENTER || keyCode == KeyEvent.KEYCODE_ENTER) {
            if (focusZone == 1 && musicHasTrack) {
                triggerMusicBtn(musicBtnIdx);
            } else {
                activateHomeDock(homeDockIdx);
            }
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
            openPanel(0);
            return true;
        }
        if (keyCode == KeyEvent.KEYCODE_BACK || keyCode == KeyEvent.KEYCODE_HOME) {
            return true;
        }
        return super.onKeyDown(keyCode, event);
    }
}
"""

MENU_JAVA = r"""package com.f50y.launcher;

import android.app.Activity;
import android.app.Dialog;
import android.app.PendingIntent;
import android.content.BroadcastReceiver;
import android.content.ComponentName;
import android.content.Context;
import android.content.Intent;
import android.content.IntentFilter;
import android.content.pm.ApplicationInfo;
import android.content.pm.PackageInstaller;
import android.content.pm.PackageManager;
import android.content.pm.ResolveInfo;
import android.graphics.Color;
import android.graphics.Typeface;
import android.graphics.drawable.ColorDrawable;
import android.graphics.drawable.Drawable;
import android.graphics.drawable.GradientDrawable;
import android.net.Uri;
import android.os.BatteryManager;
import android.os.Bundle;
import android.provider.Settings;
import android.text.TextUtils;
import android.view.Gravity;
import android.view.KeyEvent;
import android.view.View;
import android.view.ViewGroup;
import android.view.Window;
import android.widget.AdapterView;
import android.widget.BaseAdapter;
import android.widget.Button;
import android.widget.GridView;
import android.widget.ImageView;
import android.widget.LinearLayout;
import android.widget.TextView;
import android.widget.Toast;
import java.text.SimpleDateFormat;
import java.util.ArrayList;
import java.util.Collections;
import java.util.Comparator;
import java.util.Date;
import java.util.List;
import java.util.Locale;

public class MenuActivity extends Activity {
    static class AppItem {
        String label;
        String pkg;
        String cls;
        Drawable icon;
        boolean uninstallable;
    }

    private static final String ACTION_UNINSTALL_DONE = "com.f50y.launcher.UNINSTALL_DONE";
    private final List<AppItem> apps = new ArrayList<>();
    private GridView grid;
    private TextView hdrLeft;
    private TextView hdrRight;
    private TextView foot;
    private AppAdapter adapter;
    private int selectedPos = 0;
    private BroadcastReceiver uninstallReceiver;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);

        LinearLayout menuPane = new LinearLayout(this);
        menuPane.setOrientation(LinearLayout.VERTICAL);
        GradientDrawable bgGrad = new GradientDrawable(
            GradientDrawable.Orientation.TOP_BOTTOM,
            new int[] { 0xFF0A1628, 0xFF070E1A, 0xFF040914 }
        );
        menuPane.setBackground(bgGrad);

        LinearLayout hdr = new LinearLayout(this);
        hdr.setOrientation(LinearLayout.HORIZONTAL);
        hdr.setBackgroundColor(0xFF132238);
        hdr.setPadding(6, 3, 6, 3);
        hdr.setGravity(Gravity.CENTER_VERTICAL);

        hdrLeft = new TextView(this);
        hdrLeft.setTextColor(0xFF38BDF8);
        hdrLeft.setTextSize(10.5f);
        hdrLeft.setTypeface(Typeface.DEFAULT_BOLD);
        hdr.addView(hdrLeft, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));

        hdrRight = new TextView(this);
        hdrRight.setTextColor(0xFFE2E8F0);
        hdrRight.setTextSize(10.5f);
        hdrRight.setTypeface(Typeface.DEFAULT_BOLD);
        hdr.addView(hdrRight);
        menuPane.addView(hdr, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));

        grid = new GridView(this);
        grid.setNumColumns(3);
        grid.setVerticalSpacing(4);
        grid.setHorizontalSpacing(4);
        grid.setPadding(4, 6, 4, 4);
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
                updateFooter();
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

        foot = new TextView(this);
        foot.setBackgroundColor(0xFF0F172A);
        foot.setTextColor(0xFF94A3B8);
        foot.setTextSize(9.5f);
        foot.setGravity(Gravity.CENTER);
        foot.setPadding(2, 3, 2, 3);
        foot.setText("OK:Open  1-9:App  Back:Home");
        menuPane.addView(foot, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));

        uninstallReceiver = new BroadcastReceiver() {
            @Override
            public void onReceive(Context ctx, Intent intent) {
                int st = intent.getIntExtra(PackageInstaller.EXTRA_STATUS, -99);
                String lbl = intent.getStringExtra("app_label");
                if (st == PackageInstaller.STATUS_SUCCESS) {
                    Toast.makeText(MenuActivity.this, "Uninstalled " + (lbl != null ? lbl : "app"), Toast.LENGTH_SHORT).show();
                    loadApps();
                    refreshHeader();
                } else if (st == PackageInstaller.STATUS_PENDING_USER_ACTION) {
                    Intent ci = intent.getParcelableExtra(Intent.EXTRA_INTENT);
                    if (ci != null) {
                        ci.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
                        try { startActivity(ci); } catch (Exception ignored) {}
                    }
                } else {
                    String msg = intent.getStringExtra(PackageInstaller.EXTRA_STATUS_MESSAGE);
                    Toast.makeText(MenuActivity.this, msg != null && !msg.isEmpty() ? msg : "Uninstall canceled", Toast.LENGTH_SHORT).show();
                    loadApps();
                }
            }
        };
        registerReceiver(uninstallReceiver, new IntentFilter(ACTION_UNINSTALL_DONE));

        setContentView(menuPane);
        loadApps();
        refreshHeader();
    }

    @Override
    protected void onDestroy() {
        super.onDestroy();
        if (uninstallReceiver != null) {
            try { unregisterReceiver(uninstallReceiver); } catch (Exception ignored) {}
            uninstallReceiver = null;
        }
    }

    private void updateFooter() {
        if (foot == null) return;
        if (selectedPos >= 0 && selectedPos < apps.size() && apps.get(selectedPos).uninstallable) {
            foot.setText("OK:Open  CALL/SoftL:Uninstall  Back:Home");
        } else {
            foot.setText("OK:Open  CALL:Dial  0:Set  Back:Home");
        }
    }

    @Override
    protected void onResume() {
        super.onResume();
        loadApps();
        refreshHeader();
        grid.requestFocus();
        grid.setSelection(selectedPos);
    }

    private void refreshHeader() {
        String hm = new SimpleDateFormat("HH:mm", Locale.US).format(new Date());
        int bat = -1;
        try {
            BatteryManager bm = (BatteryManager) getSystemService(BATTERY_SERVICE);
            if (bm != null) bat = bm.getIntProperty(BatteryManager.BATTERY_PROPERTY_CAPACITY);
        } catch (Exception ignored) {}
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
            ApplicationInfo ai = ri.activityInfo.applicationInfo;
            boolean isSys = (ai != null) && ((ai.flags & ApplicationInfo.FLAG_SYSTEM) != 0);
            boolean isUpdSys = (ai != null) && ((ai.flags & ApplicationInfo.FLAG_UPDATED_SYSTEM_APP) != 0);
            it.uninstallable = (!isSys || isUpdSys) && !getPackageName().equals(it.pkg);
            apps.add(it);
        }
        Collections.sort(apps, new Comparator<AppItem>() {
            @Override
            public int compare(AppItem a, AppItem b) {
                return a.label.compareToIgnoreCase(b.label);
            }
        });
        if (selectedPos >= apps.size()) selectedPos = Math.max(0, apps.size() - 1);
        updateFooter();
        adapter.notifyDataSetChanged();
    }

    private void showUninstallDialog(final AppItem it) {
        final Dialog dlg = new Dialog(this);
        dlg.requestWindowFeature(Window.FEATURE_NO_TITLE);
        if (dlg.getWindow() != null) {
            dlg.getWindow().setBackgroundDrawable(new ColorDrawable(Color.TRANSPARENT));
        }

        LinearLayout box = new LinearLayout(this);
        box.setOrientation(LinearLayout.VERTICAL);
        box.setPadding(12, 10, 12, 10);
        GradientDrawable card = new GradientDrawable();
        card.setColor(0xFF111827);
        card.setCornerRadius(10f);
        card.setStroke(2, 0xFFEF4444);
        box.setBackground(card);

        TextView title = new TextView(this);
        title.setText("Uninstall " + it.label + "?");
        title.setTextColor(Color.WHITE);
        title.setTextSize(13f);
        title.setTypeface(Typeface.DEFAULT_BOLD);
        title.setGravity(Gravity.CENTER);
        box.addView(title);

        TextView sub = new TextView(this);
        sub.setText(it.pkg);
        sub.setTextColor(0xFF94A3B8);
        sub.setTextSize(9.5f);
        sub.setGravity(Gravity.CENTER);
        sub.setPadding(0, 3, 0, 10);
        sub.setMaxLines(1);
        sub.setEllipsize(TextUtils.TruncateAt.END);
        box.addView(sub);

        LinearLayout row = new LinearLayout(this);
        row.setOrientation(LinearLayout.HORIZONTAL);
        row.setGravity(Gravity.CENTER);

        final Button btnNo = new Button(this);
        btnNo.setText("No");
        btnNo.setAllCaps(false);
        btnNo.setTextSize(12f);
        btnNo.setTextColor(Color.WHITE);
        btnNo.setPadding(14, 4, 14, 4);
        btnNo.setFocusable(true);
        btnNo.setFocusableInTouchMode(true);

        final Button btnYes = new Button(this);
        btnYes.setText("Yes");
        btnYes.setAllCaps(false);
        btnYes.setTextSize(12f);
        btnYes.setTextColor(Color.WHITE);
        btnYes.setPadding(14, 4, 14, 4);
        btnYes.setFocusable(true);
        btnYes.setFocusableInTouchMode(true);

        final Runnable styleButtons = new Runnable() {
            @Override
            public void run() {
                GradientDrawable noBg = new GradientDrawable();
                noBg.setCornerRadius(6f);
                noBg.setColor(btnNo.hasFocus() ? 0xFF1D4ED8 : 0xFF334155);
                if (btnNo.hasFocus()) noBg.setStroke(2, 0xFF60A5FA);
                btnNo.setBackground(noBg);

                GradientDrawable yesBg = new GradientDrawable();
                yesBg.setCornerRadius(6f);
                yesBg.setColor(btnYes.hasFocus() ? 0xFFDC2626 : 0xFF472125);
                if (btnYes.hasFocus()) yesBg.setStroke(2, 0xFFFCA5A5);
                btnYes.setBackground(yesBg);
            }
        };
        View.OnFocusChangeListener fcl = new View.OnFocusChangeListener() {
            @Override
            public void onFocusChange(View v, boolean hasFocus) { styleButtons.run(); }
        };
        btnNo.setOnFocusChangeListener(fcl);
        btnYes.setOnFocusChangeListener(fcl);
        btnNo.setId(View.generateViewId());
        btnYes.setId(View.generateViewId());
        btnNo.setNextFocusRightId(btnYes.getId());
        btnYes.setNextFocusLeftId(btnNo.getId());

        btnNo.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) { dlg.dismiss(); }
        });
        btnYes.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                dlg.dismiss();
                performUninstall(it);
            }
        });

        LinearLayout.LayoutParams lpNo = new LinearLayout.LayoutParams(0, 34, 1f);
        lpNo.setMargins(0, 0, 6, 0);
        row.addView(btnNo, lpNo);
        LinearLayout.LayoutParams lpYes = new LinearLayout.LayoutParams(0, 34, 1f);
        lpYes.setMargins(6, 0, 0, 0);
        row.addView(btnYes, lpYes);
        box.addView(row, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));

        dlg.setContentView(box, new ViewGroup.LayoutParams(210, ViewGroup.LayoutParams.WRAP_CONTENT));
        dlg.show();
        btnNo.requestFocus();
        styleButtons.run();
    }

    private void performUninstall(AppItem it) {
        try {
            PackageInstaller pi = getPackageManager().getPackageInstaller();
            Intent cb = new Intent(ACTION_UNINSTALL_DONE);
            cb.putExtra("app_label", it.label);
            PendingIntent sender = PendingIntent.getBroadcast(
                this, (int) (System.currentTimeMillis() & 0x7FFF), cb, PendingIntent.FLAG_UPDATE_CURRENT
            );
            pi.uninstall(it.pkg, sender.getIntentSender());
        } catch (Exception e) {
            try {
                Intent del = new Intent(Intent.ACTION_DELETE, Uri.parse("package:" + it.pkg));
                del.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
                startActivity(del);
            } catch (Exception ignored) {}
        }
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
        if (keyCode >= KeyEvent.KEYCODE_1 && keyCode <= KeyEvent.KEYCODE_9) {
            launchAt(keyCode - KeyEvent.KEYCODE_1);
            return true;
        }
        if (keyCode == KeyEvent.KEYCODE_CALL || keyCode == KeyEvent.KEYCODE_MENU) {
            if (selectedPos >= 0 && selectedPos < apps.size() && apps.get(selectedPos).uninstallable) {
                showUninstallDialog(apps.get(selectedPos));
                return true;
            }
            if (keyCode == KeyEvent.KEYCODE_CALL) {
                try { startActivity(new Intent(this, DialpadActivity.class)); } catch (Exception ignored) {}
                return true;
            }
            Toast.makeText(this, "Built-in app cannot be uninstalled", Toast.LENGTH_SHORT).show();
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
        if (keyCode == KeyEvent.KEYCODE_DPAD_CENTER || keyCode == KeyEvent.KEYCODE_ENTER) {
            launchAt(selectedPos);
            return true;
        }
        if (keyCode == KeyEvent.KEYCODE_BACK || keyCode == KeyEvent.KEYCODE_HOME) {
            try { startActivity(new Intent(this, LauncherActivity.class)); } catch (Exception ignored) {}
            finish();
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
            View ind;
            if (convertView == null) {
                cell = new LinearLayout(MenuActivity.this);
                cell.setOrientation(LinearLayout.VERTICAL);
                cell.setGravity(Gravity.CENTER);
                cell.setPadding(3, 5, 3, 4);
                iv = new ImageView(MenuActivity.this);
                iv.setScaleType(ImageView.ScaleType.FIT_CENTER);
                cell.addView(iv, new LinearLayout.LayoutParams(34, 34));
                tv = new TextView(MenuActivity.this);
                tv.setTextSize(10f);
                tv.setGravity(Gravity.CENTER);
                tv.setMaxLines(1);
                tv.setEllipsize(TextUtils.TruncateAt.END);
                tv.setPadding(0, 1, 0, 2);
                cell.addView(tv, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));
                ind = new View(MenuActivity.this);
                cell.addView(ind, new LinearLayout.LayoutParams(26, 3));
            } else {
                cell = (LinearLayout) convertView;
                iv = (ImageView) cell.getChildAt(0);
                tv = (TextView) cell.getChildAt(1);
                ind = cell.getChildAt(2);
            }
            AppItem it = apps.get(p);
            iv.setImageDrawable(it.icon);
            String prefix = (p < 9) ? ((p + 1) + ".") : "";
            tv.setText(prefix + it.label);
            cell.setBackgroundColor(Color.TRANSPARENT);
            if (p == selectedPos) {
                GradientDrawable bg = new GradientDrawable();
                bg.setCornerRadius(2f);
                bg.setColor(0xFF38BDF8);
                ind.setBackground(bg);
                tv.setTextColor(Color.WHITE);
                tv.setTypeface(Typeface.DEFAULT_BOLD);
            } else {
                ind.setBackgroundColor(Color.TRANSPARENT);
                tv.setTextColor(0xFFCBD5E1);
                tv.setTypeface(Typeface.DEFAULT);
            }
            return cell;
        }
    }
}
"""

RECENTS_JAVA = r"""package com.f50y.launcher;

import android.app.Activity;
import android.app.ActivityManager;
import android.content.Intent;
import android.content.pm.ApplicationInfo;
import android.content.pm.PackageManager;
import android.graphics.Color;
import android.graphics.Typeface;
import android.graphics.drawable.Drawable;
import android.graphics.drawable.GradientDrawable;
import android.os.Bundle;
import android.text.TextUtils;
import android.view.Gravity;
import android.view.KeyEvent;
import android.view.View;
import android.view.ViewGroup;
import android.widget.ImageView;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;
import java.lang.reflect.Method;
import java.util.ArrayList;
import java.util.List;

public class RecentsActivity extends Activity {
    static class TaskRow {
        int taskId;
        String pkg;
        String label;
        Drawable icon;
        Intent baseIntent;
    }

    private final List<TaskRow> tasks = new ArrayList<>();
    private final List<LinearLayout> rowOpenCards = new ArrayList<>();
    private final List<TextView> rowCloseBtns = new ArrayList<>();
    private TextView hdrTitle;
    private ScrollView scrollView;
    private LinearLayout listBox;
    private TextView clearAllBtn;

    private int focusRow = 0; // 0 .. tasks.size()-1 = tasks, tasks.size() = Clear All
    private int focusCol = 0; // 0 = Open card, 1 = [X] Close button

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);

        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setBackgroundColor(0xFF0A1220);

        LinearLayout hdr = new LinearLayout(this);
        hdr.setOrientation(LinearLayout.HORIZONTAL);
        hdr.setBackgroundColor(0xFF132238);
        hdr.setPadding(8, 4, 8, 4);
        hdr.setGravity(Gravity.CENTER_VERTICAL);

        hdrTitle = new TextView(this);
        hdrTitle.setTextColor(0xFF38BDF8);
        hdrTitle.setTextSize(11f);
        hdrTitle.setTypeface(Typeface.DEFAULT_BOLD);
        hdr.addView(hdrTitle, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));

        TextView hdrHint = new TextView(this);
        hdrHint.setText("L/R:[X]  Back:Exit");
        hdrHint.setTextColor(0xFF94A3B8);
        hdrHint.setTextSize(9.5f);
        hdr.addView(hdrHint);
        root.addView(hdr, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));

        scrollView = new ScrollView(this);
        scrollView.setFocusable(false);
        listBox = new LinearLayout(this);
        listBox.setOrientation(LinearLayout.VERTICAL);
        listBox.setPadding(6, 6, 6, 6);
        scrollView.addView(listBox, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));
        root.addView(scrollView, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, 0, 1f));

        clearAllBtn = new TextView(this);
        clearAllBtn.setText("Clear All Apps");
        clearAllBtn.setTextSize(11.5f);
        clearAllBtn.setTypeface(Typeface.DEFAULT_BOLD);
        clearAllBtn.setGravity(Gravity.CENTER);
        clearAllBtn.setPadding(8, 8, 8, 8);
        clearAllBtn.setClickable(true);
        clearAllBtn.setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View v) { closeAllTasks(); }
        });
        LinearLayout.LayoutParams clp = new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        clp.setMargins(8, 2, 8, 6);
        root.addView(clearAllBtn, clp);

        setContentView(root);
        loadRecents();
    }

    @Override
    protected void onResume() {
        super.onResume();
        loadRecents();
    }

    @Override
    protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        loadRecents();
    }

    @SuppressWarnings("deprecation")
    private void loadRecents() {
        tasks.clear();
        ActivityManager am = (ActivityManager) getSystemService(ACTIVITY_SERVICE);
        PackageManager pm = getPackageManager();
        if (am != null) {
            List<ActivityManager.RecentTaskInfo> list = am.getRecentTasks(16, ActivityManager.RECENT_WITH_EXCLUDED);
            if (list != null) {
                for (ActivityManager.RecentTaskInfo info : list) {
                    if (info.baseIntent == null || info.baseIntent.getComponent() == null) continue;
                    String pkg = info.baseIntent.getComponent().getPackageName();
                    if (pkg == null || getPackageName().equals(pkg) || "com.android.systemui".equals(pkg)) continue;
                    TaskRow row = new TaskRow();
                    row.taskId = info.persistentId;
                    row.pkg = pkg;
                    row.baseIntent = info.baseIntent;
                    row.label = pkg;
                    try {
                        ApplicationInfo ai = pm.getApplicationInfo(pkg, 0);
                        CharSequence lbl = pm.getApplicationLabel(ai);
                        if (lbl != null) row.label = lbl.toString();
                        row.icon = pm.getApplicationIcon(ai);
                    } catch (Exception ignored) {}
                    tasks.add(row);
                }
            }
        }
        if (focusRow > tasks.size()) focusRow = tasks.size();
        if (tasks.isEmpty()) focusCol = 0;
        rebuildRows();
    }

    private void rebuildRows() {
        listBox.removeAllViews();
        rowOpenCards.clear();
        rowCloseBtns.clear();
        hdrTitle.setText("Recent Apps (" + tasks.size() + ")");

        if (tasks.isEmpty()) {
            TextView empty = new TextView(this);
            empty.setText("No open apps in background");
            empty.setTextColor(0xFF94A3B8);
            empty.setTextSize(12f);
            empty.setGravity(Gravity.CENTER);
            empty.setPadding(8, 36, 8, 36);
            listBox.addView(empty);
            clearAllBtn.setText("Back to Home");
        } else {
            clearAllBtn.setText("Close All (" + tasks.size() + ")");
            for (int i = 0; i < tasks.size(); i++) {
                final int rowIdx = i;
                TaskRow tr = tasks.get(i);

                LinearLayout row = new LinearLayout(this);
                row.setOrientation(LinearLayout.HORIZONTAL);
                row.setGravity(Gravity.CENTER_VERTICAL);
                LinearLayout.LayoutParams rlp = new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
                rlp.setMargins(0, 2, 0, 4);

                LinearLayout card = new LinearLayout(this);
                card.setOrientation(LinearLayout.HORIZONTAL);
                card.setGravity(Gravity.CENTER_VERTICAL);
                card.setPadding(6, 6, 6, 6);
                card.setClickable(true);
                card.setOnClickListener(new View.OnClickListener() {
                    @Override public void onClick(View v) { openTaskAt(rowIdx); }
                });

                ImageView iv = new ImageView(this);
                iv.setScaleType(ImageView.ScaleType.FIT_CENTER);
                if (tr.icon != null) iv.setImageDrawable(tr.icon);
                card.addView(iv, new LinearLayout.LayoutParams(26, 26));

                TextView tv = new TextView(this);
                tv.setText(tr.label);
                tv.setTextColor(Color.WHITE);
                tv.setTextSize(11.5f);
                tv.setTypeface(Typeface.DEFAULT_BOLD);
                tv.setMaxLines(1);
                tv.setEllipsize(TextUtils.TruncateAt.END);
                tv.setPadding(8, 0, 4, 0);
                card.addView(tv, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));

                row.addView(card, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));

                TextView closeBtn = new TextView(this);
                closeBtn.setText("\u2715");
                closeBtn.setTextSize(12f);
                closeBtn.setTypeface(Typeface.DEFAULT_BOLD);
                closeBtn.setGravity(Gravity.CENTER);
                closeBtn.setPadding(10, 7, 10, 7);
                closeBtn.setClickable(true);
                closeBtn.setOnClickListener(new View.OnClickListener() {
                    @Override public void onClick(View v) { closeTaskAt(rowIdx); }
                });
                LinearLayout.LayoutParams xlp = new LinearLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT);
                xlp.setMargins(4, 0, 0, 0);
                row.addView(closeBtn, xlp);

                listBox.addView(row, rlp);
                rowOpenCards.add(card);
                rowCloseBtns.add(closeBtn);
            }
        }
        renderFocus();
    }

    private void renderFocus() {
        for (int i = 0; i < rowOpenCards.size(); i++) {
            GradientDrawable cBg = new GradientDrawable();
            cBg.setCornerRadius(8f);
            if (focusRow == i && focusCol == 0) {
                cBg.setColor(0xFF0E7490);
            } else {
                cBg.setColor(0xFF132238);
            }
            rowOpenCards.get(i).setBackground(cBg);

            GradientDrawable xBg = new GradientDrawable();
            xBg.setCornerRadius(8f);
            if (focusRow == i && focusCol == 1) {
                xBg.setColor(0xFFDC2626);
                rowCloseBtns.get(i).setTextColor(Color.WHITE);
            } else {
                xBg.setColor(0x44DC2626);
                rowCloseBtns.get(i).setTextColor(0xFFFCA5A5);
            }
            rowCloseBtns.get(i).setBackground(xBg);
        }
        GradientDrawable clrBg = new GradientDrawable();
        clrBg.setCornerRadius(8f);
        if (focusRow >= tasks.size()) {
            clrBg.setColor(tasks.isEmpty() ? 0xFF0284C7 : 0xFFDC2626);
            clearAllBtn.setTextColor(Color.WHITE);
        } else {
            clrBg.setColor(0xFF1E293B);
            clearAllBtn.setTextColor(0xFFCBD5E1);
        }
        clearAllBtn.setBackground(clrBg);

        if (focusRow >= 0 && focusRow < rowOpenCards.size()) {
            final View target = (View) rowOpenCards.get(focusRow).getParent();
            scrollView.post(new Runnable() {
                @Override
                public void run() {
                    int top = target.getTop();
                    int bot = target.getBottom();
                    int sy = scrollView.getScrollY();
                    int sh = scrollView.getHeight();
                    if (top < sy) scrollView.smoothScrollTo(0, top);
                    else if (bot > sy + sh) scrollView.smoothScrollTo(0, bot - sh);
                }
            });
        }
    }

    private void removeTaskFromSystem(TaskRow tr) {
        ActivityManager am = (ActivityManager) getSystemService(ACTIVITY_SERVICE);
        if (am == null || tr == null) return;
        try {
            Method rm = ActivityManager.class.getMethod("removeTask", int.class);
            rm.invoke(am, tr.taskId);
        } catch (Exception ignored) {}
        try {
            Method fs = ActivityManager.class.getMethod("forceStopPackage", String.class);
            fs.invoke(am, tr.pkg);
        } catch (Exception e) {
            try { am.killBackgroundProcesses(tr.pkg); } catch (Exception ignored) {}
        }
    }

    private void openTaskAt(int idx) {
        if (idx < 0 || idx >= tasks.size()) return;
        TaskRow tr = tasks.get(idx);
        ActivityManager am = (ActivityManager) getSystemService(ACTIVITY_SERVICE);
        boolean moved = false;
        if (am != null) {
            try {
                am.moveTaskToFront(tr.taskId, 0);
                moved = true;
            } catch (Exception ignored) {}
        }
        if (!moved) {
            try {
                Intent i = getPackageManager().getLaunchIntentForPackage(tr.pkg);
                if (i == null) i = new Intent(tr.baseIntent);
                i.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK | Intent.FLAG_ACTIVITY_REORDER_TO_FRONT);
                startActivity(i);
            } catch (Exception ignored) {}
        }
        finish();
    }

    private void closeTaskAt(int idx) {
        if (idx < 0 || idx >= tasks.size()) return;
        TaskRow tr = tasks.remove(idx);
        removeTaskFromSystem(tr);
        if (focusRow >= tasks.size()) {
            focusRow = tasks.size();
            focusCol = 0;
        }
        rebuildRows();
    }

    private void closeAllTasks() {
        for (TaskRow tr : tasks) {
            removeTaskFromSystem(tr);
        }
        tasks.clear();
        try { startActivity(new Intent(this, LauncherActivity.class)); } catch (Exception ignored) {}
        finish();
    }

    @Override
    public boolean dispatchKeyEvent(KeyEvent event) {
        if (event.getAction() == KeyEvent.ACTION_DOWN) {
            int kc = event.getKeyCode();
            if (kc == KeyEvent.KEYCODE_DPAD_UP) {
                if (focusRow > 0) focusRow--;
                else focusRow = tasks.size();
                if (focusRow == tasks.size()) focusCol = 0;
                renderFocus();
                return true;
            }
            if (kc == KeyEvent.KEYCODE_DPAD_DOWN) {
                if (focusRow < tasks.size()) focusRow++;
                else focusRow = 0;
                if (focusRow == tasks.size()) focusCol = 0;
                renderFocus();
                return true;
            }
            if (kc == KeyEvent.KEYCODE_DPAD_LEFT) {
                if (focusRow < tasks.size()) {
                    focusCol = 0;
                    renderFocus();
                }
                return true;
            }
            if (kc == KeyEvent.KEYCODE_DPAD_RIGHT) {
                if (focusRow < tasks.size()) {
                    focusCol = 1;
                    renderFocus();
                }
                return true;
            }
            if (kc == KeyEvent.KEYCODE_DPAD_CENTER || kc == KeyEvent.KEYCODE_ENTER) {
                if (focusRow >= tasks.size()) {
                    closeAllTasks();
                } else if (focusCol == 1) {
                    closeTaskAt(focusRow);
                } else {
                    openTaskAt(focusRow);
                }
                return true;
            }
            if (kc == KeyEvent.KEYCODE_DEL) {
                if (focusRow < tasks.size()) {
                    closeTaskAt(focusRow);
                    return true;
                }
            }
            if (kc == KeyEvent.KEYCODE_BACK || kc == KeyEvent.KEYCODE_HOME) {
                try { startActivity(new Intent(this, LauncherActivity.class)); } catch (Exception ignored) {}
                finish();
                return true;
            }
        }
        return super.dispatchKeyEvent(event);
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
    android:versionCode="2"
    android:versionName="2.0">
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
    public boolean onEvaluateInputViewShown() {
        return true;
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
        [JAVAC, "-encoding", "UTF-8", "--release", "8", "-classpath", ANDROID_JAR, "-d", cls_dir] + java_paths,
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


def build_youtube() -> str:
    import f50y_youtube_app
    return f50y_youtube_app.build_youtube_apk(compile_apk)


def build_nfc() -> str:
    import f50y_nfc_app
    return f50y_nfc_app.build_nfc_apk(compile_apk)


def build_nfc_companion() -> str:
    import f50y_nfc_companion
    return f50y_nfc_companion.build_companion_apk(compile_apk)


def build_cloud() -> str:
    import f50y_cloud_app
    return f50y_cloud_app.build_cloud_apk(compile_apk)


def build_all() -> tuple[str, str]:
    l_apk = compile_apk(
        "F50YLauncher",
        os.path.join("com", "f50y", "launcher"),
        LAUNCHER_MANIFEST,
        {
            "LauncherActivity.java": LAUNCHER_JAVA,
            "MenuActivity.java": MENU_JAVA,
            "RecentsActivity.java": RECENTS_JAVA,
            "DialpadActivity.java": DIALPAD_JAVA,
            "PanelActivity.java": f50y_panel_app.PANEL_JAVA,
            "F50YNotifService.java": f50y_panel_app.NOTIF_SERVICE_JAVA,
        },
    )
    i_apk = compile_apk(
        "F50YKeyIME",
        os.path.join("com", "f50y", "ime"),
        IME_MANIFEST,
        {"F50YKeyIME.java": IME_JAVA},
        res_files={"xml/method.xml": IME_METHOD_XML},
    )
    build_convx()
    build_youtube()
    build_nfc()
    build_nfc_companion()
    build_cloud()
    return l_apk, i_apk


if __name__ == "__main__":
    build_all()
