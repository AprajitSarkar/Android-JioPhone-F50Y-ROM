# -*- coding: utf-8 -*-
"""JioPhone-style Quick Settings Control Center, Hardware Flashlight, and
Notification Listener service sources for F50YLauncher.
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
        if (instance == this) {
            instance = null;
        }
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
        try {
            list = getActiveNotifications();
        } catch (Exception ignored) {}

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
                    if (text.length() == 0) {
                        text = charSeqToStr(ex.getCharSequence("android.text"));
                    }
                    if (text.length() == 0) {
                        text = charSeqToStr(ex.getCharSequence("android.subText"));
                    }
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
                if (item.key != null && item.key.equals(key)) {
                    target = item;
                    break;
                }
            }
        }
        if (target == null) return false;
        boolean launched = false;
        if (target.contentIntent != null) {
            try {
                target.contentIntent.send();
                launched = true;
            } catch (Exception ignored) {}
        }
        if (target.clearable && target.autoCancel) {
            dismissAlert(key);
        }
        return launched;
    }

    public void dismissAlert(String key) {
        if (key == null) return;
        try {
            cancelNotification(key);
        } catch (Exception ignored) {}
        mainHandler.postDelayed(new Runnable() {
            @Override
            public void run() {
                if (listenerBound) refreshNotifications();
            }
        }, 120L);
    }

    public void clearAllClearable() {
        try {
            cancelAllNotifications();
        } catch (Exception ignored) {}
        mainHandler.postDelayed(new Runnable() {
            @Override
            public void run() {
                if (listenerBound) refreshNotifications();
            }
        }, 150L);
    }

    private void notifyAlertUiChanged() {
        Intent bc = new Intent(ACTION_ALERTS_CHANGED);
        bc.putExtra("count", getAlertCount());
        try {
            sendBroadcast(bc);
        } catch (Exception ignored) {}
        mainHandler.post(new Runnable() {
            @Override
            public void run() {
                PanelActivity.notifyAlertsUpdated();
            }
        });
    }

    private static String charSeqToStr(CharSequence cs) {
        if (cs == null) return "";
        return cs.toString().replace('\n', ' ').trim();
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
                            String line;
                            while ((line = br.readLine()) != null) {
                                handleIpcCommand(line.trim());
                            }
                        } catch (Exception ignored) {
                        } finally {
                            if (client != null) {
                                try { client.close(); } catch (Exception ignored) {}
                            }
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

    private void handleIpcCommand(final String cmd) {
        if ("PANEL_CYCLE".equals(cmd)) {
            mainHandler.post(new Runnable() {
                @Override
                public void run() {
                    if (PanelActivity.isForeground()) {
                        PanelActivity.cycleActiveOrClose();
                    } else {
                        Intent i = new Intent(F50YNotifService.this, PanelActivity.class);
                        i.addFlags(
                            Intent.FLAG_ACTIVITY_NEW_TASK |
                            Intent.FLAG_ACTIVITY_SINGLE_TOP |
                            Intent.FLAG_ACTIVITY_NO_ANIMATION
                        );
                        i.putExtra("tab", 0);
                        startActivity(i);
                    }
                }
            });
        } else if ("TORCH_SYNC".equals(cmd)) {
            mainHandler.post(new Runnable() {
                @Override
                public void run() {
                    try {
                        sendBroadcast(new Intent(ACTION_TORCH_SYNC));
                    } catch (Exception ignored) {}
                    PanelActivity.syncTorchFromService();
                }
            });
        }
    }
}
"""

PANEL_JAVA = r"""package com.f50y.launcher;

import android.app.Activity;
import android.bluetooth.BluetoothAdapter;
import android.content.ContentResolver;
import android.content.Context;
import android.content.Intent;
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
import android.widget.ImageView;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;
import java.io.BufferedReader;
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
    private static final int[] BRIGHT_LEVELS = { 20, 85, 170, 255 };
    private static final String[] BRIGHT_LABELS = { "10%", "35%", "65%", "100%" };

    private static volatile PanelActivity activeInstance;
    private static volatile boolean foreground = false;

    private final Handler handler = new Handler(Looper.getMainLooper());
    private int activeTab = 0; // 0 = Quick Settings, 1 = Notices
    private int gridIdx = 0;
    private int alertIdx = 0;

    private TextView tabQuickBtn;
    private TextView tabAlertBtn;
    private LinearLayout quickGridWrap;
    private ScrollView alertsScroll;
    private LinearLayout alertsListWrap;
    private TextView skLeft;
    private TextView skCenter;
    private TextView skRight;

    private final LinearLayout[] tileCards = new LinearLayout[9];
    private final ImageView[] tileIcons = new ImageView[9];
    private final TextView[] tileTitles = new TextView[9];
    private final TextView[] tileStates = new TextView[9];

    private List<F50YNotifService.AlertItem> currentAlerts = new ArrayList<F50YNotifService.AlertItem>();
    private final List<LinearLayout> alertCards = new ArrayList<LinearLayout>();

    public static boolean isForeground() {
        return foreground && activeInstance != null;
    }

    public static void cycleActiveOrClose() {
        PanelActivity act = activeInstance;
        if (act != null && !act.isFinishing()) {
            act.onCycleCommand();
        }
    }

    public static void notifyAlertsUpdated() {
        PanelActivity act = activeInstance;
        if (act != null && !act.isFinishing()) {
            act.refreshAll();
        }
    }

    public static void syncTorchFromService() {
        PanelActivity act = activeInstance;
        if (act != null && !act.isFinishing()) {
            act.refreshQuickTiles();
        }
    }

    public static boolean isTorchOn() {
        BufferedReader br = null;
        try {
            br = new BufferedReader(new FileReader(FLASHLIGHT_SYSFS));
            String s = br.readLine();
            if (s != null) {
                return Integer.parseInt(s.trim()) > 0;
            }
        } catch (Exception ignored) {
        } finally {
            if (br != null) {
                try { br.close(); } catch (Exception ignored) {}
            }
        }
        return false;
    }

    public static boolean setTorchOn(Context ctx, boolean enable) {
        String v = enable ? "255" : "0";
        boolean ok = false;
        FileOutputStream fos = null;
        try {
            fos = new FileOutputStream(FLASHLIGHT_SYSFS);
            fos.write(v.getBytes());
            fos.flush();
            ok = true;
        } catch (Exception ignored) {
        } finally {
            if (fos != null) {
                try { fos.close(); } catch (Exception ignored) {}
            }
        }
        if (!ok) {
            execRoot("echo " + v + " > " + FLASHLIGHT_SYSFS);
            ok = (isTorchOn() == enable);
        }
        try {
            ctx.sendBroadcast(new Intent(F50YNotifService.ACTION_TORCH_SYNC));
        } catch (Exception ignored) {}
        return ok;
    }

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        activeInstance = this;
        try {
            startService(new Intent(this, F50YNotifService.class));
        } catch (Exception ignored) {}

        int reqTab = getIntent().getIntExtra("tab", 0);
        if (reqTab == 1) activeTab = 1;

        buildUi();
        refreshAll();
    }

    @Override
    protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        setIntent(intent);
        if (intent != null && intent.hasExtra("tab")) {
            activeTab = intent.getIntExtra("tab", 0);
        }
        refreshAll();
    }

    @Override
    protected void onResume() {
        super.onResume();
        activeInstance = this;
        foreground = true;
        F50YNotifService svc = F50YNotifService.getInstance();
        if (svc != null && F50YNotifService.isListenerBound()) {
            svc.refreshNotifications();
        }
        refreshAll();
    }

    @Override
    protected void onPause() {
        foreground = false;
        super.onPause();
    }

    @Override
    protected void onDestroy() {
        foreground = false;
        if (activeInstance == this) {
            activeInstance = null;
        }
        super.onDestroy();
    }

    public void onCycleCommand() {
        if (activeTab == 0) {
            switchTab(1);
        } else {
            finishPanel();
        }
    }

    private void finishPanel() {
        foreground = false;
        finish();
        overridePendingTransition(0, 0);
    }

    private void switchTab(int tab) {
        activeTab = (tab == 1) ? 1 : 0;
        refreshAll();
    }

    private void buildUi() {
        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setBackgroundColor(0xE8070F1C);
        root.setPadding(6, 4, 6, 4);

        // JioPhone top tab bar
        LinearLayout tabBar = new LinearLayout(this);
        tabBar.setOrientation(LinearLayout.HORIZONTAL);
        tabBar.setGravity(Gravity.CENTER_VERTICAL);
        GradientDrawable tabBg = new GradientDrawable();
        tabBg.setColor(0xFF0E1B2E);
        tabBg.setCornerRadius(8f);
        tabBg.setStroke(1, 0xFF233854);
        tabBar.setBackground(tabBg);
        tabBar.setPadding(3, 3, 3, 3);

        tabQuickBtn = new TextView(this);
        tabQuickBtn.setText("Quick");
        tabQuickBtn.setTextSize(10.5f);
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
        tabAlertBtn.setTextSize(10.5f);
        tabAlertBtn.setTypeface(Typeface.DEFAULT_BOLD);
        tabAlertBtn.setGravity(Gravity.CENTER);
        tabAlertBtn.setPadding(4, 3, 4, 3);
        tabAlertBtn.setClickable(true);
        tabAlertBtn.setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View v) { switchTab(1); }
        });
        tabBar.addView(tabAlertBtn, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));

        LinearLayout.LayoutParams tbLp = new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        tbLp.setMargins(0, 0, 0, 5);
        root.addView(tabBar, tbLp);

        // Quick Settings 3x3 grid container
        quickGridWrap = new LinearLayout(this);
        quickGridWrap.setOrientation(LinearLayout.VERTICAL);
        quickGridWrap.setGravity(Gravity.CENTER);
        for (int r = 0; r < 3; r++) {
            LinearLayout row = new LinearLayout(this);
            row.setOrientation(LinearLayout.HORIZONTAL);
            for (int c = 0; c < 3; c++) {
                final int idx = r * 3 + c;
                LinearLayout card = new LinearLayout(this);
                card.setOrientation(LinearLayout.VERTICAL);
                card.setGravity(Gravity.CENTER);
                card.setPadding(3, 5, 3, 4);
                card.setClickable(true);
                card.setOnClickListener(new View.OnClickListener() {
                    @Override
                    public void onClick(View v) {
                        gridIdx = idx;
                        renderTileFocus();
                        activateTile(idx);
                    }
                });

                ImageView iv = new ImageView(this);
                LinearLayout.LayoutParams ivLp = new LinearLayout.LayoutParams(26, 26);
                ivLp.setMargins(0, 0, 0, 2);
                card.addView(iv, ivLp);

                TextView tvTitle = new TextView(this);
                tvTitle.setTextSize(9.5f);
                tvTitle.setTypeface(Typeface.DEFAULT_BOLD);
                tvTitle.setTextColor(0xFFF1F5F9);
                tvTitle.setGravity(Gravity.CENTER);
                tvTitle.setMaxLines(1);
                card.addView(tvTitle);

                TextView tvState = new TextView(this);
                tvState.setTextSize(8.5f);
                tvState.setGravity(Gravity.CENTER);
                tvState.setMaxLines(1);
                tvState.setEllipsize(TextUtils.TruncateAt.END);
                card.addView(tvState);

                LinearLayout.LayoutParams clp = new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.MATCH_PARENT, 1f);
                clp.setMargins(3, 3, 3, 3);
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
        skBar.setPadding(6, 4, 6, 3);

        skLeft = new TextView(this);
        skLeft.setTextColor(0xFF94A3B8);
        skLeft.setTextSize(9.5f);
        skLeft.setTypeface(Typeface.DEFAULT_BOLD);
        skLeft.setGravity(Gravity.START);
        skLeft.setClickable(true);
        skLeft.setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View v) { onCycleCommand(); }
        });
        skBar.addView(skLeft, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));

        skCenter = new TextView(this);
        skCenter.setTextColor(0xFF38BDF8);
        skCenter.setTextSize(10f);
        skCenter.setTypeface(Typeface.DEFAULT_BOLD);
        skCenter.setGravity(Gravity.CENTER);
        skCenter.setClickable(true);
        skCenter.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                if (activeTab == 0) activateTile(gridIdx);
                else openFocusedAlert();
            }
        });
        skBar.addView(skCenter, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));

        skRight = new TextView(this);
        skRight.setText("Close");
        skRight.setTextColor(0xFF94A3B8);
        skRight.setTextSize(9.5f);
        skRight.setTypeface(Typeface.DEFAULT_BOLD);
        skRight.setGravity(Gravity.END);
        skRight.setClickable(true);
        skRight.setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View v) { finishPanel(); }
        });
        skBar.addView(skRight, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));

        root.addView(skBar, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));
        setContentView(root);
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
            skCenter.setText(gridIdx == 8 ? "OPEN" : "TOGGLE");
            skRight.setText("Close");
        } else {
            skLeft.setText("Close");
            skLeft.setTextColor(0xFFCBD5E1);
            if (currentAlerts.isEmpty()) {
                skCenter.setText("QUICK");
            } else {
                skCenter.setText("OPEN (*Del 0:All)");
            }
            skRight.setText("Back");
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
                        if (ss.length() > 0 && !"<unknown ssid>".equalsIgnoreCase(ss)) {
                            wifiLabel = ss;
                        }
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

        int brightIdx = getBrightStepIndex();
        String brightLabel = BRIGHT_LABELS[brightIdx];

        String volLabel = getVolumeLabel();
        boolean volMuted = "Mute".equals(volLabel);

        boolean hotspotOn = isHotspotEnabled(wm);
        boolean airplaneOn = isAirplaneEnabled();
        int alertCount = currentAlerts.size();

        setTile(0, 0, "Wi-Fi", wifiLabel, wifiOn, false);
        setTile(1, 1, "Data", dataOn ? "ON" : "OFF", dataOn, false);
        setTile(2, 2, "Torch", torchOn ? "ON" : "OFF", torchOn, true);
        setTile(3, 3, "Bluetooth", btOn ? "ON" : "OFF", btOn, false);
        setTile(4, 4, "Bright", brightLabel, brightIdx >= 2, false);
        setTile(5, 5, "Volume", volLabel, !volMuted, false);
        setTile(6, 6, "Hotspot", hotspotOn ? "ON" : "OFF", hotspotOn, false);
        setTile(7, 7, "Airplane", airplaneOn ? "ON" : "OFF", airplaneOn, true);
        setTile(8, 8, "Notices", alertCount > 0 ? (alertCount + " new") : "Empty", alertCount > 0, alertCount > 0);

        renderTileFocus();
    }

    private void setTile(int idx, int iconKind, String title, String state, boolean active, boolean warmAccent) {
        tileTitles[idx].setText(title);
        tileStates[idx].setText(state);
        int accent = warmAccent ? 0xFFFACC15 : 0xFF38BDF8;
        tileStates[idx].setTextColor(active ? accent : 0xFF64748B);
        tileIcons[idx].setImageDrawable(drawTileIcon(iconKind, active, warmAccent));
    }

    private void renderTileFocus() {
        boolean torchOn = isTorchOn();
        boolean dataOn = isMobileDataEnabled();
        WifiManager wm = (WifiManager) getApplicationContext().getSystemService(Context.WIFI_SERVICE);
        boolean wifiOn = (wm != null && wm.isWifiEnabled());
        boolean btOn = false;
        try {
            BluetoothAdapter ba = BluetoothAdapter.getDefaultAdapter();
            btOn = (ba != null && ba.isEnabled());
        } catch (Exception ignored) {}
        boolean hotspotOn = isHotspotEnabled(wm);
        boolean airplaneOn = isAirplaneEnabled();
        int alertCount = currentAlerts.size();

        boolean[] actives = {
            wifiOn,
            dataOn,
            torchOn,
            btOn,
            getBrightStepIndex() >= 2,
            !"Mute".equals(getVolumeLabel()),
            hotspotOn,
            airplaneOn,
            alertCount > 0
        };

        for (int i = 0; i < 9; i++) {
            boolean focused = (i == gridIdx);
            boolean active = actives[i];
            GradientDrawable gd = new GradientDrawable();
            gd.setCornerRadius(9f);
            if (focused) {
                gd.setColor((i == 2 && active) ? 0xFF42320B : (active ? 0xFF133654 : 0xFF1E293B));
                gd.setStroke(2, (i == 2 && active) ? 0xFFFACC15 : 0xFF38BDF8);
            } else {
                gd.setColor((i == 2 && active) ? 0xFF281F0A : (active ? 0xFF0E263D : 0xFF0C1524));
                gd.setStroke(1, active ? 0xFF1D4E78 : 0xFF17253B);
            }
            tileCards[i].setBackground(gd);
        }
        updateSoftkeys();
    }

    private Drawable drawTileIcon(int kind, boolean active, boolean warmAccent) {
        Bitmap bmp = Bitmap.createBitmap(44, 44, Bitmap.Config.ARGB_8888);
        Canvas c = new Canvas(bmp);
        Paint p = new Paint(Paint.ANTI_ALIAS_FLAG);
        int col = active ? (warmAccent ? 0xFFFACC15 : 0xFF38BDF8) : 0xFF64748B;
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
        } else if (kind == 1) { // Mobile Data arrows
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
            head.moveTo(13, 11);
            head.lineTo(31, 11);
            head.lineTo(27, 19);
            head.lineTo(17, 19);
            head.close();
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
                float x1 = 22f + (float) (Math.cos(rad) * 10.5);
                float y1 = 22f + (float) (Math.sin(rad) * 10.5);
                float x2 = 22f + (float) (Math.cos(rad) * 15.0);
                float y2 = 22f + (float) (Math.sin(rad) * 15.0);
                c.drawLine(x1, y1, x2, y2, p);
            }
        } else if (kind == 5) { // Volume speaker
            p.setStyle(Paint.Style.FILL);
            Path spk = new Path();
            spk.moveTo(9, 18);
            spk.lineTo(15, 18);
            spk.lineTo(23, 11);
            spk.lineTo(23, 33);
            spk.lineTo(15, 26);
            spk.lineTo(9, 26);
            spk.close();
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
            c.drawArc(new RectF(14, 16, 30, 32), 35, -70, false, p);
            c.drawArc(new RectF(8, 10, 36, 38), -145, 110, false, p);
        } else if (kind == 7) { // Airplane
            p.setStyle(Paint.Style.FILL);
            Path plane = new Path();
            plane.moveTo(22, 6);
            plane.lineTo(25, 17);
            plane.lineTo(37, 23);
            plane.lineTo(37, 26);
            plane.lineTo(25, 23);
            plane.lineTo(25, 32);
            plane.lineTo(30, 36);
            plane.lineTo(30, 38);
            plane.lineTo(22, 36);
            plane.lineTo(14, 38);
            plane.lineTo(14, 36);
            plane.lineTo(19, 32);
            plane.lineTo(19, 23);
            plane.lineTo(7, 26);
            plane.lineTo(7, 23);
            plane.lineTo(19, 17);
            plane.close();
            c.drawPath(plane, p);
        } else { // Notices bell
            p.setStyle(Paint.Style.FILL);
            Path bell = new Path();
            bell.moveTo(22, 8);
            bell.quadTo(31, 9, 31, 20);
            bell.lineTo(34, 29);
            bell.lineTo(10, 29);
            bell.lineTo(13, 20);
            bell.quadTo(13, 9, 22, 8);
            bell.close();
            c.drawPath(bell, p);
            c.drawCircle(22, 33, 3.3f, p);
        }
        return new BitmapDrawable(getResources(), bmp);
    }

    private void activateTile(int idx) {
        if (idx == 0) {
            WifiManager wm = (WifiManager) getApplicationContext().getSystemService(Context.WIFI_SERVICE);
            if (wm != null) {
                try { wm.setWifiEnabled(!wm.isWifiEnabled()); } catch (Exception ignored) {}
            }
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
                if (ba != null) {
                    if (ba.isEnabled()) ba.disable();
                    else ba.enable();
                }
            } catch (Exception ignored) {}
            scheduleTileRefresh();
        } else if (idx == 4) {
            cycleBrightness();
            refreshQuickTiles();
        } else if (idx == 5) {
            cycleVolume();
            refreshQuickTiles();
        } else if (idx == 6) {
            toggleHotspot();
            scheduleTileRefresh();
        } else if (idx == 7) {
            toggleAirplane();
            scheduleTileRefresh();
        } else if (idx == 8) {
            switchTab(1);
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
        } catch (Exception ignored) {
            return true;
        }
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
        if (!ok) {
            execRoot("svc data " + (next ? "enable" : "disable"));
        }
    }

    private int getBrightStepIndex() {
        int cur = 120;
        try {
            cur = Settings.System.getInt(getContentResolver(), Settings.System.SCREEN_BRIGHTNESS, 120);
        } catch (Exception ignored) {}
        int best = 0;
        int bestDiff = 9999;
        for (int i = 0; i < BRIGHT_LEVELS.length; i++) {
            int d = Math.abs(cur - BRIGHT_LEVELS[i]);
            if (d < bestDiff) {
                bestDiff = d;
                best = i;
            }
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
        if (!wrote) {
            execRoot("settings put system screen_brightness_mode 0 && settings put system screen_brightness " + nextVal);
        }
        FileOutputStream fos = null;
        try {
            fos = new FileOutputStream(BACKLIGHT_SYSFS);
            fos.write(String.valueOf(nextVal).getBytes());
            fos.flush();
        } catch (Exception ignored) {
            execRoot("echo " + nextVal + " > " + BACKLIGHT_SYSFS);
        } finally {
            if (fos != null) {
                try { fos.close(); } catch (Exception ignored) {}
            }
        }
        try {
            WindowManager.LayoutParams lp = getWindow().getAttributes();
            lp.screenBrightness = nextVal / 255f;
            getWindow().setAttributes(lp);
        } catch (Exception ignored) {}
    }

    private int getVolumeStep(AudioManager am) {
        if (am == null) return 2;
        int rm = am.getRingerMode();
        if (rm == AudioManager.RINGER_MODE_SILENT) return 0;
        if (rm == AudioManager.RINGER_MODE_VIBRATE) return 1;
        int maxR = Math.max(1, am.getStreamMaxVolume(AudioManager.STREAM_RING));
        int curR = am.getStreamVolume(AudioManager.STREAM_RING);
        int pct = (curR * 100) / maxR;
        if (pct >= 80) return 3;
        if (pct > 0) return 2;
        int maxM = Math.max(1, am.getStreamMaxVolume(AudioManager.STREAM_MUSIC));
        int curM = am.getStreamVolume(AudioManager.STREAM_MUSIC);
        return (curM * 100) / maxM >= 80 ? 3 : 2;
    }

    private String getVolumeLabel() {
        AudioManager am = (AudioManager) getSystemService(Context.AUDIO_SERVICE);
        int st = getVolumeStep(am);
        if (st == 0) return "Mute";
        if (st == 1) return "Vibe";
        if (st == 2) return "Mid";
        return "Max";
    }

    private void cycleVolume() {
        AudioManager am = (AudioManager) getSystemService(Context.AUDIO_SERVICE);
        if (am == null) return;
        int next = (getVolumeStep(am) + 1) % 4;
        int maxR = Math.max(1, am.getStreamMaxVolume(AudioManager.STREAM_RING));
        int maxN = Math.max(1, am.getStreamMaxVolume(AudioManager.STREAM_NOTIFICATION));
        int maxM = Math.max(1, am.getStreamMaxVolume(AudioManager.STREAM_MUSIC));
        try {
            if (next == 0) {
                am.setRingerMode(AudioManager.RINGER_MODE_SILENT);
                am.setStreamVolume(AudioManager.STREAM_MUSIC, 0, 0);
            } else if (next == 1) {
                am.setRingerMode(AudioManager.RINGER_MODE_VIBRATE);
                am.setStreamVolume(AudioManager.STREAM_MUSIC, 0, 0);
            } else if (next == 2) {
                am.setRingerMode(AudioManager.RINGER_MODE_NORMAL);
                am.setStreamVolume(AudioManager.STREAM_RING, Math.max(1, (maxR * 60) / 100), 0);
                am.setStreamVolume(AudioManager.STREAM_NOTIFICATION, Math.max(1, (maxN * 60) / 100), 0);
                am.setStreamVolume(AudioManager.STREAM_MUSIC, Math.max(1, (maxM * 60) / 100), 0);
            } else {
                am.setRingerMode(AudioManager.RINGER_MODE_NORMAL);
                am.setStreamVolume(AudioManager.STREAM_RING, maxR, 0);
                am.setStreamVolume(AudioManager.STREAM_NOTIFICATION, maxN, 0);
                am.setStreamVolume(AudioManager.STREAM_MUSIC, maxM, 0);
            }
        } catch (Exception ignored) {}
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
            if (next && wm.isWifiEnabled()) {
                wm.setWifiEnabled(false);
            }
            Method m = wm.getClass().getMethod("setWifiApEnabled", WifiConfiguration.class, boolean.class);
            m.invoke(wm, null, next);
        } catch (Exception ignored) {}
    }

    private boolean isAirplaneEnabled() {
        try {
            return Settings.Global.getInt(getContentResolver(), Settings.Global.AIRPLANE_MODE_ON, 0) == 1;
        } catch (Exception ignored) {
            return false;
        }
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
            execRoot(
                "settings put global airplane_mode_on " + (next ? 1 : 0) +
                " && am broadcast -a android.intent.action.AIRPLANE_MODE --ez state " + next
            );
        }
    }

    private void rebuildAlertsList() {
        alertsListWrap.removeAllViews();
        alertCards.clear();

        if (!F50YNotifService.isListenerBound()) {
            TextView tv = new TextView(this);
            tv.setText("Enabling notification listener...\nPress OK to open Notification Access or try again.");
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

            TextView hint = new TextView(this);
            hint.setText("Press Soft-Left or Left to return to Quick Settings");
            hint.setTextColor(0xFF64748B);
            hint.setTextSize(9.5f);
            hint.setGravity(Gravity.CENTER);
            hint.setPadding(8, 2, 8, 8);
            alertsListWrap.addView(hint);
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
                @Override
                public void onClick(View v) {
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
                @Override
                public void run() {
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
        if (currentAlerts.isEmpty()) {
            switchTab(0);
            return;
        }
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
        if (keyCode == KeyEvent.KEYCODE_MENU) {
            onCycleCommand();
            return true;
        }
        if (keyCode == KeyEvent.KEYCODE_BACK || keyCode == KeyEvent.KEYCODE_ENDCALL || keyCode == KeyEvent.KEYCODE_HOME) {
            finishPanel();
            return true;
        }
        if (keyCode == KeyEvent.KEYCODE_POUND) {
            try {
                Intent i = new Intent(Settings.ACTION_SETTINGS);
                i.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
                startActivity(i);
                finishPanel();
            } catch (Exception ignored) {}
            return true;
        }

        if (activeTab == 0) {
            int r = gridIdx / 3;
            int c = gridIdx % 3;
            if (keyCode == KeyEvent.KEYCODE_DPAD_LEFT) {
                c = (c + 2) % 3;
                gridIdx = r * 3 + c;
                renderTileFocus();
                return true;
            }
            if (keyCode == KeyEvent.KEYCODE_DPAD_RIGHT) {
                c = (c + 1) % 3;
                gridIdx = r * 3 + c;
                renderTileFocus();
                return true;
            }
            if (keyCode == KeyEvent.KEYCODE_DPAD_UP) {
                r = (r + 2) % 3;
                gridIdx = r * 3 + c;
                renderTileFocus();
                return true;
            }
            if (keyCode == KeyEvent.KEYCODE_DPAD_DOWN) {
                r = (r + 1) % 3;
                gridIdx = r * 3 + c;
                renderTileFocus();
                return true;
            }
            if (keyCode == KeyEvent.KEYCODE_DPAD_CENTER || keyCode == KeyEvent.KEYCODE_ENTER) {
                activateTile(gridIdx);
                return true;
            }
            if (keyCode == KeyEvent.KEYCODE_STAR) {
                switchTab(1);
                return true;
            }
            if (keyCode >= KeyEvent.KEYCODE_1 && keyCode <= KeyEvent.KEYCODE_9) {
                int idx = keyCode - KeyEvent.KEYCODE_1;
                gridIdx = idx;
                renderTileFocus();
                activateTile(idx);
                return true;
            }
        } else {
            if (keyCode == KeyEvent.KEYCODE_DPAD_LEFT) {
                switchTab(0);
                return true;
            }
            if (keyCode == KeyEvent.KEYCODE_DPAD_UP && !currentAlerts.isEmpty()) {
                alertIdx = (alertIdx - 1 + currentAlerts.size()) % currentAlerts.size();
                renderAlertFocus();
                return true;
            }
            if (keyCode == KeyEvent.KEYCODE_DPAD_DOWN && !currentAlerts.isEmpty()) {
                alertIdx = (alertIdx + 1) % currentAlerts.size();
                renderAlertFocus();
                return true;
            }
            if (keyCode == KeyEvent.KEYCODE_DPAD_CENTER || keyCode == KeyEvent.KEYCODE_ENTER) {
                if (!F50YNotifService.isListenerBound()) {
                    try {
                        startActivity(new Intent("android.settings.ACTION_NOTIFICATION_LISTENER_SETTINGS")
                            .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK));
                        finishPanel();
                    } catch (Exception ignored) {}
                    return true;
                }
                openFocusedAlert();
                return true;
            }
            if (keyCode == KeyEvent.KEYCODE_STAR) {
                dismissFocusedAlert();
                return true;
            }
            if (keyCode == KeyEvent.KEYCODE_0) {
                F50YNotifService svc = F50YNotifService.getInstance();
                if (svc != null) svc.clearAllClearable();
                return true;
            }
        }
        return super.onKeyDown(keyCode, event);
    }

    private static void execRoot(String cmd) {
        try {
            Process p = Runtime.getRuntime().exec(new String[] { "su", "-c", cmd });
            p.waitFor();
        } catch (Exception ignored) {}
    }
}
"""
