/*
 * F50Y Self-Hosted Cloud Phone Daemon (/system/xbin/f50y_cloudd)
 * Runs entirely on the F50Y (no PC or ADB required):
 *   - Localhost TCP control (127.0.0.1:18830) used by com.f50y.cloud
 *   - Public Wi-Fi HTTP/MJPEG server (0.0.0.0:8080) served to any browser
 *   - Native libjpeg.so JPEG compression over raw screencap stream
 *   - Virtual /dev/uinput touchscreen (0..10000 auto-scaled) + QWERTY keyboard
 *   - Dynamic wm size fit (up to 480x640 hardware limit, 0.2s switch) & reset on Stop
 */

#include <arpa/inet.h>
#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <linux/input.h>
#include <linux/uinput.h>
#include <netinet/in.h>
#include <pthread.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/socket.h>
#include <unistd.h>

#define CTRL_PORT 18830
#define HTTP_PORT 8080

/* ---- Dynamic /system/lib/libjpeg.so IJG 6b wrapper (verified ABI: ver=62, sz=376) ---- */
static void *g_libjpeg = NULL;
static void *(*j_std_error)(void *err) = NULL;
static void (*j_create_compress)(void *cinfo, int version, size_t sz) = NULL;
static void (*j_mem_dest)(void *cinfo, unsigned char **outbuffer, unsigned long *outsize) = NULL;
static void (*j_set_defaults)(void *cinfo) = NULL;
static void (*j_set_quality)(void *cinfo, int quality, int force_baseline) = NULL;
static void (*j_start_compress)(void *cinfo, int write_all_tables) = NULL;
static unsigned int (*j_write_scanlines)(void *cinfo, unsigned char **scanlines, unsigned int num_lines) = NULL;
static void (*j_finish_compress)(void *cinfo) = NULL;
static void (*j_destroy_compress)(void *cinfo) = NULL;

static int init_libjpeg(void) {
    if (g_libjpeg) return 0;
    g_libjpeg = dlopen("/system/lib/libjpeg.so", RTLD_NOW);
    if (!g_libjpeg) return -1;
    j_std_error = dlsym(g_libjpeg, "jpeg_std_error");
    j_create_compress = dlsym(g_libjpeg, "jpeg_CreateCompress");
    j_mem_dest = dlsym(g_libjpeg, "jpeg_mem_dest");
    j_set_defaults = dlsym(g_libjpeg, "jpeg_set_defaults");
    j_set_quality = dlsym(g_libjpeg, "jpeg_set_quality");
    j_start_compress = dlsym(g_libjpeg, "jpeg_start_compress");
    j_write_scanlines = dlsym(g_libjpeg, "jpeg_write_scanlines");
    j_finish_compress = dlsym(g_libjpeg, "jpeg_finish_compress");
    j_destroy_compress = dlsym(g_libjpeg, "jpeg_destroy_compress");
    return (j_std_error && j_create_compress && j_mem_dest && j_set_defaults &&
            j_set_quality && j_start_compress && j_write_scanlines &&
            j_finish_compress && j_destroy_compress) ? 0 : -2;
}

static int encode_rgba_to_jpeg(const uint8_t *rgba, uint32_t w, uint32_t h, int quality,
                               uint8_t **out_buf, unsigned long *out_len) {
    if (init_libjpeg() != 0 || w == 0 || h == 0 || w > 1280 || h > 1280) return -1;
    uint8_t cinfo[384];
    uint8_t jerr[256];
    memset(cinfo, 0, sizeof(cinfo));
    memset(jerr, 0, sizeof(jerr));

    /* struct jpeg_compress_struct offsets verified against libjpeg.so (ver=62, sz=376):
       +0x00 err, +0x1C image_width, +0x20 image_height, +0x24 input_components, +0x28 in_color_space */
    *(void **)(cinfo + 0x00) = j_std_error(jerr);
    j_create_compress(cinfo, 62, 376);

    *out_buf = NULL;
    *out_len = 0;
    j_mem_dest(cinfo, out_buf, out_len);

    *(uint32_t *)(cinfo + 0x1C) = w;
    *(uint32_t *)(cinfo + 0x20) = h;
    *(int *)(cinfo + 0x24) = 3;
    *(int *)(cinfo + 0x28) = 2; /* JCS_RGB */

    j_set_defaults(cinfo);
    j_set_quality(cinfo, quality, 1);
    j_start_compress(cinfo, 1);

    uint8_t *row_rgb = (uint8_t *)malloc(w * 3);
    if (!row_rgb) { j_destroy_compress(cinfo); return -2; }

    for (uint32_t y = 0; y < h; y++) {
        const uint8_t *s = rgba + y * w * 4;
        uint8_t *d = row_rgb;
        for (uint32_t x = 0; x < w; x++) {
            d[0] = s[0];
            d[1] = s[1];
            d[2] = s[2];
            s += 4;
            d += 3;
        }
        uint8_t *ptrs[1] = { row_rgb };
        j_write_scanlines(cinfo, ptrs, 1);
    }
    free(row_rgb);
    j_finish_compress(cinfo);
    j_destroy_compress(cinfo);
    return (*out_buf && *out_len > 0) ? 0 : -3;
}

/* ---- Virtual /dev/uinput Touch (0..10000) & QWERTY Keyboard ---- */
static int g_touch_fd = -1;
static int g_kbd_fd = -1;
static pthread_mutex_t g_inp_mtx = PTHREAD_MUTEX_INITIALIZER;

static void emit_ev(int fd, uint16_t type, uint16_t code, int32_t val) {
    struct input_event ev;
    memset(&ev, 0, sizeof(ev));
    ev.type = type;
    ev.code = code;
    ev.value = val;
    write(fd, &ev, sizeof(ev));
}

static void init_uinput_devices(void) {
    int created = 0;
    pthread_mutex_lock(&g_inp_mtx);
    if (g_touch_fd < 0) {
        int fd = open("/dev/uinput", O_WRONLY | O_NONBLOCK);
        if (fd >= 0) {
            ioctl(fd, UI_SET_EVBIT, EV_KEY);
            ioctl(fd, UI_SET_KEYBIT, BTN_TOUCH);
            ioctl(fd, UI_SET_EVBIT, EV_ABS);
            ioctl(fd, UI_SET_ABSBIT, ABS_MT_SLOT);
            ioctl(fd, UI_SET_ABSBIT, ABS_MT_TRACKING_ID);
            ioctl(fd, UI_SET_ABSBIT, ABS_MT_POSITION_X);
            ioctl(fd, UI_SET_ABSBIT, ABS_MT_POSITION_Y);
            ioctl(fd, UI_SET_ABSBIT, ABS_MT_TOUCH_MAJOR);
            ioctl(fd, UI_SET_PROPBIT, INPUT_PROP_DIRECT);

            struct uinput_user_dev udev;
            memset(&udev, 0, sizeof(udev));
            snprintf(udev.name, UINPUT_MAX_NAME_SIZE, "atmel-touchscreen");
            udev.id.bustype = BUS_VIRTUAL;
            udev.id.vendor = 0x18D1;
            udev.id.product = 0x50F0;
            udev.absmax[ABS_MT_SLOT] = 0;
            udev.absmax[ABS_MT_TRACKING_ID] = 65535;
            udev.absmax[ABS_MT_POSITION_X] = 10000;
            udev.absmax[ABS_MT_POSITION_Y] = 10000;
            udev.absmax[ABS_MT_TOUCH_MAJOR] = 32;
            write(fd, &udev, sizeof(udev));
            if (ioctl(fd, UI_DEV_CREATE) == 0) { g_touch_fd = fd; created = 1; }
            else close(fd);
        }
    }
    if (g_kbd_fd < 0) {
        int fd = open("/dev/uinput", O_WRONLY | O_NONBLOCK);
        if (fd >= 0) {
            ioctl(fd, UI_SET_EVBIT, EV_KEY);
            for (int k = 1; k < 248; k++) ioctl(fd, UI_SET_KEYBIT, k);
            ioctl(fd, UI_SET_KEYBIT, KEY_APPSELECT);
            struct uinput_user_dev udev;
            memset(&udev, 0, sizeof(udev));
            snprintf(udev.name, UINPUT_MAX_NAME_SIZE, "Generic");
            udev.id.bustype = BUS_VIRTUAL;
            udev.id.vendor = 0x18D1;
            udev.id.product = 0x50F2;
            write(fd, &udev, sizeof(udev));
            if (ioctl(fd, UI_DEV_CREATE) == 0) { g_kbd_fd = fd; created = 1; }
            else close(fd);
        }
    }
    pthread_mutex_unlock(&g_inp_mtx);
    if (created) usleep(180000);
}

static void send_touch_norm(char act, float nx, float ny) {
    init_uinput_devices();
    if (g_touch_fd < 0) return;
    if (nx < 0.0f) nx = 0.0f; if (nx > 1.0f) nx = 1.0f;
    if (ny < 0.0f) ny = 0.0f; if (ny > 1.0f) ny = 1.0f;
    int px = (int)(nx * 10000.0f);
    int py = (int)(ny * 10000.0f);
    pthread_mutex_lock(&g_inp_mtx);
    if (act == 'd') {
        emit_ev(g_touch_fd, EV_ABS, ABS_MT_SLOT, 0);
        emit_ev(g_touch_fd, EV_ABS, ABS_MT_TRACKING_ID, 42);
        emit_ev(g_touch_fd, EV_ABS, ABS_MT_POSITION_X, px);
        emit_ev(g_touch_fd, EV_ABS, ABS_MT_POSITION_Y, py);
        emit_ev(g_touch_fd, EV_ABS, ABS_MT_TOUCH_MAJOR, 8);
        emit_ev(g_touch_fd, EV_KEY, BTN_TOUCH, 1);
        emit_ev(g_touch_fd, EV_SYN, SYN_REPORT, 0);
    } else if (act == 'm') {
        emit_ev(g_touch_fd, EV_ABS, ABS_MT_SLOT, 0);
        emit_ev(g_touch_fd, EV_ABS, ABS_MT_POSITION_X, px);
        emit_ev(g_touch_fd, EV_ABS, ABS_MT_POSITION_Y, py);
        emit_ev(g_touch_fd, EV_SYN, SYN_REPORT, 0);
    } else {
        emit_ev(g_touch_fd, EV_ABS, ABS_MT_SLOT, 0);
        emit_ev(g_touch_fd, EV_ABS, ABS_MT_TRACKING_ID, -1);
        emit_ev(g_touch_fd, EV_KEY, BTN_TOUCH, 0);
        emit_ev(g_touch_fd, EV_SYN, SYN_REPORT, 0);
    }
    pthread_mutex_unlock(&g_inp_mtx);
}

static void tap_kbd_key(uint16_t code, int shift) {
    init_uinput_devices();
    if (g_kbd_fd < 0 || code == 0) return;
    pthread_mutex_lock(&g_inp_mtx);
    if (shift) { emit_ev(g_kbd_fd, EV_KEY, KEY_LEFTSHIFT, 1); emit_ev(g_kbd_fd, EV_SYN, SYN_REPORT, 0); }
    emit_ev(g_kbd_fd, EV_KEY, code, 1); emit_ev(g_kbd_fd, EV_SYN, SYN_REPORT, 0);
    emit_ev(g_kbd_fd, EV_KEY, code, 0); emit_ev(g_kbd_fd, EV_SYN, SYN_REPORT, 0);
    if (shift) { emit_ev(g_kbd_fd, EV_KEY, KEY_LEFTSHIFT, 0); emit_ev(g_kbd_fd, EV_SYN, SYN_REPORT, 0); }
    pthread_mutex_unlock(&g_inp_mtx);
}

static void type_ascii_text(const char *s) {
    static const uint16_t az[26] = {
        KEY_A,KEY_B,KEY_C,KEY_D,KEY_E,KEY_F,KEY_G,KEY_H,KEY_I,KEY_J,KEY_K,KEY_L,KEY_M,
        KEY_N,KEY_O,KEY_P,KEY_Q,KEY_R,KEY_S,KEY_T,KEY_U,KEY_V,KEY_W,KEY_X,KEY_Y,KEY_Z
    };
    static const uint16_t num[10] = {
        KEY_0,KEY_1,KEY_2,KEY_3,KEY_4,KEY_5,KEY_6,KEY_7,KEY_8,KEY_9
    };
    for (int i = 0; s[i]; i++) {
        unsigned char c = (unsigned char)s[i];
        uint16_t k = 0; int sh = 0;
        if (c >= 'a' && c <= 'z') { k = az[c - 'a']; }
        else if (c >= 'A' && c <= 'Z') { k = az[c - 'A']; sh = 1; }
        else if (c >= '0' && c <= '9') { k = num[c - '0']; }
        else if (c == ' ') k = KEY_SPACE;
        else if (c == '\n' || c == '\r') k = KEY_ENTER;
        else if (c == '\b') k = KEY_BACKSPACE;
        else if (c == '.') k = KEY_DOT;
        else if (c == ',') k = KEY_COMMA;
        else if (c == '/') k = KEY_SLASH;
        else if (c == '?') { k = KEY_SLASH; sh = 1; }
        else if (c == '-') k = KEY_MINUS;
        else if (c == '_') { k = KEY_MINUS; sh = 1; }
        else if (c == '=') k = KEY_EQUAL;
        else if (c == '+') { k = KEY_EQUAL; sh = 1; }
        else if (c == ':') { k = KEY_SEMICOLON; sh = 1; }
        else if (c == ';') k = KEY_SEMICOLON;
        else if (c == '\'') k = KEY_APOSTROPHE;
        else if (c == '"') { k = KEY_APOSTROPHE; sh = 1; }
        else if (c == '!') { k = KEY_1; sh = 1; }
        else if (c == '@') { k = KEY_2; sh = 1; }
        else if (c == '#') { k = KEY_3; sh = 1; }
        else if (c == '$') { k = KEY_4; sh = 1; }
        else if (c == '%') { k = KEY_5; sh = 1; }
        else if (c == '&') { k = KEY_7; sh = 1; }
        else if (c == '*') { k = KEY_8; sh = 1; }
        else if (c == '(') { k = KEY_9; sh = 1; }
        else if (c == ')') { k = KEY_0; sh = 1; }
        if (k) { tap_kbd_key(k, sh); usleep(5000); }
    }
}

/* ---- Global Server & Frame State ---- */
static pthread_mutex_t g_srv_mtx = PTHREAD_MUTEX_INITIALIZER;
static pthread_mutex_t g_frm_mtx = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t  g_frm_cv = PTHREAD_COND_INITIALIZER;

static volatile int g_active = 0;
static volatile int g_http_fd = -1;
static volatile int g_stream_clients = 0;
static int g_disp_w = 240, g_disp_h = 320;
static uint8_t *g_jpeg = NULL;
static unsigned long g_jpeg_len = 0;
static uint64_t g_frame_seq = 0;

static void apply_display_size(int w, int h) {
    char cmd[64];
    if (w <= 240 && h <= 320) {
        g_disp_w = 240; g_disp_h = 320;
        snprintf(cmd, sizeof(cmd), "/system/bin/wm size reset");
    } else {
        if (w < 240) w = 240; if (w > 480) w = 480;
        if (h < 320) h = 320; if (h > 640) h = 640;
        g_disp_w = w; g_disp_h = h;
        snprintf(cmd, sizeof(cmd), "/system/bin/wm size %dx%d", w, h);
    }
    system(cmd);
}

static int read_exact(FILE *fp, void *buf, size_t n) {
    size_t got = 0;
    uint8_t *p = (uint8_t *)buf;
    while (got < n) {
        size_t r = fread(p + got, 1, n - got, fp);
        if (r == 0) return -1;
        got += r;
    }
    return 0;
}

static void capture_one_frame(void) {
    FILE *fp = popen("/system/bin/screencap", "r");
    if (!fp) return;
    uint32_t hdr[3];
    if (read_exact(fp, hdr, 12) == 0) {
        uint32_t w = hdr[0], h = hdr[1];
        if (w > 0 && h > 0 && w <= 640 && h <= 800) {
            size_t sz = (size_t)w * h * 4;
            uint8_t *rgba = (uint8_t *)malloc(sz);
            if (rgba && read_exact(fp, rgba, sz) == 0) {
                uint8_t *jb = NULL; unsigned long jl = 0;
                if (encode_rgba_to_jpeg(rgba, w, h, 78, &jb, &jl) == 0) {
                    pthread_mutex_lock(&g_frm_mtx);
                    free(g_jpeg);
                    g_jpeg = jb;
                    g_jpeg_len = jl;
                    g_disp_w = (int)w;
                    g_disp_h = (int)h;
                    g_frame_seq++;
                    pthread_cond_broadcast(&g_frm_cv);
                    pthread_mutex_unlock(&g_frm_mtx);
                } else {
                    free(jb);
                }
            }
            free(rgba);
        }
    }
    pclose(fp);
}

static void *capture_thread(void *arg) {
    (void)arg;
    while (g_active) {
        if (g_stream_clients > 0) {
            capture_one_frame();
            usleep(15000);
        } else {
            usleep(100000);
        }
    }
    return NULL;
}

static void url_decode(const char *src, char *dst, int dsz) {
    int j = 0;
    for (int i = 0; src[i] && j + 1 < dsz; i++) {
        if (src[i] == '+') dst[j++] = ' ';
        else if (src[i] == '%' && src[i+1] && src[i+2]) {
            unsigned int v = 0;
            if (sscanf(src + i + 1, "%2x", &v) == 1) { dst[j++] = (char)v; i += 2; }
            else dst[j++] = src[i];
        } else dst[j++] = src[i];
    }
    dst[j] = '\0';
}

static int get_param(const char *qs, const char *key, char *out, int osz) {
    size_t klen = strlen(key);
    const char *p = qs;
    while (p && *p) {
        const char *amp = strchr(p, '&');
        size_t len = amp ? (size_t)(amp - p) : strlen(p);
        if (len > klen + 1 && strncmp(p, key, klen) == 0 && p[klen] == '=') {
            char enc[512];
            size_t vlen = len - klen - 1;
            if (vlen >= sizeof(enc)) vlen = sizeof(enc) - 1;
            memcpy(enc, p + klen + 1, vlen);
            enc[vlen] = '\0';
            url_decode(enc, out, osz);
            return 1;
        }
        p = amp ? amp + 1 : NULL;
    }
    return 0;
}

static void apply_display_size(int w, int h);
static void stop_cloud_server(void);
static const char *CLOUD_HTML =
"<!DOCTYPE html><html><head><meta charset='utf-8'>"
"<meta name='viewport' content='width=device-width,initial-scale=1,maximum-scale=1,user-scalable=no,viewport-fit=cover'>"
"<meta name='mobile-web-app-capable' content='yes'><meta name='theme-color' content='#000'>"
"<title>F50Y Cloud Phone</title><style>"
"*{box-sizing:border-box;margin:0;padding:0;-webkit-tap-highlight-color:transparent;user-select:none}"
"html,body{width:100%;height:100%;background:#000;overflow:hidden;font-family:system-ui,sans-serif;touch-action:none}"
"#stage{position:fixed;inset:0;display:flex;align-items:center;justify-content:center;background:#000}"
"#scr{width:100%;height:100%;object-fit:contain;display:block;touch-action:none}"
"#fab{position:fixed;top:10px;right:10px;z-index:20;display:flex;flex-direction:column;align-items:flex-end;gap:6px}"
"#pill{background:rgba(15,23,42,.72);color:#fff;border:1px solid rgba(255,255,255,.22);border-radius:20px;padding:6px 11px;font-size:13px;font-weight:600;backdrop-filter:blur(8px)}"
"#menu{display:none;flex-direction:column;gap:5px;background:rgba(15,23,42,.92);border:1px solid rgba(255,255,255,.18);border-radius:12px;padding:8px;min-width:158px}"
"#menu.open{display:flex}"
"#menu button{background:#1e293b;color:#f8fafc;border:1px solid #334155;border-radius:8px;padding:8px 10px;font-size:12px;font-weight:600;text-align:left}"
"#menu button.pri{background:#0d9488;border-color:#14b8a6}#menu button.red{background:#991b1b;border-color:#dc2626}"
"#rowNav{display:flex;gap:4px}#rowNav button{flex:1;text-align:center;padding:8px 4px}"
"#kbWrap{position:fixed;left:0;right:0;bottom:0;z-index:25;display:none;background:rgba(15,23,42,.96);padding:8px;gap:6px;border-top:1px solid #334155}"
"#kbWrap.open{display:flex}"
"#kbIn{flex:1;background:#0b1120;color:#fff;border:1px solid #38bdf8;border-radius:8px;padding:8px 10px;font-size:15px;outline:none}"
"#kbSend,#kbClose{background:#2563eb;color:#fff;border:0;border-radius:8px;padding:0 12px;font-weight:600}"
"#kbClose{background:#334155}"
"</style></head><body>"
"<div id='stage'><img id='scr' src='/stream' alt='F50Y'></div>"
"<div id='fab'><button id='pill' onclick='toggleMenu()'>Cloud Menu</button>"
"<div id='menu'>"
"<div id='rowNav'><button onclick=\"sendKey('back')\">Back</button><button onclick=\"sendKey('home')\">Home</button><button onclick=\"sendKey('recents')\">Apps</button></div>"
"<button class='pri' onclick='openKb()'>Keyboard (Your Phone)</button>"
"<button onclick='goFull()'>Fullscreen View</button>"
"<button onclick=\"fitMode('phone')\">Fit 6-inch Phone CPU</button>"
"<button onclick=\"fitMode('wide')\">Wide Mode (480x640)</button>"
"<button onclick=\"fitMode('native')\">Reset F50Y Default Size</button>"
"<button class='red' onclick='stopServer()'>Stop Cloud & Reset</button>"
"</div></div>"
"<div id='kbWrap'><input id='kbIn' placeholder='Type using your phone keyboard...' autocomplete='off' autocorrect='off' autocapitalize='none'>"
"<button id='kbSend' onclick=\"sendKey('enter')\">Enter</button><button id='kbClose' onclick='closeKb()'>X</button></div>"
"<script>"
"const scr=document.getElementById('scr'),menu=document.getElementById('menu'),kbW=document.getElementById('kbWrap'),kb=document.getElementById('kbIn');"
"let imgW=240,imgH=320,down=false,lastT=0;"
"scr.onload=()=>{if(scr.naturalWidth){imgW=scr.naturalWidth;imgH=scr.naturalHeight;}};"
"setInterval(()=>{if(scr.naturalWidth){imgW=scr.naturalWidth;imgH=scr.naturalHeight;}},800);"
"function toggleMenu(){menu.classList.toggle('open');}"
"function goFull(){menu.classList.remove('open');let d=document.documentElement;(d.requestFullscreen||d.webkitRequestFullscreen).call(d);}"
"function fitMode(m){menu.classList.remove('open');let sw=screen.width,sh=screen.height;fetch('/api/display?mode='+m+'&sw='+sw+'&sh='+sh,{method:'POST'});}"
"function stopServer(){fetch('/api/stop',{method:'POST'}).then(()=>{document.body.innerHTML='<h2 style=\"color:#fff;padding:24px\">Cloud stopped & F50Y size reset.</h2>';});}"
"function sendKey(k){fetch('/api/key?k='+k,{method:'POST'});}"
"function openKb(){menu.classList.remove('open');kbW.classList.add('open');kb.value='';kb.focus();}"
"function closeKb(){kb.blur();kbW.classList.remove('open');}"
"let prev='';kb.addEventListener('input',()=>{"
"let v=kb.value;if(v.length>prev.length&&v.startsWith(prev)){let add=v.slice(prev.length);fetch('/api/type',{method:'POST',body:add});}"
"else if(v.length<prev.length){for(let i=0;i<prev.length-v.length;i++)sendKey('del');}"
"else if(v!==prev){fetch('/api/type',{method:'POST',body:v});}"
"prev=v;if(v.length>40){kb.value='';prev='';}});"
"kb.addEventListener('keydown',e=>{if(e.key==='Backspace'&&kb.value===''){e.preventDefault();sendKey('del');}"
"if(e.key==='Enter'){e.preventDefault();sendKey('enter');kb.value='';prev='';}});"
"function mapPt(cx,cy){const r=scr.getBoundingClientRect();const ir=imgW/imgH,br=r.width/r.height;"
"let dw,dh,ox,oy;if(br>ir){dh=r.height;dw=dh*ir;ox=r.left+(r.width-dw)/2;oy=r.top;}else{dw=r.width;dh=dw/ir;ox=r.left;oy=r.top+(r.height-dh)/2;}"
"return [Math.max(0,Math.min(1,(cx-ox)/dw)),Math.max(0,Math.min(1,(cy-oy)/dh))];}"
"function sendPt(t,cx,cy){const [x,y]=mapPt(cx,cy);fetch('/api/touch?t='+t+'&x='+x.toFixed(4)+'&y='+y.toFixed(4),{method:'POST'});}"
"scr.addEventListener('pointerdown',e=>{e.preventDefault();menu.classList.remove('open');down=true;scr.setPointerCapture(e.pointerId);sendPt('d',e.clientX,e.clientY);});"
"scr.addEventListener('pointermove',e=>{if(!down)return;let n=Date.now();if(n-lastT<24)return;lastT=n;sendPt('m',e.clientX,e.clientY);});"
"scr.addEventListener('pointerup',e=>{if(!down)return;down=false;sendPt('u',e.clientX,e.clientY);});"
"scr.addEventListener('pointercancel',e=>{if(down){down=false;sendPt('u',e.clientX,e.clientY);}});"
"</script></body></html>";

static void send_http_text(int fd, int code, const char *ctype, const char *body) {
    char hdr[256];
    int blen = body ? (int)strlen(body) : 0;
    int hlen = snprintf(hdr, sizeof(hdr),
        "HTTP/1.1 %d OK\r\nContent-Type: %s\r\nContent-Length: %d\r\nCache-Control: no-store\r\nConnection: close\r\n\r\n",
        code, ctype, blen);
    send(fd, hdr, hlen, MSG_NOSIGNAL);
    if (blen > 0) send(fd, body, blen, MSG_NOSIGNAL);
}

static void *http_client_worker(void *arg) {
    int fd = (int)(intptr_t)arg;
    char req[4096];
    int r = (int)recv(fd, req, sizeof(req) - 1, 0);
    if (r <= 0) { close(fd); return NULL; }
    req[r] = '\0';

    char method[16] = "", path[512] = "";
    sscanf(req, "%15s %511s", method, path);
    char *qs = strchr(path, '?');
    if (qs) *qs++ = '\0'; else qs = "";

    /* Find body if POST */
    char *body = strstr(req, "\r\n\r\n");
    if (body) body += 4; else body = "";

    if (strcmp(path, "/") == 0) {
        send_http_text(fd, 200, "text/html; charset=utf-8", CLOUD_HTML);
    } else if (strcmp(path, "/frame.jpg") == 0) {
        if (g_stream_clients == 0 || !g_jpeg) capture_one_frame();
        pthread_mutex_lock(&g_frm_mtx);
        if (g_jpeg && g_jpeg_len > 0) {
            char hdr[192];
            int hl = snprintf(hdr, sizeof(hdr),
                "HTTP/1.1 200 OK\r\nContent-Type: image/jpeg\r\nContent-Length: %lu\r\nCache-Control: no-store\r\nConnection: close\r\n\r\n",
                g_jpeg_len);
            send(fd, hdr, hl, MSG_NOSIGNAL);
            send(fd, g_jpeg, g_jpeg_len, MSG_NOSIGNAL);
        } else {
            send_http_text(fd, 503, "text/plain", "No frame");
        }
        pthread_mutex_unlock(&g_frm_mtx);
    } else if (strcmp(path, "/stream") == 0) {
        const char *hdr = "HTTP/1.1 200 OK\r\nContent-Type: multipart/x-mixed-replace; boundary=f50yframe\r\nCache-Control: no-store\r\nConnection: close\r\n\r\n";
        send(fd, hdr, strlen(hdr), MSG_NOSIGNAL);
        __sync_fetch_and_add(&g_stream_clients, 1);
        uint64_t last_seq = 0;
        while (g_active) {
            pthread_mutex_lock(&g_frm_mtx);
            while (g_active && g_frame_seq == last_seq) {
                struct timespec ts;
                clock_gettime(CLOCK_REALTIME, &ts);
                ts.tv_nsec += 250000000L;
                if (ts.tv_nsec >= 1000000000L) { ts.tv_sec++; ts.tv_nsec -= 1000000000L; }
                pthread_cond_timedwait(&g_frm_cv, &g_frm_mtx, &ts);
            }
            if (!g_active || !g_jpeg || g_jpeg_len == 0) {
                pthread_mutex_unlock(&g_frm_mtx);
                if (!g_active) break;
                continue;
            }
            unsigned long jlen = g_jpeg_len;
            uint8_t *copy = (uint8_t *)malloc(jlen);
            if (copy) memcpy(copy, g_jpeg, jlen);
            last_seq = g_frame_seq;
            pthread_mutex_unlock(&g_frm_mtx);

            if (copy) {
                char part[128];
                int pl = snprintf(part, sizeof(part), "--f50yframe\r\nContent-Type: image/jpeg\r\nContent-Length: %lu\r\n\r\n", jlen);
                if (send(fd, part, pl, MSG_NOSIGNAL) <= 0 ||
                    send(fd, copy, jlen, MSG_NOSIGNAL) <= 0 ||
                    send(fd, "\r\n", 2, MSG_NOSIGNAL) <= 0) {
                    free(copy);
                    break;
                }
                free(copy);
            }
        }
        __sync_fetch_and_sub(&g_stream_clients, 1);
    } else if (strcmp(path, "/api/touch") == 0) {
        char ts[8]="u", xs[24]="0.5", ys[24]="0.5";
        get_param(qs, "t", ts, sizeof(ts));
        get_param(qs, "x", xs, sizeof(xs));
        get_param(qs, "y", ys, sizeof(ys));
        send_touch_norm(ts[0], (float)atof(xs), (float)atof(ys));
        send_http_text(fd, 200, "text/plain", "ok");
    } else if (strcmp(path, "/api/key") == 0) {
        char ks[32]="";
        get_param(qs, "k", ks, sizeof(ks));
        if (strcmp(ks, "back") == 0) tap_kbd_key(KEY_BACK, 0);
        else if (strcmp(ks, "home") == 0) tap_kbd_key(KEY_HOMEPAGE, 0);
        else if (strcmp(ks, "recents") == 0) tap_kbd_key(KEY_APPSELECT, 0);
        else if (strcmp(ks, "enter") == 0) tap_kbd_key(KEY_ENTER, 0);
        else if (strcmp(ks, "del") == 0) tap_kbd_key(KEY_BACKSPACE, 0);
        else if (strcmp(ks, "volup") == 0) tap_kbd_key(KEY_VOLUMEUP, 0);
        else if (strcmp(ks, "voldown") == 0) tap_kbd_key(KEY_VOLUMEDOWN, 0);
        send_http_text(fd, 200, "text/plain", "ok");
    } else if (strcmp(path, "/api/type") == 0) {
        type_ascii_text(body);
        send_http_text(fd, 200, "text/plain", "ok");
    } else if (strcmp(path, "/api/display") == 0) {
        char mode[24]="phone", sws[16]="393", shs[16]="873";
        get_param(qs, "mode", mode, sizeof(mode));
        get_param(qs, "sw", sws, sizeof(sws));
        get_param(qs, "sh", shs, sizeof(shs));
        if (strcmp(mode, "native") == 0) apply_display_size(240, 320);
        else if (strcmp(mode, "wide") == 0) apply_display_size(480, 640);
        else {
            float sw = (float)atof(sws), sh = (float)atof(shs);
            if (sw > sh) { float tmp = sw; sw = sh; sh = tmp; }
            float asp = (sh > 0 && sw > 0) ? (sw / sh) : 0.45f;
            int tw = (int)(640.0f * asp + 0.5f);
            tw = (tw + 3) & ~3;
            if (tw < 280) tw = 280;
            if (tw > 480) tw = 480;
            apply_display_size(tw, 640);
        }
        send_http_text(fd, 200, "text/plain", "ok");
    } else if (strcmp(path, "/api/stop") == 0) {
        send_http_text(fd, 200, "text/plain", "stopping");
        g_active = 0;
        apply_display_size(240, 320);
        if (g_http_fd >= 0) { shutdown(g_http_fd, SHUT_RDWR); close(g_http_fd); g_http_fd = -1; }
    } else {
        send_http_text(fd, 404, "text/plain", "not found");
    }
    close(fd);
    return NULL;
}

static void *http_accept_thread(void *arg) {
    (void)arg;
    while (g_active && g_http_fd >= 0) {
        int cfd = accept(g_http_fd, NULL, NULL);
        if (cfd < 0) break;
        pthread_t th;
        pthread_attr_t attr;
        pthread_attr_init(&attr);
        pthread_attr_setdetachstate(&attr, PTHREAD_CREATE_DETACHED);
        pthread_create(&th, &attr, http_client_worker, (void *)(intptr_t)cfd);
        pthread_attr_destroy(&attr);
    }
    return NULL;
}

static void stop_cloud_server(void) {
    pthread_mutex_lock(&g_srv_mtx);
    int was = g_active;
    g_active = 0;
    pthread_mutex_lock(&g_frm_mtx);
    free(g_jpeg);
    g_jpeg = NULL;
    g_jpeg_len = 0;
    pthread_cond_broadcast(&g_frm_cv);
    pthread_mutex_unlock(&g_frm_mtx);
    if (g_http_fd >= 0) {
        shutdown(g_http_fd, SHUT_RDWR);
        close(g_http_fd);
        g_http_fd = -1;
    }
    if (was || g_disp_w != 240 || g_disp_h != 320) {
        apply_display_size(240, 320);
    }
    pthread_mutex_unlock(&g_srv_mtx);
}

static int start_cloud_server(int w, int h) {
    stop_cloud_server();
    pthread_mutex_lock(&g_srv_mtx);
    init_uinput_devices();
    int s = socket(AF_INET, SOCK_STREAM, 0);
    if (s < 0) { pthread_mutex_unlock(&g_srv_mtx); return -1; }
    int one = 1;
    setsockopt(s, SOL_SOCKET, SO_REUSEADDR, &one, sizeof(one));
    struct sockaddr_in sa;
    memset(&sa, 0, sizeof(sa));
    sa.sin_family = AF_INET;
    sa.sin_port = htons(HTTP_PORT);
    sa.sin_addr.s_addr = htonl(INADDR_ANY);
    if (bind(s, (struct sockaddr *)&sa, sizeof(sa)) != 0 || listen(s, 16) != 0) {
        close(s);
        pthread_mutex_unlock(&g_srv_mtx);
        return -2;
    }
    g_http_fd = s;
    g_active = 1;
    apply_display_size(w, h);

    pthread_t th1, th2;
    pthread_attr_t attr;
    pthread_attr_init(&attr);
    pthread_attr_setdetachstate(&attr, PTHREAD_CREATE_DETACHED);
    pthread_create(&th1, &attr, capture_thread, NULL);
    pthread_create(&th2, &attr, http_accept_thread, NULL);
    pthread_attr_destroy(&attr);
    pthread_mutex_unlock(&g_srv_mtx);
    return 0;
}

int main(int argc, char **argv) {
    signal(SIGPIPE, SIG_IGN);
    signal(SIGHUP, SIG_IGN);
    if (argc > 1 && strcmp(argv[1], "--daemon") == 0) {
        if (daemon(0, 0) != 0) return 1;
    }
    int srv = socket(AF_INET, SOCK_STREAM, 0);
    int one = 1;
    setsockopt(srv, SOL_SOCKET, SO_REUSEADDR, &one, sizeof(one));
    struct sockaddr_in sa;
    memset(&sa, 0, sizeof(sa));
    sa.sin_family = AF_INET;
    sa.sin_port = htons(CTRL_PORT);
    sa.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    if (bind(srv, (struct sockaddr *)&sa, sizeof(sa)) != 0 || listen(srv, 4) != 0) {
        return 1;
    }
    for (;;) {
        int cfd = accept(srv, NULL, NULL);
        if (cfd < 0) continue;
        FILE *fp = fdopen(dup(cfd), "r");
        char line[256];
        while (fp && fgets(line, sizeof(line), fp)) {
            size_t ln = strlen(line);
            while (ln > 0 && (line[ln-1] == '\n' || line[ln-1] == '\r')) line[--ln] = '\0';
            char rsp[256];
            if (strcmp(line, "STATUS") == 0) {
                snprintf(rsp, sizeof(rsp), "STATUS|active=%d|port=%d|w=%d|h=%d|clients=%d\n",
                         g_active, HTTP_PORT, g_disp_w, g_disp_h, g_stream_clients);
                send(cfd, rsp, strlen(rsp), MSG_NOSIGNAL);
            } else if (strncmp(line, "START ", 6) == 0) {
                int w = 288, h = 640;
                sscanf(line + 6, "%d %d", &w, &h);
                int rc = start_cloud_server(w, h);
                snprintf(rsp, sizeof(rsp), rc == 0 ? "OK|STARTED %dx%d\n" : "ERR|START %d\n",
                         rc == 0 ? g_disp_w : rc, g_disp_h);
                send(cfd, rsp, strlen(rsp), MSG_NOSIGNAL);
            } else if (strncmp(line, "RESIZE ", 7) == 0) {
                int w = 240, h = 320;
                sscanf(line + 7, "%d %d", &w, &h);
                apply_display_size(w, h);
                snprintf(rsp, sizeof(rsp), "OK|RESIZED %dx%d\n", g_disp_w, g_disp_h);
                send(cfd, rsp, strlen(rsp), MSG_NOSIGNAL);
            } else if (strcmp(line, "STOP") == 0) {
                stop_cloud_server();
                send(cfd, "OK|STOPPED 240x320\n", 19, MSG_NOSIGNAL);
            }
        }
        if (fp) fclose(fp);
        close(cfd);
    }
    return 0;
}
