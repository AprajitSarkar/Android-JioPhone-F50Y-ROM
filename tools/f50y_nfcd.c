/*
 * F50Y Hardware NFC RX/TX Engine (/system/xbin/f50y_nfcd)
 * Uses NXP NQ330 HAL (/system/lib/hw/nfc_nci.pn54x.default.so -> /dev/nq-nci)
 * to support:
 *   - RX Read: Poll Type-A/B/F, T2T NTAG/Ultralight page dump, ISO-DEP NDEF read, UID/ATQA/SAK
 *   - TX Emulate: Custom UID (4/7B) + SAK + Type-4 ISO-DEP NDEF responder over Listen Mode A
 *   - TX Write: Write NDEF TLV onto physical Type-2 tags (0xA2 WRITE) & verify
 * Protocol: TCP 127.0.0.1:18820 line commands (IDLE draws 0mA with HAL closed).
 */

#include <arpa/inet.h>
#include <dlfcn.h>
#include <errno.h>
#include <netinet/in.h>
#include <pthread.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <unistd.h>

#define NFC_PORT 18820

typedef void (nfc_stack_callback_t)(uint8_t event, uint8_t status);
typedef void (nfc_stack_data_callback_t)(uint16_t data_len, uint8_t *p_data);

static void *g_hal = NULL;
static int (*fn_open)(nfc_stack_callback_t *, nfc_stack_data_callback_t *) = NULL;
static int (*fn_write)(uint16_t, const uint8_t *) = NULL;
static int (*fn_core_init)(uint8_t *) = NULL;
static int (*fn_close)(void) = NULL;

static pthread_mutex_t g_mtx = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t g_cv = PTHREAD_COND_INITIALIZER;

static volatile int g_hal_open = 0;
static volatile int g_hal_opened = 0;
static volatile int g_hal_inited = 0;
static volatile int g_mode = 0; /* 0=IDLE, 1=RX, 2=TX, 3=WRITE, 4=DETECT, 5=CLONE_UID, 6=APDU */
static volatile int g_stop_req = 0;
static volatile int g_client_fd = -1;

/* NCI RX queue */
#define QCAP 32
typedef struct {
    uint16_t len;
    uint8_t data[512];
} NciPkt;
static NciPkt g_q[QCAP];
static int g_qh = 0, g_qt = 0, g_qc = 0;
static char g_fw_ver[32] = "NQ330";
static char g_last_err[128] = "";

/* Pending TX emulation state */
static uint8_t g_tx_sak = 0x20;
static uint8_t g_tx_uid[10];
static int g_tx_uid_len = 0;
static uint8_t g_tx_ndef[1024];
static int g_tx_ndef_len = 0;

/* Pending WRITE / CLONE / APDU state */
static uint8_t g_wr_ndef[1024];
static int g_wr_ndef_len = 0;
static uint8_t g_clone_uid[10];
static int g_clone_uid_len = 0;
static uint8_t g_apdu_cmd[260];
static int g_apdu_cmd_len = 0;

static void send_event_line(const char *line) {
    pthread_mutex_lock(&g_mtx);
    int fd = g_client_fd;
    pthread_mutex_unlock(&g_mtx);
    if (fd >= 0) {
        size_t n = strlen(line);
        send(fd, line, n, MSG_NOSIGNAL);
        send(fd, "\n", 1, MSG_NOSIGNAL);
    }
}

static void hal_cback(uint8_t event, uint8_t status) {
    pthread_mutex_lock(&g_mtx);
    if (event == 0 && status == 0) g_hal_opened = 1;
    if (event == 1) { g_hal_open = 0; g_hal_opened = 0; g_hal_inited = 0; }
    if (event == 2 && status == 0) g_hal_inited = 1;
    pthread_cond_broadcast(&g_cv);
    pthread_mutex_unlock(&g_mtx);
}

static void hal_data_cback(uint16_t len, uint8_t *data) {
    if (!data || len == 0 || len > 512) return;
    pthread_mutex_lock(&g_mtx);
    if (g_qc < QCAP) {
        g_q[g_qt].len = len;
        memcpy(g_q[g_qt].data, data, len);
        g_qt = (g_qt + 1) % QCAP;
        g_qc++;
        pthread_cond_broadcast(&g_cv);
    }
    pthread_mutex_unlock(&g_mtx);
}

static void clear_rx_queue(void) {
    pthread_mutex_lock(&g_mtx);
    g_qh = g_qt = g_qc = 0;
    pthread_mutex_unlock(&g_mtx);
}

static int pop_pkt(NciPkt *out, int timeout_ms) {
    struct timespec ts;
    clock_gettime(CLOCK_REALTIME, &ts);
    long nsec = ts.tv_nsec + (long)(timeout_ms % 1000) * 1000000L;
    ts.tv_sec += timeout_ms / 1000 + nsec / 1000000000L;
    ts.tv_nsec = nsec % 1000000000L;

    pthread_mutex_lock(&g_mtx);
    while (g_qc == 0 && !g_stop_req) {
        int rc = pthread_cond_timedwait(&g_cv, &g_mtx, &ts);
        if (rc == ETIMEDOUT) break;
    }
    if (g_qc > 0) {
        *out = g_q[g_qh];
        g_qh = (g_qh + 1) % QCAP;
        g_qc--;
        pthread_mutex_unlock(&g_mtx);
        return 1;
    }
    pthread_mutex_unlock(&g_mtx);
    return 0;
}

static int nci_cmd(const uint8_t *cmd, uint16_t len, NciPkt *rsp, uint8_t expect_gid, uint8_t expect_oid) {
    if (!fn_write) return -1;
    fn_write(len, cmd);
    for (int tries = 0; tries < 25 && !g_stop_req; tries++) {
        NciPkt p;
        if (!pop_pkt(&p, 120)) continue;
        if (p.len >= 3 && (p.data[0] & 0xEF) == (0x40 | (expect_gid & 0x0F)) && p.data[1] == expect_oid) {
            if (rsp) *rsp = p;
            return (p.len >= 4) ? p.data[3] : 0;
        }
    }
    return -2;
}

static int ensure_hal_symbols(void) {
    if (g_hal) return 0;
    g_hal = dlopen("/system/lib/hw/nfc_nci.pn54x.default.so", RTLD_NOW);
    if (!g_hal) {
        snprintf(g_last_err, sizeof(g_last_err), "dlopen failed");
        return -1;
    }
    fn_open = dlsym(g_hal, "phNxpNciHal_open");
    fn_write = dlsym(g_hal, "phNxpNciHal_write");
    fn_core_init = dlsym(g_hal, "phNxpNciHal_core_initialized");
    fn_close = dlsym(g_hal, "phNxpNciHal_close");
    if (!fn_open || !fn_write || !fn_core_init || !fn_close) return -1;
    return 0;
}

static int open_and_init_chip(char *errbuf, int errsz) {
    if (ensure_hal_symbols() != 0) {
        snprintf(errbuf, errsz, "dlopen HAL failed");
        return -1;
    }
    if (g_hal_open) return 0;

    pthread_mutex_lock(&g_mtx);
    g_hal_opened = 0;
    g_hal_inited = 0;
    g_qh = g_qt = g_qc = 0;
    pthread_mutex_unlock(&g_mtx);

    int orc = fn_open(hal_cback, hal_data_cback);
    if (orc != 0) {
        snprintf(errbuf, errsz, "hal_open rc=%d", orc);
        return -2;
    }
    for (int i = 0; i < 80 && !g_hal_opened; i++) usleep(50000);
    if (!g_hal_opened) {
        snprintf(errbuf, errsz, "hal_open timeout");
        return -3;
    }
    g_hal_open = 1;

    NciPkt rsp;
    uint8_t reset[] = {0x20, 0x00, 0x01, 0x00};
    int rrc = nci_cmd(reset, sizeof(reset), &rsp, 0x00, 0x00);
    if (rrc != 0) { snprintf(errbuf, errsz, "CORE_RESET rc=%d", rrc); return -4; }

    uint8_t init[] = {0x20, 0x01, 0x00};
    int irc = nci_cmd(init, sizeof(init), &rsp, 0x00, 0x01);
    if (irc != 0) { snprintf(errbuf, errsz, "CORE_INIT rc=%d", irc); return -5; }
    if (rsp.len >= 28) {
        snprintf(g_fw_ver, sizeof(g_fw_ver), "NQ330(HW%02X/FW%02X.%02X.%02X)",
                 rsp.data[rsp.len - 4], rsp.data[rsp.len - 3],
                 rsp.data[rsp.len - 2], rsp.data[rsp.len - 1]);
    }
    fn_core_init(rsp.data);
    for (int i = 0; i < 60 && !g_hal_inited; i++) usleep(50000);
    clear_rx_queue();
    return 0;
}

static void close_chip(void) {
    if (g_hal_open && fn_close) {
        uint8_t deact[] = {0x21, 0x06, 0x01, 0x00};
        fn_write(sizeof(deact), deact);
        usleep(80000);
        fn_close();
        usleep(120000);
    }
    g_hal_open = 0;
    g_hal_opened = 0;
    g_hal_inited = 0;
}

static void bytes_to_hex(const uint8_t *b, int n, char *out, int out_sz) {
    int p = 0;
    for (int i = 0; i < n && p + 3 <= out_sz; i++) {
        p += snprintf(out + p, out_sz - p, "%02X", b[i]);
    }
    out[p] = '\0';
}

static int hex_to_bytes(const char *hex, uint8_t *out, int max_out) {
    int n = 0;
    size_t len = strlen(hex);
    for (size_t i = 0; i + 1 < len && n < max_out; ) {
        if (hex[i] == ' ' || hex[i] == ':' || hex[i] == '\r' || hex[i] == '\n') { i++; continue; }
        unsigned int v = 0;
        if (sscanf(hex + i, "%2x", &v) != 1) break;
        out[n++] = (uint8_t)v;
        i += 2;
    }
    return n;
}

static void json_escape(const char *in, char *out, int out_sz) {
    int j = 0;
    for (int i = 0; in[i] && j + 6 < out_sz; i++) {
        unsigned char c = (unsigned char)in[i];
        if (c == '"' || c == '\\') { out[j++] = '\\'; out[j++] = c; }
        else if (c == '\n') { out[j++] = '\\'; out[j++] = 'n'; }
        else if (c < 0x20 || c > 0x7E) { out[j++] = '.'; }
        else out[j++] = c;
    }
    out[j] = '\0';
}

static void decode_ndef_summary(const uint8_t *ndef, int nlen, char *out, int out_sz) {
    out[0] = '\0';
    if (nlen < 3) return;
    int hdr = ndef[0];
    int sr = (hdr & 0x10) != 0;
    int il = (hdr & 0x08) != 0;
    int tnf = hdr & 0x07;
    int idx = 1;
    int tlen = ndef[idx++];
    int plen = 0;
    if (sr) { if (idx >= nlen) return; plen = ndef[idx++]; }
    else { if (idx + 3 >= nlen) return; plen = (ndef[idx]<<24)|(ndef[idx+1]<<16)|(ndef[idx+2]<<8)|ndef[idx+3]; idx += 4; }
    int ilen = il ? (idx < nlen ? ndef[idx++] : 0) : 0;
    if (idx + tlen + ilen > nlen) return;
    const uint8_t *type = ndef + idx;
    idx += tlen + ilen;
    if (plen <= 0 || idx >= nlen) return;
    if (idx + plen > nlen) plen = nlen - idx;
    const uint8_t *pay = ndef + idx;

    if (tnf == 0x01 && tlen == 1 && type[0] == 'T' && plen > 1) {
        int lcode = pay[0] & 0x3F;
        if (1 + lcode < plen) {
            char tmp[256];
            int cpy = plen - 1 - lcode;
            if (cpy >= (int)sizeof(tmp)) cpy = sizeof(tmp) - 1;
            memcpy(tmp, pay + 1 + lcode, cpy);
            tmp[cpy] = '\0';
            json_escape(tmp, out, out_sz);
            return;
        }
    } else if (tnf == 0x01 && tlen == 1 && type[0] == 'U' && plen > 1) {
        static const char *prefixes[] = {
            "", "http://www.", "https://www.", "http://", "https://", "tel:", "mailto:",
            "ftp://anonymous:anonymous@", "ftp://ftp.", "ftps://", "sftp://"
        };
        int code = pay[0];
        const char *pre = (code < 11) ? prefixes[code] : "";
        char tmp[280];
        int pn = snprintf(tmp, sizeof(tmp), "%s", pre);
        int cpy = plen - 1;
        if (pn + cpy >= (int)sizeof(tmp)) cpy = (int)sizeof(tmp) - 1 - pn;
        memcpy(tmp + pn, pay + 1, cpy);
        tmp[pn + cpy] = '\0';
        json_escape(tmp, out, out_sz);
        return;
    }
    char raw[192];
    int rp = 0;
    for (int i = 0; i < plen && rp < 180; i++) {
        raw[rp++] = (pay[i] >= 0x20 && pay[i] <= 0x7E) ? (char)pay[i] : '.';
    }
    raw[rp] = '\0';
    json_escape(raw, out, out_sz);
}

static int transceive_data(const uint8_t *tx, int txlen, uint8_t *rx, int max_rx, int timeout_ms) {
    uint8_t pkt[300];
    if (txlen <= 0 || txlen > 255) return -1;
    pkt[0] = 0x00; pkt[1] = 0x00; pkt[2] = (uint8_t)txlen;
    memcpy(pkt + 3, tx, txlen);
    fn_write((uint16_t)(txlen + 3), pkt);

    long elapsed = 0;
    while (elapsed < timeout_ms && !g_stop_req) {
        NciPkt p;
        if (!pop_pkt(&p, 80)) { elapsed += 80; continue; }
        if (p.len >= 4 && p.data[0] == 0x00 && p.data[1] == 0x00) {
            int plen = p.data[2];
            if (plen > p.len - 3) plen = p.len - 3;
            if (plen > max_rx) plen = max_rx;
            memcpy(rx, p.data + 3, plen);
            return plen;
        }
        if (p.len >= 3 && p.data[0] == 0x61 && p.data[1] == 0x06) {
            return -2; /* RF deactivated */
        }
    }
    return -1;
}

static void handle_rx_tag(const NciPkt *act) {
    if (act->len < 10) return;
    uint8_t intf = act->data[4];
    uint8_t proto = act->data[5];
    uint8_t mode = act->data[6];
    int tlen = act->data[9];
    const uint8_t *tp = act->data + 10;
    if (act->len < 10 + tlen) return;

    uint8_t uid[12]; int uid_len = 0;
    uint8_t atqa[2] = {0, 0};
    uint8_t sak = 0;
    const char *tech_str = "NFC";

    if (mode == 0x00 && tlen >= 3) { /* Poll A */
        atqa[0] = tp[0]; atqa[1] = tp[1];
        uid_len = tp[2];
        if (uid_len > 10) uid_len = 10;
        if (3 + uid_len <= tlen) {
            memcpy(uid, tp + 3, uid_len);
            int sl = (3 + uid_len < tlen) ? tp[3 + uid_len] : 0;
            if (sl > 0 && 4 + uid_len < tlen) sak = tp[4 + uid_len];
        }
        if (proto == 0x02) tech_str = "NTAG/Ultralight";
        else if (proto == 0x04) tech_str = "ISO-DEP (T4T)";
        else if (proto == 0x80) {
            if (sak == 0x08) tech_str = "MIFARE Classic 1K";
            else if (sak == 0x18) tech_str = "MIFARE Classic 4K";
            else if (sak == 0x09) tech_str = "MIFARE Mini";
            else tech_str = "MIFARE Classic";
        }
        else if (proto == 0x01) tech_str = "Type1 (Topaz)";
        else tech_str = "TypeA";
    } else if (mode == 0x01 && tlen >= 5) { /* Poll B */
        uid_len = 4; memcpy(uid, tp + 1, 4);
        tech_str = "ISO14443-B";
    } else if (mode == 0x02 && tlen >= 10) { /* Poll F */
        uid_len = 8; memcpy(uid, tp + 2, 8);
        tech_str = "FeliCa (T3T)";
    }

    char ats_hex[128] = "";
    int act_off = 10 + tlen;
    if (act_off + 4 < act->len && proto == 0x04) {
        int alen = act->data[act_off + 3];
        if (alen > 0 && act_off + 4 + alen <= act->len && alen < 60) {
            bytes_to_hex(act->data + act_off + 4, alen, ats_hex, sizeof(ats_hex));
        }
    }

    uint8_t pages[256][4];
    int page_cnt = 0;
    uint8_t ndef_buf[1024];
    int ndef_len = 0;
    char app_hint[64] = "";

    if (proto == 0x02 && intf == 0x01) {
        int max_pg = 48;
        uint8_t gv[1] = {0x60};
        uint8_t gvrx[16];
        int gvrn = transceive_data(gv, 1, gvrx, sizeof(gvrx), 200);
        if (gvrn >= 8 && gvrx[2] == 0x04) {
            uint8_t sz = gvrx[6];
            if (sz == 0x0F) { max_pg = 45; tech_str = "NTAG213"; }
            else if (sz == 0x11) { max_pg = 135; tech_str = "NTAG215"; }
            else if (sz == 0x13) { max_pg = 231; tech_str = "NTAG216"; }
            else if (sz == 0x0B || sz == 0x0E) { max_pg = 41; tech_str = "Ultralight EV1"; }
        }
        for (int pg = 0; pg < max_pg && !g_stop_req; pg += 4) {
            uint8_t cmd[2] = {0x30, (uint8_t)pg};
            uint8_t rx[32];
            int rn = transceive_data(cmd, 2, rx, sizeof(rx), 220);
            if (rn < 16) break;
            if (rn >= 17 && rx[16] != 0x00) break;
            int take = max_pg - pg;
            if (take > 4) take = 4;
            for (int k = 0; k < take && page_cnt < 256; k++) {
                memcpy(pages[page_cnt++], rx + k * 4, 4);
            }
        }
        /* Scan TLV starting page 4 (byte offset 16) */
        if (page_cnt > 4) {
            uint8_t raw[1024];
            int raw_n = 0;
            for (int p = 4; p < page_cnt && raw_n + 4 <= (int)sizeof(raw); p++) {
                memcpy(raw + raw_n, pages[p], 4);
                raw_n += 4;
            }
            for (int i = 0; i < raw_n; ) {
                uint8_t t = raw[i++];
                if (t == 0x00) continue;
                if (t == 0xFE) break;
                if (i >= raw_n) break;
                int l = raw[i++];
                if (l == 0xFF && i + 2 <= raw_n) { l = (raw[i]<<8)|raw[i+1]; i += 2; }
                if (t == 0x03 && l > 0) {
                    ndef_len = (i + l <= raw_n) ? l : (raw_n - i);
                    if (ndef_len > (int)sizeof(ndef_buf)) ndef_len = sizeof(ndef_buf);
                    memcpy(ndef_buf, raw + i, ndef_len);
                    break;
                }
                i += l;
            }
        }
    } else if (proto == 0x04 && intf == 0x02) {
        /* Try Type-4 NDEF APDU read */
        uint8_t sel_app[] = {0x00,0xA4,0x04,0x00,0x07,0xD2,0x76,0x00,0x00,0x85,0x01,0x01,0x00};
        uint8_t rx[260];
        int rn = transceive_data(sel_app, sizeof(sel_app), rx, sizeof(rx), 400);
        if (rn >= 2 && rx[rn-2] == 0x90 && rx[rn-1] == 0x00) {
            uint8_t sel_cc[] = {0x00,0xA4,0x00,0x0C,0x02,0xE1,0x03};
            rn = transceive_data(sel_cc, sizeof(sel_cc), rx, sizeof(rx), 300);
            uint8_t fid[2] = {0xE1, 0x04};
            if (rn >= 2 && rx[rn-2] == 0x90) {
                uint8_t rd_cc[] = {0x00,0xB0,0x00,0x00,0x0F};
                rn = transceive_data(rd_cc, sizeof(rd_cc), rx, sizeof(rx), 300);
                if (rn >= 15) { fid[0] = rx[9]; fid[1] = rx[10]; }
            }
            uint8_t sel_ndef[] = {0x00,0xA4,0x00,0x0C,0x02,fid[0],fid[1]};
            rn = transceive_data(sel_ndef, sizeof(sel_ndef), rx, sizeof(rx), 300);
            if (rn >= 2 && rx[rn-2] == 0x90) {
                uint8_t rd_len[] = {0x00,0xB0,0x00,0x00,0x02};
                rn = transceive_data(rd_len, sizeof(rd_len), rx, sizeof(rx), 300);
                if (rn >= 4 && rx[rn-2] == 0x90) {
                    int nlen = (rx[0]<<8)|rx[1];
                    if (nlen > 0 && nlen < (int)sizeof(ndef_buf)) {
                        int off = 2, got = 0;
                        while (got < nlen && !g_stop_req) {
                            int chunk = nlen - got;
                            if (chunk > 200) chunk = 200;
                            uint8_t rd[] = {0x00,0xB0,(uint8_t)(off>>8),(uint8_t)(off&0xFF),(uint8_t)chunk};
                            rn = transceive_data(rd, sizeof(rd), rx, sizeof(rx), 350);
                            if (rn <= 2) break;
                            int pay = rn - 2;
                            memcpy(ndef_buf + got, rx, pay);
                            got += pay;
                            off += pay;
                        }
                        ndef_len = got;
                    }
                }
            }
        }
        if (ndef_len == 0 && !g_stop_req) {
            uint8_t ppse[] = {0x00,0xA4,0x04,0x00,0x0E,0x32,0x50,0x41,0x59,0x2E,0x53,0x59,0x53,0x2E,0x44,0x44,0x46,0x30,0x31,0x00};
            rn = transceive_data(ppse, sizeof(ppse), rx, sizeof(rx), 300);
            if (rn >= 4 && rx[rn-2] == 0x90 && rx[rn-1] == 0x00) {
                tech_str = "EMV / SmartCard";
                snprintf(app_hint, sizeof(app_hint), "PPSE Applet Detected");
                for (int k = 0; k + 5 < rn - 2; k++) {
                    if (rx[k] == 0xA0 && rx[k+1] == 0x00 && rx[k+2] == 0x00) {
                        if (rx[k+3] == 0x00 && rx[k+4] == 0x03) { snprintf(app_hint, sizeof(app_hint), "EMV Visa"); break; }
                        if (rx[k+3] == 0x00 && rx[k+4] == 0x04) { snprintf(app_hint, sizeof(app_hint), "EMV Mastercard"); break; }
                        if (rx[k+3] == 0x05 && rx[k+4] == 0x24) { snprintf(app_hint, sizeof(app_hint), "EMV RuPay"); break; }
                        if (rx[k+3] == 0x00 && rx[k+4] == 0x65) { snprintf(app_hint, sizeof(app_hint), "EMV JCB"); break; }
                    }
                }
            }
        }
    }

    char uid_hex[32], atqa_hex[8], ndef_hex[2050], ndef_txt[320], pages_hex[4096];
    bytes_to_hex(uid, uid_len, uid_hex, sizeof(uid_hex));
    bytes_to_hex(atqa, 2, atqa_hex, sizeof(atqa_hex));
    bytes_to_hex(ndef_buf, ndef_len, ndef_hex, sizeof(ndef_hex));
    decode_ndef_summary(ndef_buf, ndef_len, ndef_txt, sizeof(ndef_txt));
    pages_hex[0] = '\0';
    int pp = 0;
    for (int i = 0; i < page_cnt && i < 256 && pp + 10 < (int)sizeof(pages_hex); i++) {
        if (i > 0) pages_hex[pp++] = ',';
        pp += snprintf(pages_hex + pp, sizeof(pages_hex) - pp, "%02X%02X%02X%02X",
                       pages[i][0], pages[i][1], pages[i][2], pages[i][3]);
    }
    pages_hex[pp] = '\0';

    char ev[8192];
    snprintf(ev, sizeof(ev),
             "TAG|{\"uid\":\"%s\",\"atqa\":\"%s\",\"sak\":\"%02X\",\"ats\":\"%s\",\"tech\":\"%s\",\"app_hint\":\"%s\",\"proto\":%u,\"pages\":%d,\"ndef_text\":\"%s\",\"ndef_hex\":\"%s\",\"pages_hex\":\"%s\"}",
             uid_hex, atqa_hex, sak, ats_hex, tech_str, app_hint, proto, page_cnt, ndef_txt, ndef_hex, pages_hex);
    send_event_line(ev);
}

static void handle_tx_listen_session(void) {
    /* ISO-DEP Type-4 Tag APDU responder carrying saved/custom NDEF */
    static const uint8_t cc_file[] = {0x00,0x0F, 0x20, 0x00,0xFF, 0x00,0xFF, 0x04,0x06, 0xE1,0x04, 0x04,0x00, 0x00,0x00};
    int sel_file = 0; /* 0=none, 1=CC(E103), 2=NDEF(E104) */
    uint8_t ndef_file[1030];
    ndef_file[0] = (uint8_t)((g_tx_ndef_len >> 8) & 0xFF);
    ndef_file[1] = (uint8_t)(g_tx_ndef_len & 0xFF);
    if (g_tx_ndef_len > 0) memcpy(ndef_file + 2, g_tx_ndef, g_tx_ndef_len);
    int ndef_total = g_tx_ndef_len + 2;

    send_event_line("TX_HIT|Reader connected");
    while (!g_stop_req && g_mode == 2) {
        NciPkt p;
        if (!pop_pkt(&p, 150)) continue;
        if (p.len >= 3 && p.data[0] == 0x61 && p.data[1] == 0x06) {
            /* RF deactivated back to poll/listen -> wait for next tap */
            break;
        }
        if (p.len >= 4 && p.data[0] == 0x00 && p.data[1] == 0x00) {
            int alen = p.data[2];
            if (alen > p.len - 3) alen = p.len - 3;
            const uint8_t *apdu = p.data + 3;
            uint8_t rsp[260];
            int rlen = 0;

            if (alen >= 4 && apdu[1] == 0xA4) { /* SELECT */
                if (alen >= 12 && apdu[2] == 0x04 && apdu[5] == 0xD2 && apdu[6] == 0x76) {
                    sel_file = 0;
                    rsp[rlen++] = 0x90; rsp[rlen++] = 0x00;
                } else if (alen >= 7 && apdu[2] == 0x00 && apdu[5] == 0xE1 && apdu[6] == 0x03) {
                    sel_file = 1;
                    rsp[rlen++] = 0x90; rsp[rlen++] = 0x00;
                } else if (alen >= 7 && apdu[2] == 0x00 && apdu[5] == 0xE1 && apdu[6] == 0x04) {
                    sel_file = 2;
                    rsp[rlen++] = 0x90; rsp[rlen++] = 0x00;
                } else {
                    rsp[rlen++] = 0x6A; rsp[rlen++] = 0x82;
                }
            } else if (alen >= 5 && apdu[1] == 0xB0) { /* READ BINARY */
                int off = (apdu[2] << 8) | apdu[3];
                int le = apdu[4];
                if (le == 0) le = 240;
                const uint8_t *src = (sel_file == 1) ? cc_file : (sel_file == 2 ? ndef_file : NULL);
                int slen = (sel_file == 1) ? (int)sizeof(cc_file) : (sel_file == 2 ? ndef_total : 0);
                if (!src || off >= slen) {
                    rsp[rlen++] = 0x6A; rsp[rlen++] = 0x82;
                } else {
                    int n = slen - off;
                    if (n > le) n = le;
                    if (n > 240) n = 240;
                    memcpy(rsp, src + off, n);
                    rlen = n;
                    rsp[rlen++] = 0x90; rsp[rlen++] = 0x00;
                    if (sel_file == 2 && off >= 2) {
                        send_event_line("TX_HIT|Transmitted NDEF payload to reader!");
                    }
                }
            } else {
                char ahex[128];
                bytes_to_hex(apdu, alen > 60 ? 60 : alen, ahex, sizeof(ahex));
                char msg[192];
                snprintf(msg, sizeof(msg), "TX_HIT|Reader APDU (%dB): %s", alen, ahex);
                send_event_line(msg);
                rsp[rlen++] = 0x6D; rsp[rlen++] = 0x00;
            }
            uint8_t out[265];
            out[0] = 0x00; out[1] = 0x00; out[2] = (uint8_t)rlen;
            memcpy(out + 3, rsp, rlen);
            fn_write((uint16_t)(rlen + 3), out);
        }
    }
}

static void handle_write_tag(const NciPkt *act) {
    if (act->len < 10) return;
    uint8_t intf = act->data[4];
    uint8_t proto = act->data[5];
    if (proto != 0x02 || intf != 0x01) {
        send_event_line("WRITE_ERR|Hold a writable Type-2 tag (NTAG213/215/Ultralight)");
        return;
    }
    uint8_t tlv[1040];
    int p = 0;
    tlv[p++] = 0x03;
    if (g_wr_ndef_len >= 0xFF) {
        tlv[p++] = 0xFF;
        tlv[p++] = (uint8_t)(g_wr_ndef_len >> 8);
        tlv[p++] = (uint8_t)(g_wr_ndef_len & 0xFF);
    } else {
        tlv[p++] = (uint8_t)g_wr_ndef_len;
    }
    memcpy(tlv + p, g_wr_ndef, g_wr_ndef_len);
    p += g_wr_ndef_len;
    tlv[p++] = 0xFE;
    while (p % 4 != 0) tlv[p++] = 0x00;

    int pages_needed = p / 4;
    for (int i = 0; i < pages_needed; i++) {
        uint8_t cmd[6] = {0xA2, (uint8_t)(4 + i), tlv[i*4], tlv[i*4+1], tlv[i*4+2], tlv[i*4+3]};
        uint8_t rx[16];
        int rn = transceive_data(cmd, 6, rx, sizeof(rx), 300);
        if (rn < 1 || (rx[0] != 0x0A && rx[0] != 0x00)) {
            char msg[128];
            snprintf(msg, sizeof(msg), "WRITE_ERR|Failed at page %d (locked or removed)", 4 + i);
            send_event_line(msg);
            return;
        }
    }
    char msg[128];
    snprintf(msg, sizeof(msg), "WRITE_OK|Wrote %d bytes (%d pages) to tag!", g_wr_ndef_len, pages_needed);
    send_event_line(msg);
}

static void handle_detect_reader_session(void) {
    send_event_line("READER_HIT|External NFC Reader Detected!");
    while (!g_stop_req && g_mode == 4) {
        NciPkt p;
        if (!pop_pkt(&p, 150)) continue;
        if (p.len >= 3 && p.data[0] == 0x61 && p.data[1] == 0x06) break;
        if (p.len >= 4 && p.data[0] == 0x00 && p.data[1] == 0x00) {
            int alen = p.data[2];
            if (alen > p.len - 3) alen = p.len - 3;
            char ahex[256];
            bytes_to_hex(p.data + 3, alen > 120 ? 120 : alen, ahex, sizeof(ahex));
            char msg[320];
            snprintf(msg, sizeof(msg), "READER_HIT|APDU %dB: %s", alen, ahex);
            send_event_line(msg);
            uint8_t rsp[5] = {0x00, 0x00, 0x02, 0x6A, 0x82};
            fn_write(sizeof(rsp), rsp);
        }
    }
}

static void handle_clone_uid_tag(const NciPkt *act) {
    if (act->len < 10 || g_clone_uid_len < 4) {
        send_event_line("WRITE_ERR|Invalid clone UID length (need 4 or 7 bytes)");
        return;
    }
    uint8_t intf = act->data[4];
    uint8_t proto = act->data[5];
    uint8_t rx[32];
    if (proto == 0x02 && intf == 0x01) {
        if (g_clone_uid_len == 4) {
            uint8_t bcc0 = g_clone_uid[0] ^ g_clone_uid[1] ^ g_clone_uid[2] ^ g_clone_uid[3];
            uint8_t p0[6] = {0xA2, 0x00, g_clone_uid[0], g_clone_uid[1], g_clone_uid[2], bcc0};
            int rn = transceive_data(p0, 6, rx, sizeof(rx), 300);
            if (rn < 1 || (rx[0] != 0x0A && rx[0] != 0x00)) {
                send_event_line("WRITE_ERR|UID Page 0 write locked (requires Magic/Unlocked Type2 tag)");
                return;
            }
            send_event_line("WRITE_OK|Cloned 4B UID onto Magic Type-2 Page 0!");
        } else {
            uint8_t bcc0 = 0x88 ^ g_clone_uid[0] ^ g_clone_uid[1] ^ g_clone_uid[2];
            uint8_t bcc1 = g_clone_uid[3] ^ g_clone_uid[4] ^ g_clone_uid[5] ^ g_clone_uid[6];
            uint8_t p0[6] = {0xA2, 0x00, g_clone_uid[0], g_clone_uid[1], g_clone_uid[2], bcc0};
            uint8_t p1[6] = {0xA2, 0x01, g_clone_uid[3], g_clone_uid[4], g_clone_uid[5], g_clone_uid[6]};
            uint8_t p2[6] = {0xA2, 0x02, bcc1, 0x48, 0x00, 0x00};
            int r0 = transceive_data(p0, 6, rx, sizeof(rx), 300);
            int r1 = (r0 >= 1) ? transceive_data(p1, 6, rx, sizeof(rx), 300) : -1;
            int r2 = (r1 >= 1) ? transceive_data(p2, 6, rx, sizeof(rx), 300) : -1;
            if (r0 < 1 || r1 < 1 || r2 < 1 || (rx[0] != 0x0A && rx[0] != 0x00)) {
                send_event_line("WRITE_ERR|7B UID pages write locked (requires Magic/Unlocked Type2 tag)");
                return;
            }
            send_event_line("WRITE_OK|Cloned 7B UID onto Magic Type-2 Pages 0-2!");
        }
        return;
    }
    send_event_line("WRITE_ERR|Hold a writable Gen2/Magic Type-2 UID card on back");
}

static void handle_raw_apdu_tag(const NciPkt *act) {
    (void)act;
    if (g_apdu_cmd_len <= 0) {
        send_event_line("WRITE_ERR|Empty APDU command");
        return;
    }
    uint8_t rx[260];
    int rn = transceive_data(g_apdu_cmd, g_apdu_cmd_len, rx, sizeof(rx), 500);
    if (rn <= 0) {
        send_event_line("APDU_RSP|NO_RESPONSE (timeout or unsupported)");
        return;
    }
    char rhex[540];
    bytes_to_hex(rx, rn > 250 ? 250 : rn, rhex, sizeof(rhex));
    char msg[600];
    snprintf(msg, sizeof(msg), "APDU_RSP|%s", rhex);
    send_event_line(msg);
}

static void *rf_worker(void *arg) {
    (void)arg;
    char err[128] = "";
    if (open_and_init_chip(err, sizeof(err)) != 0) {
        char msg[160];
        snprintf(msg, sizeof(msg), "ERR|%s", err[0] ? err : "Failed to open NFC HAL");
        send_event_line(msg);
        close_chip();
        g_mode = 0;
        return NULL;
    }
    if (g_stop_req) goto done;

    if (g_mode == 1 || g_mode == 3 || g_mode == 5 || g_mode == 6) {
        uint8_t map_rx[] = {
            0x21, 0x00, 16, 5,
            0x01, 0x01, 0x01,
            0x02, 0x01, 0x01,
            0x03, 0x01, 0x01,
            0x04, 0x01, 0x02,
            0x80, 0x01, 0x80
        };
        nci_cmd(map_rx, sizeof(map_rx), NULL, 0x01, 0x00);
        uint8_t disc[] = {0x21, 0x03, 7, 3, 0x00, 0x01, 0x01, 0x01, 0x02, 0x01};
        if (nci_cmd(disc, sizeof(disc), NULL, 0x01, 0x03) != 0) {
            send_event_line("ERR|RF discovery start failed");
            goto done;
        }
        if (g_mode == 1) send_event_line("STATE|RX_POLLING");
        else if (g_mode == 3) send_event_line("STATE|WRITE_WAIT");
        else if (g_mode == 5) send_event_line("STATE|CLONE_WAIT");
        else send_event_line("STATE|APDU_WAIT");

        while (!g_stop_req && (g_mode == 1 || g_mode == 3 || g_mode == 5 || g_mode == 6)) {
            NciPkt p;
            if (!pop_pkt(&p, 200)) continue;
            if (p.len >= 6 && p.data[0] == 0x61 && p.data[1] == 0x05) {
                if (g_mode == 1) handle_rx_tag(&p);
                else if (g_mode == 3) handle_write_tag(&p);
                else if (g_mode == 5) handle_clone_uid_tag(&p);
                else handle_raw_apdu_tag(&p);
                /* Restart discovery for next tag tap */
                uint8_t deact_disc[] = {0x21, 0x06, 0x01, 0x03};
                nci_cmd(deact_disc, sizeof(deact_disc), NULL, 0x01, 0x06);
                clear_rx_queue();
                if (g_mode != 1) break;
            }
        }
    } else if (g_mode == 2 || g_mode == 4) {
        int ulen = (g_tx_uid_len == 7 || g_tx_uid_len == 4) ? g_tx_uid_len : 4;
        uint8_t uid[7] = {0x04, 0xF5, 0x0A, 0x01, 0x22, 0x33, 0x44};
        if (g_tx_uid_len == 4 || g_tx_uid_len == 7) memcpy(uid, g_tx_uid, g_tx_uid_len);

        uint8_t c0[] = {0x20, 0x02, 4, 1, 0x30, 1, 0x04};
        uint8_t c1[] = {0x20, 0x02, 4, 1, 0x31, 1, 0x00};
        uint8_t c2[] = {0x20, 0x02, 4, 1, 0x32, 1, g_tx_sak};
        uint8_t c3[16] = {0x20, 0x02, (uint8_t)(3 + ulen), 1, 0x33, (uint8_t)ulen};
        memcpy(c3 + 6, uid, ulen);

        nci_cmd(c0, sizeof(c0), NULL, 0x00, 0x02);
        nci_cmd(c1, sizeof(c1), NULL, 0x00, 0x02);
        nci_cmd(c2, sizeof(c2), NULL, 0x00, 0x02);
        nci_cmd(c3, (uint16_t)(6 + ulen), NULL, 0x00, 0x02);

        /* Route Tech A & ISO-DEP to DH (0x00) */
        uint8_t rt[] = {
            0x21, 0x01, 12, 0x00, 2,
            0x00, 0x03, 0x00, 0x01, 0x00,
            0x01, 0x03, 0x00, 0x01, 0x04
        };
        nci_cmd(rt, sizeof(rt), NULL, 0x01, 0x01);

        uint8_t map_tx[] = {0x21, 0x00, 4, 1, 0x04, 0x02, 0x02};
        nci_cmd(map_tx, sizeof(map_tx), NULL, 0x01, 0x00);

        uint8_t disc[] = {0x21, 0x03, 3, 1, 0x80, 0x01};
        if (nci_cmd(disc, sizeof(disc), NULL, 0x01, 0x03) != 0) {
            send_event_line("ERR|TX Listen Mode start failed");
            goto done;
        }
        char uhex[20];
        bytes_to_hex(uid, ulen, uhex, sizeof(uhex));
        char st[128];
        if (g_mode == 4) {
            send_event_line("STATE|DETECT_LISTEN");
        } else {
            snprintf(st, sizeof(st), "STATE|TX_EMULATE UID=%s SAK=%02X", uhex, g_tx_sak);
            send_event_line(st);
        }

        while (!g_stop_req && (g_mode == 2 || g_mode == 4)) {
            NciPkt p;
            if (!pop_pkt(&p, 200)) continue;
            if (p.len >= 6 && p.data[0] == 0x61 && p.data[1] == 0x05) {
                if (g_mode == 4) handle_detect_reader_session();
                else handle_tx_listen_session();
            }
        }
    }

done:
    close_chip();
    g_mode = 0;
    send_event_line("STATE|IDLE");
    return NULL;
}

static pthread_t g_worker;
static int g_worker_active = 0;

static void stop_worker(void) {
    if (!g_worker_active) return;
    g_stop_req = 1;
    pthread_mutex_lock(&g_mtx);
    pthread_cond_broadcast(&g_cv);
    pthread_mutex_unlock(&g_mtx);
    pthread_join(g_worker, NULL);
    g_worker_active = 0;
    g_stop_req = 0;
    g_mode = 0;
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
    sa.sin_port = htons(NFC_PORT);
    sa.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    if (bind(srv, (struct sockaddr *)&sa, sizeof(sa)) != 0 || listen(srv, 4) != 0) {
        perror("bind/listen");
        return 1;
    }
    printf("f50y_nfcd listening on 127.0.0.1:%d\n", NFC_PORT);
    fflush(stdout);

    for (;;) {
        int cfd = accept(srv, NULL, NULL);
        if (cfd < 0) continue;
        pthread_mutex_lock(&g_mtx);
        g_client_fd = cfd;
        pthread_mutex_unlock(&g_mtx);

        FILE *fp = fdopen(dup(cfd), "r");
        char line[2400];
        while (fp && fgets(line, sizeof(line), fp)) {
            size_t ln = strlen(line);
            while (ln > 0 && (line[ln-1] == '\n' || line[ln-1] == '\r')) line[--ln] = '\0';
            if (strcmp(line, "STATUS") == 0) {
                char msg[128];
                snprintf(msg, sizeof(msg), "STATUS|chip=%s|mode=%d", g_fw_ver, g_mode);
                send_event_line(msg);
            } else if (strcmp(line, "STOP") == 0) {
                stop_worker();
            } else if (strcmp(line, "RX_START") == 0) {
                stop_worker();
                g_mode = 1; g_stop_req = 0;
                pthread_create(&g_worker, NULL, rf_worker, NULL);
                g_worker_active = 1;
            } else if (strncmp(line, "TX_START ", 9) == 0) {
                stop_worker();
                char sak_s[8] = "20", uid_s[32] = "", ndef_s[2100] = "";
                sscanf(line + 9, "%7s %31s %2099s", sak_s, uid_s, ndef_s);
                unsigned int sv = 0x20;
                sscanf(sak_s, "%x", &sv);
                g_tx_sak = (uint8_t)sv;
                g_tx_uid_len = hex_to_bytes(uid_s, g_tx_uid, sizeof(g_tx_uid));
                g_tx_ndef_len = hex_to_bytes(ndef_s, g_tx_ndef, sizeof(g_tx_ndef));
                g_mode = 2; g_stop_req = 0;
                pthread_create(&g_worker, NULL, rf_worker, NULL);
                g_worker_active = 1;
            } else if (strncmp(line, "WRITE_START ", 12) == 0) {
                stop_worker();
                g_wr_ndef_len = hex_to_bytes(line + 12, g_wr_ndef, sizeof(g_wr_ndef));
                g_mode = 3; g_stop_req = 0;
                pthread_create(&g_worker, NULL, rf_worker, NULL);
                g_worker_active = 1;
            } else if (strcmp(line, "DETECT_START") == 0) {
                stop_worker();
                g_mode = 4; g_stop_req = 0;
                pthread_create(&g_worker, NULL, rf_worker, NULL);
                g_worker_active = 1;
            } else if (strncmp(line, "CLONE_UID ", 10) == 0) {
                stop_worker();
                g_clone_uid_len = hex_to_bytes(line + 10, g_clone_uid, sizeof(g_clone_uid));
                g_mode = 5; g_stop_req = 0;
                pthread_create(&g_worker, NULL, rf_worker, NULL);
                g_worker_active = 1;
            } else if (strncmp(line, "APDU_START ", 11) == 0) {
                stop_worker();
                g_apdu_cmd_len = hex_to_bytes(line + 11, g_apdu_cmd, sizeof(g_apdu_cmd));
                g_mode = 6; g_stop_req = 0;
                pthread_create(&g_worker, NULL, rf_worker, NULL);
                g_worker_active = 1;
            }
        }
        if (fp) fclose(fp);
        stop_worker();
        pthread_mutex_lock(&g_mtx);
        g_client_fd = -1;
        pthread_mutex_unlock(&g_mtx);
        close(cfd);
    }
    return 0;
}
