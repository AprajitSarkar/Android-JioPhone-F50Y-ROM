/*
 * f50y_keyd.c - Hardware keypad, smart Red End/Power button, and D-pad mouse-toggle daemon
 * for LYF JioPhone F50Y (MSM8909, Android 6.0.1).
 *
 * Grabs physical evdev inputs ("matrix_keypad", "qpnp_pon", "gpio-keys") and exposes:
 *   1) "f50y-keypad"  (pure EV_KEY; no touchscreen so Android keeps D-pad focus highlights)
 *   2) "f50y-pointer" (EV_REL mouse pointer toggled on/off by holding '#' 550ms)
 *
 * Key behavior:
 *   - Red / End / Power key (116):
 *       * Screen OFF -> instant Wake to Lock Screen (KEY_POWER pulse)
 *       * Short tap (<1400ms):
 *           - On Lock Screen (mShowingLockscreen=true) -> Lock / Sleep (KEY_POWER pulse)
 *           - Keyboard / IME open (mInputShown=true) -> Backspace (KEY_BACKSPACE)
 *           - On Home Screen (LauncherActivity) -> Lock screen (KEY_POWER pulse)
 *           - In any other app / menu -> End Call / Back (KEY_ENDCALL + KEY_BACK)
 *   - OK / D-Pad Up on Swipe Lock Screen -> Auto-swipe up to unlock (when not in mouse/vol/shade mode)
 *       * Hold 3.0s -> Instantly triggers KEY_HOME at 3000ms (no need to release)
 *       * Hold 5.0s -> Triggers Power Menu (holds KEY_POWER from 4500ms)
 *   - Soft Left / Top-Left (139):
 *       * Short tap -> Cycle JioPhone Panel (Quick Controls <-> Notifications <-> Close; Uninstall in Menu)
 *       * Hold >=600ms -> KEY_MENU (Options menu)
 *   - '0' Key (11):
 *       * Short tap -> '0' | Hold >=550ms -> Instant Flashlight / Torch ON/OFF
 *   - Soft Right / Top-Right (158):
 *       * Short tap -> KEY_BACK
 *       * Hold >=550ms -> Opens Custom D-Pad Recents Manager (com.f50y.launcher/.RecentsActivity)
 *   - '*' (522): Short = '*' | Hold >=450ms = Volume Dialog Mode (Up/Down control Volume)
 *   - '#' (523): Short = '#' | Hold >=550ms = Toggle D-Pad Mouse Cursor Mode
 *   - In Volume Mode (from Status Bar 'Volume panel' tile or '*' Hold):
 *       * D-Pad Up / Down -> KEY_VOLUMEUP / KEY_VOLUMEDOWN
 *   - In Mouse Mode: D-Pad glides cursor @ 60Hz, OK = Left Click, '*' = Scroll Up, '#' = Scroll Down
 */

#include <arpa/inet.h>
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <linux/input.h>
#include <linux/uinput.h>
#include <netinet/in.h>
#include <poll.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/file.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/types.h>
#include <time.h>
#include <unistd.h>

#ifndef KEY_APP_SWITCH
#define KEY_APP_SWITCH 580
#endif
#define F50Y_KEY_ENDCALL 107
#define F50Y_KEY_CALL    231
#define F50Y_KEY_FOCUS   528

static volatile int g_running = 1;
static int g_kbd_fd = -1;
static int g_ptr_fd = -1;
static int g_ctl_pipe[2] = {-1, -1};
static int g_src_fds[8];
static int g_num_src = 0;

static void on_sig(int sig) {
    (void)sig;
    g_running = 0;
}

static uint64_t now_ms(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (uint64_t)ts.tv_sec * 1000ULL + (uint64_t)(ts.tv_nsec / 1000000ULL);
}

static int is_screen_on(void) {
    char buf[32];
    int fd = open("/sys/class/leds/lcd-backlight/brightness", O_RDONLY);
    if (fd < 0) return 1;
    ssize_t n = read(fd, buf, sizeof(buf) - 1);
    close(fd);
    if (n <= 0) return 1;
    buf[n] = '\0';
    return atoi(buf) > 0;
}

static void emit(int fd, uint16_t type, uint16_t code, int32_t val) {
    struct input_event ie;
    if (fd < 0) return;
    memset(&ie, 0, sizeof(ie));
    ie.type = type;
    ie.code = code;
    ie.value = val;
    write(fd, &ie, sizeof(ie));
}

static void emit_key(uint16_t code, int32_t val) {
    emit(g_kbd_fd, EV_KEY, code, val);
    emit(g_kbd_fd, EV_SYN, SYN_REPORT, 0);
}

static void tap_key(uint16_t code) {
    emit_key(code, 1);
    usleep(12000);
    emit_key(code, 0);
}

static void emit_rel(int32_t dx, int32_t dy, int32_t wheel) {
    if (g_ptr_fd < 0) return;
    if (dx) emit(g_ptr_fd, EV_REL, REL_X, dx);
    if (dy) emit(g_ptr_fd, EV_REL, REL_Y, dy);
    if (wheel) emit(g_ptr_fd, EV_REL, REL_WHEEL, wheel);
    emit(g_ptr_fd, EV_SYN, SYN_REPORT, 0);
}

static void emit_btn(uint16_t btn, int32_t val) {
    if (g_ptr_fd < 0) return;
    emit(g_ptr_fd, EV_KEY, btn, val);
    emit(g_ptr_fd, EV_SYN, SYN_REPORT, 0);
}

static int setup_uinput_kbd(void) {
    int fd = open("/dev/uinput", O_WRONLY | O_NONBLOCK);
    if (fd < 0) return -1;

    ioctl(fd, UI_SET_EVBIT, EV_KEY);
    static const uint16_t keys[] = {
        KEY_1, KEY_2, KEY_3, KEY_4, KEY_5, KEY_6, KEY_7, KEY_8, KEY_9, KEY_0,
        KEY_BACKSPACE, KEY_HOME, KEY_UP, KEY_DOWN, KEY_LEFT, KEY_RIGHT,
        F50Y_KEY_ENDCALL, KEY_VOLUMEDOWN, KEY_VOLUMEUP, KEY_POWER,
        KEY_MENU, KEY_WAKEUP, KEY_BACK, F50Y_KEY_CALL, KEY_OK,
        KEY_NUMERIC_STAR, KEY_NUMERIC_POUND, F50Y_KEY_FOCUS, KEY_CAMERA,
        227 /* STAR */, 228 /* POUND */, KEY_APP_SWITCH
    };
    for (size_t i = 0; i < sizeof(keys) / sizeof(keys[0]); i++) {
        ioctl(fd, UI_SET_KEYBIT, keys[i]);
    }

    struct uinput_user_dev ud;
    memset(&ud, 0, sizeof(ud));
    snprintf(ud.name, UINPUT_MAX_NAME_SIZE, "f50y-keypad");
    ud.id.bustype = BUS_VIRTUAL;
    ud.id.vendor = 0x18D1;
    ud.id.product = 0xF501;
    ud.id.version = 1;
    if (write(fd, &ud, sizeof(ud)) < 0 || ioctl(fd, UI_DEV_CREATE) < 0) {
        close(fd);
        return -1;
    }
    return fd;
}

static int setup_uinput_ptr(void) {
    int fd = open("/dev/uinput", O_WRONLY | O_NONBLOCK);
    if (fd < 0) return -1;

    ioctl(fd, UI_SET_EVBIT, EV_KEY);
    ioctl(fd, UI_SET_KEYBIT, BTN_LEFT);
    ioctl(fd, UI_SET_KEYBIT, BTN_RIGHT);

    ioctl(fd, UI_SET_EVBIT, EV_REL);
    ioctl(fd, UI_SET_RELBIT, REL_X);
    ioctl(fd, UI_SET_RELBIT, REL_Y);
    ioctl(fd, UI_SET_RELBIT, REL_WHEEL);

    struct uinput_user_dev ud;
    memset(&ud, 0, sizeof(ud));
    snprintf(ud.name, UINPUT_MAX_NAME_SIZE, "f50y-pointer");
    ud.id.bustype = BUS_USB;
    ud.id.vendor = 0x18D1;
    ud.id.product = 0xF502;
    ud.id.version = 1;
    if (write(fd, &ud, sizeof(ud)) < 0 || ioctl(fd, UI_DEV_CREATE) < 0) {
        close(fd);
        return -1;
    }
    return fd;
}

static void open_hardware_inputs(void) {
    int got_matrix = 0, got_pon = 0, got_gpio = 0;
    for (int attempt = 0; attempt < 15 && g_num_src < 3; attempt++) {
        for (int idx = 0; idx < 16 && g_num_src < 8; idx++) {
            char path[64];
            char name[128] = {0};
            snprintf(path, sizeof(path), "/dev/input/event%d", idx);
            int fd = open(path, O_RDONLY | O_NONBLOCK);
            if (fd < 0) continue;
            if (ioctl(fd, EVIOCGNAME(sizeof(name) - 1), name) >= 0) {
                int want = 0;
                if (!got_matrix && strcmp(name, "matrix_keypad") == 0) want = 1;
                else if (!got_pon && strcmp(name, "qpnp_pon") == 0) want = 2;
                else if (!got_gpio && strcmp(name, "gpio-keys") == 0) want = 3;
                if (want > 0 && ioctl(fd, EVIOCGRAB, 1) == 0) {
                    if (want == 1) got_matrix = 1;
                    else if (want == 2) got_pon = 1;
                    else if (want == 3) got_gpio = 1;
                    g_src_fds[g_num_src++] = fd;
                    continue;
                }
            }
            close(fd);
        }
        if (got_matrix && got_pon && got_gpio) break;
        usleep(100000);
    }
}

static int cmd_contains(const char *cmd, const char *needle) {
    FILE *fp = popen(cmd, "r");
    if (!fp) return 0;
    char line[512];
    int found = 0;
    while (fgets(line, sizeof(line), fp)) {
        if (strstr(line, needle)) {
            found = 1;
            break;
        }
    }
    pclose(fp);
    return found;
}

static void query_sysui(int *expanded, int *qs) {
    *expanded = 0;
    *qs = 0;
    FILE *fp = popen("dumpsys activity service com.android.systemui 2>/dev/null", "r");
    if (!fp) return;
    char line[512];
    while (fgets(line, sizeof(line), fp)) {
        if (strstr(line, "mExpandedVisible=true")) *expanded = 1;
        if (strstr(line, "qsExpanded: true")) *qs = 1;
        if (*expanded && *qs) break;
    }
    pclose(fp);
}

static pid_t fork_child_clean(void) {
    pid_t pid = fork();
    if (pid == 0) {
        if (g_ctl_pipe[0] >= 0) close(g_ctl_pipe[0]);
        for (int i = 0; i < g_num_src; i++) {
            if (g_src_fds[i] >= 0) close(g_src_fds[i]);
        }
        if (g_kbd_fd >= 0) close(g_kbd_fd);
        if (g_ptr_fd >= 0) close(g_ptr_fd);
        int devnull = open("/dev/null", O_RDWR);
        if (devnull >= 0) {
            dup2(devnull, 0);
            dup2(devnull, 1);
            dup2(devnull, 2);
            if (devnull > 2) close(devnull);
        }
    }
    return pid;
}

static void notify_parent(char ch) {
    if (g_ctl_pipe[1] >= 0) {
        (void)write(g_ctl_pipe[1], &ch, 1);
    }
}

static int send_panel_ipc(const char *cmd) {
    int s = socket(AF_INET, SOCK_STREAM, 0);
    if (s < 0) return -1;
    struct timeval tv;
    tv.tv_sec = 0;
    tv.tv_usec = 300000;
    setsockopt(s, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof(tv));
    setsockopt(s, SOL_SOCKET, SO_SNDTIMEO, &tv, sizeof(tv));
    struct sockaddr_in sa;
    memset(&sa, 0, sizeof(sa));
    sa.sin_family = AF_INET;
    sa.sin_port = htons(18840);
    sa.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    if (connect(s, (struct sockaddr *)&sa, sizeof(sa)) != 0) {
        close(s);
        return -1;
    }
    send(s, cmd, strlen(cmd), 0);
    char rsp[32] = "";
    ssize_t r = recv(s, rsp, sizeof(rsp) - 1, 0);
    close(s);
    return (r > 0) ? 0 : -1;
}

static void toggle_hardware_flashlight(void) {
    const char *p = "/sys/class/leds/flashlight/brightness";
    chmod(p, 0666);
    int fd = open(p, O_RDWR);
    if (fd < 0) return;
    char buf[16] = "0";
    ssize_t n = read(fd, buf, sizeof(buf) - 1);
    int cur = (n > 0) ? atoi(buf) : 0;
    const char *val = (cur > 0) ? "0\n" : "127\n";
    lseek(fd, 0, SEEK_SET);
    (void)write(fd, val, strlen(val));
    close(fd);
    (void)send_panel_ipc("TORCH_SYNC\n");
}

static void trigger_panel_mode(int open_qs) {
    if (fork_child_clean() != 0) return;

    if (send_panel_ipc(open_qs ? "PANEL_QS\n" : "PANEL_NOTIF\n") == 0) {
        _exit(0);
    }

    (void)system(
        open_qs
        ? "am start -n com.f50y.launcher/.PanelActivity --ei tab 0 >/dev/null 2>&1"
        : "am start -n com.f50y.launcher/.PanelActivity --ei tab 1 >/dev/null 2>&1"
    );
    _exit(0);
}

static void trigger_vol_dialog_check(void) {
    if (fork_child_clean() != 0) return;
    usleep(180000);
    if (cmd_contains("dumpsys window windows 2>/dev/null", "VolumeDialog")) {
        notify_parent('V');
    } else {
        int exp = 0, qs = 0;
        query_sysui(&exp, &qs);
        notify_parent(qs ? 'Q' : (exp ? 'N' : 'C'));
    }
    _exit(0);
}

static void trigger_red_short(void) {
    if (fork_child_clean() != 0) return;
    int lock_shown = 0;
    int ime_shown = 0;
    int on_home = 0;
    FILE *fp = popen(
        "dumpsys window policy 2>/dev/null | grep -E 'mShowingLockscreen='; "
        "dumpsys input_method 2>/dev/null | grep -E 'mInputShown='; "
        "dumpsys window windows 2>/dev/null | grep -E 'mCurrentFocus=|InputMethod'",
        "r"
    );
    if (fp) {
        char line[512];
        int in_ime_win = 0;
        while (fgets(line, sizeof(line), fp)) {
            if (strstr(line, "mShowingLockscreen=true")) {
                lock_shown = 1;
            }
            if (strstr(line, "mInputShown=true")) {
                ime_shown = 1;
            }
            if (strstr(line, "mCurrentFocus=")) {
                in_ime_win = 0;
                if (strstr(line, "LauncherActivity")) {
                    on_home = 1;
                }
            } else if (strstr(line, "Window{") && strstr(line, "InputMethod")) {
                in_ime_win = 1;
            } else if (in_ime_win && strstr(line, "mHasSurface=true")) {
                ime_shown = 1;
            }
        }
        pclose(fp);
    }

    if (lock_shown) {
        notify_parent('P');
    } else if (ime_shown) {
        notify_parent('B');
    } else if (on_home) {
        notify_parent('P');
    } else {
        notify_parent('E');
    }
    _exit(0);
}

static void trigger_keyguard_check_and_unlock(char replay_ch) {
    if (fork_child_clean() != 0) return;
    if (cmd_contains("service call window 48 2>/dev/null", "00000001") ||
        cmd_contains("dumpsys window policy 2>/dev/null", "mShowingLockscreen=true")) {
        (void)system("service call window 51 >/dev/null 2>&1");
        usleep(80000);
        if (cmd_contains("service call window 48 2>/dev/null", "00000001")) {
            (void)system("input swipe 120 290 120 40 240 >/dev/null 2>&1");
        }
        notify_parent('U');
    } else {
        notify_parent(replay_ch);
    }
    _exit(0);
}

static void trigger_recents(void) {
    if (fork_child_clean() != 0) return;
    (void)system("am start -n com.f50y.launcher/.RecentsActivity >/dev/null 2>&1");
    _exit(0);
}

int main(int argc, char **argv) {
    signal(SIGHUP, SIG_IGN);
    if (argc > 1 && strcmp(argv[1], "--daemon") == 0) {
        if (daemon(0, 0) != 0) return 1;
    }
    signal(SIGTERM, on_sig);
    signal(SIGINT, on_sig);
    signal(SIGCHLD, SIG_IGN);
    signal(SIGPIPE, SIG_IGN);

    int lock_fd = open("/dev/.f50y_keyd.lock", O_CREAT | O_RDWR | O_CLOEXEC, 0600);
    if (lock_fd >= 0 && flock(lock_fd, LOCK_EX | LOCK_NB) != 0) {
        usleep(300000);
        if (flock(lock_fd, LOCK_EX | LOCK_NB) != 0) {
            close(lock_fd);
            return 0;
        }
    }

    if (pipe(g_ctl_pipe) == 0) {
        fcntl(g_ctl_pipe[0], F_SETFL, O_NONBLOCK);
        fcntl(g_ctl_pipe[0], F_SETFD, FD_CLOEXEC);
    }
    chmod("/sys/class/leds/flashlight/brightness", 0666);
    chmod("/sys/class/leds/lcd-backlight/brightness", 0666);

    g_kbd_fd = setup_uinput_kbd();
    g_ptr_fd = setup_uinput_ptr();
    open_hardware_inputs();
    if (g_kbd_fd < 0 || g_ptr_fd < 0 || g_num_src == 0) {
        fprintf(stderr, "f50y_keyd init failed: kbd=%d ptr=%d src=%d errno=%d\n",
                g_kbd_fd, g_ptr_fd, g_num_src, errno);
        return 1;
    }

    int mouse_mode = 0;
    int shade_state = 0; /* 0=closed, 1=notif, 2=qs */
    int vol_mode = 0;
    uint64_t vol_until_ms = 0;
    int kg_hint = 1;
    int kg_unlocking = 0;
    uint64_t kg_unlock_ms = 0;
    uint64_t last_wake_ms = 0;
    uint64_t last_key_ms = now_ms();
    uint8_t skip_rel[1024] = {0};
    int dir_up = 0, dir_dn = 0, dir_lt = 0, dir_rt = 0;
    int move_ticks = 0;
    uint64_t last_tick_ms = 0;

    // Held-key states for Red(116), Menu(139), Back(158), Star(522), Pound(523)
    int red_down = 0, red_wake = 0, red_home_sent = 0, red_menu_sent = 0;
    uint64_t red_down_ms = 0;

    int sleft_down = 0, sleft_long = 0, sleft_pending = 0;
    uint64_t sleft_down_ms = 0, sleft_pending_ms = 0;

    int sright_down = 0, sright_long = 0;
    uint64_t sright_down_ms = 0;

    int star_down = 0, star_long = 0;
    uint64_t star_down_ms = 0;

    int pound_down = 0, pound_long = 0;
    uint64_t pound_down_ms = 0;

    int zero_down = 0, zero_long = 0;
    uint64_t zero_down_ms = 0;

    struct pollfd pfds[9];
    while (g_running) {
        int any_dir = mouse_mode && (dir_up || dir_dn || dir_lt || dir_rt);
        int any_timer = red_down || sleft_down || sleft_pending || sright_down || star_down || pound_down || zero_down || vol_mode || kg_unlocking;
        int timeout_ms = any_dir ? 16 : (any_timer ? 30 : -1);

        int nfds = 0;
        for (int i = 0; i < g_num_src; i++) {
            pfds[nfds].fd = g_src_fds[i];
            pfds[nfds].events = POLLIN;
            pfds[nfds].revents = 0;
            nfds++;
        }
        int ctl_idx = -1;
        if (g_ctl_pipe[0] >= 0) {
            ctl_idx = nfds;
            pfds[nfds].fd = g_ctl_pipe[0];
            pfds[nfds].events = POLLIN;
            pfds[nfds].revents = 0;
            nfds++;
        }
        int rc = poll(pfds, (nfds_t)nfds, timeout_ms);
        uint64_t t = now_ms();

        if (vol_mode && t >= vol_until_ms) {
            vol_mode = 0;
        }

        if (rc > 0 && ctl_idx >= 0 && (pfds[ctl_idx].revents & POLLIN)) {
            char msg[32];
            ssize_t rn;
            while ((rn = read(g_ctl_pipe[0], msg, sizeof(msg))) > 0) {
                for (ssize_t mi = 0; mi < rn; mi++) {
                    if (msg[mi] == 'N') {
                        shade_state = 1;
                    } else if (msg[mi] == 'Q') {
                        shade_state = 2;
                    } else if (msg[mi] == 'C') {
                        shade_state = 0;
                        vol_mode = 0;
                    } else if (msg[mi] == 'V') {
                        vol_mode = 1;
                        vol_until_ms = t + 3600ULL;
                    } else if (msg[mi] == 'v') {
                        vol_mode = 0;
                    } else if (msg[mi] == 'B') {
                        tap_key(KEY_BACKSPACE);
                    } else if (msg[mi] == 'M') {
                        shade_state = 0;
                        vol_mode = 0;
                        tap_key(KEY_MENU);
                    } else if (msg[mi] == 'P') {
                        shade_state = 0;
                        vol_mode = 0;
                        kg_hint = 1;
                        kg_unlocking = 0;
                        tap_key(KEY_POWER);
                    } else if (msg[mi] == 'U') {
                        kg_hint = 0;
                        kg_unlocking = 0;
                    } else if (msg[mi] == 'K') {
                        kg_hint = 0;
                        kg_unlocking = 0;
                        tap_key(KEY_OK);
                    } else if (msg[mi] == 'W') {
                        kg_hint = 0;
                        kg_unlocking = 0;
                        tap_key(KEY_UP);
                    } else if (msg[mi] == 'E') {
                        shade_state = 0;
                        vol_mode = 0;
                        tap_key(F50Y_KEY_ENDCALL);
                        tap_key(KEY_BACK);
                    }
                }
            }
        }

        if (rc > 0) {
            for (int i = 0; i < g_num_src; i++) {
                if (!(pfds[i].revents & POLLIN)) continue;
                struct input_event ev;
                while (read(g_src_fds[i], &ev, sizeof(ev)) == (ssize_t)sizeof(ev)) {
                    if (ev.type != EV_KEY || ev.value == 2) continue;
                    uint16_t c = ev.code;
                    int v = ev.value ? 1 : 0;
                    if ((t - last_key_ms) >= 15000ULL) {
                        kg_hint = 1;
                    }
                    last_key_ms = t;

                    if (!v && c < 1024 && skip_rel[c]) {
                        skip_rel[c] = 0;
                        continue;
                    }
                    if (!is_screen_on()) {
                        if (v) {
                            if (c < 1024) skip_rel[c] = 1;
                            shade_state = 0;
                            vol_mode = 0;
                            kg_hint = 1;
                            kg_unlocking = 0;
                            if ((t - last_wake_ms) >= 900ULL) {
                                last_wake_ms = t;
                                tap_key(KEY_POWER);
                            }
                        }
                        continue;
                    }

                    if (c == KEY_POWER) {
                        if (v && !red_down) {
                            red_down = 1;
                            red_down_ms = t;
                            red_home_sent = 0;
                            red_menu_sent = 0;
                            red_wake = 0;
                        } else if (!v && red_down) {
                            if (red_menu_sent) {
                                emit_key(KEY_POWER, 0);
                            } else if (!red_wake && !red_home_sent) {
                                uint64_t dt = t - red_down_ms;
                                vol_mode = 0;
                                if (dt < 1400ULL) {
                                    trigger_red_short();
                                }
                            }
                            red_down = 0;
                            red_wake = 0;
                            red_home_sent = 0;
                            red_menu_sent = 0;
                        }
                    } else if (c == KEY_MENU) {
                        if (v && !sleft_down) {
                            sleft_down = 1;
                            sleft_long = 0;
                            sleft_down_ms = t;
                        } else if (!v && sleft_down) {
                            if (!sleft_long) {
                                if (sleft_pending) {
                                    sleft_pending = 0;
                                    trigger_panel_mode(1); /* Double-click -> Status Bar */
                                } else {
                                    sleft_pending = 1;
                                    sleft_pending_ms = t;
                                }
                            }
                            sleft_down = 0;
                        }
                    } else if (c == KEY_BACK) {
                        if (v && !sright_down) {
                            sright_down = 1;
                            sright_long = 0;
                            sright_down_ms = t;
                        } else if (!v && sright_down) {
                            if (!sright_long) {
                                vol_mode = 0;
                                tap_key(KEY_BACK);
                                if (shade_state) trigger_vol_dialog_check();
                            }
                            sright_down = 0;
                        }
                    } else if (c == KEY_NUMERIC_POUND) {
                        if (v && !pound_down) {
                            pound_down = 1;
                            pound_long = 0;
                            pound_down_ms = t;
                        } else if (!v && pound_down) {
                            if (!pound_long) {
                                if (mouse_mode) emit_rel(0, 0, -2);
                                else tap_key(KEY_NUMERIC_POUND);
                            }
                            pound_down = 0;
                        }
                    } else if (c == KEY_NUMERIC_STAR) {
                        if (v && !star_down) {
                            star_down = 1;
                            star_long = 0;
                            star_down_ms = t;
                        } else if (!v && star_down) {
                            if (!star_long) {
                                if (mouse_mode) emit_rel(0, 0, 2);
                                else tap_key(KEY_NUMERIC_STAR);
                            }
                            star_down = 0;
                        }
                    } else if (c == KEY_0) {
                        if (v && !zero_down) {
                            zero_down = 1;
                            zero_long = 0;
                            zero_down_ms = t;
                        } else if (!v && zero_down) {
                            if (!zero_long) tap_key(KEY_0);
                            zero_down = 0;
                        }
                    } else if (vol_mode && (c == KEY_UP || c == KEY_DOWN || c == KEY_RIGHT || c == KEY_LEFT || c == KEY_OK)) {
                        if (v) {
                            if (c == KEY_UP || c == KEY_RIGHT) {
                                tap_key(KEY_VOLUMEUP);
                                vol_until_ms = t + 3600ULL;
                            } else if (c == KEY_DOWN || c == KEY_LEFT) {
                                tap_key(KEY_VOLUMEDOWN);
                                vol_until_ms = t + 3600ULL;
                            }
                        } else if (c == KEY_OK) {
                            vol_mode = 0;
                        }
                    } else if (mouse_mode && (c == KEY_UP || c == KEY_DOWN || c == KEY_LEFT || c == KEY_RIGHT)) {
                        if (c == KEY_UP) dir_up = v;
                        else if (c == KEY_DOWN) dir_dn = v;
                        else if (c == KEY_LEFT) dir_lt = v;
                        else if (c == KEY_RIGHT) dir_rt = v;
                        if (v) {
                            emit_rel((dir_rt - dir_lt) * 4, (dir_dn - dir_up) * 4, 0);
                            last_tick_ms = t;
                            move_ticks = 1;
                        } else if (!(dir_up || dir_dn || dir_lt || dir_rt)) {
                            move_ticks = 0;
                        }
                    } else if (mouse_mode && c == KEY_OK) {
                        emit_btn(BTN_LEFT, v);
                    } else if (kg_hint && !vol_mode && !mouse_mode && (c == KEY_OK || c == KEY_UP)) {
                        if (v && !kg_unlocking) {
                            kg_unlocking = 1;
                            kg_unlock_ms = t;
                            trigger_keyguard_check_and_unlock(c == KEY_OK ? 'K' : 'W');
                        }
                    } else {
                        emit_key(c, v);
                        if (v && c == KEY_OK && shade_state) {
                            trigger_vol_dialog_check();
                        }
                    }
                }
            }
        }

        // Long-press timers
        if (kg_unlocking && (t - kg_unlock_ms) >= 4000ULL) {
            kg_unlocking = 0;
        }
        if (red_down && !red_wake && !red_home_sent && (t - red_down_ms) >= 3000ULL) {
            red_home_sent = 1;
            vol_mode = 0;
            shade_state = 0;
            tap_key(KEY_HOME);
        }
        if (red_down && !red_wake && !red_menu_sent && (t - red_down_ms) >= 4500ULL) {
            emit_key(KEY_POWER, 1);
            red_menu_sent = 1;
        }
        if (sleft_pending && !sleft_down && (t - sleft_pending_ms) >= 320ULL) {
            sleft_pending = 0;
            trigger_panel_mode(0); /* Single-click -> Notifications */
        }
        if (sleft_down && !sleft_long && (t - sleft_down_ms) >= 600ULL) {
            sleft_pending = 0;
            vol_mode = 0;
            shade_state = 0;
            tap_key(KEY_MENU);
            sleft_long = 1;
        }
        if (sright_down && !sright_long && (t - sright_down_ms) >= 550ULL) {
            vol_mode = 0;
            shade_state = 0;
            trigger_recents();
            sright_long = 1;
        }
        if (star_down && !star_long && (t - star_down_ms) >= 450ULL) {
            star_long = 1;
            if (!mouse_mode) {
                tap_key(KEY_VOLUMEUP);
                vol_mode = 1;
                vol_until_ms = t + 3600ULL;
            }
        }
        if (pound_down && !pound_long && (t - pound_down_ms) >= 550ULL) {
            mouse_mode = !mouse_mode;
            pound_long = 1;
            dir_up = dir_dn = dir_lt = dir_rt = 0;
            move_ticks = 0;
            if (mouse_mode) {
                emit_rel(2, 0, 0);
                emit_rel(-2, 0, 0);
            } else {
                // Exit touch mode highlight cleanly by ensuring pointer isn't clicked
                emit_btn(BTN_LEFT, 0);
            }
        }
        if (zero_down && !zero_long && (t - zero_down_ms) >= 550ULL) {
            zero_long = 1;
            toggle_hardware_flashlight();
        }

        // Smooth cursor glide in Mouse Mode
        if (mouse_mode && (dir_up || dir_dn || dir_lt || dir_rt) && (t - last_tick_ms) >= 16ULL) {
            last_tick_ms = t;
            move_ticks++;
            int speed = (move_ticks < 6) ? 3 : ((move_ticks < 16) ? 6 : 10);
            emit_rel((dir_rt - dir_lt) * speed, (dir_dn - dir_up) * speed, 0);
        }
    }

    for (int i = 0; i < g_num_src; i++) {
        ioctl(g_src_fds[i], EVIOCGRAB, 0);
        close(g_src_fds[i]);
    }
    if (g_ptr_fd >= 0) {
        ioctl(g_ptr_fd, UI_DEV_DESTROY);
        close(g_ptr_fd);
    }
    if (g_kbd_fd >= 0) {
        ioctl(g_kbd_fd, UI_DEV_DESTROY);
        close(g_kbd_fd);
    }
    if (g_ctl_pipe[0] >= 0) close(g_ctl_pipe[0]);
    if (g_ctl_pipe[1] >= 0) close(g_ctl_pipe[1]);
    return 0;
}
