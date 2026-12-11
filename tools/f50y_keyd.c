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
 *       * Screen OFF -> instant Wake (KEY_POWER pulse)
 *       * Short tap (<500ms) -> KEY_ENDCALL + KEY_BACK (ends active call or goes Back, never locks)
 *       * Hold 500..1000ms -> KEY_HOME
 *       * Hold 1000..1450ms -> Lock screen (KEY_POWER pulse on release)
 *       * Hold >=1450ms -> Power Menu (holds KEY_POWER down)
 *   - Soft Left (139): Short = KEY_MENU | Hold >=500ms = APP_SWITCH (Recents, 580)
 *   - Soft Right (158): Short = KEY_BACK | Hold >=500ms = DEL (Backspace, 14)
 *   - '#' (523): Short = '#' | Hold >=550ms = Toggle D-Pad Mouse Cursor Mode
 *   - In Mouse Mode: D-Pad glides cursor @ 60Hz, OK = Left Click, '*' = Scroll Up, '#' = Scroll Down
 */

#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <linux/input.h>
#include <linux/uinput.h>
#include <poll.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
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
    for (int idx = 0; idx < 16 && g_num_src < 8; idx++) {
        char path[64];
        char name[128] = {0};
        snprintf(path, sizeof(path), "/dev/input/event%d", idx);
        int fd = open(path, O_RDONLY | O_NONBLOCK);
        if (fd < 0) continue;
        if (ioctl(fd, EVIOCGNAME(sizeof(name) - 1), name) >= 0) {
            if (strcmp(name, "matrix_keypad") == 0 ||
                strcmp(name, "qpnp_pon") == 0 ||
                strcmp(name, "gpio-keys") == 0) {
                if (ioctl(fd, EVIOCGRAB, 1) == 0) {
                    g_src_fds[g_num_src++] = fd;
                    continue;
                }
            }
        }
        close(fd);
    }
}

int main(void) {
    signal(SIGTERM, on_sig);
    signal(SIGINT, on_sig);

    g_kbd_fd = setup_uinput_kbd();
    g_ptr_fd = setup_uinput_ptr();
    open_hardware_inputs();
    if (g_kbd_fd < 0 || g_ptr_fd < 0 || g_num_src == 0) {
        fprintf(stderr, "f50y_keyd init failed: kbd=%d ptr=%d src=%d errno=%d\n",
                g_kbd_fd, g_ptr_fd, g_num_src, errno);
        return 1;
    }

    int mouse_mode = 0;
    int dir_up = 0, dir_dn = 0, dir_lt = 0, dir_rt = 0;
    int move_ticks = 0;
    uint64_t last_tick_ms = 0;

    // Held-key states for Red(116), Menu(139), Back(158), Pound(523)
    int red_down = 0, red_wake = 0, red_menu_sent = 0;
    uint64_t red_down_ms = 0;

    int sleft_down = 0, sleft_long = 0;
    uint64_t sleft_down_ms = 0;

    int sright_down = 0, sright_long = 0;
    uint64_t sright_down_ms = 0;

    int pound_down = 0, pound_long = 0;
    uint64_t pound_down_ms = 0;

    struct pollfd pfds[8];
    while (g_running) {
        int any_dir = mouse_mode && (dir_up || dir_dn || dir_lt || dir_rt);
        int any_timer = red_down || sleft_down || sright_down || pound_down;
        int timeout_ms = any_dir ? 16 : (any_timer ? 40 : -1);

        for (int i = 0; i < g_num_src; i++) {
            pfds[i].fd = g_src_fds[i];
            pfds[i].events = POLLIN;
            pfds[i].revents = 0;
        }
        int rc = poll(pfds, (nfds_t)g_num_src, timeout_ms);
        uint64_t t = now_ms();

        if (rc > 0) {
            for (int i = 0; i < g_num_src; i++) {
                if (!(pfds[i].revents & POLLIN)) continue;
                struct input_event ev;
                while (read(g_src_fds[i], &ev, sizeof(ev)) == (ssize_t)sizeof(ev)) {
                    if (ev.type != EV_KEY || ev.value == 2) continue;
                    uint16_t c = ev.code;
                    int v = ev.value ? 1 : 0;

                    if (c == KEY_POWER) {
                        if (v && !red_down) {
                            red_down = 1;
                            red_down_ms = t;
                            red_menu_sent = 0;
                            if (!is_screen_on()) {
                                red_wake = 1;
                                tap_key(KEY_POWER);
                            } else {
                                red_wake = 0;
                            }
                        } else if (!v && red_down) {
                            if (red_menu_sent) {
                                emit_key(KEY_POWER, 0);
                            } else if (!red_wake) {
                                uint64_t dt = t - red_down_ms;
                                if (dt < 500ULL) {
                                    tap_key(F50Y_KEY_ENDCALL);
                                    tap_key(KEY_BACK);
                                } else if (dt < 1000ULL) {
                                    tap_key(KEY_HOME);
                                } else {
                                    tap_key(KEY_POWER);
                                }
                            }
                            red_down = 0;
                        }
                    } else if (c == KEY_MENU) {
                        if (v && !sleft_down) {
                            sleft_down = 1;
                            sleft_long = 0;
                            sleft_down_ms = t;
                        } else if (!v && sleft_down) {
                            if (!sleft_long) tap_key(KEY_MENU);
                            sleft_down = 0;
                        }
                    } else if (c == KEY_BACK) {
                        if (v && !sright_down) {
                            sright_down = 1;
                            sright_long = 0;
                            sright_down_ms = t;
                        } else if (!v && sright_down) {
                            if (!sright_long) tap_key(KEY_BACK);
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
                        if (mouse_mode) {
                            if (v) emit_rel(0, 0, 2);
                        } else {
                            emit_key(KEY_NUMERIC_STAR, v);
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
                    } else {
                        emit_key(c, v);
                    }
                }
            }
        }

        // Long-press timers
        if (red_down && !red_wake && !red_menu_sent && (t - red_down_ms) >= 1450ULL) {
            emit_key(KEY_POWER, 1);
            red_menu_sent = 1;
        }
        if (sleft_down && !sleft_long && (t - sleft_down_ms) >= 500ULL) {
            tap_key(KEY_APP_SWITCH);
            sleft_long = 1;
        }
        if (sright_down && !sright_long && (t - sright_down_ms) >= 500ULL) {
            tap_key(KEY_BACKSPACE);
            sright_long = 1;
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
    return 0;
}
