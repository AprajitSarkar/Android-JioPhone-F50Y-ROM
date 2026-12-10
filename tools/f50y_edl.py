#!/usr/bin/env python3
r"""
Custom Pure-Python Qualcomm Sahara + Firehose Tool for LYF JioPhone F50Y.
Uses pyserial OVERLAPPED I/O with PurgeComm skipped on open so buffered HELLO_REQ is never wiped.
"""

import argparse
import json
import os
import re
import struct
import sys
import time
import xml.etree.ElementTree as ET
import serial
import serial.tools.list_ports
import serial.win32 as win32


class NoPurgeSerial(serial.Serial):
    """Windows pyserial wrapper that preserves RX bytes buffered by qcser.sys on connect."""

    def open(self):
        orig_purge = win32.PurgeComm
        win32.PurgeComm = lambda h, flags: True
        try:
            super().open()
        finally:
            win32.PurgeComm = orig_purge


SAHARA_HELLO_REQ = 0x01
SAHARA_HELLO_RSP = 0x02
SAHARA_READ_DATA = 0x03
SAHARA_END_IMAGE_TX = 0x04
SAHARA_DONE_REQ = 0x05
SAHARA_DONE_RSP = 0x06
SAHARA_CMD_READY = 0x0B
SAHARA_SWITCH_MODE = 0x0C
SAHARA_CMD_EXEC = 0x0D
SAHARA_CMD_EXEC_RSP = 0x0E
SAHARA_CMD_EXEC_DATA = 0x0F
SAHARA_READ_DATA_64 = 0x12

SAHARA_MODE_IMAGE_TX_PENDING = 0x00
SAHARA_MODE_COMMAND = 0x03

EXEC_NAMES = {
    0x01: "SERIAL_NUM",
    0x02: "MSM_HW_ID",
    0x03: "OEM_PK_HASH",
    0x07: "SBL_SW_VER",
}

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_PROG = os.path.join(ROOT_DIR, "firmware", "000940e100000100_e59c064e19c13b2c_FHPRG.bin")
BACKUP_DIR = os.path.join(ROOT_DIR, "backup")


def read_exact(ser: serial.Serial, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        chunk = ser.read(n - len(buf))
        if not chunk:
            raise TimeoutError(f"Timed out waiting for {n} bytes (got {len(buf)} bytes: {bytes(buf[:32]).hex()})")
        buf.extend(chunk)
    return bytes(buf)


def read_pkt(ser: serial.Serial) -> tuple[int, bytes]:
    hdr = read_exact(ser, 8)
    cmd, length = struct.unpack("<II", hdr)
    if length < 8 or length > 65536:
        raise ValueError(f"Bad Sahara packet header cmd=0x{cmd:08x} len={length} raw={hdr.hex()}")
    body = read_exact(ser, length - 8) if length > 8 else b""
    return cmd, hdr + body


def _list_9008_ports() -> list[str]:
    out = []
    for p in serial.tools.list_ports.comports():
        desc = (p.description or "").upper()
        hwid = (p.hwid or "").upper()
        if ("VID_05C6&PID_9008" in hwid) or ("9008" in desc):
            out.append(p.device)
    return out


def open_9008(port: str | None, wait_s: float, require_replug: bool = True) -> serial.Serial:
    t0 = time.time()

    def _matches() -> str | None:
        if port:
            for p in serial.tools.list_ports.comports():
                if p.device.upper() == port.upper():
                    return p.device
            return None
        ports = _list_9008_ports()
        return ports[0] if ports else None

    if wait_s > 0:
        if require_replug and _matches():
            print("9008 already present; waiting for unplug/re-enter 9008...", flush=True)
            while time.time() - t0 < wait_s:
                if not _matches():
                    break
                time.sleep(0.05)
        target = _matches()
        if not target:
            while time.time() - t0 < wait_s:
                target = _matches()
                if target:
                    break
                time.sleep(0.015)
    else:
        target = _matches()

    if not target:
        raise TimeoutError(f"Qualcomm 9008 port not found ({port or 'auto'})")

    ser = None
    for _ in range(35):
        try:
            ser = NoPurgeSerial(port=target, baudrate=115200, timeout=3.0, write_timeout=15.0, xonxoff=False, dsrdtr=True, rtscts=True)
            break
        except serial.SerialException:
            time.sleep(0.03)
    if ser is None:
        ser = NoPurgeSerial(port=target, baudrate=115200, timeout=3.0, write_timeout=15.0, xonxoff=False, dsrdtr=True, rtscts=True)
    print(f"Connected to {target}", flush=True)
    return ser


def sahara_hello(ser: serial.Serial, req_mode: int, allow_direct: bool = True) -> tuple[int, int, int, int]:
    old_to = ser.timeout
    ser.timeout = 1.5 if allow_direct else 3.0
    try:
        cmd, pkt = read_pkt(ser)
    except TimeoutError:
        ser.timeout = old_to
        if not allow_direct:
            raise
        print("No queued HELLO_REQ; sending HELLO_RSP directly...", flush=True)
        rsp = struct.pack("<12I", SAHARA_HELLO_RSP, 48, 2, 1, 0, req_mode, 0, 0, 0, 0, 0, 0)
        ser.write(rsp)
        ser.flush()
        return 2, 1, 0, 0
    ser.timeout = old_to
    if cmd != SAHARA_HELLO_REQ or len(pkt) != 48:
        raise RuntimeError(f"Expected SAHARA_HELLO_REQ(0x01,48B), got cmd=0x{cmd:02x} len={len(pkt)} raw={pkt[:32].hex()}")
    _, _, ver, ver_min, max_cmd_len, cur_mode, *_ = struct.unpack("<12I", pkt)
    print(f"Sahara HELLO: ver={ver} min={ver_min} max_cmd={max_cmd_len} cur_mode={cur_mode}", flush=True)
    rsp = struct.pack("<12I", SAHARA_HELLO_RSP, 48, ver, ver_min, 0, req_mode, 0, 0, 0, 0, 0, 0)
    ser.write(rsp)
    ser.flush()
    return ver, ver_min, max_cmd_len, cur_mode


def probe_cmd_mode(port: str | None, wait_s: float) -> None:
    ser = open_9008(port, wait_s, require_replug=(wait_s > 0))
    try:
        _, _, _, cur_mode = sahara_hello(ser, SAHARA_MODE_COMMAND, allow_direct=True)
        if cur_mode != SAHARA_MODE_COMMAND:
            cmd, pkt = read_pkt(ser)
            if cmd != SAHARA_CMD_READY:
                raise RuntimeError(f"Expected SAHARA_CMD_READY(0x0B), got cmd=0x{cmd:02x} raw={pkt.hex()}")

        for cid, cname in EXEC_NAMES.items():
            ser.write(struct.pack("<3I", SAHARA_CMD_EXEC, 12, cid))
            ser.flush()
            cmd, pkt = read_pkt(ser)
            if cmd != SAHARA_CMD_EXEC_RSP or len(pkt) < 16:
                print(f"  {cname:12s}: unexpected cmd=0x{cmd:02x} raw={pkt.hex()}")
                continue
            _, _, ret_cid, data_len = struct.unpack("<4I", pkt[:16])
            ser.write(struct.pack("<3I", SAHARA_CMD_EXEC_DATA, 12, ret_cid))
            ser.flush()
            data = read_exact(ser, data_len)
            print(f"  {cname:12s} [{data_len}B]: {data.hex()}", flush=True)

        ser.write(struct.pack("<3I", SAHARA_SWITCH_MODE, 12, SAHARA_MODE_IMAGE_TX_PENDING))
        ser.flush()
        try:
            cmd, pkt = read_pkt(ser)
            print(f"Post-switch: cmd=0x{cmd:02x} len={len(pkt)}", flush=True)
        except TimeoutError:
            pass
    finally:
        ser.close()


def _parse_attrs(attr_str: str) -> dict[str, str]:
    return dict(re.findall(r'([A-Za-z0-9_:-]+)="([^"]*)"', attr_str))


class FirehoseClient:
    def __init__(self, ser: serial.Serial):
        self.ser = ser
        self.rx_buf = bytearray()
        self.sector_size = 512
        self.max_payload_to = 1048576
        self.max_payload_from = 4096

    def _read_chunk(self, timeout_s: float = 5.0) -> bytes:
        self.ser.timeout = timeout_s
        chunk = self.ser.read(max(4096, self.ser.in_waiting or 0))
        if not chunk:
            raise TimeoutError("Firehose read timed out")
        return chunk

    def read_xml_events(self, timeout_s: float = 8.0) -> tuple[str, dict, list[str]]:
        logs = []
        t0 = time.time()
        while True:
            while True:
                idx_start = self.rx_buf.find(b"<?xml")
                idx_data = self.rx_buf.find(b"<data")
                if idx_start < 0 or (idx_data >= 0 and idx_data < idx_start):
                    idx_start = idx_data
                if idx_start > 0:
                    del self.rx_buf[:idx_start]
                idx_end = self.rx_buf.find(b"</data>")
                if idx_start >= 0 and idx_end >= 0:
                    end_pos = idx_end + len(b"</data>")
                    xml_bytes = bytes(self.rx_buf[:end_pos])
                    del self.rx_buf[:end_pos]
                    xml_str = xml_bytes.decode("utf-8", errors="replace").strip()
                    try:
                        root = ET.fromstring(xml_str)
                        log_el = root.find("log")
                        if log_el is not None:
                            logs.append(log_el.attrib.get("value", ""))
                            continue
                        rsp_el = root.find("response")
                        if rsp_el is not None:
                            return rsp_el.attrib.get("value", ""), dict(rsp_el.attrib), logs
                    except ET.ParseError:
                        m_log = re.search(r'<log\b[^>]*\bvalue="([^"]*)"', xml_str)
                        if m_log and "<response" not in xml_str:
                            logs.append(m_log.group(1))
                            continue
                        m_rsp = re.search(r'<response\b([^/>]+)/?>', xml_str)
                        if m_rsp:
                            attrs = _parse_attrs(m_rsp.group(1))
                            return attrs.get("value", ""), attrs, logs
                break
            if time.time() - t0 > timeout_s:
                raise TimeoutError(f"Firehose XML timeout; rx_buf={bytes(self.rx_buf[:200])!r}")
            self.rx_buf.extend(self._read_chunk(timeout_s=min(2.0, timeout_s)))

    def send_xml(self, inner_xml: str, timeout_s: float = 8.0) -> tuple[str, dict, list[str]]:
        pkt = f'<?xml version="1.0" encoding="UTF-8" ?><data>{inner_xml}</data>'.encode("utf-8")
        self.ser.write(pkt)
        self.ser.flush()
        return self.read_xml_events(timeout_s=timeout_s)

    def read_raw_bytes(self, total_bytes: int) -> bytes:
        out = bytearray()
        if self.rx_buf:
            take = min(total_bytes, len(self.rx_buf))
            out.extend(self.rx_buf[:take])
            del self.rx_buf[:take]
        self.ser.timeout = 8.0
        while len(out) < total_bytes:
            need = total_bytes - len(out)
            chunk = self.ser.read(min(need, 131072))
            if not chunk:
                raise TimeoutError(f"Firehose raw read timed out at {len(out)}/{total_bytes} bytes")
            out.extend(chunk)
        return bytes(out)

    def configure(self) -> None:
        val, attrs, logs = self.send_xml(
            '<configure MemoryName="emmc" Verbose="0" AlwaysValidate="0" '
            'MaxDigestTableSizeInBytes="8192" MaxPayloadSizeToTargetInBytes="1048576" '
            'ZlpAwareHost="1" SkipStorageInit="0" />',
            timeout_s=8.0,
        )
        for lg in logs:
            if lg:
                print(f"  [FH] {lg}", flush=True)
        if "MaxPayloadSizeToTargetInBytes" in attrs:
            self.max_payload_to = int(attrs["MaxPayloadSizeToTargetInBytes"])
        if "MaxPayloadSizeFromTargetInBytes" in attrs:
            self.max_payload_from = int(attrs["MaxPayloadSizeFromTargetInBytes"])
        print(f"Firehose configure: {val} (maxTo={self.max_payload_to}, maxFrom={self.max_payload_from})", flush=True)
        if val != "ACK":
            val2, attrs2, logs2 = self.send_xml(
                f'<configure MemoryName="emmc" Verbose="0" AlwaysValidate="0" '
                f'MaxDigestTableSizeInBytes="8192" MaxPayloadSizeToTargetInBytes="{self.max_payload_to}" '
                f'ZlpAwareHost="1" SkipStorageInit="0" />',
                timeout_s=8.0,
            )
            for lg in logs2:
                if lg:
                    print(f"  [FH] {lg}", flush=True)
            print(f"Firehose configure retry: {val2} {attrs2}", flush=True)
            if val2 != "ACK":
                raise RuntimeError(f"Firehose configure failed: {val2} {attrs2}")

    def get_storage_info(self) -> list[str]:
        val, attrs, logs = self.send_xml('<getstorageinfo physical_partition_number="0" />', timeout_s=6.0)
        for lg in logs:
            print(f"  [Storage] {lg}", flush=True)
        print(f"  getstorageinfo -> {val} {attrs}", flush=True)
        return logs

    def read_sectors_mem(self, start_sector: int, num_sectors: int) -> bytes:
        val, attrs, logs = self.send_xml(
            f'<read SECTOR_SIZE_IN_BYTES="{self.sector_size}" '
            f'num_partition_sectors="{num_sectors}" '
            f'physical_partition_number="0" '
            f'start_sector="{start_sector}" />',
            timeout_s=10.0,
        )
        if val != "ACK" or attrs.get("rawmode", "").lower() != "true":
            raise RuntimeError(f"Firehose read rejected: {val} {attrs} logs={logs}")
        data = self.read_raw_bytes(num_sectors * self.sector_size)
        val2, attrs2, logs2 = self.read_xml_events(timeout_s=10.0)
        if val2 != "ACK":
            raise RuntimeError(f"Firehose read trailer failed: {val2} {attrs2} {logs2}")
        return data

    def dump_partition(self, start_sector: int, num_sectors: int, out_path: str, chunk_sectors: int = 2048) -> None:
        total_bytes = num_sectors * self.sector_size
        done_sectors = 0
        t0 = time.time()
        last_pct = -10
        with open(out_path, "wb") as f:
            while done_sectors < num_sectors:
                n = min(chunk_sectors, num_sectors - done_sectors)
                val, attrs, logs = self.send_xml(
                    f'<read SECTOR_SIZE_IN_BYTES="{self.sector_size}" '
                    f'num_partition_sectors="{n}" '
                    f'physical_partition_number="0" '
                    f'start_sector="{start_sector + done_sectors}" />',
                    timeout_s=10.0,
                )
                if val != "ACK" or attrs.get("rawmode", "").lower() != "true":
                    raise RuntimeError(f"Firehose read rejected: {val} {attrs} logs={logs}")
                need_bytes = n * self.sector_size
                if self.rx_buf:
                    take = min(need_bytes, len(self.rx_buf))
                    f.write(self.rx_buf[:take])
                    del self.rx_buf[:take]
                    need_bytes -= take
                self.ser.timeout = 8.0
                while need_bytes > 0:
                    c = self.ser.read(min(need_bytes, 131072))
                    if not c:
                        raise TimeoutError(f"Stream stalled at sector {start_sector + done_sectors}")
                    f.write(c)
                    need_bytes -= len(c)
                val2, attrs2, logs2 = self.read_xml_events(timeout_s=10.0)
                if val2 != "ACK":
                    raise RuntimeError(f"Firehose read trailer failed: {val2} {attrs2} {logs2}")
                done_sectors += n
                done_bytes = done_sectors * self.sector_size
                if total_bytes >= 2 * 1024 * 1024:
                    pct = (done_bytes * 100) // total_bytes
                    if pct >= last_pct + 20 or done_sectors == num_sectors:
                        last_pct = pct
                        rate = (done_bytes / (1024 * 1024)) / max(0.01, time.time() - t0)
                        print(f"    {done_bytes // (1024 * 1024)}/{total_bytes // (1024 * 1024)} MB ({pct}%) {rate:.2f} MB/s", flush=True)

    def program_bytes(self, start_sector: int, data: bytes, chunk_sectors: int = 512, label: str = "image") -> str:
        """Write bytes aligned to 512-byte sectors via Firehose <program> and return SHA-256 of written payload."""
        import hashlib
        rem = len(data) % self.sector_size
        if rem:
            data = data + (b"\x00" * (self.sector_size - rem))
        total_bytes = len(data)
        num_sectors = total_bytes // self.sector_size
        done_sectors = 0
        t0 = time.time()
        last_pct = -10
        # Send each <program> payload in ONE contiguous WriteFile call <= max_payload_to (ZlpAwareHost=1)
        max_sectors_per_xfer = max(1, min(chunk_sectors, self.max_payload_to // self.sector_size))
        self.ser.write_timeout = 30.0
        while done_sectors < num_sectors:
            n = min(max_sectors_per_xfer, num_sectors - done_sectors)
            val, attrs, logs = self.send_xml(
                f'<program SECTOR_SIZE_IN_BYTES="{self.sector_size}" '
                f'num_partition_sectors="{n}" '
                f'physical_partition_number="0" '
                f'start_sector="{start_sector + done_sectors}" />',
                timeout_s=15.0,
            )
            if val != "ACK" or attrs.get("rawmode", "").lower() != "true":
                raise RuntimeError(f"Firehose program rejected at sector {start_sector + done_sectors}: {val} {attrs} logs={logs}")
            off = done_sectors * self.sector_size
            end = off + n * self.sector_size
            chunk = data[off:end]
            written = self.ser.write(chunk)
            if written != len(chunk):
                raise IOError(f"Short USB write at sector {start_sector + done_sectors}: {written}/{len(chunk)}")
            self.ser.flush()
            val2, attrs2, logs2 = self.read_xml_events(timeout_s=20.0)
            if val2 != "ACK":
                raise RuntimeError(f"Firehose program trailer failed for {label}: {val2} {attrs2} {logs2}")
            done_sectors += n
            done_bytes = done_sectors * self.sector_size
            if total_bytes >= 512 * 1024:
                pct = (done_bytes * 100) // total_bytes
                if pct >= last_pct + 20 or done_sectors == num_sectors:
                    last_pct = pct
                    rate = (done_bytes / (1024 * 1024)) / max(0.01, time.time() - t0)
                    print(f"    [{label}] {done_bytes // (1024 * 1024)}/{total_bytes // (1024 * 1024)} MB ({pct}%) {rate:.2f} MB/s", flush=True)
        return hashlib.sha256(data).hexdigest()

    def verify_sectors_sha256(self, start_sector: int, num_sectors: int, expected_sha256: str, chunk_sectors: int = 2048) -> None:
        import hashlib
        h = hashlib.sha256()
        done_sectors = 0
        while done_sectors < num_sectors:
            n = min(chunk_sectors, num_sectors - done_sectors)
            chunk = self.read_sectors_mem(start_sector + done_sectors, n)
            h.update(chunk)
            done_sectors += n
        got = h.hexdigest()
        if got != expected_sha256:
            raise RuntimeError(f"Readback SHA-256 mismatch! expected={expected_sha256} got={got}")
        print(f"    [VERIFY OK] SHA-256={got}", flush=True)

    def reset_device(self) -> None:
        try:
            val, attrs, logs = self.send_xml('<power value="reset" />', timeout_s=4.0)
            print(f"Firehose power reset -> {val} {attrs}", flush=True)
        except Exception as exc:
            # Target frequently drops USB immediately upon executing reset
            print(f"Firehose reset sent ({exc})", flush=True)


def connect_firehose(port: str | None, wait_s: float, prog_path: str) -> tuple[serial.Serial, FirehoseClient]:
    with open(prog_path, "rb") as f:
        prog = f.read()

    ser = open_9008(port, wait_s, require_replug=(wait_s > 0))
    ser.timeout = 0.8
    hdr = ser.read(8)
    if hdr.startswith(b"<?xml") or b"<data" in hdr:
        fh = FirehoseClient(ser)
        fh.rx_buf.extend(hdr)
        fh.configure()
        return ser, fh
    is_sahara_hello = (len(hdr) == 8 and struct.unpack("<II", hdr) == (SAHARA_HELLO_REQ, 48))
    if not is_sahara_hello:
        # Firehose may already be running silently or mid-read stream on COM port; drain & probe <nop />
        ser.timeout = 0.25
        for _ in range(32):
            stale = ser.read(65536)
            if not stale:
                break
        try:
            fh = FirehoseClient(ser)
            val, _, _ = fh.send_xml("<nop />", timeout_s=1.2)
            if val == "ACK":
                print("Firehose already active on port.", flush=True)
                fh.configure()
                return ser, fh
        except Exception:
            pass
    if len(hdr) == 0:
        ser.timeout = 3.5
        hdr = read_exact(ser, 8)
    elif len(hdr) < 8:
        ser.timeout = 4.0
        hdr = hdr + read_exact(ser, 8 - len(hdr))
    ser.timeout = 4.0

    cmd, length = struct.unpack("<II", hdr)
    if length < 8 or length > 65536:
        raise ValueError(f"Bad Sahara header cmd=0x{cmd:08x} len={length} raw={hdr.hex()}")
    pkt = hdr + (read_exact(ser, length - 8) if length > 8 else b"")
    if cmd != SAHARA_HELLO_REQ or len(pkt) != 48:
        raise RuntimeError(f"Expected SAHARA_HELLO_REQ(0x01,48B), got cmd=0x{cmd:02x} len={len(pkt)} raw={pkt[:32].hex()}")

    _, _, ver, ver_min, max_cmd_len, cur_mode, *_ = struct.unpack("<12I", pkt)
    print(f"Sahara HELLO: ver={ver} min={ver_min} max_cmd={max_cmd_len} cur_mode={cur_mode}", flush=True)
    rsp = struct.pack("<12I", SAHARA_HELLO_RSP, 48, ver, ver_min, 0, SAHARA_MODE_IMAGE_TX_PENDING, 1, 2, 3, 4, 5, 6)
    ser.write(rsp)
    ser.flush()

    t_up = time.time()
    sent_bytes = 0
    while True:
        cmd, pkt = read_pkt(ser)

        if cmd == SAHARA_HELLO_REQ:
            _, _, ver, ver_min, max_cmd_len, cur_mode, *_ = struct.unpack("<12I", pkt)
            rsp = struct.pack("<12I", SAHARA_HELLO_RSP, 48, ver, ver_min, 0, SAHARA_MODE_IMAGE_TX_PENDING, 1, 2, 3, 4, 5, 6)
            ser.write(rsp)
            ser.flush()
        elif cmd in (SAHARA_READ_DATA, SAHARA_READ_DATA_64):
            if cmd == SAHARA_READ_DATA:
                _, _, img_id, off, dlen = struct.unpack("<5I", pkt[:20])
            else:
                _, _, img_id, off, dlen = struct.unpack("<2I3Q", pkt[:32])
            chunk = prog[off : off + dlen]
            if len(chunk) < dlen:
                chunk += b"\xFF" * (dlen - len(chunk))
            wrote = 0
            for pos in range(0, len(chunk), 4096):
                piece = chunk[pos : pos + 4096]
                wrote += ser.write(piece)
            print(f"  Sahara READ_DATA{'64' if cmd == SAHARA_READ_DATA_64 else ''}: img=0x{img_id:02x} off=0x{off:06x} len=0x{dlen:x} wrote={wrote}", flush=True)
            sent_bytes += wrote
        elif cmd == SAHARA_END_IMAGE_TX:
            _, _, img_id, status = struct.unpack("<4I", pkt[:16])
            print(f"Sahara END_IMAGE_TX: img=0x{img_id:02x} status=0x{status:02x} ({sent_bytes} B in {time.time()-t_up:.2f}s)", flush=True)
            if status != 0:
                raise RuntimeError(f"Sahara rejected programmer with status=0x{status:02x}")
            ser.write(struct.pack("<2I", SAHARA_DONE_REQ, 8))
            ser.flush()
            dcmd, dpkt = read_pkt(ser)
            print(f"Sahara DONE_RSP: cmd=0x{dcmd:02x} raw={dpkt.hex()}", flush=True)
            break
        else:
            raise RuntimeError(f"Unexpected Sahara cmd=0x{cmd:02x} raw={pkt.hex()}")

    time.sleep(1.0)
    # FHPRG may take ~1s or briefly reset USB / emit startup <log> banner; retry once if handle resets
    for attempt in range(3):
        try:
            fh = FirehoseClient(ser)
            # Drain any unsolicited startup <log> packets cleanly without crashing if none arrive
            old_to = ser.timeout
            ser.timeout = 0.4
            banner = ser.read(4096)
            ser.timeout = old_to
            if banner:
                fh.rx_buf.extend(banner)
            fh.configure()
            return ser, fh
        except (serial.SerialException, OSError):
            if attempt == 2 or not wait_s:
                raise
            try:
                ser.close()
            except Exception:
                pass
            time.sleep(0.8)
            ser = open_9008(port, min(15.0, wait_s), require_replug=False)
    raise RuntimeError("Unreachable")


def parse_gpt(gpt_bytes: bytes) -> list[dict]:
    if len(gpt_bytes) < 512 * 34:
        raise ValueError("GPT dump too short")
    hdr = gpt_bytes[512:1024]
    if hdr[:8] != b"EFI PART":
        raise RuntimeError(f"Missing EFI PART signature: {hdr[:16].hex()}")
    part_lba, num_entries, entry_sz = struct.unpack_from("<QII", hdr, 72)
    off = part_lba * 512
    parts = []
    for i in range(num_entries):
        ent = gpt_bytes[off + i * entry_sz : off + (i + 1) * entry_sz]
        if len(ent) < 128 or ent[:16] == b"\x00" * 16:
            continue
        first_lba, last_lba, flags = struct.unpack_from("<QQQ", ent, 32)
        name = ent[56:128].decode("utf-16-le", errors="ignore").rstrip("\x00")
        sectors = last_lba - first_lba + 1
        parts.append(
            {
                "index": i,
                "name": name,
                "start": first_lba,
                "end": last_lba,
                "sectors": sectors,
                "bytes": sectors * 512,
                "flags": f"0x{flags:x}",
            }
        )
    return parts


def cmd_gpt(port: str | None, wait_s: float, prog_path: str) -> None:
    os.makedirs(BACKUP_DIR, exist_ok=True)
    ser, fh = connect_firehose(port, wait_s, prog_path)
    try:
        fh.get_storage_info()
        gpt_raw = fh.read_sectors_mem(0, 34)
        with open(os.path.join(BACKUP_DIR, "gpt_main0.bin"), "wb") as f:
            f.write(gpt_raw)
        parts = parse_gpt(gpt_raw)
        with open(os.path.join(BACKUP_DIR, "partitions.json"), "w", encoding="utf-8") as f:
            json.dump(parts, f, indent=2)
        print(f"\nFound {len(parts)} GPT partitions (saved to {BACKUP_DIR}):")
        for p in parts:
            mb = p["bytes"] / (1024 * 1024)
            print(f"  {p['index']:2d}: {p['name']:18s} start={p['start']:8d} sectors={p['sectors']:8d} ({mb:7.2f} MB)")
    finally:
        ser.close()


def cmd_dump(port: str | None, wait_s: float, prog_path: str, names: list[str]) -> None:
    os.makedirs(BACKUP_DIR, exist_ok=True)
    ser, fh = connect_firehose(port, wait_s, prog_path)
    try:
        fh.get_storage_info()
        gpt_raw = fh.read_sectors_mem(0, 34)
        with open(os.path.join(BACKUP_DIR, "gpt_main0.bin"), "wb") as f:
            f.write(gpt_raw)
        parts = parse_gpt(gpt_raw)
        with open(os.path.join(BACKUP_DIR, "partitions.json"), "w", encoding="utf-8") as f:
            json.dump(parts, f, indent=2)
        print(f"\nFound {len(parts)} GPT partitions:", flush=True)
        for p in parts:
            print(f"  {p['index']:2d}: {p['name']:18s} start={p['start']:8d} sectors={p['sectors']:8d} ({p['bytes']/(1024*1024):7.2f} MB)")

        by_name = {p["name"].lower(): p for p in parts}
        if names == ["ALL"]:
            targets = parts
        elif names in (["CORE"], ["ALL_OS"]):
            # Critical firmware/boot/ID partitions in priority order
            prio = [
                "devinfo", "config", "keystore", "misc", "sec", "fsc", "ssd",
                "ddr", "modemst1", "modemst2", "fsg", "aboot", "abootbak",
                "sbl1", "sbl1bak", "rpm", "rpmbak", "tz", "tzbak", "pad",
                "boot", "recovery", "splash", "persist", "oem", "modem",
            ]
            if names == ["ALL_OS"]:
                prio.append("system")
            targets = [by_name[n.lower()] for n in prio if n.lower() in by_name]
        else:
            targets = []
            for n in names:
                if n.lower() not in by_name:
                    raise ValueError(f"Unknown partition '{n}'. Available: {[p['name'] for p in parts]}")
                targets.append(by_name[n.lower()])

        for p in targets:
            out_file = os.path.join(BACKUP_DIR, f"{p['name']}.img")
            if os.path.exists(out_file) and os.path.getsize(out_file) == p["bytes"]:
                print(f"Skipping {p['name']} (already backed up: {p['bytes']} B)", flush=True)
                continue
            mb = p["bytes"] / (1024 * 1024)
            print(f"Dumping {p['name']} ({mb:.2f} MB, start={p['start']}, n={p['sectors']}) -> {out_file}", flush=True)
            fh.dump_partition(p["start"], p["sectors"], out_file)
    finally:
        ser.close()


PROTECTED_PARTITIONS = {
    "modemst1", "modemst2", "fsg", "fsc", "ssd",
    "sbl1", "sbl1bak", "tz", "tzbak", "rpm", "rpmbak",
    "aboot", "abootbak", "sec", "ddr",
}


def cmd_flash(port: str | None, wait_s: float, prog_path: str, part_name: str, img_path: str, reset_after: bool, skip_verify: bool) -> None:
    if part_name.lower() in PROTECTED_PARTITIONS:
        raise SystemExit(f"REFUSED: '{part_name}' is a critical modem/bootloader/EFS partition and cannot be flashed by this command.")
    if not os.path.exists(img_path):
        raise SystemExit(f"Image not found: {img_path}")
    with open(img_path, "rb") as f:
        payload = f.read()
    ser, fh = connect_firehose(port, wait_s, prog_path)
    try:
        fh.get_storage_info()
        gpt_raw = fh.read_sectors_mem(0, 34)
        parts = parse_gpt(gpt_raw)
        by_name = {p["name"].lower(): p for p in parts}
        p = by_name.get(part_name.lower())
        if not p:
            raise SystemExit(f"Unknown partition '{part_name}'. Available: {[x['name'] for x in parts]}")
        if len(payload) > p["bytes"]:
            raise SystemExit(f"Image too large for '{p['name']}': {len(payload)} B > {p['bytes']} B")
        num_sectors = (len(payload) + fh.sector_size - 1) // fh.sector_size
        print(f"Flashing {img_path} ({len(payload)} B = {num_sectors} sectors) -> {p['name']} (start={p['start']})", flush=True)
        sha = fh.program_bytes(p["start"], payload, label=p["name"])
        if not skip_verify:
            print(f"Verifying {p['name']} readback ({num_sectors} sectors)...", flush=True)
            fh.verify_sectors_sha256(p["start"], num_sectors, sha)
        if reset_after:
            fh.reset_device()
    finally:
        ser.close()


def cmd_reboot(port: str | None, wait_s: float, prog_path: str) -> None:
    ser, fh = connect_firehose(port, wait_s, prog_path)
    try:
        fh.reset_device()
    finally:
        ser.close()


def main() -> None:
    ap = argparse.ArgumentParser(description="LYF F50Y Qualcomm Sahara/Firehose tool")
    ap.add_argument("--port", default=None, help="QDLoader 9008 COM port (default: auto-detect)")
    ap.add_argument("--wait", type=float, default=0.0, help="Seconds to wait for fresh 9008 connect")
    ap.add_argument("--prog", default=DEFAULT_PROG, help="Signed Firehose programmer path")
    sub = ap.add_subparsers(dest="action", required=True)
    sub.add_parser("probe")
    sub.add_parser("gpt")
    p_dump = sub.add_parser("dump")
    p_dump.add_argument("parts", nargs="+", help="Partition names (or CORE / ALL)")
    p_flash = sub.add_parser("flash")
    p_flash.add_argument("part", help="Target partition name (e.g. boot, recovery, system)")
    p_flash.add_argument("image", help="Local image file path")
    p_flash.add_argument("--reset", action="store_true", help="Reboot device immediately after verify")
    p_flash.add_argument("--no-verify", action="store_true", help="Skip readback SHA-256 check")
    sub.add_parser("reboot")
    args = ap.parse_args()

    if args.action == "probe":
        probe_cmd_mode(args.port, args.wait)
    elif args.action == "gpt":
        cmd_gpt(args.port, args.wait, args.prog)
    elif args.action == "dump":
        cmd_dump(args.port, args.wait, args.prog, args.parts)
    elif args.action == "flash":
        cmd_flash(args.port, args.wait, args.prog, args.part, args.image, args.reset, args.no_verify)
    elif args.action == "reboot":
        cmd_reboot(args.port, args.wait, args.prog)


if __name__ == "__main__":
    main()
