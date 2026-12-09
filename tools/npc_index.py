#!/usr/bin/env python3
"""Индекс NPC-инстансов из скомпилированных скриптов Gothic (`GOTHIC.DAT`).

Зачем: режиссёру нужно стабильное имя NPC, по которому он ссылается на
человека, и которое при этом не выдумано. В скриптах каждый NPC — это
инстанс класса `C_NPC` с идентификатором (`DIEGO`, `LEHMAR`, `WACHE_01`).
Идентификатор не меняется между языками и переводами, в отличие от
отображаемого имени.

Что здесь **нет** и почему: отображаемые имена, гильдии и распорядки дня
лежат в полях инстанса. В файле у них только адрес инструкции — значение
появляется, когда инициализатор отработает в Daedalus VM. zenkit на этом
падает (порча кучи), а с заглушками внешних функций не падает, но и не
исполняет инициализатор: адреса инструкций для инстансов приходят нулевые.
Поэтому имена приходят из игры через мост (движок знает, кого как зовут),
а здесь остаётся только то, что берётся из файла без исполнения кода.

    python tools/npc_index.py dump --dump npcs.json --world ADDONWORLD.ZEN \
        --out worlds/npc_instances.json
    python tools/npc_index.py stats --index worlds/npc_instances.json
    python tools/npc_index.py resolve --index worlds/npc_instances.json \
        OC_1201_THORUS SLD_101_DIEGO
"""
from __future__ import annotations

import argparse
import json
import pathlib
import re
import sys

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(errors="replace")  # type: ignore[union-attr]
    except (AttributeError, ValueError):
        pass

# Идентификаторы в скриптах Gothic — только ASCII: имя, цифры, подчёркивание.
IDENT = re.compile(r"[A-Z][A-Z0-9_]{1,39}\Z")

# `SELF`, `OTHER`, `VICTIM`, `HERO` — не персонажи, а текущие роли в диалоге.
ROLE_NAMES = frozenset({"SELF", "OTHER", "VICTIM", "HERO", "NPC", "PLAYER", "ITEM", "NONE"})

# Суффиксы, которые движок добавляет к имени инстанса: `PC_PSIONIC.SELF`,
# `B_AWAKE_STONEGUARDIAN.SLF` — это копии для конкретной ситуации, не NPC.
SUFFIX_MARK = "."


def is_instance_name(name: str) -> bool:
    """Годится ли идентификатор в индекс: без суффиксов-ролей и мусора."""
    if not name or SUFFIX_MARK in name or name in ROLE_NAMES:
        return False
    return bool(IDENT.match(name))


SCRIPT_PREFIX = re.compile(r"^[A-Z]{2,4}_\d+_")


def to_instance(script_name: str) -> str:
    """Имя скрипта движка (`OC_1201_THORUS`) → инстанс (`THORUS`).

    Движок называет спавн-скрипты `<гильдия>_<номер>_<ИМЯ>`, а инстанс в
    `GOTHIC.DAT` — просто `<ИМЯ>`. Режем префикс, а не гадаем по подстроке:
    иначе `OC_1201_THORUS` и `SLD_101_DIEGO` перепутаются с кем-то ещё.
    """
    name = (script_name or "").strip().upper()
    if "." in name:                       # PC_PSIONIC.SELF → PC_PSIONIC
        name = name.split(".", 1)[0]
    stripped = SCRIPT_PREFIX.sub("", name)
    return stripped or name


def resolve_candidates(script_name: str, known: set[str]) -> list[str]:
    """Все инстансы, на которые может указывать имя скрипта.

    Просто отрезать префикс мало: у одного персонажа бывает несколько
    инстансов по мирам (`DIEGOOW`, `DIEGONW`, `DIEGO_DI`), и движок берёт
    конкретный в зависимости от локации. Поэтому возвращаем кандидатов, а
    выбор мира остаётся за режиссёром — молча угадывать здесь нельзя.
    """
    base = to_instance(script_name)
    if base in known:
        return [base]
    tail = base
    matches = [n for n in known if n.startswith(base) or n.endswith("_" + base)]
    if tail != base:
        matches = sorted(set(matches) | {n for n in known if n == tail})
    return sorted(set(matches))


def build(raw: dict) -> dict:
    """Сырой дамп (список инстансов класса C_NPC) → компактный индекс."""
    rows = raw.get("npcs") or []
    kept, dropped = [], {"role": 0, "suffixed": 0, "malformed": 0}
    seen = set()
    for row in rows:
        name = (row.get("instance") or "").strip()
        if name in ROLE_NAMES:
            dropped["role"] += 1
        elif SUFFIX_MARK in name:
            dropped["suffixed"] += 1
        elif not is_instance_name(name):
            dropped["malformed"] += 1
        elif name in seen:
            continue
        else:
            seen.add(name)
            kept.append(name)
    kept.sort()
    return {
        "schema_version": 1,
        "source": raw.get("source", "GOTHIC.DAT"),
        "kind": "npc_instances",
        "fields_available": ["instance"],
        "fields_unavailable": ["name", "guild", "level", "daily_routine", "spawnpoint", "voice"],
        "note": ("Отображаемые имена и распорядки требуют исполнения Daedalus VM; "
                 "zenkit на этом падает нативно. Имена берём из игры через мост."),
        "count": len(kept),
        "dropped": dropped,
        "instances": kept,
    }


def cmd_dump(args: argparse.Namespace) -> int:
    raw = json.loads(pathlib.Path(args.dump).read_text(encoding="utf-8"))
    index = build(raw)
    if args.world:
        index["world_name"] = args.world.upper()
    out = pathlib.Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(index, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(f"{out}: {index['count']} инстансов, отброшено {index['dropped']}")
    return 0


def cmd_resolve(args: argparse.Namespace) -> int:
    """Проверить, что имя из скрипта действительно указывает на NPC."""
    index = json.loads(pathlib.Path(args.index).read_text(encoding="utf-8"))
    known = set(index["instances"])
    bad = 0
    for script in args.script:
        found = resolve_candidates(script, known)
        if len(found) == 1:
            print(f"{script} → {found[0]}")
        elif found:
            print(f"{script} → варианты: {', '.join(found)}")
        else:
            print(f"{script} → НЕТ в индексе")
            bad += 1
    return 1 if bad else 0


def cmd_stats(args: argparse.Namespace) -> int:
    index = json.loads(pathlib.Path(args.index).read_text(encoding="utf-8"))
    names = index["instances"]
    print(f"{args.index}: {len(names)} NPC-инстансов")
    print("первые:", ", ".join(names[:12]))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="cmd", required=True)

    d = sub.add_parser("dump", help="сырой дамп C_NPC → индекс")
    d.add_argument("--dump", required=True)
    d.add_argument("--world", default="")
    d.add_argument("--out", required=True)
    d.set_defaults(func=cmd_dump)

    s = sub.add_parser("stats", help="что в индексе")
    s.add_argument("--index", required=True)
    s.set_defaults(func=cmd_stats)

    r = sub.add_parser("resolve", help="имя скрипта движка → инстанс NPC")
    r.add_argument("--index", required=True)
    r.add_argument("script", nargs="+")
    r.set_defaults(func=cmd_resolve)

    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
