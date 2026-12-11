import os
import struct

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
with open(os.path.join(ROOT_DIR, "backup", "aboot.img"), "rb") as f:
    d = f.read()

conds = ["eq", "ne", "cs", "cc", "mi", "pl", "vs", "vc", "hi", "ls", "ge", "lt", "gt", "le", "", "nv"]

def dump_arm(start, end):
    for off in range(start, end, 4):
        w, = struct.unpack_from("<I", d, off)
        c = conds[(w >> 28) & 0xF]
        desc = f"raw 0x{w:08x}"
        if (w & 0x0F000000) == 0x0B000000:
            simm = w & 0xFFFFFF
            if simm & 0x800000:
                simm -= 0x1000000
            desc = f"bl{c:2s}   0x{off + 8 + (simm << 2):05x}"
        elif (w & 0x0F000000) == 0x0A000000:
            simm = w & 0xFFFFFF
            if simm & 0x800000:
                simm -= 0x1000000
            desc = f"b{c:2s}    0x{off + 8 + (simm << 2):05x}"
        elif (w & 0x0F5F0000) == 0x051F0000:
            u = (w >> 23) & 1
            rd = (w >> 12) & 0xF
            imm12 = w & 0xFFF
            pool = off + 8 + (imm12 if u else -imm12)
            pv = struct.unpack_from("<i", d, pool)[0] if pool + 4 <= len(d) else 0
            desc = f"ldr{c:2s}  r{rd}, [pc, #{imm12 if u else -imm12}] ; pool@0x{pool:05x}=0x{pv & 0xFFFFFFFF:08x}"
        elif (w & 0x0FE00000) == 0x00800000 and not (w & (1 << 25)):
            rd = (w >> 12) & 0xF
            rn = (w >> 16) & 0xF
            rm = w & 0xF
            extra = ""
            if rn == 15 or rm == 15:
                # Try resolving previous LDR to rd or rn/rm
                other = rm if rn == 15 else rn
                for back in (off - 4, off - 8, off - 12):
                    bw, = struct.unpack_from("<I", d, back)
                    if (bw & 0x0F5F0000) == 0x051F0000 and ((bw >> 12) & 0xF) == other:
                        bu = (bw >> 23) & 1
                        bimm = bw & 0xFFF
                        bpool = back + 8 + (bimm if bu else -bimm)
                        bpv, = struct.unpack_from("<i", d, bpool)
                        tgt = off + 8 + bpv
                        if 0x4d800 <= tgt < len(d):
                            s = d[tgt : tgt + 56].split(b"\x00", 1)[0]
                            if len(s) >= 2 and all(32 <= ch < 127 or ch == 10 for ch in s[:4]):
                                extra = f" ; -> {s!r}"
                        break
            desc = f"add{c:2s}  r{rd}, r{rn}, r{rm}{extra}"
        elif (w & 0x0D000000) == 0x05000000 and not (w & (1 << 25)):
            rn = (w >> 16) & 0xF
            rd = (w >> 12) & 0xF
            imm12 = w & 0xFFF
            u = "" if ((w >> 23) & 1) else "-"
            op = "ldr" if ((w >> 20) & 1) else "str"
            b = "b" if ((w >> 22) & 1) else ""
            desc = f"{op}{b}{c:2s} r{rd}, [r{rn}, #{u}{imm12}]"
        elif (w & 0x0FE00000) in (0x03A00000, 0x03500000, 0x01A00000, 0x01500000):
            op_map = {0x03A00000: "mov", 0x03500000: "cmp", 0x01A00000: "mov", 0x01500000: "cmp"}
            op = op_map[w & 0x0FE00000]
            rd = (w >> 12) & 0xF
            rn = (w >> 16) & 0xF
            if w & 0x02000000:
                rot = ((w >> 8) & 0xF) * 2
                imm = w & 0xFF
                val = ((imm >> rot) | (imm << (32 - rot))) & 0xFFFFFFFF if rot else imm
                reg = rn if op == "cmp" else rd
                desc = f"{op}{c:2s}  r{reg}, #0x{val:x}"
            else:
                rm = w & 0xF
                reg = rn if op == "cmp" else rd
                desc = f"{op}{c:2s}  r{reg}, r{rm}"
        elif (w & 0x0FFF0000) == 0x012FFF10:
            desc = f"bx{c:2s}   r{w & 0xF}"
        elif (w & 0x0FFF0000) == 0x092D0000:
            desc = f"push  0x{w & 0xFFFF:04x}"
        elif (w & 0x0FFF0000) == 0x08BD0000:
            desc = f"pop   0x{w & 0xFFFF:04x}"
        print(f"0x{off:05x}: {desc}")

print("=== Boot verification block 0x274c0..0x275b0 ===")
dump_arm(0x274c0, 0x275b0)
