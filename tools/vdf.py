"""Минимальный читатель VDF (`.vdf` / `.mod`) — только stdlib.

Формат описан в ZenKit: `docs/engine/formats/vdf.md`.
Нужен, чтобы достать `.zen`-мир и `Speech*.vdf` без установки Gothic и без
`Vdfs32g.exe` (он 32-битный и не работает в Wine на ARM/Mac).

    from tools.vdf import Vdf
    v = Vdf("Data/modvdf/G1_Worlds.mod")
    for path in v.list("/"):
        print(path)
    data = v.read("_WORK/DATA/WORLDS/WORLD.ZEN")
"""
from __future__ import annotations

import pathlib
import struct
from dataclasses import dataclass

HEADER = struct.Struct("<256s16sIIIIII")     # 296 байт
ENTRY = struct.Struct("<64sIIII")            # 80 байт
DIR_FLAG = 0x80000000
LAST_FLAG = 0x40000000


@dataclass(slots=True)
class Entry:
    name: str
    offset: int
    size: int
    is_dir: bool
    is_last: bool
    path: str = ""


class VdfError(RuntimeError):
    pass


class Vdf:
    def __init__(self, path: str | pathlib.Path):
        self.path = pathlib.Path(path)
        self._blob = self.path.read_bytes()
        if len(self._blob) < HEADER.size:
            raise VdfError(f"{self.path}: меньше заголовка")
        (comment, signature, num_entries, num_files,
         timestamp, size, catalog_offset, version) = HEADER.unpack_from(self._blob, 0)
        if not signature.startswith(b"PSVDSC_V2.00"):
            raise VdfError(f"{self.path}: не VDF (signature={signature[:16]!r})")
        self.comment = comment.rstrip(b"\x1a\x00 ").decode("latin-1")
        self.signature = signature
        self.num_entries = num_entries
        self.num_files = num_files
        self.timestamp = timestamp
        self.size = size
        self.version = version
        self._entries = self._parse_catalog(catalog_offset or 296)

    # ------------------------------------------------------------------
    def _parse_catalog(self, offset: int) -> list[Entry]:
        out: list[Entry] = []
        for i in range(self.num_entries):
            base = offset + i * ENTRY.size
            if base + ENTRY.size > len(self._blob):
                break
            raw_name, e_off, e_size, e_type, _attr = ENTRY.unpack_from(self._blob, base)
            out.append(Entry(
                name=raw_name.split(b"\x00", 1)[0].decode("latin-1").rstrip(),
                offset=e_off, size=e_size,
                is_dir=bool(e_type & DIR_FLAG),
                is_last=bool(e_type & LAST_FLAG),
            ))
        # строим полные пути: каталог ссылается на индекс первого ребёнка
        self._assign_paths(out, 0, "")
        return out

    def _assign_paths(self, entries: list[Entry], start: int, prefix: str) -> int:
        i = start
        while i < len(entries):
            e = entries[i]
            e.path = prefix + e.name
            i += 1
            if e.is_dir:
                i = self._assign_paths(entries, i if not e.offset else e.offset, e.path + "/")
            if e.is_last:
                break
        return i

    # ------------------------------------------------------------------
    def list(self, prefix: str = "") -> list[str]:
        p = prefix.strip("/").upper()
        return [e.path for e in self._entries
                if not e.is_dir and (not p or e.path.upper().startswith(p))]

    def find(self, name: str) -> Entry | None:
        target = name.strip("/").upper()
        for e in self._entries:
            if not e.is_dir and e.path.upper() == target:
                return e
        # «по имени файла», если путь не указан точно
        for e in self._entries:
            if not e.is_dir and e.path.upper().endswith("/" + target):
                return e
        return None

    def read(self, name: str) -> bytes:
        e = self.find(name)
        if e is None:
            raise KeyError(f"{self.path}: нет файла {name}")
        return self._blob[e.offset:e.offset + e.size]

    def extract_all(self, dest: str | pathlib.Path, prefix: str = "") -> int:
        dest = pathlib.Path(dest)
        n = 0
        for e in self._entries:
            if e.is_dir:
                continue
            if prefix and not e.path.upper().startswith(prefix.strip("/").upper()):
                continue
            out = dest / e.path.replace("\\", "/")
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(self._blob[e.offset:e.offset + e.size])
            n += 1
        return n

    def stats(self) -> dict:
        return {"files": self.num_files, "entries": self.num_entries,
                "comment": self.comment, "bytes": len(self._blob)}
