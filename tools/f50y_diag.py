#!/usr/bin/env python3
"""
Pure-Python Qualcomm Diag (HDLC / NV_READ_F / NV_WRITE_F / EFS2 Sync) tool for LYF F50Y (MSM8909).

Reads and restores device NV items (such as factory IMEI NV 550, BT MAC NV 447, and WLAN MAC NV 4678)
over Qualcomm HS-USB Diagnostics (05C6:901D / 9091 / 900E) without external QPST tools.
"""

import argparse
import os
import re
import struct
import subprocess
import sys
import time

try:
    import serial
    import serial.tools.list_ports
except ImportError:
    serial = None

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DIAG_CMD_VERNO = 0x00
DIAG_CMD_NV_READ = 0x26
DIAG_CMD_NV_WRITE = 0x27
DIAG_CMD_MODE = 0x29
DIAG_CMD_SPC = 0x41
DIAG_CMD_SUBSYS = 0x4B
DIAG_SUBSYS_EFS = 0x13
EFS2_DIAG_SYNC_NO_WAIT = 0x0030

NV_STATUS_NAMES = {
    0: "NV_DONE_S (OK)",
    1: "NV_BUSY_S",
    2: "NV_BADCMD_S",
    3: "NV_FULL_S",
    4: "NV_FAIL_S",
    5: "NV_NOTACTIVE_S (UNWRITTEN)",
    6: "NV_BADPARM_S",
    7: "NV_READONLY_S (OTP/LOCKED)",
    8: "NV_BADTG_S",
    9: "NV_NOMEM_S",
    10: "NV_NOTALLOC_S",
}


def find_adb() -> str:
    for p in (r"C:\adb\adb.exe", os.path.join(os.environ.get("LOCALAPPDATA", ""), r"Android\Sdk\platform-tools\adb.exe")):
        if p and os.path.isfile(p):
            return p
    return "adb"


def find_f50y_serial(adb: str) -> str:
    pref = os.environ.get("F50Y_SERIAL", "").strip()
    out = subprocess.run([adb, "devices", "-l"], capture_output=True, text=True, timeout=5).stdout
    cands = []
    for line in out.splitlines()[1:]:
        parts = line.split()
        if len(parts) >= 2 and parts[1] == "device":
            if pref and parts[0] == pref:
                return parts[0]
            if "F50Y" in line or re.fullmatch(r"[0-9a-f]{8}", parts[0]):
                cands.append(parts[0])
    if len(cands) == 1:
        return cands[0]
    raise RuntimeError(f"Could not uniquely identify live F50Y ADB device (found={cands})")


def crc16_x25(data: bytes) -> int:
    crc = 0xFFFF
    for b in data:
        crc ^= b
        for _ in range(8):
            if crc & 1:
                crc = (crc >> 1) ^ 0x8408
            else:
                crc >>= 1
    return crc ^ 0xFFFF


def hdlc_encode(payload: bytes) -> bytes:
    crc = crc16_x25(payload)
    raw = payload + struct.pack("<H", crc)
    out = bytearray(b"\x7e")
    for b in raw:
        if b in (0x7D, 0x7E):
            out.append(0x7D)
            out.append(b ^ 0x20)
        else:
            out.append(b)
    out.append(0x7E)
    return bytes(out)


def hdlc_decode(frame: bytes) -> bytes:
    unesc = bytearray()
    esc = False
    for b in frame:
        if b == 0x7E:
            continue
        if esc:
            unesc.append(b ^ 0x20)
            esc = False
        elif b == 0x7D:
            esc = True
        else:
            unesc.append(b)
    if len(unesc) < 3:
        raise ValueError(f"Short Diag frame ({len(unesc)} B): {bytes(unesc).hex()}")
    body, rx_crc = bytes(unesc[:-2]), struct.unpack_from("<H", unesc, len(unesc) - 2)[0]
    calc = crc16_x25(body)
    if rx_crc != calc:
        raise ValueError(f"Diag CRC mismatch: rx=0x{rx_crc:04x} != calc=0x{calc:04x}")
    return body


def luhn_check(imei: str) -> bool:
    if not re.fullmatch(r"\d{15}", imei):
        return False
    total = 0
    for idx, ch in enumerate(imei[:-1]):
        d = int(ch)
        if idx % 2 == 1:
            d *= 2
            if d > 9:
                d = d // 10 + d % 10
        total += d
    chk = (10 - (total % 10)) % 10
    return chk == int(imei[-1])


def encode_imei_nv(imei: str) -> bytes:
    if not luhn_check(imei):
        raise ValueError(f"Invalid 15-digit Luhn IMEI: {imei!r}")
    out = bytearray([0x08, (int(imei[0]) << 4) | 0x0A])
    for i in range(1, 15, 2):
        lo = int(imei[i])
        hi = int(imei[i + 1])
        out.append((hi << 4) | lo)
    return bytes(out)


def decode_imei_nv(data: bytes) -> str:
    if len(data) < 9:
        return ""
    ln = data[0]
    if ln == 0:
        return "0"
    digits = []
    if (data[1] & 0x0F) == 0x0A:
        digits.append(str((data[1] >> 4) & 0x0F))
        for b in data[2:9]:
            digits.append(str(b & 0x0F))
            digits.append(str((b >> 4) & 0x0F))
        return "".join(digits[:15])
    return f"RAW:{data[:9].hex()}"


def parse_mac(mac_str: str) -> bytes:
    hx = re.sub(r"[^0-9A-Fa-f]", "", mac_str)
    if len(hx) != 12:
        raise ValueError(f"Invalid MAC address: {mac_str!r}")
    return bytes.fromhex(hx)


def find_diag_port() -> str | None:
    if serial is None:
        raise RuntimeError("pyserial is required (pip install pyserial)")
    for p in serial.tools.list_ports.comports():
        hwid = (p.hwid or "").upper()
        desc = (p.description or "").upper()
        if "05C6" in hwid and ("DIAG" in desc or any(pid in hwid for pid in ("901D", "9091", "900E", "903A"))):
            if "QDLOADER 9008" not in desc:
                return p.device
    return None


def enable_usb_diag(adb: str, serial_id: str, timeout_s: float = 20.0) -> str:
    port = find_diag_port()
    if port:
        return port
    cur = subprocess.run([adb, "-s", serial_id, "shell", "getprop sys.usb.config"], capture_output=True, text=True, timeout=5).stdout.strip()
    print(f"[{serial_id}] Current sys.usb.config={cur!r}; switching to diag,adb (05C6:901D)...", flush=True)
    subprocess.run([adb, "-s", serial_id, "shell", "setprop sys.usb.config diag,adb"], check=True, timeout=8)
    t0 = time.time()
    while time.time() - t0 < timeout_s:
        port = find_diag_port()
        if port:
            time.sleep(0.5)
            return port
        time.sleep(0.5)
    raise TimeoutError("Timed out waiting for Qualcomm HS-USB Diagnostics COM port after enabling diag,adb")


class DiagClient:
    def __init__(self, port: str, baudrate: int = 115200, timeout: float = 2.0):
        if serial is None:
            raise RuntimeError("pyserial is required")
        self.ser = serial.Serial(port=port, baudrate=baudrate, timeout=timeout, write_timeout=timeout)
        self.ser.reset_input_buffer()

    def close(self) -> None:
        self.ser.close()

    def transact(self, payload: bytes, expected_cmd: int | None = None, timeout: float = 2.5) -> bytes:
        pkt = hdlc_encode(payload)
        self.ser.reset_input_buffer()
        self.ser.write(pkt)
        self.ser.flush()
        buf = bytearray()
        deadline = time.time() + timeout
        while time.time() < deadline:
            chunk = self.ser.read(self.ser.in_waiting or 1)
            if not chunk:
                continue
            buf.extend(chunk)
            while b"\x7e" in buf:
                pos = buf.index(0x7E)
                frame = bytes(buf[:pos])
                del buf[: pos + 1]
                if len(frame) < 3:
                    continue
                try:
                    body = hdlc_decode(frame)
                except Exception:
                    continue
                if expected_cmd is None or body[0] == expected_cmd:
                    return body
        raise TimeoutError(f"No Diag response for cmd 0x{payload[0]:02x}")

    def send_spc(self, spc: str = "000000") -> bool:
        resp = self.transact(bytes([DIAG_CMD_SPC]) + spc.encode("ascii")[:6].ljust(6, b"0"), expected_cmd=DIAG_CMD_SPC)
        return len(resp) >= 2 and resp[1] == 1

    def nv_read(self, item: int) -> tuple[int, bytes]:
        req = struct.pack("<BH", DIAG_CMD_NV_READ, item) + b"\x00" * 130
        resp = self.transact(req, expected_cmd=DIAG_CMD_NV_READ)
        if len(resp) < 133:
            raise ValueError(f"Unexpected NV_READ length {len(resp)}: {resp.hex()}")
        stat = struct.unpack_from("<H", resp, 131)[0]
        return stat, resp[3:131]

    def nv_write(self, item: int, data: bytes) -> tuple[int, bytes]:
        if len(data) > 128:
            raise ValueError("NV payload max 128 bytes")
        req = struct.pack("<BH", DIAG_CMD_NV_WRITE, item) + data.ljust(128, b"\x00") + b"\x00\x00"
        resp = self.transact(req, expected_cmd=DIAG_CMD_NV_WRITE)
        if len(resp) < 133:
            raise ValueError(f"Unexpected NV_WRITE length {len(resp)}: {resp.hex()}")
        stat = struct.unpack_from("<H", resp, 131)[0]
        return stat, resp[3:131]

    def efs_sync(self) -> tuple[int, int]:
        # EFS2_DIAG_SYNC_NO_WAIT (subsys 0x13, subcmd 0x0030): seq_num(u16) + path("/\0")
        req = struct.pack("<BBHH", DIAG_CMD_SUBSYS, DIAG_SUBSYS_EFS, EFS2_DIAG_SYNC_NO_WAIT, 1) + b"/\x00"
        resp = self.transact(req, expected_cmd=DIAG_CMD_SUBSYS)
        if len(resp) >= 14:
            _cmd, _sub, _scmd, _seq, sync_token, err = struct.unpack_from("<BBHHII", resp, 0)
            return sync_token, err
        return 0, -1


def main() -> None:
    ap = argparse.ArgumentParser(description="F50Y Qualcomm Diag NV Reader & Factory IMEI/MAC Restorer")
    ap.add_argument("--port", help="Explicit Diag COM port (auto-detected if omitted)")
    ap.add_argument("--read", action="store_true", help="Read version, NV 550 (IMEI), NV 447 (BT), NV 4678 (WLAN)")
    ap.add_argument("--restore-imei", help="Restore 15-digit Luhn-verified IMEI to NV 550")
    ap.add_argument("--restore-mac", help="Restore 12-hex Wi-Fi/BT MAC (e.g. AABBCCDDEEFF)")
    ap.add_argument("--restore-usb", action="store_true", help="Switch USB back to mtp,adb when finished")
    args = ap.parse_args()

    adb = find_adb()
    serial_id = None
    port = args.port or find_diag_port()
    if not port:
        serial_id = find_f50y_serial(adb)
        port = enable_usb_diag(adb, serial_id)
    print(f"[DIAG] Connected on {port}", flush=True)

    dc = DiagClient(port)
    try:
        ver = dc.transact(bytes([DIAG_CMD_VERNO]), expected_cmd=DIAG_CMD_VERNO)
        print("Version :", repr(ver[1:].rstrip(b"\x00").decode("ascii", "replace")))
        spc_ok = dc.send_spc("000000")
        print("SPC 000000:", "ACCEPTED" if spc_ok else "REJECTED")

        for item, label in ((550, "IMEI (NV 550)"), (447, "BT MAC (NV 447)"), (4678, "WLAN MAC (NV 4678)")):
            st, raw = dc.nv_read(item)
            extra = f" -> IMEI={decode_imei_nv(raw)}" if item == 550 else f" -> hex={raw[:8].hex()}"
            print(f"READ {label:20s}: stat={st} ({NV_STATUS_NAMES.get(st, '?')}){extra}")

        if args.restore_imei:
            bcd = encode_imei_nv(args.restore_imei)
            st, _ = dc.nv_write(550, bcd)
            print(f"WRITE IMEI NV 550 ({args.restore_imei}, bcd={bcd.hex()}): stat={st} ({NV_STATUS_NAMES.get(st, '?')})")
            st_chk, raw_chk = dc.nv_read(550)
            print(f"VERIFY IMEI NV 550  : stat={st_chk} decoded={decode_imei_nv(raw_chk)} raw={raw_chk[:9].hex()}")

        if args.restore_mac:
            mac_bytes = parse_mac(args.restore_mac)
            bt_lsb = mac_bytes[::-1]
            st_bt, _ = dc.nv_write(447, bt_lsb)
            print(f"WRITE BT NV 447 ({mac_bytes.hex(':')}): stat={st_bt} ({NV_STATUS_NAMES.get(st_bt, '?')})")
            st_wl, _ = dc.nv_write(4678, mac_bytes)
            print(f"WRITE WLAN NV 4678 ({mac_bytes.hex(':')}): stat={st_wl} ({NV_STATUS_NAMES.get(st_wl, '?')})")

        if args.restore_imei or args.restore_mac:
            try:
                tok, err = dc.efs_sync()
                print(f"EFS Sync (EFS2_DIAG_SYNC_NO_WAIT): token={tok} errno={err}")
            except Exception as e:
                print("EFS Sync note:", e)
    finally:
        dc.close()

    if args.restore_usb and serial_id:
        subprocess.run([adb, "-s", serial_id, "shell", "setprop sys.usb.config mtp,adb"], check=False, timeout=8)


if __name__ == "__main__":
    main()
