/*
 * f50y_vinput.c - Tiny native ARMv7 uinput virtual mouse + direct evdev key injector for LYF F50Y.
 * Reads newline-delimited commands from stdin:
 *   K <ev_idx 0..2> <code> <val 0|1>  - inject physical keypad/power/up event + SYN_REPORT
 *   M <dx> <dy>                       - move virtual uinput mouse (REL_X, REL_Y)
 *   W <dz>                            - virtual uinput scroll wheel (REL_WHEEL)
 *   B <0|1|2> <val 0|1>               - mouse button: 0=BTN_LEFT, 1=BTN_RIGHT, 2=BTN_MIDDLE
 *   T <x 0..240> <y 0..320> <val 0|1> - optional touch tap if mouse mode unavailable
 */
#include <errno.h>
#include <fcntl.h>
#include <linux/input.h>
#include <linux/uinput.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

static int ev_fds[3] = {-1, -1, -1};
static int ufd = -1;
static int tfd = -1;

static void emit(int fd, __u16 type, __u16 code, __s32 val) {
    struct input_event ie;
    memset(&ie, 0, sizeof(ie));
    ie.type = type;
    ie.code = code;
    ie.value = val;
    if (fd >= 0) write(fd, &ie, sizeof(ie));
}

static int init_uinput_mouse(void) {
    ufd = open("/dev/uinput", O_WRONLY | O_NONBLOCK);
    if (ufd < 0) return -1;

    ioctl(ufd, UI_SET_EVBIT, EV_KEY);
    ioctl(ufd, UI_SET_KEYBIT, BTN_LEFT);
    ioctl(ufd, UI_SET_KEYBIT, BTN_RIGHT);
    ioctl(ufd, UI_SET_KEYBIT, BTN_MIDDLE);
    ioctl(ufd, UI_SET_KEYBIT, KEY_VOLUMEUP);
    ioctl(ufd, UI_SET_KEYBIT, KEY_VOLUMEDOWN);
    ioctl(ufd, UI_SET_KEYBIT, KEY_MUTE);

    ioctl(ufd, UI_SET_EVBIT, EV_REL);
    ioctl(ufd, UI_SET_RELBIT, REL_X);
    ioctl(ufd, UI_SET_RELBIT, REL_Y);
    ioctl(ufd, UI_SET_RELBIT, REL_WHEEL);

    struct uinput_user_dev uidev;
    memset(&uidev, 0, sizeof(uidev));
    snprintf(uidev.name, UINPUT_MAX_NAME_SIZE, "f50y-vmouse");
    uidev.id.bustype = BUS_USB;
    uidev.id.vendor = 0x1234;
    uidev.id.product = 0x5678;
    uidev.id.version = 1;
    if (write(ufd, &uidev, sizeof(uidev)) < 0) return -1;
    if (ioctl(ufd, UI_DEV_CREATE) < 0) return -1;
    return 0;
}

static int init_uinput_touch(void) {
    tfd = open("/dev/uinput", O_WRONLY | O_NONBLOCK);
    if (tfd < 0) return -1;

    ioctl(tfd, UI_SET_EVBIT, EV_KEY);
    ioctl(tfd, UI_SET_KEYBIT, BTN_TOUCH);
    ioctl(tfd, UI_SET_EVBIT, EV_ABS);
    ioctl(tfd, UI_SET_ABSBIT, ABS_MT_POSITION_X);
    ioctl(tfd, UI_SET_ABSBIT, ABS_MT_POSITION_Y);
    ioctl(tfd, UI_SET_ABSBIT, ABS_MT_TRACKING_ID);
    ioctl(tfd, UI_SET_ABSBIT, ABS_MT_TOUCH_MAJOR);
    ioctl(tfd, UI_SET_PROPBIT, INPUT_PROP_DIRECT);

    struct uinput_user_dev tdev;
    memset(&tdev, 0, sizeof(tdev));
    snprintf(tdev.name, UINPUT_MAX_NAME_SIZE, "Atmel_maXTouch_Touchscreen_controller");
    tdev.id.bustype = BUS_VIRTUAL;
    tdev.id.vendor = 0x1234;
    tdev.id.product = 0x5679;
    tdev.id.version = 1;
    tdev.absmin[ABS_MT_POSITION_X] = 0;
    tdev.absmax[ABS_MT_POSITION_X] = 240;
    tdev.absmin[ABS_MT_POSITION_Y] = 0;
    tdev.absmax[ABS_MT_POSITION_Y] = 320;
    tdev.absmin[ABS_MT_TRACKING_ID] = 0;
    tdev.absmax[ABS_MT_TRACKING_ID] = 65535;
    tdev.absmin[ABS_MT_TOUCH_MAJOR] = 0;
    tdev.absmax[ABS_MT_TOUCH_MAJOR] = 32;
    if (write(tfd, &tdev, sizeof(tdev)) < 0) return -1;
    if (ioctl(tfd, UI_DEV_CREATE) < 0) return -1;
    return 0;
}

int main(void) {
    const char *devs[3] = {"/dev/input/event0", "/dev/input/event1", "/dev/input/event2"};
    for (int i = 0; i < 3; i++) {
        ev_fds[i] = open(devs[i], O_WRONLY | O_NONBLOCK);
    }
    int mouse_ok = (init_uinput_mouse() == 0);
    int touch_ok = (init_uinput_touch() == 0);
    setvbuf(stdout, NULL, _IONBF, 0);
    printf("READY mouse=%d touch=%d ev=%d,%d,%d\n", mouse_ok, touch_ok, ev_fds[0] >= 0, ev_fds[1] >= 0, ev_fds[2] >= 0);

    char line[128];
    int tid = 1;
    while (fgets(line, sizeof(line), stdin)) {
        char cmd = 0;
        int a = 0, b = 0, c = 0;
        if (sscanf(line, " %c %d %d %d", &cmd, &a, &b, &c) < 1) continue;
        if (cmd == 'K' && a >= 0 && a <= 2 && ev_fds[a] >= 0) {
            emit(ev_fds[a], EV_KEY, (__u16)b, c);
            emit(ev_fds[a], EV_SYN, SYN_REPORT, 0);
        } else if (cmd == 'M' && ufd >= 0) {
            if (a != 0) emit(ufd, EV_REL, REL_X, a);
            if (b != 0) emit(ufd, EV_REL, REL_Y, b);
            emit(ufd, EV_SYN, SYN_REPORT, 0);
        } else if (cmd == 'W' && ufd >= 0) {
            emit(ufd, EV_REL, REL_WHEEL, a);
            emit(ufd, EV_SYN, SYN_REPORT, 0);
        } else if (cmd == 'B' && ufd >= 0) {
            __u16 btn = (a == 1) ? BTN_RIGHT : ((a == 2) ? BTN_MIDDLE : BTN_LEFT);
            emit(ufd, EV_KEY, btn, b ? 1 : 0);
            emit(ufd, EV_SYN, SYN_REPORT, 0);
        } else if (cmd == 'V' && ufd >= 0) {
            __u16 vk = (a > 0) ? KEY_VOLUMEUP : ((a < 0) ? KEY_VOLUMEDOWN : KEY_MUTE);
            emit(ufd, EV_KEY, vk, 1);
            emit(ufd, EV_SYN, SYN_REPORT, 0);
            emit(ufd, EV_KEY, vk, 0);
            emit(ufd, EV_SYN, SYN_REPORT, 0);
        } else if (cmd == 'T' && tfd >= 0) {
            if (c > 0) {
                if (c == 1) {
                    emit(tfd, EV_KEY, BTN_TOUCH, 1);
                    emit(tfd, EV_ABS, ABS_MT_TRACKING_ID, tid);
                }
                emit(tfd, EV_ABS, ABS_MT_POSITION_X, a);
                emit(tfd, EV_ABS, ABS_MT_POSITION_Y, b);
                emit(tfd, EV_ABS, ABS_MT_TOUCH_MAJOR, 10);
                emit(tfd, EV_SYN, SYN_MT_REPORT, 0);
                emit(tfd, EV_SYN, SYN_REPORT, 0);
            } else {
                emit(tfd, EV_ABS, ABS_MT_TRACKING_ID, -1);
                emit(tfd, EV_KEY, BTN_TOUCH, 0);
                emit(tfd, EV_SYN, SYN_MT_REPORT, 0);
                emit(tfd, EV_SYN, SYN_REPORT, 0);
                tid++;
            }
        } else if (cmd == 'Q') {
            break;
        }
    }

    if (tfd >= 0) {
        ioctl(tfd, UI_DEV_DESTROY);
        close(tfd);
    }
    if (ufd >= 0) {
        ioctl(ufd, UI_DEV_DESTROY);
        close(ufd);
    }
    for (int i = 0; i < 3; i++) {
        if (ev_fds[i] >= 0) close(ev_fds[i]);
    }
    return 0;
}
