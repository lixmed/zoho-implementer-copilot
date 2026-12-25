"""Writes the file format of old Office files, which Outlook still uses for .msg. Only for tests.

Everything is stored in full sectors: streams are padded to 4096 bytes, so no mini stream is needed.
"""

import struct

FREE, END = 0xFFFFFFFF, 0xFFFFFFFE


def compound(tree: dict) -> bytes:
    """`tree`: name -> bytes (a stream) or dict (a storage)."""
    entries: list[list] = []  # name, kind, child, right, start, size
    sectors: list[bytes] = []
    chain: list[int] = []

    def store(data: bytes) -> int:
        data = data.ljust(4096, b"\0") if len(data) < 4096 else data
        parts = [data[i : i + 512].ljust(512, b"\0") for i in range(0, len(data), 512)]
        start = len(sectors)
        for n, part in enumerate(parts):
            sectors.append(part)
            chain.append(start + n + 1 if n + 1 < len(parts) else END)
        return start

    def add(name: str, node) -> int:
        me = len(entries)
        if isinstance(node, bytes):
            entries.append([name, 2, FREE, FREE, store(node), max(len(node), 4096)])
            return me
        entries.append([name, 5 if not entries else 1, FREE, FREE, END, 0])
        before = None
        for child, content in sorted(node.items(), key=lambda kv: (len(kv[0]), kv[0].upper())):
            sid = add(child, content)
            entries[me if before is None else before][2 if before is None else 3] = sid
            before = sid
        return me

    add("Root Entry", tree)
    directory = b""
    for name, kind, child, right, start, size in entries:
        raw = (name + "\0").encode("utf-16-le")
        directory += raw.ljust(64, b"\0") + struct.pack(
            "<HBBIII16sIQQIQ", len(raw), kind, 1, FREE, right, child, b"", 0, 0, 0, start, size
        )
    first_dir = len(sectors)
    parts = [directory[i : i + 512].ljust(512, b"\0") for i in range(0, len(directory), 512)]
    for n, part in enumerate(parts):
        sectors.append(part)
        chain.append(first_dir + n + 1 if n + 1 < len(parts) else END)
    n_fat = 1
    while n_fat * 128 < len(sectors) + n_fat:
        n_fat += 1
    fat_at = len(sectors)
    chain += [0xFFFFFFFD] * n_fat
    chain += [FREE] * (n_fat * 128 - len(chain))
    fat = struct.pack(f"<{len(chain)}I", *chain)
    header = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\0" * 16
    header += struct.pack("<HHHHH6sIIIIIIIII", 0x3E, 3, 0xFFFE, 9, 6, b"", 0, n_fat, first_dir, 0, 4096, END, 0, END, 0)  # fmt: skip
    header += struct.pack("<109I", *[fat_at + n if n < n_fat else FREE for n in range(109)])
    return header + b"".join(sectors) + fat
