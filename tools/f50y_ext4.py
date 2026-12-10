#!/usr/bin/env python3
"""
Pure-Python read-only EXT4 image inspector & extractor (no FUSE/mount/external tools required).
Supports ext4 extents (depth 0..5), indirect block pointers, linear & htree directories, fast/block symlinks.
"""

import argparse
import os
import posixpath
import re
import stat
import struct
import sys

EXT4_SUPER_MAGIC = 0xEF53
EXT4_EXTENTS_FL = 0x00080000
EXT4_INLINE_DATA_FL = 0x10000000
INCOMPAT_64BIT = 0x0080


class Ext4Image:
    def __init__(self, path: str):
        self.path = path
        self.f = open(path, "rb")
        self.f.seek(1024)
        sb = self.f.read(1024)
        if len(sb) < 1024:
            raise ValueError("Truncated superblock")
        (
            self.inodes_count,
            self.blocks_count_lo,
            _,
            _,
            _,
            self.first_data_block,
            log_block_size,
            _,
            self.blocks_per_group,
            _,
            self.inodes_per_group,
        ) = struct.unpack_from("<11I", sb, 0)
        magic, = struct.unpack_from("<H", sb, 0x38)
        if magic != EXT4_SUPER_MAGIC:
            raise ValueError(f"Not an ext2/3/4 image (magic=0x{magic:04x})")
        self.block_size = 1024 << log_block_size
        self.rev_level, = struct.unpack_from("<I", sb, 0x4C)
        self.first_ino, self.inode_size = struct.unpack_from("<IH", sb, 0x54)
        self.feat_compat, self.feat_incompat, self.feat_ro = struct.unpack_from("<3I", sb, 0x5C)
        desc_sz, = struct.unpack_from("<H", sb, 0xFE)
        self.desc_size = desc_sz if (self.feat_incompat & INCOMPAT_64BIT) and desc_sz >= 32 else 32
        hi_blocks, = struct.unpack_from("<I", sb, 0x150) if (self.feat_incompat & INCOMPAT_64BIT) else (0,)
        self.blocks_count = self.blocks_count_lo | (hi_blocks << 32)
        self.num_groups = (self.blocks_count + self.blocks_per_group - 1) // self.blocks_per_group
        self.gdt_offset = (1 if self.block_size > 1024 else 2) * self.block_size
        self.f.seek(self.gdt_offset)
        self.gdt = self.f.read(self.num_groups * self.desc_size)

    def close(self) -> None:
        self.f.close()

    def _read_block(self, blk: int) -> bytes:
        if blk == 0:
            return b"\x00" * self.block_size
        self.f.seek(blk * self.block_size)
        data = self.f.read(self.block_size)
        if len(data) < self.block_size:
            raise EOFError(f"Block {blk} at offset {blk * self.block_size} is past EOF (dump incomplete?)")
        return data

    def _inode_table_block(self, grp: int) -> int:
        off = grp * self.desc_size
        lo, = struct.unpack_from("<I", self.gdt, off + 8)
        hi = 0
        if self.desc_size >= 64:
            hi, = struct.unpack_from("<I", self.gdt, off + 40)
        return lo | (hi << 32)

    def read_inode(self, ino: int) -> dict:
        if ino < 1 or ino > self.inodes_count:
            raise KeyError(f"Invalid inode {ino}")
        grp = (ino - 1) // self.inodes_per_group
        idx = (ino - 1) % self.inodes_per_group
        itbl_blk = self._inode_table_block(grp)
        byte_off = itbl_blk * self.block_size + idx * self.inode_size
        self.f.seek(byte_off)
        raw = self.f.read(self.inode_size)
        mode, uid_lo, size_lo, atime, ctime, mtime, dtime, gid_lo, links = struct.unpack_from(
            "<HHIIIIIHH", raw, 0
        )
        flags, = struct.unpack_from("<I", raw, 0x20)
        i_block = raw[0x28:0x64]
        size_hi, = struct.unpack_from("<I", raw, 0x6C) if not stat.S_ISDIR(mode) else (0,)
        uid_hi, gid_hi = struct.unpack_from("<HH", raw, 0x78)
        return {
            "ino": ino,
            "mode": mode,
            "uid": uid_lo | (uid_hi << 16),
            "gid": gid_lo | (gid_hi << 16),
            "size": size_lo | (size_hi << 32),
            "mtime": mtime,
            "links": links,
            "flags": flags,
            "i_block": i_block,
        }

    def _collect_extent_blocks(self, hdr_and_nodes: bytes, total_blocks: int) -> dict[int, int]:
        magic, entries, _max_e, depth, _gen = struct.unpack_from("<HHHHI", hdr_and_nodes, 0)
        if magic != 0xF30A:
            raise ValueError(f"Bad extent magic 0x{magic:04x}")
        mapping: dict[int, int] = {}
        if depth == 0:
            for i in range(entries):
                ee_block, ee_len, ee_start_hi, ee_start_lo = struct.unpack_from(
                    "<IHHI", hdr_and_nodes, 12 + i * 12
                )
                # Unwritten extents have high bit of ee_len set (>32768) -> treat as zero sparse
                uninit = ee_len > 32768
                real_len = ee_len - 32768 if uninit else ee_len
                phys = ee_start_lo | (ee_start_hi << 32)
                for k in range(real_len):
                    if ee_block + k < total_blocks and not uninit:
                        mapping[ee_block + k] = phys + k
        else:
            for i in range(entries):
                _ei_block, ei_leaf_lo, ei_leaf_hi, _unused = struct.unpack_from(
                    "<IIHH", hdr_and_nodes, 12 + i * 12
                )
                child = self._read_block(ei_leaf_lo | (ei_leaf_hi << 32))
                mapping.update(self._collect_extent_blocks(child, total_blocks))
        return mapping

    def _collect_indirect_blocks(self, i_block: bytes, total_blocks: int) -> dict[int, int]:
        ptrs = struct.unpack_from("<15I", i_block, 0)
        ppb = self.block_size // 4
        mapping: dict[int, int] = {}
        for i in range(min(12, total_blocks)):
            if ptrs[i]:
                mapping[i] = ptrs[i]
        idx = 12
        if idx < total_blocks and ptrs[12]:
            blk1 = struct.unpack(f"<{ppb}I", self._read_block(ptrs[12]))
            for p in blk1:
                if idx >= total_blocks:
                    break
                if p:
                    mapping[idx] = p
                idx += 1
        elif idx < total_blocks:
            idx += ppb
        if idx < total_blocks and ptrs[13]:
            blk2 = struct.unpack(f"<{ppb}I", self._read_block(ptrs[13]))
            for p1 in blk2:
                if idx >= total_blocks:
                    break
                if p1:
                    sub = struct.unpack(f"<{ppb}I", self._read_block(p1))
                    for p in sub:
                        if idx >= total_blocks:
                            break
                        if p:
                            mapping[idx] = p
                        idx += 1
                else:
                    idx += ppb
        return mapping

    def read_inode_data(self, node: dict) -> bytes:
        size = node["size"]
        if stat.S_ISLNK(node["mode"]) and size <= 60 and not (node["flags"] & EXT4_EXTENTS_FL):
            return node["i_block"][:size]
        if size == 0:
            return b""
        total_blocks = (size + self.block_size - 1) // self.block_size
        if node["flags"] & EXT4_EXTENTS_FL:
            mapping = self._collect_extent_blocks(node["i_block"], total_blocks)
        else:
            mapping = self._collect_indirect_blocks(node["i_block"], total_blocks)
        out = bytearray()
        zero_blk = b"\x00" * self.block_size
        for lb in range(total_blocks):
            blk = mapping.get(lb, 0)
            chunk = self._read_block(blk) if blk else zero_blk
            rem = size - len(out)
            out.extend(chunk[:rem] if rem < self.block_size else chunk)
        return bytes(out)

    def read_dir(self, ino: int) -> list[dict]:
        node = self.read_inode(ino)
        if not stat.S_ISDIR(node["mode"]):
            raise NotADirectoryError(f"Inode {ino} is not a directory")
        raw = self.read_inode_data(node)
        items = []
        off = 0
        while off + 8 <= len(raw):
            d_ino, rec_len, name_len, file_type = struct.unpack_from("<IHBB", raw, off)
            if rec_len < 8 or off + rec_len > len(raw):
                break
            if d_ino != 0 and name_len > 0:
                name = raw[off + 8 : off + 8 + name_len].decode("utf-8", "replace")
                items.append({"ino": d_ino, "name": name, "type": file_type})
            off += rec_len
        return items

    def resolve(self, path: str, follow_symlinks: bool = False) -> dict:
        norm = posixpath.normpath("/" + path.strip("/"))
        if norm == "/":
            return self.read_inode(2)
        parts = [p for p in norm.split("/") if p]
        cur_ino = 2
        for idx, part in enumerate(parts):
            found = None
            for e in self.read_dir(cur_ino):
                if e["name"] == part:
                    found = e["ino"]
                    break
            if found is None:
                raise FileNotFoundError(path)
            node = self.read_inode(found)
            if stat.S_ISLNK(node["mode"]) and (follow_symlinks or idx < len(parts) - 1):
                target = self.read_inode_data(node).decode("utf-8", "replace")
                if target.startswith("/"):
                    node = self.resolve(target, follow_symlinks=True)
                else:
                    parent = "/" + "/".join(parts[:idx])
                    node = self.resolve(posixpath.join(parent, target), follow_symlinks=True)
            cur_ino = node["ino"]
        return self.read_inode(cur_ino)

    def ls(self, path: str = "/") -> list[dict]:
        node = self.resolve(path, follow_symlinks=True)
        res = []
        for e in self.read_dir(node["ino"]):
            if e["name"] in (".", ".."):
                continue
            cn = self.read_inode(e["ino"])
            kind = "d" if stat.S_ISDIR(cn["mode"]) else ("l" if stat.S_ISLNK(cn["mode"]) else "-")
            target = self.read_inode_data(cn).decode("utf-8", "replace") if kind == "l" else ""
            res.append(
                {
                    "name": e["name"],
                    "kind": kind,
                    "mode": cn["mode"],
                    "size": cn["size"],
                    "ino": cn["ino"],
                    "target": target,
                }
            )
        return sorted(res, key=lambda x: (x["kind"] != "d", x["name"]))

    def walk(self, root_path: str = "/"):
        norm = posixpath.normpath("/" + root_path.strip("/"))
        items = self.ls(norm)
        yield norm, items
        for it in items:
            if it["kind"] == "d":
                sub = posixpath.join(norm, it["name"])
                yield from self.walk(sub)


def main() -> None:
    ap = argparse.ArgumentParser(description="Pure-Python EXT4 image reader")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_ls = sub.add_parser("ls")
    p_ls.add_argument("img")
    p_ls.add_argument("path", nargs="?", default="/")

    p_tree = sub.add_parser("tree")
    p_tree.add_argument("img")
    p_tree.add_argument("path", nargs="?", default="/")
    p_tree.add_argument("--max-depth", type=int, default=4)

    p_cat = sub.add_parser("cat")
    p_cat.add_argument("img")
    p_cat.add_argument("path")

    p_ext = sub.add_parser("extract")
    p_ext.add_argument("img")
    p_ext.add_argument("src")
    p_ext.add_argument("dst")

    p_grep = sub.add_parser("grep")
    p_grep.add_argument("img")
    p_grep.add_argument("pattern")
    p_grep.add_argument("path", nargs="?", default="/")

    args = ap.parse_args()
    img = Ext4Image(args.img)
    try:
        print(f"[EXT4] blocks={img.blocks_count} blk_sz={img.block_size} ({img.blocks_count * img.block_size // (1024*1024)} MB)")
        if args.cmd == "ls":
            for it in img.ls(args.path):
                extra = f" -> {it['target']}" if it["target"] else ""
                print(f"{it['kind']} {oct(it['mode'] & 0o7777):6s} {it['size']:10d} {it['name']}{extra}")
        elif args.cmd == "tree":
            base_depth = args.path.strip("/").count("/") if args.path != "/" else 0
            for root, items in img.walk(args.path):
                depth = 0 if root == "/" else root.strip("/").count("/") - base_depth + 1
                if depth > args.max_depth:
                    continue
                for it in items:
                    p = posixpath.join(root, it["name"])
                    extra = f" -> {it['target']}" if it["target"] else ""
                    print(f"{it['kind']} {it['size']:10d} {p}{extra}")
        elif args.cmd == "cat":
            node = img.resolve(args.path, follow_symlinks=True)
            sys.stdout.buffer.write(img.read_inode_data(node))
        elif args.cmd == "extract":
            node = img.resolve(args.src, follow_symlinks=True)
            if stat.S_ISDIR(node["mode"]):
                for root, items in img.walk(args.src):
                    rel = posixpath.relpath(root, args.src)
                    out_dir = os.path.join(args.dst, "" if rel == "." else rel.replace("/", os.sep))
                    os.makedirs(out_dir, exist_ok=True)
                    for it in items:
                        if it["kind"] == "-":
                            fnode = img.read_inode(it["ino"])
                            with open(os.path.join(out_dir, it["name"]), "wb") as f:
                                f.write(img.read_inode_data(fnode))
                print(f"Extracted dir {args.src} -> {args.dst}")
            else:
                os.makedirs(os.path.dirname(os.path.abspath(args.dst)), exist_ok=True)
                with open(args.dst, "wb") as f:
                    f.write(img.read_inode_data(node))
                print(f"Extracted {args.src} ({node['size']} B) -> {args.dst}")
        elif args.cmd == "grep":
            rx = re.compile(args.pattern.encode("utf-8"), re.I)
            for root, items in img.walk(args.path):
                for it in items:
                    if it["kind"] != "-" or it["size"] == 0 or it["size"] > 2 * 1024 * 1024:
                        continue
                    fnode = img.read_inode(it["ino"])
                    data = img.read_inode_data(fnode)
                    if b"\x00" in data[:512]:
                        continue
                    for ln_no, line in enumerate(data.splitlines(), 1):
                        if rx.search(line):
                            print(f"{posixpath.join(root, it['name'])}:{ln_no}: {line.decode('utf-8', 'replace')[:180]}")
    finally:
        img.close()


if __name__ == "__main__":
    main()
