"""Read-only parser for Windows jump lists (*.automaticDestinations-ms): a Compound File (OLE/CFB)
whose 'DestList' stream lists recently opened paths with their last-access time. Stdlib only."""
from __future__ import annotations

import struct
from datetime import datetime, timedelta, timezone

EPOCH_1601 = datetime(1601, 1, 1, tzinfo=timezone.utc)
FREE, END = 0xFFFFFFFF, 0xFFFFFFFE


def _stream(data: bytes, name: str) -> bytes | None:
    """Return one top-level stream of a CFB file by name, or None."""
    if data[:8] != b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1":
        raise ValueError("not a compound file")
    sec_shift, mini_shift = struct.unpack_from("<HH", data, 0x1E)
    if sec_shift not in (9, 12) or mini_shift != 6:  # the only values the format allows
        raise ValueError("bad sector size")
    sec, mini = 1 << sec_shift, 1 << mini_shift
    n_fat, dir_start = struct.unpack_from("<II", data, 0x2C)
    mini_cutoff, minifat_start, _n_minifat, difat_start, _n_difat = struct.unpack_from("<IIIII", data, 0x38)

    def sector(i: int) -> bytes:
        return data[(i + 1) * sec:(i + 2) * sec]

    fat_secs = [s for s in struct.unpack_from("<109I", data, 0x4C) if s not in (FREE, END)]
    d, seen_difat = difat_start, set()
    while d not in (FREE, END) and len(fat_secs) < n_fat and d not in seen_difat:  # rare: very large files
        seen_difat.add(d)
        vals = struct.unpack(f"<{sec // 4}I", sector(d))
        fat_secs += [s for s in vals[:-1] if s not in (FREE, END)]
        d = vals[-1]
    fat = [x for s in fat_secs[:n_fat] for x in struct.unpack(f"<{sec // 4}I", sector(s))]

    def chain(start: int, table: list[int]) -> list[int]:
        out, seen = [], set()
        while start not in (FREE, END) and start < len(table) and start not in seen:
            seen.add(start)
            out.append(start)
            start = table[start]
        return out

    dir_data = b"".join(sector(s) for s in chain(dir_start, fat))
    entries = [dir_data[i:i + 128] for i in range(0, len(dir_data), 128) if len(dir_data[i:i + 128]) == 128]
    if not entries:
        raise ValueError("empty directory")
    root = entries[0]
    root_stream = b"".join(sector(s) for s in chain(struct.unpack_from("<I", root, 0x74)[0], fat))
    minifat = [x for s in chain(minifat_start, fat) for x in struct.unpack(f"<{sec // 4}I", sector(s))]
    for e in entries:
        nlen = struct.unpack_from("<H", e, 0x40)[0]
        if nlen < 2 or e[0x42] != 2:  # 2 = stream
            continue
        if e[:nlen - 2].decode("utf-16-le", errors="ignore") != name:
            continue
        start, size = struct.unpack_from("<IQ", e, 0x74)
        size &= 0xFFFFFFFF
        if size < mini_cutoff:
            return b"".join(root_stream[s * mini:(s + 1) * mini] for s in chain(start, minifat))[:size]
        return b"".join(sector(s) for s in chain(start, fat))[:size]
    return None


def destlist(data: bytes) -> list[dict]:
    """[{path, last_access(datetime UTC), access_count, pinned}] from one jump list file (Win10/11 v3/v4)."""
    s = _stream(data, "DestList")
    if not s or len(s) < 32:
        return []
    version, count = struct.unpack_from("<II", s, 0)
    if version < 3:
        return []  # older Windows layout, not used on this PC
    out, off = [], 32
    for _ in range(count):
        if off + 130 > len(s):
            break
        ft = struct.unpack_from("<Q", s, off + 0x64)[0]
        pinned = struct.unpack_from("<i", s, off + 0x6C)[0] != -1
        access_count = struct.unpack_from("<I", s, off + 0x74)[0]
        plen = struct.unpack_from("<H", s, off + 0x80)[0]
        path = s[off + 0x82:off + 0x82 + plen * 2].decode("utf-16-le", errors="ignore")
        out.append({"path": path, "access_count": access_count, "pinned": pinned,
                    "last_access": EPOCH_1601 + timedelta(microseconds=ft // 10) if ft else None})
        off += 0x82 + plen * 2 + 4
    return out
