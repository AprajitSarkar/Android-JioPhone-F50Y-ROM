# -*- coding: utf-8 -*-
"""JioPhone-style Quick Settings Control Center, Hardware Flashlight (127),
Location, Interactive Volume Bar, System Settings, NFC Toggle & Status Icon Sync,
Long-Press-to-Settings, and Live Notification Center sources for F50YLauncher.
"""

NOTIF_SERVICE_JAVA = r"""package com.f50y.launcher;

import android.app.Notification;
import android.app.PendingIntent;
import android.content.Intent;
import android.content.pm.ApplicationInfo;
import android.content.pm.PackageManager;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.service.notification.NotificationListenerService;
import android.service.notification.StatusBarNotification;
import java.io.BufferedReader;
import java.io.InputStreamReader;
import java.net.InetAddress;
import java.net.ServerSocket;
import java.net.Socket;
import java.util.ArrayList;
import java.util.Collections;
import java.util.Comparator;
import java.util.List;

public class F50YNotifService extends NotificationListenerService {
    public static final String ACTION_ALERTS_CHANGED = "com.f50y.panel.ALERTS_CHANGED";
    public static final String ACTION_TORCH_SYNC = "com.f50y.panel.TORCH_SYNC";
    public static final int IPC_PORT = 18840;

    public static final class AlertItem {
        public String key;
        public String pkg;
        public String appName;
        public String title;
        public String text;
        public long when;
        public boolean clearable;
        public boolean autoCancel;
        public PendingIntent contentIntent;
    }

    private static volatile F50YNotifService instance;
    private static volatile boolean listenerBound = false;
    private static final Object LOCK = new Object();
    private static final List<AlertItem> CACHED_ALERTS = new ArrayList<AlertItem>();

    private final Handler mainHandler = new Handler(Looper.getMainLooper());
    private Thread ipcThread;
    private volatile boolean ipcRunning = false;
    private ServerSocket serverSocket;

    public static F50YNotifService getInstance() {
        return instance;
    }

    public static boolean isListenerBound() {
        return listenerBound;
    }

    public static List<AlertItem> getAlertsSnapshot() {
        synchronized (LOCK) {
            return new ArrayList<AlertItem>(CACHED_ALERTS);
        }
    }

    public static int getAlertCount() {
        synchronized (LOCK) {
            return CACHED_ALERTS.size();
        }
    }

    @Override
    public void onCreate() {
        super.onCreate();
        instance = this;
        startIpcServer();
    }

    @Override
    public int onStartCommand(Intent intent, int flags, int startId) {
        instance = this;
        startIpcServer();
        if (listenerBound) {
            refreshNotifications();
        }
        return START_STICKY;
    }

    @Override
    public void onDestroy() {
        stopIpcServer();
        if (instance == this) instance = null;
        listenerBound = false;
        super.onDestroy();
    }

    @Override
    public void onListenerConnected() {
        super.onListenerConnected();
        instance = this;
        listenerBound = true;
        refreshNotifications();
    }

    @Override
    public void onListenerDisconnected() {
        listenerBound = false;
        super.onListenerDisconnected();
    }

    @Override
    public void onNotificationPosted(StatusBarNotification sbn) {
        listenerBound = true;
        refreshNotifications();
    }

    @Override
    public void onNotificationRemoved(StatusBarNotification sbn) {
        listenerBound = true;
        refreshNotifications();
    }

    public void refreshNotifications() {
        StatusBarNotification[] list = null;
        try { list = getActiveNotifications(); } catch (Exception ignored) {}

        PackageManager pm = getPackageManager();
        List<AlertItem> next = new ArrayList<AlertItem>();
        if (list != null) {
            for (StatusBarNotification sbn : list) {
                if (sbn == null || sbn.getNotification() == null) continue;
                Notification n = sbn.getNotification();
                if ((n.flags & Notification.FLAG_GROUP_SUMMARY) != 0) continue;

                Bundle ex = n.extras;
                String title = "";
                String text = "";
                if (ex != null) {
                    title = charSeqToStr(ex.getCharSequence("android.title"));
                    text = charSeqToStr(ex.getCharSequence("android.bigText"));
                    if (text.length() == 0) text = charSeqToStr(ex.getCharSequence("android.text"));
                    if (text.length() == 0) text = charSeqToStr(ex.getCharSequence("android.subText"));
                }
                if (title.length() == 0 && text.length() == 0 && n.tickerText != null) {
                    title = n.tickerText.toString().trim();
                }

                String pkg = sbn.getPackageName() != null ? sbn.getPackageName() : "";
                String appName = resolveAppName(pm, pkg);
                if (title.length() == 0) title = appName;

                AlertItem item = new AlertItem();
                item.key = sbn.getKey();
                item.pkg = pkg;
                item.appName = appName;
                item.title = title;
                item.text = text;
                item.when = sbn.getPostTime() > 0 ? sbn.getPostTime() : n.when;
                item.clearable = sbn.isClearable();
                item.autoCancel = (n.flags & Notification.FLAG_AUTO_CANCEL) != 0;
                item.contentIntent = n.contentIntent;
                next.add(item);
            }
        }

        Collections.sort(next, new Comparator<AlertItem>() {
            @Override
            public int compare(AlertItem a, AlertItem b) {
                if (a.clearable != b.clearable) return a.clearable ? -1 : 1;
                return Long.compare(b.when, a.when);
            }
        });

        synchronized (LOCK) {
            CACHED_ALERTS.clear();
            CACHED_ALERTS.addAll(next);
        }
        notifyAlertUiChanged();
    }

    public boolean openAlert(String key) {
        AlertItem target = null;
        synchronized (LOCK) {
            for (AlertItem item : CACHED_ALERTS) {
                if (item.key != null && item.key.equals(key)) { target = item; break; }
            }
        }
        if (target == null) return false;
        boolean launched = false;
        if (target.contentIntent != null) {
            try { target.contentIntent.send(); launched = true; } catch (Exception ignored) {}
        }
        if (target.clearable && target.autoCancel) dismissAlert(key);
        return launched;
    }

    public void dismissAlert(String key) {
        if (key == null) return;
        try { cancelNotification(key); } catch (Exception ignored) {}
        mainHandler.postDelayed(new Runnable() {
            @Override public void run() { if (listenerBound) refreshNotifications(); }
        }, 120L);
    }

    public void clearAllClearable() {
        try { cancelAllNotifications(); } catch (Exception ignored) {}
        mainHandler.postDelayed(new Runnable() {
            @Override public void run() { if (listenerBound) refreshNotifications(); }
        }, 150L);
    }

    private void notifyAlertUiChanged() {
        Intent bc = new Intent(ACTION_ALERTS_CHANGED);
        bc.putExtra("count", getAlertCount());
        try { sendBroadcast(bc); } catch (Exception ignored) {}
        mainHandler.post(new Runnable() {
            @Override public void run() { PanelActivity.notifyAlertsUpdated(); }
        });
    }

    private static String charSeqToStr(CharSequence cs) {
        return cs == null ? "" : cs.toString().replace('\n', ' ').trim();
    }

    private static String resolveAppName(PackageManager pm, String pkg) {
        if ("android".equals(pkg)) return "Android";
        if ("com.android.systemui".equals(pkg)) return "System";
        try {
            ApplicationInfo ai = pm.getApplicationInfo(pkg, 0);
            CharSequence label = pm.getApplicationLabel(ai);
            if (label != null && label.length() > 0) return label.toString();
        } catch (Exception ignored) {}
        int dot = pkg.lastIndexOf('.');
        return dot >= 0 && dot + 1 < pkg.length() ? pkg.substring(dot + 1) : pkg;
    }

    private synchronized void startIpcServer() {
        if (ipcRunning) return;
        ipcRunning = true;
        ipcThread = new Thread(new Runnable() {
            @Override
            public void run() {
                try {
                    serverSocket = new ServerSocket(IPC_PORT, 8, InetAddress.getByName("127.0.0.1"));
                    while (ipcRunning) {
                        Socket client = null;
                        try {
                            client = serverSocket.accept();
                            BufferedReader br = new BufferedReader(new InputStreamReader(client.getInputStream()));
                            String line = br.readLine();
                            if (line != null) {
                                handleIpcCommand(line.trim());
                                try {
                                    client.getOutputStream().write("OK\n".getBytes("UTF-8"));
                                    client.getOutputStream().flush();
                                } catch (Exception ignored) {}
                            }
                        } catch (Exception ignored) {
                        } finally {
                            if (client != null) { try { client.close(); } catch (Exception ignored) {} }
                        }
                    }
                } catch (Exception ignored) {
                } finally {
                    ipcRunning = false;
                }
            }
        }, "F50YPanelIPC");
        ipcThread.setDaemon(true);
        ipcThread.start();
    }

    private synchronized void stopIpcServer() {
        ipcRunning = false;
        if (serverSocket != null) {
            try { serverSocket.close(); } catch (Exception ignored) {}
            serverSocket = null;
        }
    }

    private void openPanelTab(int tab) {
        Intent i = new Intent(F50YNotifService.this, PanelActivity.class);
        i.addFlags(
            Intent.FLAG_ACTIVITY_NEW_TASK |
            Intent.FLAG_ACTIVITY_SINGLE_TOP |
            Intent.FLAG_ACTIVITY_NO_ANIMATION
        );
        i.putExtra("tab", tab);
        startActivity(i);
    }

    private void handleIpcCommand(final String cmd) {
        if ("PANEL_NOTIF".equals(cmd)) {
            mainHandler.post(new Runnable() {
                @Override public void run() {
                    if (PanelActivity.isForeground()) PanelActivity.handleNotifPress();
                    else openPanelTab(1);
                }
            });
        } else if ("PANEL_QS".equals(cmd)) {
            mainHandler.post(new Runnable() {
                @Override public void run() {
                    if (PanelActivity.isForeground()) PanelActivity.handleQsPress();
                    else openPanelTab(0);
                }
            });
        } else if ("PANEL_CYCLE".equals(cmd)) {
            mainHandler.post(new Runnable() {
                @Override public void run() {
                    if (PanelActivity.isForeground()) PanelActivity.cycleActiveOrClose();
                    else openPanelTab(0);
                }
            });
        } else if ("TORCH_SYNC".equals(cmd)) {
            mainHandler.post(new Runnable() {
                @Override public void run() {
                    try { sendBroadcast(new Intent(ACTION_TORCH_SYNC)); } catch (Exception ignored) {}
                    PanelActivity.syncFromService();
                }
            });
        }
    }
}
"""

PANEL_JAVA = r"""package com.f50y.launcher;

import android.app.Activity;
import android.bluetooth.BluetoothAdapter;
import android.content.BroadcastReceiver;
import android.content.ComponentName;
import android.content.ContentResolver;
import android.content.Context;
import android.content.Intent;
import android.content.IntentFilter;
import android.graphics.Bitmap;
import android.graphics.Canvas;
import android.graphics.Color;
import android.graphics.Paint;
import android.graphics.Path;
import android.graphics.RectF;
import android.graphics.Typeface;
import android.graphics.drawable.BitmapDrawable;
import android.graphics.drawable.Drawable;
import android.graphics.drawable.GradientDrawable;
import android.media.AudioManager;
import android.net.wifi.WifiConfiguration;
import android.net.wifi.WifiInfo;
import android.net.wifi.WifiManager;
import android.os.Bundle;
import android.os.Environment;
import android.os.Handler;
import android.os.Looper;
import android.provider.Settings;
import android.telephony.TelephonyManager;
import android.text.TextUtils;
import android.view.Gravity;
import android.view.KeyEvent;
import android.view.View;
import android.view.ViewGroup;
import android.view.WindowManager;
import android.widget.FrameLayout;
import android.widget.ImageView;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;
import android.widget.Toast;
import java.io.BufferedReader;
import java.io.File;
import java.io.FileOutputStream;
import java.io.FileReader;
import java.lang.reflect.Method;
import java.text.SimpleDateFormat;
import java.util.ArrayList;
import java.util.Date;
import java.util.List;
import java.util.Locale;

public class PanelActivity extends Activity {
    private static final String FLASHLIGHT_SYSFS = "/sys/class/leds/flashlight/brightness";
    private static final String BACKLIGHT_SYSFS = "/sys/class/leds/lcd-backlight/brightness";
    private static final String TORCH_ON_VAL = "127"; // Verified kernel driver accepts 0 or 127 (LED_HALF)
    private static final int[] BRIGHT_LEVELS = { 20, 85, 170, 255 };
    private static final String[] BRIGHT_LABELS = { "10%", "35%", "65%", "100%" };
    private static final int TILE_COUNT = 12;

    private static volatile PanelActivity activeInstance;
    private static volatile boolean foreground = false;

    private final Handler handler = new Handler(Looper.getMainLooper());
    private int activeTab = 0; // 0 = Status Bar (Quick 3x4), 1 = Notices
    private int gridIdx = 0;
    private int alertIdx = 0;

    // Keypad OK long-press detector
    private boolean okDownTracking = false;
    private boolean okLongFired = false;
    private final Runnable okLongRunnable = new Runnable() {
        @Override public void run() {
            if (okDownTracking) {
                okLongFired = true;
                openTileSettings(gridIdx);
            }
        }
    };

    // Interactive Volume Bar overlay state
    private boolean volBarOpen = false;
    private int volStreamSel = 0; // 0=Media, 1=Ring, 2=Alarm
    private LinearLayout volOverlay;
    private final LinearLayout[] volRows = new LinearLayout[3];
    private final TextView[] volPctTvs = new TextView[3];
    private final View[] volFillBars = new View[3];

    private TextView tabQuickBtn;
    private TextView tabAlertBtn;
    private TextView topSettingsBtn;
    private LinearLayout quickGridWrap;
    private ScrollView alertsScroll;
    private LinearLayout alertsListWrap;
    private TextView skLeft;
    private TextView skCenter;
    private TextView skRight;

    private final LinearLayout[] tileCards = new LinearLayout[TILE_COUNT];
    private final ImageView[] tileIcons = new ImageView[TILE_COUNT];
    private final TextView[] tileTitles = new TextView[TILE_COUNT];
    private final TextView[] tileStates = new TextView[TILE_COUNT];

    private List<F50YNotifService.AlertItem> currentAlerts = new ArrayList<F50YNotifService.AlertItem>();
    private final List<LinearLayout> alertCards = new ArrayList<LinearLayout>();

    private final BroadcastReceiver panelRx = new BroadcastReceiver() {
        @Override public void onReceive(Context context, Intent intent) {
            if (!isFinishing()) refreshQuickTiles();
        }
    };

    public static boolean isForeground() {
        return foreground && activeInstance != null;
    }

    public static void handleNotifPress() {
        PanelActivity act = activeInstance;
        if (act == null || act.isFinishing()) return;
        if (act.activeTab == 1) act.finishPanel();
        else act.switchTab(1);
    }

    public static void handleQsPress() {
        PanelActivity act = activeInstance;
        if (act == null || act.isFinishing()) return;
        if (act.activeTab == 0) act.finishPanel();
        else act.switchTab(0);
    }

    public static void cycleActiveOrClose() {
        PanelActivity act = activeInstance;
        if (act != null && !act.isFinishing()) act.onCycleCommand();
    }

    public static void notifyAlertsUpdated() {
        PanelActivity act = activeInstance;
        if (act != null && !act.isFinishing()) act.refreshAll();
    }

    public static void syncFromService() {
        PanelActivity act = activeInstance;
        if (act != null && !act.isFinishing()) act.refreshQuickTiles();
    }

    public static boolean isTorchOn() {
        BufferedReader br = null;
        try {
            br = new BufferedReader(new FileReader(FLASHLIGHT_SYSFS));
            String s = br.readLine();
            if (s != null) return Integer.parseInt(s.trim()) > 0;
        } catch (Exception ignored) {
        } finally {
            if (br != null) { try { br.close(); } catch (Exception ignored) {} }
        }
        return false;
    }

    public static boolean setTorchOn(Context ctx, boolean enable) {
        String v = enable ? TORCH_ON_VAL : "0";
        boolean ok = false;
        FileOutputStream fos = null;
        try {
            fos = new FileOutputStream(FLASHLIGHT_SYSFS);
            fos.write(v.getBytes());
            fos.flush();
            ok = true;
        } catch (Exception ignored) {
        } finally {
            if (fos != null) { try { fos.close(); } catch (Exception ignored) {} }
        }
        if (!ok) {
            execRoot("chmod 0666 " + FLASHLIGHT_SYSFS + " && echo " + v + " > " + FLASHLIGHT_SYSFS);
            ok = (isTorchOn() == enable);
        }
        try { ctx.sendBroadcast(new Intent(F50YNotifService.ACTION_TORCH_SYNC)); } catch (Exception ignored) {}
        return ok;
    }

    public static String[] readNfcState() {
        // Returns { enabled("1"|"0"), mode, peer }
        try {
            File f = new File(Environment.getExternalStorageDirectory(), "F50Y_NFC/.nfc_state");
            if (f.exists()) {
                try (BufferedReader br = new BufferedReader(new FileReader(f))) {
                    String s = br.readLine();
                    if (s != null && s.contains("|")) {
                        String[] p = s.split("\\|", -1);
                        return new String[] {
                            p.length > 0 ? p[0] : "1",
                            p.length > 1 ? p[1] : "IDLE",
                            p.length > 2 ? p[2] : ""
                        };
                    }
                }
            }
        } catch (Exception ignored) {}
        return new String[] { "1", "IDLE", "" };
    }

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        activeInstance = this;
        try { startService(new Intent(this, F50YNotifService.class)); } catch (Exception ignored) {}

        int reqTab = getIntent().getIntExtra("tab", 0);
        activeTab = (reqTab == 1) ? 1 : 0;

        buildUi();
        refreshAll();
    }

    @Override
    protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        setIntent(intent);
        if (intent != null && intent.hasExtra("tab")) {
            activeTab = (intent.getIntExtra("tab", 0) == 1) ? 1 : 0;
        }
        volBarOpen = false;
        if (volOverlay != null) volOverlay.setVisibility(View.GONE);
        refreshAll();
    }

    @Override
    protected void onResume() {
        super.onResume();
        activeInstance = this;
        foreground = true;
        IntentFilter f = new IntentFilter();
        f.addAction("com.f50y.nfc.NFC_STATE");
        f.addAction(F50YNotifService.ACTION_TORCH_SYNC);
        registerReceiver(panelRx, f);
        F50YNotifService svc = F50YNotifService.getInstance();
        if (svc != null && F50YNotifService.isListenerBound()) {
            svc.refreshNotifications();
        }
        refreshAll();
    }

    @Override
    protected void onPause() {
        foreground = false;
        handler.removeCallbacks(okLongRunnable);
        okDownTracking = false;
        try { unregisterReceiver(panelRx); } catch (Exception ignored) {}
        super.onPause();
    }

    @Override
    protected void onDestroy() {
        foreground = false;
        handler.removeCallbacks(okLongRunnable);
        if (activeInstance == this) activeInstance = null;
        super.onDestroy();
    }

    public void onCycleCommand() {
        if (volBarOpen) {
            closeVolumeBar();
            return;
        }
        if (activeTab == 0) switchTab(1);
        else finishPanel();
    }

    private void finishPanel() {
        foreground = false;
        finish();
        overridePendingTransition(0, 0);
    }

    private void switchTab(int tab) {
        activeTab = (tab == 1) ? 1 : 0;
        closeVolumeBar();
        refreshAll();
    }

    private void buildUi() {
        FrameLayout outer = new FrameLayout(this);

        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setBackgroundColor(0xEB070F1C);
        root.setPadding(5, 4, 5, 3);

        // Top Bar: [Quick] [Notices] [Settings Icon]
        LinearLayout tabBar = new LinearLayout(this);
        tabBar.setOrientation(LinearLayout.HORIZONTAL);
        tabBar.setGravity(Gravity.CENTER_VERTICAL);
        GradientDrawable tabBg = new GradientDrawable();
        tabBg.setColor(0xFF0E1B2E);
        tabBg.setCornerRadius(8f);
        tabBg.setStroke(1, 0xFF233854);
        tabBar.setBackground(tabBg);
        tabBar.setPadding(3, 2, 3, 2);

        tabQuickBtn = new TextView(this);
        tabQuickBtn.setText("Status Bar");
        tabQuickBtn.setTextSize(10f);
        tabQuickBtn.setTypeface(Typeface.DEFAULT_BOLD);
        tabQuickBtn.setGravity(Gravity.CENTER);
        tabQuickBtn.setPadding(4, 3, 4, 3);
        tabQuickBtn.setClickable(true);
        tabQuickBtn.setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View v) { switchTab(0); }
        });
        tabBar.addView(tabQuickBtn, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));

        tabAlertBtn = new TextView(this);
        tabAlertBtn.setText("Notices");
        tabAlertBtn.setTextSize(10f);
        tabAlertBtn.setTypeface(Typeface.DEFAULT_BOLD);
        tabAlertBtn.setGravity(Gravity.CENTER);
        tabAlertBtn.setPadding(4, 3, 4, 3);
        tabAlertBtn.setClickable(true);
        tabAlertBtn.setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View v) { switchTab(1); }
        });
        tabBar.addView(tabAlertBtn, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));

        topSettingsBtn = new TextView(this);
        topSettingsBtn.setText("\u2699 Set");
        topSettingsBtn.setTextColor(0xFFE2E8F0);
        topSettingsBtn.setTextSize(9.5f);
        topSettingsBtn.setTypeface(Typeface.DEFAULT_BOLD);
        topSettingsBtn.setGravity(Gravity.CENTER);
        topSettingsBtn.setPadding(7, 3, 7, 3);
        GradientDrawable setBg = new GradientDrawable();
        setBg.setColor(0xFF17273D);
        setBg.setCornerRadius(6f);
        topSettingsBtn.setBackground(setBg);
        topSettingsBtn.setClickable(true);
        topSettingsBtn.setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View v) { openActionSettings(Settings.ACTION_SETTINGS); }
        });
        tabBar.addView(topSettingsBtn, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT));

        LinearLayout.LayoutParams tbLp = new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        tbLp.setMargins(0, 0, 0, 4);
        root.addView(tabBar, tbLp);

        // Quick Settings 3x4 (12-tile) grid container
        quickGridWrap = new LinearLayout(this);
        quickGridWrap.setOrientation(LinearLayout.VERTICAL);
        quickGridWrap.setGravity(Gravity.CENTER);
        for (int r = 0; r < 4; r++) {
            LinearLayout row = new LinearLayout(this);
            row.setOrientation(LinearLayout.HORIZONTAL);
            for (int c = 0; c < 3; c++) {
                final int idx = r * 3 + c;
                LinearLayout card = new LinearLayout(this);
                card.setOrientation(LinearLayout.VERTICAL);
                card.setGravity(Gravity.CENTER);
                card.setPadding(2, 3, 2, 2);
                card.setClickable(true);
                card.setLongClickable(true);
                card.setOnClickListener(new View.OnClickListener() {
                    @Override public void onClick(View v) {
                        gridIdx = idx;
                        renderTileFocus();
                        activateTile(idx);
                    }
                });
                card.setOnLongClickListener(new View.OnLongClickListener() {
                    @Override public boolean onLongClick(View v) {
                        gridIdx = idx;
                        renderTileFocus();
                        openTileSettings(idx);
                        return true;
                    }
                });

                ImageView iv = new ImageView(this);
                LinearLayout.LayoutParams ivLp = new LinearLayout.LayoutParams(21, 21);
                ivLp.setMargins(0, 0, 0, 1);
                card.addView(iv, ivLp);

                TextView tvTitle = new TextView(this);
                tvTitle.setTextSize(8.8f);
                tvTitle.setTypeface(Typeface.DEFAULT_BOLD);
                tvTitle.setTextColor(0xFFF1F5F9);
                tvTitle.setGravity(Gravity.CENTER);
                tvTitle.setMaxLines(1);
                card.addView(tvTitle);

                TextView tvState = new TextView(this);
                tvState.setTextSize(7.8f);
                tvState.setGravity(Gravity.CENTER);
                tvState.setMaxLines(1);
                tvState.setEllipsize(TextUtils.TruncateAt.END);
                card.addView(tvState);

                LinearLayout.LayoutParams clp = new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.MATCH_PARENT, 1f);
                clp.setMargins(2, 2, 2, 2);
                row.addView(card, clp);

                tileCards[idx] = card;
                tileIcons[idx] = iv;
                tileTitles[idx] = tvTitle;
                tileStates[idx] = tvState;
            }
            quickGridWrap.addView(row, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, 0, 1f));
        }
        root.addView(quickGridWrap, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, 0, 1f));

        // Notices scrollable list container
        alertsScroll = new ScrollView(this);
        alertsScroll.setFillViewport(true);
        alertsScroll.setVerticalScrollBarEnabled(false);
        alertsListWrap = new LinearLayout(this);
        alertsListWrap.setOrientation(LinearLayout.VERTICAL);
        alertsListWrap.setPadding(1, 2, 1, 2);
        alertsScroll.addView(alertsListWrap);
        alertsScroll.setVisibility(View.GONE);
        root.addView(alertsScroll, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, 0, 1f));

        // JioPhone softkey footer
        LinearLayout skBar = new LinearLayout(this);
        skBar.setOrientation(LinearLayout.HORIZONTAL);
        skBar.setGravity(Gravity.CENTER_VERTICAL);
        skBar.setBackgroundColor(0xFF0A1424);
        skBar.setPadding(5, 3, 5, 2);

        skLeft = new TextView(this);
        skLeft.setTextColor(0xFF94A3B8);
        skLeft.setTextSize(8.8f);
        skLeft.setTypeface(Typeface.DEFAULT_BOLD);
        skLeft.setGravity(Gravity.START);
        skLeft.setClickable(true);
        skLeft.setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View v) { onCycleCommand(); }
        });
        skBar.addView(skLeft, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));

        skCenter = new TextView(this);
        skCenter.setTextColor(0xFF38BDF8);
        skCenter.setTextSize(8.8f);
        skCenter.setTypeface(Typeface.DEFAULT_BOLD);
        skCenter.setGravity(Gravity.CENTER);
        skCenter.setClickable(true);
        skCenter.setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View v) {
                if (activeTab == 0) activateTile(gridIdx);
                else openFocusedAlert();
            }
        });
        skBar.addView(skCenter, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1.3f));

        skRight = new TextView(this);
        skRight.setText("Close");
        skRight.setTextColor(0xFF94A3B8);
        skRight.setTextSize(8.8f);
        skRight.setTypeface(Typeface.DEFAULT_BOLD);
        skRight.setGravity(Gravity.END);
        skRight.setClickable(true);
        skRight.setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View v) {
                if (volBarOpen) closeVolumeBar();
                else finishPanel();
            }
        });
        skBar.addView(skRight, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 0.8f));

        root.addView(skBar, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));
        outer.addView(root, new FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));

        // Interactive Volume Bar Overlay (pops over panel on Volume tile click)
        volOverlay = buildVolumeBarOverlay();
        volOverlay.setVisibility(View.GONE);
        outer.addView(volOverlay, new FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));

        setContentView(outer);
    }

    private LinearLayout buildVolumeBarOverlay() {
        LinearLayout dim = new LinearLayout(this);
        dim.setOrientation(LinearLayout.VERTICAL);
        dim.setGravity(Gravity.CENTER);
        dim.setBackgroundColor(0xCC030712);
        dim.setPadding(10, 10, 10, 10);
        dim.setClickable(true);
        dim.setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View v) { closeVolumeBar(); }
        });

        LinearLayout box = new LinearLayout(this);
        box.setOrientation(LinearLayout.VERTICAL);
        box.setPadding(10, 8, 10, 8);
        GradientDrawable bg = new GradientDrawable();
        bg.setColor(0xFF0F1B2E);
        bg.setCornerRadius(10f);
        bg.setStroke(2, 0xFF38BDF8);
        box.setBackground(bg);
        box.setClickable(true);

        TextView head = new TextView(this);
        head.setText("Volume Control");
        head.setTextColor(0xFF38BDF8);
        head.setTextSize(11.5f);
        head.setTypeface(Typeface.DEFAULT_BOLD);
        head.setGravity(Gravity.CENTER);
        head.setPadding(0, 0, 0, 6);
        box.addView(head);

        final String[] names = { "Media", "Ring / Alert", "Alarm" };
        final int[] streams = { AudioManager.STREAM_MUSIC, AudioManager.STREAM_RING, AudioManager.STREAM_ALARM };
        for (int i = 0; i < 3; i++) {
            final int sIdx = i;
            LinearLayout row = new LinearLayout(this);
            row.setOrientation(LinearLayout.VERTICAL);
            row.setPadding(6, 5, 6, 6);

            LinearLayout top = new LinearLayout(this);
            top.setOrientation(LinearLayout.HORIZONTAL);
            TextView lbl = new TextView(this);
            lbl.setText(names[i]);
            lbl.setTextColor(Color.WHITE);
            lbl.setTextSize(9.5f);
            lbl.setTypeface(Typeface.DEFAULT_BOLD);
            top.addView(lbl, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));

            TextView pct = new TextView(this);
            pct.setTextColor(0xFF38BDF8);
            pct.setTextSize(9.5f);
            pct.setTypeface(Typeface.MONOSPACE, Typeface.BOLD);
            top.addView(pct);
            row.addView(top);

            LinearLayout ctrl = new LinearLayout(this);
            ctrl.setOrientation(LinearLayout.HORIZONTAL);
            ctrl.setGravity(Gravity.CENTER_VERTICAL);
            ctrl.setPadding(0, 4, 0, 0);

            TextView btnMinus = new TextView(this);
            btnMinus.setText(" - ");
            btnMinus.setTextColor(Color.WHITE);
            btnMinus.setTextSize(12f);
            btnMinus.setTypeface(Typeface.DEFAULT_BOLD);
            btnMinus.setBackgroundColor(0xFF1E293B);
            btnMinus.setPadding(5, 1, 5, 1);
            btnMinus.setClickable(true);
            btnMinus.setOnClickListener(new View.OnClickListener() {
                @Override public void onClick(View v) { volStreamSel = sIdx; stepStreamVol(streams[sIdx], -1); }
            });
            ctrl.addView(btnMinus);

            FrameLayout track = new FrameLayout(this);
            track.setBackgroundColor(0xFF1E293B);
            LinearLayout.LayoutParams tlp = new LinearLayout.LayoutParams(0, 10, 1f);
            tlp.setMargins(5, 0, 5, 0);
            View fill = new View(this);
            fill.setBackgroundColor(0xFF38BDF8);
            track.addView(fill, new FrameLayout.LayoutParams(0, ViewGroup.LayoutParams.MATCH_PARENT));
            ctrl.addView(track, tlp);

            TextView btnPlus = new TextView(this);
            btnPlus.setText(" + ");
            btnPlus.setTextColor(Color.WHITE);
            btnPlus.setTextSize(12f);
            btnPlus.setTypeface(Typeface.DEFAULT_BOLD);
            btnPlus.setBackgroundColor(0xFF1E293B);
            btnPlus.setPadding(5, 1, 5, 1);
            btnPlus.setClickable(true);
            btnPlus.setOnClickListener(new View.OnClickListener() {
                @Override public void onClick(View v) { volStreamSel = sIdx; stepStreamVol(streams[sIdx], +1); }
            });
            ctrl.addView(btnPlus);

            row.addView(ctrl);
            LinearLayout.LayoutParams rlp = new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
            rlp.setMargins(0, 2, 0, 4);
            box.addView(row, rlp);

            volRows[i] = row;
            volPctTvs[i] = pct;
            volFillBars[i] = fill;
        }

        LinearLayout fRow = new LinearLayout(this);
        fRow.setOrientation(LinearLayout.HORIZONTAL);
        fRow.setPadding(0, 6, 0, 0);
        TextView hint = new TextView(this);
        hint.setText("Up/Down:Row  L/R:Level  OK/Back:Done");
        hint.setTextColor(0xFF94A3B8);
        hint.setTextSize(8f);
        hint.setGravity(Gravity.CENTER);
        fRow.addView(hint, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));
        box.addView(fRow);

        dim.addView(box, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));
        return dim;
    }

    private void showVolumeBar() {
        volBarOpen = true;
        volStreamSel = 0;
        volOverlay.setVisibility(View.VISIBLE);
        refreshVolumeBar();
    }

    private void closeVolumeBar() {
        if (!volBarOpen) return;
        volBarOpen = false;
        volOverlay.setVisibility(View.GONE);
        refreshQuickTiles();
    }

    private void stepStreamVol(int stream, int dir) {
        AudioManager am = (AudioManager) getSystemService(Context.AUDIO_SERVICE);
        if (am == null) return;
        try {
            if (dir > 0 && am.getRingerMode() != AudioManager.RINGER_MODE_NORMAL && stream == AudioManager.STREAM_RING) {
                am.setRingerMode(AudioManager.RINGER_MODE_NORMAL);
            }
            am.adjustStreamVolume(stream, dir > 0 ? AudioManager.ADJUST_RAISE : AudioManager.ADJUST_LOWER, AudioManager.FLAG_PLAY_SOUND);
        } catch (Exception ignored) {}
        refreshVolumeBar();
    }

    private void refreshVolumeBar() {
        AudioManager am = (AudioManager) getSystemService(Context.AUDIO_SERVICE);
        if (am == null) return;
        final int[] streams = { AudioManager.STREAM_MUSIC, AudioManager.STREAM_RING, AudioManager.STREAM_ALARM };
        for (int i = 0; i < 3; i++) {
            int max = Math.max(1, am.getStreamMaxVolume(streams[i]));
            int cur = am.getStreamVolume(streams[i]);
            int pct = (cur * 100) / max;
            volPctTvs[i].setText(pct + "%");
            boolean sel = (i == volStreamSel);
            GradientDrawable rbg = new GradientDrawable();
            rbg.setCornerRadius(6f);
            rbg.setColor(sel ? 0xFF152943 : 0xFF0A1424);
            rbg.setStroke(sel ? 2 : 1, sel ? 0xFF38BDF8 : 0xFF1E293B);
            volRows[i].setBackground(rbg);

            final View fill = volFillBars[i];
            final int fPct = pct;
            fill.post(new Runnable() {
                @Override public void run() {
                    View p = (View) fill.getParent();
                    int pw = p != null ? p.getWidth() : 120;
                    if (pw <= 0) pw = 120;
                    ViewGroup.LayoutParams lp = fill.getLayoutParams();
                    lp.width = Math.max(0, (pw * fPct) / 100);
                    fill.setLayoutParams(lp);
                }
            });
        }
    }

    private void refreshAll() {
        currentAlerts = F50YNotifService.getAlertsSnapshot();
        int count = currentAlerts.size();

        if (activeTab == 0) {
            tabQuickBtn.setBackground(pillBg(0xFF0284C7, 0xFF38BDF8));
            tabQuickBtn.setTextColor(Color.WHITE);
            tabAlertBtn.setBackground(null);
            tabAlertBtn.setTextColor(count > 0 ? 0xFFFACC15 : 0xFF94A3B8);
            quickGridWrap.setVisibility(View.VISIBLE);
            alertsScroll.setVisibility(View.GONE);
            refreshQuickTiles();
        } else {
            tabQuickBtn.setBackground(null);
            tabQuickBtn.setTextColor(0xFF94A3B8);
            tabAlertBtn.setBackground(pillBg(0xFF0284C7, 0xFF38BDF8));
            tabAlertBtn.setTextColor(Color.WHITE);
            quickGridWrap.setVisibility(View.GONE);
            alertsScroll.setVisibility(View.VISIBLE);
            rebuildAlertsList();
        }
        tabAlertBtn.setText(count > 0 ? ("Notices (" + count + ")") : "Notices");
        updateSoftkeys();
    }

    private GradientDrawable pillBg(int fill, int stroke) {
        GradientDrawable gd = new GradientDrawable();
        gd.setColor(fill);
        gd.setCornerRadius(6f);
        gd.setStroke(1, stroke);
        return gd;
    }

    private void updateSoftkeys() {
        if (activeTab == 0) {
            int n = currentAlerts.size();
            skLeft.setText(n > 0 ? ("Notices(" + n + ")") : "Notices");
            skLeft.setTextColor(n > 0 ? 0xFFFACC15 : 0xFFCBD5E1);
            skCenter.setText("OK:Use  Hold:Set");
            skRight.setText("Close");
        } else {
            skLeft.setText("Status Bar");
            skLeft.setTextColor(0xFFCBD5E1);
            skCenter.setText(currentAlerts.isEmpty() ? "QUICK" : "OPEN (*Del 0:All)");
            skRight.setText("Close");
        }
    }

    private void refreshQuickTiles() {
        WifiManager wm = (WifiManager) getApplicationContext().getSystemService(Context.WIFI_SERVICE);
        boolean wifiOn = false;
        String wifiLabel = "OFF";
        if (wm != null) {
            wifiOn = wm.isWifiEnabled();
            if (wifiOn) {
                wifiLabel = "ON";
                try {
                    WifiInfo wi = wm.getConnectionInfo();
                    if (wi != null && wi.getSSID() != null) {
                        String ss = wi.getSSID().replace("\"", "");
                        if (ss.length() > 0 && !"<unknown ssid>".equalsIgnoreCase(ss)) wifiLabel = ss;
                    }
                } catch (Exception ignored) {}
            }
        }

        boolean dataOn = isMobileDataEnabled();
        boolean torchOn = isTorchOn();

        boolean btOn = false;
        try {
            BluetoothAdapter ba = BluetoothAdapter.getDefaultAdapter();
            btOn = (ba != null && ba.isEnabled());
        } catch (Exception ignored) {}

        boolean locOn = isLocationEnabled();
        String volLabel = getVolumeLabel();
        int brightIdx = getBrightStepIndex();
        boolean hotspotOn = isHotspotEnabled(wm);
        boolean airplaneOn = isAirplaneEnabled();

        String[] nfc = readNfcState();
        boolean nfcOn = "1".equals(nfc[0]);
        String nfcLabel = !nfcOn ? "OFF"
            : (!"IDLE".equals(nfc[1]) ? nfc[1]
            : (nfc[2].length() > 0 ? "BT Link" : "ON"));

        int alertCount = currentAlerts.size();

        // 3x4 Grid: Volume right beside Location!
        setTile(0, 0, "Wi-Fi", wifiLabel, wifiOn, 0);
        setTile(1, 1, "Data", dataOn ? "ON" : "OFF", dataOn, 0);
        setTile(2, 2, "Torch", torchOn ? "ON" : "OFF", torchOn, 1);
        setTile(3, 3, "Bluetooth", btOn ? "ON" : "OFF", btOn, 0);
        setTile(4, 9, "Location", locOn ? "ON" : "OFF", locOn, 0);
        setTile(5, 5, "Volume", volLabel, !"Mute".equals(volLabel), 0);
        setTile(6, 4, "Bright", BRIGHT_LABELS[brightIdx], brightIdx >= 2, 0);
        setTile(7, 6, "Hotspot", hotspotOn ? "ON" : "OFF", hotspotOn, 0);
        setTile(8, 7, "Airplane", airplaneOn ? "ON" : "OFF", airplaneOn, 1);
        setTile(9, 10, "NFC", nfcLabel, nfcOn, 2); // Flipper Orange accent when NFC is ON!
        setTile(10, 11, "Settings", "Open", true, 0);
        setTile(11, 8, "Notices", alertCount > 0 ? (alertCount + " new") : "Empty", alertCount > 0, 1);

        renderTileFocus();
    }

    private void setTile(int idx, int iconKind, String title, String state, boolean active, int accentKind) {
        tileTitles[idx].setText(title);
        tileStates[idx].setText(state);
        int accent = accentKind == 2 ? 0xFFFF8200 : (accentKind == 1 ? 0xFFFACC15 : 0xFF38BDF8);
        tileStates[idx].setTextColor(active ? accent : 0xFF64748B);
        tileIcons[idx].setImageDrawable(drawTileIcon(iconKind, active, accent));
    }

    private void renderTileFocus() {
        WifiManager wm = (WifiManager) getApplicationContext().getSystemService(Context.WIFI_SERVICE);
        boolean wifiOn = (wm != null && wm.isWifiEnabled());
        boolean dataOn = isMobileDataEnabled();
        boolean torchOn = isTorchOn();
        boolean btOn = false;
        try {
            BluetoothAdapter ba = BluetoothAdapter.getDefaultAdapter();
            btOn = (ba != null && ba.isEnabled());
        } catch (Exception ignored) {}
        boolean locOn = isLocationEnabled();
        boolean hotspotOn = isHotspotEnabled(wm);
        boolean airplaneOn = isAirplaneEnabled();
        boolean nfcOn = "1".equals(readNfcState()[0]);
        int alertCount = currentAlerts.size();

        boolean[] actives = {
            wifiOn, dataOn, torchOn,
            btOn, locOn, !"Mute".equals(getVolumeLabel()),
            getBrightStepIndex() >= 2, hotspotOn, airplaneOn,
            nfcOn, false, alertCount > 0
        };

        for (int i = 0; i < TILE_COUNT; i++) {
            boolean focused = (i == gridIdx);
            boolean active = actives[i];
            int strokeCol = (i == 9 && active) ? 0xFFFF8200 : ((i == 2 && active) ? 0xFFFACC15 : 0xFF38BDF8);
            GradientDrawable gd = new GradientDrawable();
            gd.setCornerRadius(8f);
            if (focused) {
                int fillCol = (i == 9 && active) ? 0xFF331D08 : ((i == 2 && active) ? 0xFF42320B : (active ? 0xFF133654 : 0xFF1E293B));
                gd.setColor(fillCol);
                gd.setStroke(2, strokeCol);
            } else {
                int fillCol = (i == 9 && active) ? 0xFF261606 : ((i == 2 && active) ? 0xFF281F0A : (active ? 0xFF0E263D : 0xFF0C1524));
                gd.setColor(fillCol);
                gd.setStroke(1, active ? ((i == 9) ? 0xFF9A4D00 : 0xFF1D4E78) : 0xFF17253B);
            }
            tileCards[i].setBackground(gd);
        }
        updateSoftkeys();
    }

    private Drawable drawTileIcon(int kind, boolean active, int accentColor) {
        Bitmap bmp = Bitmap.createBitmap(44, 44, Bitmap.Config.ARGB_8888);
        Canvas c = new Canvas(bmp);
        Paint p = new Paint(Paint.ANTI_ALIAS_FLAG);
        int col = active ? accentColor : 0xFF64748B;
        p.setColor(col);
        p.setStrokeCap(Paint.Cap.ROUND);
        p.setStrokeJoin(Paint.Join.ROUND);

        if (kind == 0) { // Wi-Fi
            p.setStyle(Paint.Style.STROKE);
            p.setStrokeWidth(3f);
            c.drawArc(new RectF(7, 10, 37, 40), -135, 90, false, p);
            c.drawArc(new RectF(13, 17, 31, 35), -135, 90, false, p);
            p.setStyle(Paint.Style.FILL);
            c.drawCircle(22, 32, 3f, p);
        } else if (kind == 1) { // Data arrows
            p.setStyle(Paint.Style.STROKE);
            p.setStrokeWidth(3.2f);
            c.drawLine(15, 33, 15, 11, p);
            c.drawLine(10, 17, 15, 11, p);
            c.drawLine(20, 17, 15, 11, p);
            c.drawLine(29, 11, 29, 33, p);
            c.drawLine(24, 27, 29, 33, p);
            c.drawLine(34, 27, 29, 33, p);
        } else if (kind == 2) { // Torch flashlight
            p.setStyle(Paint.Style.STROKE);
            p.setStrokeWidth(2.8f);
            c.drawLine(14, 7, 12, 3, p);
            c.drawLine(22, 6, 22, 2, p);
            c.drawLine(30, 7, 32, 3, p);
            p.setStyle(Paint.Style.FILL);
            Path head = new Path();
            head.moveTo(13, 11); head.lineTo(31, 11); head.lineTo(27, 19); head.lineTo(17, 19); head.close();
            c.drawPath(head, p);
            c.drawRoundRect(new RectF(18, 19, 26, 39), 3f, 3f, p);
        } else if (kind == 3) { // Bluetooth
            p.setStyle(Paint.Style.STROKE);
            p.setStrokeWidth(2.8f);
            c.drawLine(22, 7, 22, 37, p);
            c.drawLine(22, 7, 31, 15, p);
            c.drawLine(31, 15, 14, 29, p);
            c.drawLine(14, 15, 31, 29, p);
            c.drawLine(31, 29, 22, 37, p);
        } else if (kind == 4) { // Brightness sun
            p.setStyle(Paint.Style.FILL);
            c.drawCircle(22, 22, 6.5f, p);
            p.setStyle(Paint.Style.STROKE);
            p.setStrokeWidth(2.6f);
            for (int a = 0; a < 8; a++) {
                double rad = a * Math.PI / 4.0;
                c.drawLine(22f + (float)(Math.cos(rad)*10.5), 22f + (float)(Math.sin(rad)*10.5),
                           22f + (float)(Math.cos(rad)*15.0), 22f + (float)(Math.sin(rad)*15.0), p);
            }
        } else if (kind == 5) { // Volume speaker
            p.setStyle(Paint.Style.FILL);
            Path spk = new Path();
            spk.moveTo(9, 18); spk.lineTo(15, 18); spk.lineTo(23, 11); spk.lineTo(23, 33); spk.lineTo(15, 26); spk.lineTo(9, 26); spk.close();
            c.drawPath(spk, p);
            p.setStyle(Paint.Style.STROKE);
            p.setStrokeWidth(2.6f);
            if (active) {
                c.drawArc(new RectF(21, 15, 31, 29), -55, 110, false, p);
                c.drawArc(new RectF(22, 10, 36, 34), -55, 110, false, p);
            } else {
                c.drawLine(28, 17, 36, 27, p);
                c.drawLine(36, 17, 28, 27, p);
            }
        } else if (kind == 6) { // Hotspot
            p.setStyle(Paint.Style.FILL);
            c.drawCircle(22, 24, 3.2f, p);
            c.drawLine(22, 26, 22, 37, p);
            p.setStyle(Paint.Style.STROKE);
            p.setStrokeWidth(2.6f);
            c.drawArc(new RectF(14, 16, 30, 32), -145, 110, false, p);
            c.drawArc(new RectF(8, 10, 36, 38), -145, 110, false, p);
        } else if (kind == 7) { // Airplane
            p.setStyle(Paint.Style.FILL);
            Path plane = new Path();
            plane.moveTo(22, 6); plane.lineTo(25, 17); plane.lineTo(37, 23); plane.lineTo(37, 26);
            plane.lineTo(25, 23); plane.lineTo(25, 32); plane.lineTo(30, 36); plane.lineTo(30, 38);
            plane.lineTo(22, 36); plane.lineTo(14, 38); plane.lineTo(14, 36); plane.lineTo(19, 32);
            plane.lineTo(19, 23); plane.lineTo(7, 26); plane.lineTo(7, 23); plane.lineTo(19, 17);
            plane.close();
            c.drawPath(plane, p);
        } else if (kind == 8) { // Notices bell
            p.setStyle(Paint.Style.FILL);
            Path bell = new Path();
            bell.moveTo(22, 8); bell.quadTo(31, 9, 31, 20); bell.lineTo(34, 29);
            bell.lineTo(10, 29); bell.lineTo(13, 20); bell.quadTo(13, 9, 22, 8);
            bell.close();
            c.drawPath(bell, p);
            c.drawCircle(22, 33, 3.3f, p);
        } else if (kind == 9) { // Location Pin
            p.setStyle(Paint.Style.FILL);
            Path pin = new Path();
            c.drawCircle(22, 18, 9.5f, p);
            pin.moveTo(13.5f, 22f); pin.lineTo(22f, 38f); pin.lineTo(30.5f, 22f); pin.close();
            c.drawPath(pin, p);
            p.setColor(0xFF0C1524);
            c.drawCircle(22, 18, 4f, p);
        } else if (kind == 10) { // NFC Waves + Tag
            p.setStyle(Paint.Style.FILL);
            c.drawRoundRect(new RectF(8, 12, 17, 32), 2.5f, 2.5f, p);
            p.setStyle(Paint.Style.STROKE);
            p.setStrokeWidth(2.8f);
            c.drawArc(new RectF(12, 14, 28, 30), -48, 96, false, p);
            c.drawArc(new RectF(14, 9, 36, 35), -48, 96, false, p);
        } else { // Settings Gear
            p.setStyle(Paint.Style.STROKE);
            p.setStrokeWidth(3.2f);
            c.drawCircle(22, 22, 7.5f, p);
            for (int a = 0; a < 8; a++) {
                double rad = a * Math.PI / 4.0;
                c.drawLine(22f + (float)(Math.cos(rad)*9.5), 22f + (float)(Math.sin(rad)*9.5),
                           22f + (float)(Math.cos(rad)*14.0), 22f + (float)(Math.sin(rad)*14.0), p);
            }
        }
        return new BitmapDrawable(getResources(), bmp);
    }

    private void activateTile(int idx) {
        if (idx == 0) {
            WifiManager wm = (WifiManager) getApplicationContext().getSystemService(Context.WIFI_SERVICE);
            if (wm != null) { try { wm.setWifiEnabled(!wm.isWifiEnabled()); } catch (Exception ignored) {} }
            scheduleTileRefresh();
        } else if (idx == 1) {
            toggleMobileData();
            scheduleTileRefresh();
        } else if (idx == 2) {
            setTorchOn(this, !isTorchOn());
            refreshQuickTiles();
        } else if (idx == 3) {
            try {
                BluetoothAdapter ba = BluetoothAdapter.getDefaultAdapter();
                if (ba != null) { if (ba.isEnabled()) ba.disable(); else ba.enable(); }
            } catch (Exception ignored) {}
            scheduleTileRefresh();
        } else if (idx == 4) {
            toggleLocation();
            refreshQuickTiles();
        } else if (idx == 5) {
            showVolumeBar();
        } else if (idx == 6) {
            cycleBrightness();
            refreshQuickTiles();
        } else if (idx == 7) {
            toggleHotspot();
            scheduleTileRefresh();
        } else if (idx == 8) {
            toggleAirplane();
            scheduleTileRefresh();
        } else if (idx == 9) {
            toggleNfcBackgroundService();
            handler.postDelayed(new Runnable() {
                @Override public void run() { if (!isFinishing()) refreshQuickTiles(); }
            }, 350L);
        } else if (idx == 10) {
            openActionSettings(Settings.ACTION_SETTINGS);
        } else if (idx == 11) {
            switchTab(1);
        }
    }

    private void openTileSettings(int idx) {
        if (idx == 0) openActionSettings(Settings.ACTION_WIFI_SETTINGS);
        else if (idx == 1) openMobileDataSettings();
        else if (idx == 2) openActionSettings(Settings.ACTION_DISPLAY_SETTINGS);
        else if (idx == 3) openActionSettings(Settings.ACTION_BLUETOOTH_SETTINGS);
        else if (idx == 4) openActionSettings(Settings.ACTION_LOCATION_SOURCE_SETTINGS);
        else if (idx == 5) openActionSettings(Settings.ACTION_SOUND_SETTINGS);
        else if (idx == 6) openActionSettings(Settings.ACTION_DISPLAY_SETTINGS);
        else if (idx == 7) openHotspotSettings();
        else if (idx == 8) openActionSettings(Settings.ACTION_AIRPLANE_MODE_SETTINGS);
        else if (idx == 9) {
            try {
                Intent i = new Intent();
                i.setComponent(new ComponentName("com.f50y.nfc", "com.f50y.nfc.NfcActivity"));
                i.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
                startActivity(i);
                finishPanel();
            } catch (Exception e) { Toast.makeText(this, "NFC app unavailable", Toast.LENGTH_SHORT).show(); }
        } else if (idx == 10) openActionSettings(Settings.ACTION_SETTINGS);
        else if (idx == 11) openActionSettings("android.settings.ACTION_NOTIFICATION_LISTENER_SETTINGS");
    }

    private void openActionSettings(String action) {
        try {
            Intent i = new Intent(action);
            i.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
            startActivity(i);
            finishPanel();
        } catch (Exception e) {
            try {
                Intent fb = new Intent(Settings.ACTION_SETTINGS);
                fb.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
                startActivity(fb);
                finishPanel();
            } catch (Exception ignored) {}
        }
    }

    private void openMobileDataSettings() {
        try {
            Intent i = new Intent();
            i.setComponent(new ComponentName("com.android.phone", "com.android.phone.MobileNetworkSettings"));
            i.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
            startActivity(i);
            finishPanel();
        } catch (Exception e) {
            openActionSettings(Settings.ACTION_DATA_ROAMING_SETTINGS);
        }
    }

    private void openHotspotSettings() {
        try {
            Intent i = new Intent();
            i.setComponent(new ComponentName("com.android.settings", "com.android.settings.TetherSettings"));
            i.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
            startActivity(i);
            finishPanel();
        } catch (Exception e) {
            openActionSettings(Settings.ACTION_WIRELESS_SETTINGS);
        }
    }

    private void toggleNfcBackgroundService() {
        try {
            Intent i = new Intent("com.f50y.nfc.TOGGLE");
            i.setComponent(new ComponentName("com.f50y.nfc", "com.f50y.nfc.NfcBtService"));
            startService(i);
        } catch (Exception e) {
            Toast.makeText(this, "Start NFC service failed", Toast.LENGTH_SHORT).show();
        }
    }

    private void scheduleTileRefresh() {
        refreshQuickTiles();
        handler.postDelayed(new Runnable() {
            @Override public void run() { if (!isFinishing()) refreshQuickTiles(); }
        }, 350L);
        handler.postDelayed(new Runnable() {
            @Override public void run() { if (!isFinishing()) refreshQuickTiles(); }
        }, 1000L);
    }

    private boolean isLocationEnabled() {
        try {
            return Settings.Secure.getInt(getContentResolver(), Settings.Secure.LOCATION_MODE, 0) != 0;
        } catch (Exception ignored) { return false; }
    }

    private void toggleLocation() {
        boolean next = !isLocationEnabled();
        int mode = next ? Settings.Secure.LOCATION_MODE_HIGH_ACCURACY : Settings.Secure.LOCATION_MODE_OFF;
        boolean ok = false;
        try {
            ok = Settings.Secure.putInt(getContentResolver(), Settings.Secure.LOCATION_MODE, mode);
        } catch (Exception ignored) {}
        if (!ok) {
            execRoot("settings put secure location_mode " + mode);
        }
    }

    private boolean isMobileDataEnabled() {
        try {
            TelephonyManager tm = (TelephonyManager) getSystemService(Context.TELEPHONY_SERVICE);
            if (tm != null) {
                Method m = tm.getClass().getMethod("getDataEnabled");
                Object res = m.invoke(tm);
                if (res instanceof Boolean) return ((Boolean) res).booleanValue();
            }
        } catch (Exception ignored) {}
        try {
            return Settings.Global.getInt(getContentResolver(), "mobile_data", 1) == 1;
        } catch (Exception ignored) { return true; }
    }

    private void toggleMobileData() {
        boolean next = !isMobileDataEnabled();
        boolean ok = false;
        try {
            TelephonyManager tm = (TelephonyManager) getSystemService(Context.TELEPHONY_SERVICE);
            if (tm != null) {
                Method m = tm.getClass().getMethod("setDataEnabled", boolean.class);
                m.invoke(tm, next);
                ok = true;
            }
        } catch (Exception ignored) {}
        if (!ok) execRoot("svc data " + (next ? "enable" : "disable"));
    }

    private int getBrightStepIndex() {
        int cur = 120;
        try { cur = Settings.System.getInt(getContentResolver(), Settings.System.SCREEN_BRIGHTNESS, 120); } catch (Exception ignored) {}
        int best = 0; int bestDiff = 9999;
        for (int i = 0; i < BRIGHT_LEVELS.length; i++) {
            int d = Math.abs(cur - BRIGHT_LEVELS[i]);
            if (d < bestDiff) { bestDiff = d; best = i; }
        }
        return best;
    }

    private void cycleBrightness() {
        int nextIdx = (getBrightStepIndex() + 1) % BRIGHT_LEVELS.length;
        int nextVal = BRIGHT_LEVELS[nextIdx];
        boolean wrote = false;
        try {
            ContentResolver cr = getContentResolver();
            Settings.System.putInt(cr, Settings.System.SCREEN_BRIGHTNESS_MODE, Settings.System.SCREEN_BRIGHTNESS_MODE_MANUAL);
            wrote = Settings.System.putInt(cr, Settings.System.SCREEN_BRIGHTNESS, nextVal);
        } catch (Exception ignored) {}
        if (!wrote) execRoot("settings put system screen_brightness_mode 0 && settings put system screen_brightness " + nextVal);
        FileOutputStream fos = null;
        try {
            fos = new FileOutputStream(BACKLIGHT_SYSFS);
            fos.write(String.valueOf(nextVal).getBytes());
            fos.flush();
        } catch (Exception ignored) {
            execRoot("echo " + nextVal + " > " + BACKLIGHT_SYSFS);
        } finally {
            if (fos != null) { try { fos.close(); } catch (Exception ignored) {} }
        }
        try {
            WindowManager.LayoutParams lp = getWindow().getAttributes();
            lp.screenBrightness = nextVal / 255f;
            getWindow().setAttributes(lp);
        } catch (Exception ignored) {}
    }

    private String getVolumeLabel() {
        AudioManager am = (AudioManager) getSystemService(Context.AUDIO_SERVICE);
        if (am == null) return "Mid";
        int rm = am.getRingerMode();
        if (rm == AudioManager.RINGER_MODE_SILENT) return "Mute";
        if (rm == AudioManager.RINGER_MODE_VIBRATE) return "Vibe";
        int maxM = Math.max(1, am.getStreamMaxVolume(AudioManager.STREAM_MUSIC));
        int curM = am.getStreamVolume(AudioManager.STREAM_MUSIC);
        return ((curM * 100) / maxM) + "%";
    }

    private boolean isHotspotEnabled(WifiManager wm) {
        if (wm == null) return false;
        try {
            Method m = wm.getClass().getMethod("isWifiApEnabled");
            Object res = m.invoke(wm);
            if (res instanceof Boolean) return ((Boolean) res).booleanValue();
        } catch (Exception ignored) {}
        return false;
    }

    private void toggleHotspot() {
        WifiManager wm = (WifiManager) getApplicationContext().getSystemService(Context.WIFI_SERVICE);
        if (wm == null) return;
        boolean next = !isHotspotEnabled(wm);
        try {
            if (next && wm.isWifiEnabled()) wm.setWifiEnabled(false);
            Method m = wm.getClass().getMethod("setWifiApEnabled", WifiConfiguration.class, boolean.class);
            m.invoke(wm, null, next);
        } catch (Exception ignored) {}
    }

    private boolean isAirplaneEnabled() {
        try { return Settings.Global.getInt(getContentResolver(), Settings.Global.AIRPLANE_MODE_ON, 0) == 1; }
        catch (Exception ignored) { return false; }
    }

    private void toggleAirplane() {
        boolean next = !isAirplaneEnabled();
        boolean ok = false;
        try {
            Settings.Global.putInt(getContentResolver(), Settings.Global.AIRPLANE_MODE_ON, next ? 1 : 0);
            Intent i = new Intent(Intent.ACTION_AIRPLANE_MODE_CHANGED);
            i.putExtra("state", next);
            sendBroadcast(i);
            ok = true;
        } catch (Exception ignored) {}
        if (!ok) {
            execRoot("settings put global airplane_mode_on " + (next ? 1 : 0) +
                     " && am broadcast -a android.intent.action.AIRPLANE_MODE --ez state " + next);
        }
    }

    private void rebuildAlertsList() {
        alertsListWrap.removeAllViews();
        alertCards.clear();

        if (!F50YNotifService.isListenerBound()) {
            TextView tv = new TextView(this);
            tv.setText("Enabling notification listener...\nPress OK to open Notification Access.");
            tv.setTextColor(0xFFFACC15);
            tv.setTextSize(10f);
            tv.setGravity(Gravity.CENTER);
            tv.setPadding(8, 20, 8, 12);
            alertsListWrap.addView(tv);
            return;
        }

        if (currentAlerts.isEmpty()) {
            TextView tv = new TextView(this);
            tv.setText("No notifications");
            tv.setTextColor(0xFF94A3B8);
            tv.setTextSize(11.5f);
            tv.setTypeface(Typeface.DEFAULT_BOLD);
            tv.setGravity(Gravity.CENTER);
            tv.setPadding(8, 36, 8, 10);
            alertsListWrap.addView(tv);
            alertIdx = 0;
            return;
        }

        if (alertIdx >= currentAlerts.size()) alertIdx = currentAlerts.size() - 1;
        if (alertIdx < 0) alertIdx = 0;

        SimpleDateFormat fmt = new SimpleDateFormat("HH:mm", Locale.US);
        for (int i = 0; i < currentAlerts.size(); i++) {
            final int idx = i;
            F50YNotifService.AlertItem item = currentAlerts.get(i);
            LinearLayout card = new LinearLayout(this);
            card.setOrientation(LinearLayout.VERTICAL);
            card.setPadding(7, 5, 7, 5);
            card.setClickable(true);
            card.setOnClickListener(new View.OnClickListener() {
                @Override public void onClick(View v) {
                    alertIdx = idx;
                    renderAlertFocus();
                    openFocusedAlert();
                }
            });

            LinearLayout meta = new LinearLayout(this);
            meta.setOrientation(LinearLayout.HORIZONTAL);
            TextView tvApp = new TextView(this);
            tvApp.setText(item.appName);
            tvApp.setTextColor(0xFF38BDF8);
            tvApp.setTextSize(9f);
            tvApp.setTypeface(Typeface.DEFAULT_BOLD);
            tvApp.setMaxLines(1);
            meta.addView(tvApp, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));

            TextView tvTime = new TextView(this);
            tvTime.setText(item.when > 0 ? fmt.format(new Date(item.when)) : "");
            tvTime.setTextColor(0xFF64748B);
            tvTime.setTextSize(8.5f);
            meta.addView(tvTime);
            card.addView(meta);

            TextView tvTitle = new TextView(this);
            tvTitle.setText(item.title);
            tvTitle.setTextColor(0xFFF8FAFC);
            tvTitle.setTextSize(10.5f);
            tvTitle.setTypeface(Typeface.DEFAULT_BOLD);
            tvTitle.setMaxLines(1);
            tvTitle.setEllipsize(TextUtils.TruncateAt.END);
            card.addView(tvTitle);

            if (item.text != null && item.text.length() > 0) {
                TextView tvBody = new TextView(this);
                tvBody.setText(item.text);
                tvBody.setTextColor(0xFFCBD5E1);
                tvBody.setTextSize(9.5f);
                tvBody.setMaxLines(2);
                tvBody.setEllipsize(TextUtils.TruncateAt.END);
                card.addView(tvBody);
            }

            LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
            lp.setMargins(2, 2, 2, 4);
            alertsListWrap.addView(card, lp);
            alertCards.add(card);
        }
        renderAlertFocus();
    }

    private void renderAlertFocus() {
        for (int i = 0; i < alertCards.size(); i++) {
            boolean focused = (i == alertIdx);
            GradientDrawable gd = new GradientDrawable();
            gd.setCornerRadius(7f);
            gd.setColor(focused ? 0xFF132D46 : 0xFF0C1626);
            gd.setStroke(focused ? 2 : 1, focused ? 0xFF38BDF8 : 0xFF1A2940);
            alertCards.get(i).setBackground(gd);
        }
        if (alertIdx >= 0 && alertIdx < alertCards.size()) {
            final View v = alertCards.get(alertIdx);
            alertsScroll.post(new Runnable() {
                @Override public void run() {
                    int top = v.getTop();
                    int bottom = v.getBottom();
                    int sy = alertsScroll.getScrollY();
                    int h = alertsScroll.getHeight();
                    if (top < sy) alertsScroll.smoothScrollTo(0, Math.max(0, top - 6));
                    else if (bottom > sy + h) alertsScroll.smoothScrollTo(0, bottom - h + 6);
                }
            });
        }
    }

    private void openFocusedAlert() {
        if (currentAlerts.isEmpty()) { switchTab(0); return; }
        if (alertIdx < 0 || alertIdx >= currentAlerts.size()) return;
        F50YNotifService svc = F50YNotifService.getInstance();
        if (svc != null) {
            svc.openAlert(currentAlerts.get(alertIdx).key);
            finishPanel();
        }
    }

    private void dismissFocusedAlert() {
        if (currentAlerts.isEmpty() || alertIdx < 0 || alertIdx >= currentAlerts.size()) return;
        F50YNotifService svc = F50YNotifService.getInstance();
        if (svc != null && currentAlerts.get(alertIdx).clearable) {
            svc.dismissAlert(currentAlerts.get(alertIdx).key);
        }
    }

    @Override
    public boolean onKeyDown(int keyCode, KeyEvent event) {
        if (volBarOpen) {
            final int[] streams = { AudioManager.STREAM_MUSIC, AudioManager.STREAM_RING, AudioManager.STREAM_ALARM };
            if (keyCode == KeyEvent.KEYCODE_DPAD_UP) {
                volStreamSel = (volStreamSel + 2) % 3; refreshVolumeBar(); return true;
            }
            if (keyCode == KeyEvent.KEYCODE_DPAD_DOWN) {
                volStreamSel = (volStreamSel + 1) % 3; refreshVolumeBar(); return true;
            }
            if (keyCode == KeyEvent.KEYCODE_DPAD_LEFT || keyCode == KeyEvent.KEYCODE_VOLUME_DOWN) {
                stepStreamVol(streams[volStreamSel], -1); return true;
            }
            if (keyCode == KeyEvent.KEYCODE_DPAD_RIGHT || keyCode == KeyEvent.KEYCODE_VOLUME_UP) {
                stepStreamVol(streams[volStreamSel], +1); return true;
            }
            if (keyCode == KeyEvent.KEYCODE_DPAD_CENTER || keyCode == KeyEvent.KEYCODE_ENTER || keyCode == KeyEvent.KEYCODE_BACK) {
                closeVolumeBar(); return true;
            }
            return true;
        }

        if (keyCode == KeyEvent.KEYCODE_MENU) { onCycleCommand(); return true; }
        if (keyCode == KeyEvent.KEYCODE_BACK || keyCode == KeyEvent.KEYCODE_ENDCALL || keyCode == KeyEvent.KEYCODE_HOME) {
            finishPanel(); return true;
        }
        if (keyCode == KeyEvent.KEYCODE_POUND) {
            openActionSettings(Settings.ACTION_SETTINGS);
            return true;
        }

        if (activeTab == 0) {
            int r = gridIdx / 3;
            int c = gridIdx % 3;
            if (keyCode == KeyEvent.KEYCODE_DPAD_LEFT) { gridIdx = r * 3 + ((c + 2) % 3); renderTileFocus(); return true; }
            if (keyCode == KeyEvent.KEYCODE_DPAD_RIGHT) { gridIdx = r * 3 + ((c + 1) % 3); renderTileFocus(); return true; }
            if (keyCode == KeyEvent.KEYCODE_DPAD_UP) { gridIdx = ((r + 3) % 4) * 3 + c; renderTileFocus(); return true; }
            if (keyCode == KeyEvent.KEYCODE_DPAD_DOWN) { gridIdx = ((r + 1) % 4) * 3 + c; renderTileFocus(); return true; }
            if (keyCode == KeyEvent.KEYCODE_DPAD_CENTER || keyCode == KeyEvent.KEYCODE_ENTER) {
                if (event.getRepeatCount() == 0 && !okDownTracking) {
                    okDownTracking = true;
                    okLongFired = false;
                    handler.postDelayed(okLongRunnable, 520L);
                }
                return true;
            }
            if (keyCode == KeyEvent.KEYCODE_STAR) { switchTab(1); return true; }
            if (keyCode >= KeyEvent.KEYCODE_1 && keyCode <= KeyEvent.KEYCODE_9) {
                int idx = keyCode - KeyEvent.KEYCODE_1;
                gridIdx = idx;
                renderTileFocus();
                activateTile(idx);
                return true;
            }
        } else {
            if (keyCode == KeyEvent.KEYCODE_DPAD_LEFT) { switchTab(0); return true; }
            if (keyCode == KeyEvent.KEYCODE_DPAD_UP && !currentAlerts.isEmpty()) {
                alertIdx = (alertIdx - 1 + currentAlerts.size()) % currentAlerts.size(); renderAlertFocus(); return true;
            }
            if (keyCode == KeyEvent.KEYCODE_DPAD_DOWN && !currentAlerts.isEmpty()) {
                alertIdx = (alertIdx + 1) % currentAlerts.size(); renderAlertFocus(); return true;
            }
            if (keyCode == KeyEvent.KEYCODE_DPAD_CENTER || keyCode == KeyEvent.KEYCODE_ENTER) {
                if (!F50YNotifService.isListenerBound()) {
                    openActionSettings("android.settings.ACTION_NOTIFICATION_LISTENER_SETTINGS");
                    return true;
                }
                openFocusedAlert();
                return true;
            }
            if (keyCode == KeyEvent.KEYCODE_STAR) { dismissFocusedAlert(); return true; }
            if (keyCode == KeyEvent.KEYCODE_0) {
                F50YNotifService svc = F50YNotifService.getInstance();
                if (svc != null) svc.clearAllClearable();
                return true;
            }
        }
        return super.onKeyDown(keyCode, event);
    }

    @Override
    public boolean onKeyUp(int keyCode, KeyEvent event) {
        if (activeTab == 0 && !volBarOpen && (keyCode == KeyEvent.KEYCODE_DPAD_CENTER || keyCode == KeyEvent.KEYCODE_ENTER)) {
            if (okDownTracking) {
                okDownTracking = false;
                handler.removeCallbacks(okLongRunnable);
                if (!okLongFired) {
                    activateTile(gridIdx);
                }
            }
            return true;
        }
        return super.onKeyUp(keyCode, event);
    }

    private static void execRoot(String cmd) {
        try {
            Process p = Runtime.getRuntime().exec(new String[] { "su", "-c", cmd });
            p.waitFor();
        } catch (Exception ignored) {}
    }
}
"""
