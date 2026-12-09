#!/usr/bin/env python3
"""Разбор `log.txt` OpenGothic в факты, которые можно проверить.

Зачем это нужно. Часть данных о NPC живёт только внутри работающей игры:
отображаемое имя, гильдия, уровень — это поля инстанса, которые заполняет
Daedalus VM при создании персонажа. Из `GOTHIC.DAT` их не достать (см.
`docs/ENVIRONMENT.md`), а руками вписывать 300 имён бессмысленно: они
устареют при первом моде.

Но игра и так пишет о себе факты. В её логе есть строки вида

    addNpc: 7390 (SLD_725_SOELDNER) has invalid spawnpoint (NC_DAM)

то есть имя скрипта, идентификатор инстанса и точка спавна — три вещи,
которые мы можем сверить с уже собранными данными. Этот модуль вытаскивает
такие факты из лога и проверяет их:

* есть ли имя скрипта в картотеке инстансов (`worlds/npc_instances.json`);
* существует ли точка спавна в упакованном waynet'е мира.

Так лог становится источником правды, а не мусором для чтения глазами.

    python tools/world_log.py parse --log log.txt --world NEWWORLD.ZEN
    python tools/world_log.py check --log log.txt --world WORLD.ZEN \\
        --index worlds/npc_instances.json \\
        --index worlds/npc_horinis_from_save.json \\
        --waynet worlds/valley_of_mines/waynet.txt.gz
"""
from __future__ import annotations

import argparse
import gzip
import json
import pathlib
import re
import sys

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(errors="replace")  # type: ignore[union-attr]
    except (AttributeError, ValueError):
        pass

# `addNpc: 7390 (SLD_725_SOELDNER) has invalid spawnpoint (NC_DAM)`
ADD_NPC = re.compile(
    r"addNpc:\s*(?P<id>\d+)\s*\((?P<script>[^)]+)\)\s*has invalid spawnpoint\s*\((?P<point>[^)]*)\)"
)

# `[zenkit] Accessing member "C_NPC.NAME" without an instance set`
MEMBER_NO_INSTANCE = re.compile(r"Accessing member \"(?P<member>[^\"]+)\" without an instance set")

# `[zenkit] detected invalid use of KEYWORD "ani" in "Model" block`
SCRIPT_WARNING = re.compile(r"detected invalid use of KEYWORD \"(?P<keyword>[^\"]+)\" in \"(?P<block>[^\"]+)\"")

# `unable to load sound fx: WOOD_NIGHT2`
MISSING_SOUND = re.compile(r"unable to load sound fx:\s*(?P<name>\S+)")

# `invalid particle system: "INVISIBLE_VOBBOX.3DS"`
MISSING_PARTICLE = re.compile(r"invalid particle system:\s*\"(?P<name>[^\"]+)\"")

# движок печатает `[npc] <script>|<display>|<guild>|<waypoint>|<x> <y> <z>` после
# патча из `engine/patches/npc-log-line.patch`
NPC_LINE = re.compile(
    r"\[npc\] (?P<script>[^|\s]+)\|(?P<display>[^|]*)\|(?P<guild>[^|]*)\|(?P<point>[^|]*)\|"
    r"(?P<x>-?[\d.]+) (?P<y>-?[\d.]+) (?P<z>-?[\d.]+)"
)


def parse(text: str) -> dict:
    """Лог → структурированные факты. Ничего не выдумывает: только то, что в логе."""
    spawn_errors: dict[tuple[str, str], dict] = {}
    members: set[str] = set()
    script_warnings: set[tuple[str, str]] = set()
    missing_sounds: set[str] = set()
    missing_particles: set[str] = set()
    npcs: list[dict] = []

    for line in text.splitlines():
        if m := ADD_NPC.search(line):
            key = (m["script"], m["point"])
            entry = spawn_errors.setdefault(key, {
                "instance_id": int(m["id"]),
                "script_name": m["script"],
                "waypoint": m["point"],
                "occurrences": 0,
            })
            entry["occurrences"] += 1
        if m := MEMBER_NO_INSTANCE.search(line):
            members.add(m["member"])
        if m := SCRIPT_WARNING.search(line):
            script_warnings.add((m["keyword"], m["block"]))
        if m := MISSING_SOUND.search(line):
            missing_sounds.add(m["name"])
        if m := MISSING_PARTICLE.search(line):
            missing_particles.add(m["name"])
        if m := NPC_LINE.search(line):
            npcs.append({
                "script_name": m["script"],
                "display_name": m["display"],
                "guild": m["guild"],
                "waypoint": m["point"],
                "pos": [float(m["x"]), float(m["y"]), float(m["z"])],
            })

    return {
        "spawn_errors": sorted(spawn_errors.values(), key=lambda e: (e["script_name"], e["waypoint"])),
        "members_without_instance": sorted(members),
        "script_warnings": [{"keyword": k, "block": b} for k, b in sorted(script_warnings)],
        "missing_sounds": sorted(missing_sounds),
        "missing_particles": sorted(missing_particles),
        "npcs": npcs,
        "counts": {
            "spawn_errors": len(spawn_errors),
            "members_without_instance": len(members),
            "script_warnings": len(script_warnings),
            "missing_sounds": len(missing_sounds),
            "missing_particles": len(missing_particles),
            "npcs": len(npcs),
        },
    }


def script_to_instance(script_name: str) -> str | None:
    """`SLD_725_SOELDNER` → `SOELDNER`.

    Движок называет спавн-скрипты `<гильдия>_<номер>_<ИМЯ>`, инстанс в
    `GOTHIC.DAT` — просто `<ИМЯ>`. Если префикса нет, имя возвращается как есть.
    """
    name = (script_name or "").strip().upper()
    if not name:
        return None
    if "." in name:
        name = name.split(".", 1)[0]
    parts = name.split("_")
    if len(parts) >= 3 and parts[1].isdigit():
        return "_".join(parts[2:])
    return name


def load_waypoint_names(pack: pathlib.Path) -> set[str]:
    """Имена точек из упакованного waynet'а (без рёбер и координат)."""
    raw = gzip.decompress(pack.read_bytes()).decode("utf-8", errors="replace")
    names: set[str] = set()
    for line in raw.splitlines():
        if not line or line.startswith("#") or line == "--":
            continue
        if "|" not in line:
            break  # начались рёбра
        names.add(line.split("|", 1)[0])
    return names


def load_instances(path: pathlib.Path) -> set[str]:
    """Имена NPC-инстансов из любой из наших картотек.

    Поддерживаем два формата: статический индекс из `GOTHIC.DAT`
    (`npc_instances.json`, поле `instances`) и картотеку из сейва
    (`npc_from_save.json`, у записей поле `instances`). Оба — про одно и то же,
    и проверять имя скрипта надо против объединения, а не против одного файла.
    """
    data = json.loads(path.read_text(encoding="utf-8"))
    if "instances" in data:                      # статический индекс
        return set(data["instances"])
    out: set[str] = set()
    for npc in data.get("npcs", []):
        out.update(npc.get("instances") or [])
    return out


def check(facts: dict, known_instances: set[str], waypoints: set[str] | None) -> dict:
    """Сверить факты лога с картотекой и waynet'ом."""
    upper = {name.upper(): name for name in known_instances}
    rows = []
    for err in facts["spawn_errors"]:
        instance = script_to_instance(err["script_name"])
        in_index = instance in upper if instance else False
        if in_index:
            instance = upper[instance]
        # Инстансы бывают двух видов записи: `SOELDNER` (статический индекс из
        # GOTHIC.DAT) и `SLD_725_SOELDNER` (как назвал движок в сейве). Одно и
        # то же лицо, поэтому ищем и по началу, и по хвосту `_<имя>`.
        variants = sorted(n for n in known_instances
                          if instance and (n.upper().startswith(instance)
                                           or n.upper().endswith("_" + instance)))
        if not in_index and variants:
            in_index = True
        point_known = waypoints is None or err["waypoint"] in waypoints
        rows.append({
            **err,
            "instance": instance,
            "in_index": in_index,
            "index_variants": variants if not in_index else [],
            "waypoint_in_waynet": point_known,
        })
    return {
        "spawn_errors": rows,
        "unknown_instance": [r for r in rows if not r["in_index"]],
        "unknown_waypoint": [r for r in rows if not r["waypoint_in_waynet"]],
    }


def cmd_parse(args: argparse.Namespace) -> int:
    text = pathlib.Path(args.log).read_text(encoding="utf-8", errors="replace")
    facts = parse(text)
    if args.world:
        facts["world_name"] = args.world.upper()
    out = pathlib.Path(args.out) if args.out else None
    payload = json.dumps(facts, ensure_ascii=False, indent=1) + "\n"
    if out:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(payload, encoding="utf-8")
        print(f"{out}: {facts['counts']}")
    else:
        print(payload)
    return 0


def cmd_check(args: argparse.Namespace) -> int:
    text = pathlib.Path(args.log).read_text(encoding="utf-8", errors="replace")
    facts = parse(text)

    known: set[str] = set()
    for path in args.index:
        known |= load_instances(pathlib.Path(path))

    waypoints = load_waypoint_names(pathlib.Path(args.waynet)) if args.waynet else None
    result = check(facts, known, waypoints)

    print(f"проблемных спавнов: {len(result['spawn_errors'])}")
    for row in result["spawn_errors"]:
        marks = []
        if not row["in_index"]:
            marks.append("нет в картотеке")
            if row["index_variants"]:
                marks.append("есть варианты: " + ", ".join(row["index_variants"]))
        if not row["waypoint_in_waynet"]:
            marks.append("точки нет в waynet")
        suffix = (" — " + "; ".join(marks)) if marks else " — всё сходится"
        print(f"  {row['script_name']} → {row['instance']} @ {row['waypoint']}{suffix}")
    return 1 if (result["unknown_instance"] or result["unknown_waypoint"]) else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("parse", help="лог → JSON с фактами")
    p.add_argument("--log", required=True)
    p.add_argument("--world", default="")
    p.add_argument("--out", default="")
    p.set_defaults(func=cmd_parse)

    c = sub.add_parser("check", help="сверить факты с картотекой и waynet'ом")
    c.add_argument("--log", required=True)
    c.add_argument("--world", default="")
    c.add_argument("--index", action="append", default=[],
                   help="картотека инстансов; можно указать несколько")
    c.add_argument("--waynet", default="")
    c.set_defaults(func=cmd_check)

    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
