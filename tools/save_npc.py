#!/usr/bin/env python3
"""Картотека NPC из настоящего сейва игры — без ручного ввода и без патча движка.

Откуда берутся данные. `WorldObjects::addNpc` пишет в `log.txt` только
сломанные точки спавна, поэтому по логу полный список не собрать. Зато
сохранение игры (F5) — это обычный zip, и движок кладёт туда по одному
файлу на каждого NPC: `worlds/<мир>/npc/<id>/data`. Внутри — тот же
`zenkit::INpc`, что живёт в памяти, со всеми полями, которых нет в
`GOTHIC.DAT`: отображаемое имя, гильдия, уровень, waypoint, позиция.

Формат `data` (см. `common/game/serialize.cpp`, `implWrite(const zenkit::INpc&)`):

    u32 symbol_index
    i32 id
    str name[5], str slot, str effect
    u32 type, u32 flags
    i32 attribute[8], i32 hitchance[5], i32 protection[8], i32 damage[8]
    i32 damage_type, guild, level
    u32 mission[5]
    i32 fight_tactic, weapon, voice, voice_pitch, body_mass
    u32 daily_routine, start_aistate
    str spawnpoint, i32 spawn_delay, senses, senses_range
    i32 aivar[100]
    str wp
    i32 exp, exp_next, lp, bodystate_interruptable_override, no_focus
    str body, str head
    i32 vHead, vTeeth, vColor, bdColor, bdFatness
    f32 x, y, z, angle, sz

где `str` — `u32 длина` + cp1251-байты без завершающего нуля.

Отдельно берём имена инстансов. В `game/daedalus` движок сохраняет таблицу
символов: `u32 количество`, затем на каждый символ `u32 тип` (`zenkit::
DaedalusDataType`) и полезная нагрузка. Для инстансов (тип 7) идёт `u8 вид`:
`1` — NPC, `2` — предмет в мире, `3` — предмет внутри NPC. У вида 1 дальше
`str имя` + `u32 id NPC в мире`. По этому id и находится
`worlds/<мир>/npc/<id>/data`, то есть имя инстанса из `GOTHIC.DAT` склеивается
с живыми полями персонажа.

У монстров инстанса нет: они порождаются спавном и существуют только в мире.
Поэтому в отчёте они отделены от «именных» NPC, а не выброшены.

    python tools/save_npc.py dump --save save_slot_0.sav --out worlds/npc_from_save.json
    python tools/save_npc.py stats --save save_slot_0.sav
"""
from __future__ import annotations

import argparse
import collections
import json
import pathlib
import struct
import sys
import zipfile

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(errors="replace")  # type: ignore[union-attr]
    except (AttributeError, ValueError):
        pass

ATTRIBUTE_NAMES = ("hp", "hp_max", "mana", "mana_max", "strength", "dexterity", "regen_hp", "regen_mana")
DAMAGE_TYPE_NAMES = ("barrier", "blunt", "edge", "fire", "fly", "magic", "point", "fall")


class Reader:
    def __init__(self, buf: bytes, pos: int = 0) -> None:
        self.buf = buf
        self.pos = pos

    def u32(self) -> int:
        v = struct.unpack_from("<I", self.buf, self.pos)[0]
        self.pos += 4
        return v

    def i32(self) -> int:
        v = struct.unpack_from("<i", self.buf, self.pos)[0]
        self.pos += 4
        return v

    def f32(self) -> float:
        v = struct.unpack_from("<f", self.buf, self.pos)[0]
        self.pos += 4
        return v

    def string(self) -> str:
        n = self.u32()
        if n > len(self.buf) - self.pos:
            raise ValueError(f"строка длиной {n} вылезает за файл (смещение {self.pos})")
        v = self.buf[self.pos:self.pos + n]
        self.pos += n
        return v.decode("cp1251", errors="replace")


def parse_npc(data: bytes) -> dict:
    r = Reader(data)
    npc: dict = {}
    npc["symbol_index"] = r.u32()
    npc["id"] = r.i32()
    names = [r.string() for _ in range(5)]
    npc["name"] = names[0]
    npc["name_alt"] = [n for n in names[1:] if n]
    npc["slot"] = r.string()
    npc["effect"] = r.string()
    npc["type"] = r.u32()
    npc["flags"] = r.u32()

    npc["attribute"] = dict(zip(ATTRIBUTE_NAMES, (r.i32() for _ in range(8))))
    npc["hitchance"] = [r.i32() for _ in range(5)]
    npc["protection"] = [r.i32() for _ in range(8)]
    npc["damage"] = [r.i32() for _ in range(8)]
    npc["damage_type"] = r.i32()
    npc["guild"] = r.i32()
    npc["level"] = r.i32()
    npc["mission"] = [r.u32() for _ in range(5)]
    npc["fight_tactic"] = r.i32()
    npc["weapon"] = r.i32()
    npc["voice"] = r.i32()
    npc["voice_pitch"] = r.i32()
    npc["body_mass"] = r.i32()
    npc["daily_routine"] = r.u32()
    npc["start_aistate"] = r.u32()
    npc["spawnpoint"] = r.string()
    npc["spawn_delay"] = r.i32()
    npc["senses"] = r.i32()
    npc["senses_range"] = r.i32()
    npc["aivar"] = [r.i32() for _ in range(100)]
    npc["wp"] = r.string()
    npc["exp"] = r.i32()
    npc["exp_next"] = r.i32()
    npc["lp"] = r.i32()
    npc["bodystate_interruptable_override"] = r.i32()
    npc["no_focus"] = r.i32()

    npc["body"] = r.string()
    npc["head"] = r.string()
    npc["v_head"] = r.i32()
    npc["v_teeth"] = r.i32()
    npc["v_color"] = r.i32()
    npc["bd_color"] = r.i32()
    npc["bd_fatness"] = r.i32()

    npc["pos"] = [round(r.f32(), 2) for _ in range(3)]
    npc["angle"] = round(r.f32(), 2)
    npc["scale"] = round(r.f32(), 3)
    npc["trailing_bytes"] = len(data) - r.pos
    return npc


def instance_map(data: bytes) -> dict[str, int]:
    """`game/daedalus` → {имя NPC-инстанса: id NPC в мире}."""
    r = Reader(data)
    count = r.u32()
    npc_map: dict[str, int] = {}
    for _ in range(count):
        kind = r.u32()
        if kind == 0:                      # VOID — символ не сохраняется
            continue
        if kind in (1, 2):                 # FLOAT, INT
            r.string()
            size = r.u32()                 # сначала читаем, потом двигаем позицию
            r.pos += 4 * size
        elif kind == 3:                    # STRING
            r.string()
            size = r.u32()
            for _ in range(size):
                r.string()
        elif kind == 7:                    # INSTANCE
            sub = data[r.pos]
            r.pos += 1
            if sub == 0:                   # null-инстанс
                continue
            name = r.string()
            value = r.u32()
            if sub == 1:                   # NPC
                npc_map[name] = value
            elif sub == 3:                 # предмет внутри NPC
                r.u32()
        else:
            raise ValueError(f"неизвестный тип символа {kind} на смещении {r.pos - 4}")
    return npc_map


def world_dirs(zf: zipfile.ZipFile) -> list[str]:
    worlds = {n.split("/")[1] for n in zf.namelist()
              if n.startswith("worlds/") and n.count("/") >= 2 and n.split("/")[1]}
    return sorted(worlds)


def npc_ids(zf: zipfile.ZipFile, world: str) -> list[int]:
    prefix = f"worlds/{world}/npc/"
    ids = []
    for n in zf.namelist():
        if n.startswith(prefix) and n.endswith("/data"):
            ids.append(int(n[len(prefix):-len("/data")]))
    return sorted(ids)


# Поля, которые нужны режиссёру и навигатору. Остальное (атрибуты, aivar,
# сопротивления) — шум для картотеки и лишние мегабайты в git.
COMPACT_FIELDS = ("index", "instance", "name", "guild", "level", "wp", "spawnpoint", "pos",
                  "body", "head", "voice", "daily_routine", "start_aistate", "exp", "lp")


def dump(save: pathlib.Path, world: str | None = None, only_named: bool = False,
         compact: bool = False) -> dict:
    zf = zipfile.ZipFile(save)
    worlds = world_dirs(zf)
    chosen = world or (worlds[0] if len(worlds) == 1 else None)
    if chosen is None:
        raise SystemExit(f"в сейве несколько миров {worlds} — укажи --world")

    # id NPC в мире → имена инстансов, которые на него ссылаются
    by_id: dict[int, list[str]] = {}
    if "game/daedalus" in zf.namelist():
        for instance, npc_id in instance_map(zf.read("game/daedalus")).items():
            by_id.setdefault(npc_id, []).append(instance)

    npcs = []
    broken = 0
    for i in npc_ids(zf, chosen):
        try:
            npc = parse_npc(zf.read(f"worlds/{chosen}/npc/{i}/data"))
        except Exception as exc:  # noqa: BLE001 — битые записи пропускаем, но считаем
            broken += 1
            npcs.append({"index": i, "error": str(exc)})
            continue
        npc["index"] = i
        # Инстанса может не быть: монстры и часть служебных NPC порождаются
        # спавном и в таблицу символов не попадают. Это не ошибка данных.
        npc["instances"] = sorted(by_id.get(i, []))
        npc["instance"] = npc["instances"][0] if len(npc["instances"]) == 1 else None
        instances = npc["instances"]
        if compact:
            npc = {k: npc[k] for k in COMPACT_FIELDS if k in npc}
            npc["instances"] = instances
        if only_named and not npc["name"].strip():
            continue
        npcs.append(npc)

    named = [n for n in npcs if n.get("name", "").strip()]
    return {
        "schema_version": 1,
        "source": save.name,
        "kind": "npc_from_save",
        "world": chosen,
        "worlds_in_save": worlds,
        "count": len(named),
        "with_instance": sum(1 for n in named if n.get("instances")),
        "total_records": len(npcs),
        "broken_records": broken,
        "note": ("Имена и поля инстансов существуют только внутри игры: они приходят из "
                 "Daedalus-VM при инициализации. Здесь они прочитаны из сейва (F5), "
                 "то есть из живого мира, а не вписаны руками."),
        "npcs": npcs,
    }


def cmd_dump(args: argparse.Namespace) -> int:
    data = dump(pathlib.Path(args.save), args.world, args.only_named, args.compact)
    out = pathlib.Path(args.out) if args.out else None
    payload = json.dumps(data, ensure_ascii=False, indent=1) + "\n"
    if out:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(payload, encoding="utf-8")
        print(f"{out}: {data['count']} именованных из {data['total_records']} записей, "
              f"с именем инстанса {data['with_instance']}, битых {data['broken_records']}")
    else:
        print(payload)
    return 0


def cmd_stats(args: argparse.Namespace) -> int:
    data = dump(pathlib.Path(args.save), args.world)
    npcs = [n for n in data["npcs"] if "error" not in n]
    named = [n for n in npcs if n["name"].strip()]
    print(f"мир: {data['world']}   записей: {len(npcs)}   с именем: {len(named)}   "
          f"с именем инстанса: {data['with_instance']}   битых: {data['broken_records']}")

    print("\nгильдии (id: сколько):")
    for guild, count in collections.Counter(n["guild"] for n in named).most_common():
        print(f"  {guild:>3}: {count}")

    print("\nсамые частые waypoint'ы:")
    for wp, count in collections.Counter(n["wp"] for n in named).most_common(10):
        print(f"  {wp or '(пусто)'}: {count}")

    print("\nпримеры:")
    for n in named[:8]:
        print(f"  #{n['index']} {n['instance'] or '—'} «{n['name']}» — {n['body']}/{n['head']}, "
              f"гильдия {n['guild']}, уровень {n['level']}, wp {n['wp']}, pos {n['pos']}")

    named_count = len(named)
    with_wp = sum(1 for n in named if n["wp"])
    print(f"\nс waypoint: {with_wp} из {named_count}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="cmd", required=True)

    d = sub.add_parser("dump", help="сейв → JSON с NPC")
    d.add_argument("--save", required=True)
    d.add_argument("--world", default=None)
    d.add_argument("--out", default="")
    d.add_argument("--only-named", action="store_true")
    d.add_argument("--compact", action="store_true", help="только нужные поля (меньше файл)")
    d.set_defaults(func=cmd_dump)

    s = sub.add_parser("stats", help="краткая сводка по сейву")
    s.add_argument("--save", required=True)
    s.add_argument("--world", default=None)
    s.set_defaults(func=cmd_stats)

    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
