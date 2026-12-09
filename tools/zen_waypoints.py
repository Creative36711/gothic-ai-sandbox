#!/usr/bin/env python3
"""Импорт waypoint'ов из `.zen` (waynet) в индекс карт `(world_name, waypoint_name)`.

Зачем: режиссёр принимает решения в координатах мира, а не в тексте. Ему нужен
карточный индекс: по имени вейпоинта — позиция, по позиции — ближайшее имя.
Имена и координаты берутся из настоящего `zCWayNet`, а не пишутся руками.

Источник данных — библиотека ZenKit (связка ctypes над нативным
`libzenkit`, автор Luis Michaelis, MIT). Она **не** обязательна для игры:
это инструмент разработчика. Пакет `ai_director` остаётся на чистом stdlib,
поэтому импорт живёт здесь, в `tools/`, и умеет два режима:

    # 1. Есть установленный zenkit (pip install zenkit) — читаем .zen напрямую
    python tools/zen_waypoints.py import \
        --zen C:/Games/Gothic/Data/worlds.vdf --world WORLD.ZEN \
        --out worlds/valley_of_mines/waypoints.json

    # 2. Есть уже снятый дамп (например, снятый на другой машине) — без zenkit
    python tools/zen_waypoints.py convert --raw waynet_world.json \
        --world WORLD.ZEN --out worlds/valley_of_mines/waypoints.json

Формат `--raw` — то, что печатает `dump_waynet()` при `--raw`:

    {"world": "WORLD.ZEN",
     "waypoints": [{"name": "OC_GATE_GUARD", "pos": [x, y, z], "fp": false}, ...],
     "edges": [[i, j], ...]}

Координаты — сантиметры, как в движке (OpenGothic хранит `Tempest::Vec3` в тех же
единицах, что `zCWaypoint::position`). Наружу отдаём как есть: конвертация в
метры — дело потребителя, а округление здесь только для читаемости диффа.

Два ключа, которые важны для мультилокации (см. docs/DECISIONS.md):

* `world_name` — имя `.zen` в верхнем регистре (`WORLD.ZEN`, `NEWWORLD.ZEN`,
  `ADDONWORLD.ZEN`, миры модов). Регистр нормализуем: движок на Windows
  регистронезависим, а JSON-ключи — нет.
* `waypoint_name` — `zCWaypoint::name` как есть, тоже в верхнем регистре.
  Дубликатов в одном мире не бывает (waynet — это дерево по именам), но
  индексатор на всякий случай схлопывает и сообщает о коллизии.
"""
from __future__ import annotations

import argparse
import json
import pathlib
import sys

# запуск бывает и как `python tools/zen_waypoints.py` (тогда корень репозитория
# не в sys.path), и как `python -m tools.zen_waypoints` — поддерживаем оба
ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.vdf import Vdf  # noqa: E402

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(errors="replace")  # type: ignore[union-attr]
    except (AttributeError, ValueError):
        pass

SCHEMA_VERSION = 1

# Префикс имени вейпоинта → тип места. В Gothic имена строятся по шаблону
# `OC_<место>_<вариант>`, где OC/OW/PSI/… — лагерь (Old Camp, Orc Wood, …).
# Это эвристика для карточек, а не истина: режиссёр видит и сырое имя.
PREFIX_KIND = {
    "OC": "old_camp",
    "OCC": "castle",
    "OCR": "orc_territory",
    "OCS": "old_camp_shack",
    "OW": "orc_wood",
    "ORC": "orc_territory",
    "PSI": "swamp_camp",
    "SC": "swamp_camp",
    "NC": "new_camp",
    "FMC": "free_mine",
    "DT": "dark_tower",
    "BRIDGE": "bridge",
    "CASTLE": "castle",
    "MAGICTOWER": "magic_tower",
    "FOGTOWER": "fog_tower",
    "GOBBO": "cave",
    "SLEEPER": "temple",
    "TEMPLE": "temple",
    "MINE": "mine",
    "OLDMINE": "mine",
    "FREEMINE": "mine",
    "TAVERN": "tavern",
    "GAME": "start",
    "START": "start",
    "FREEPOINT": "freepoint",
    "FP": "freepoint",
    "TRAIL": "path",
    "WAY": "path",
    "WP": "path",
}


def normalize(value: str) -> str:
    return value.strip().upper()


def world_name_of(path: str) -> str:
    """`C:/…/WORLD.ZEN` → `WORLD.ZEN`; имя VDF без `.ZEN` не годится — нужен мир."""
    return pathlib.PurePosixPath(str(path).replace("\\", "/")).name.upper()


def kind_of(waypoint_name: str) -> str:
    parts = normalize(waypoint_name).split("_")
    for part in parts[:2]:
        if part in PREFIX_KIND:
            return PREFIX_KIND[part]
    return "unknown"


def to_float3(pos, *, digits: int = 2) -> list[float]:
    if isinstance(pos, dict):
        seq = [pos.get("x", 0), pos.get("y", 0), pos.get("z", 0)]
    else:
        seq = list(pos)
    if len(seq) != 3:
        raise ValueError(f"позиция должна быть из трёх чисел, получено {pos!r}")
    return [round(float(v), digits) for v in seq]


def build_index(world_name: str, raw_points: list[dict], edges: list | None = None) -> dict:
    """Сырые точки → карточный индекс. Чистая функция: без файлов и без zenkit."""
    world = normalize(world_name)
    if not world.endswith(".ZEN"):
        raise ValueError(f"имя мира должно кончаться на .ZEN, получено {world!r}")

    points: list[dict] = []
    seen: dict[str, int] = {}
    collisions: list[str] = []
    for item in raw_points:
        name = normalize(str(item["name"]))
        if not name:
            continue
        if name in seen:
            collisions.append(name)
            continue
        seen[name] = len(points)
        points.append(
            {
                "name": name,
                "pos": to_float3(item["pos"]),
                "kind": kind_of(name),
                "freepoint": bool(item.get("fp", item.get("freepoint", False))),
            }
        )

    # Рёбра waynet'а дают связность: по ним режиссёр может строить маршрут
    # «через что идти» вместо прямой. Индексы пересобираем после дедупликации,
    # потому что при коллизии нумерация съезжает.
    # Рёбра можно задавать двумя способами:
    #   [1, 4]                  — индексами исходного списка (так отдаёт .zen);
    #   ["OC_GATE", "OC_MARKET"] — именами (так удобно в курируемой картотеке).
    # Имена надёжнее: индексы съезжают, как только список отфильтровали.
    link_count = 0
    links: list[list[int]] = []
    if edges:
        remap: dict[int, int] = {}
        for i, item in enumerate(raw_points):
            remap[i] = seen.get(normalize(str(item["name"])), -1)
        for edge in edges:
            if len(edge) != 2:
                continue
            a, b = edge
            if isinstance(a, str) or isinstance(b, str):
                ia = seen.get(normalize(str(a)), -1)
                ib = seen.get(normalize(str(b)), -1)
            else:
                ia, ib = remap.get(int(a), -1), remap.get(int(b), -1)
            if ia < 0 or ib < 0 or ia == ib:
                continue
            links.append([ia, ib])
            link_count += 1

    return {
        "schema_version": SCHEMA_VERSION,
        "world_name": world,
        "waypoint_count": len(points),
        "link_count": link_count,
        "waypoints": points,
        "links": links,
        "collisions": collisions,
    }


def build_lookup(index: dict) -> dict:
    """Индекс по ключу `(world_name, waypoint_name)` — то, чем пользуется режиссёр."""
    return {
        (index["world_name"], item["name"]): item
        for item in index["waypoints"]
    }


def nearest(index: dict, pos, *, limit: int = 1) -> list[dict]:
    """Ближайшие вейпоинты к точке — обратный поиск «где я стою»."""
    px, py, pz = to_float3(pos)
    scored = []
    for item in index["waypoints"]:
        x, y, z = item["pos"]
        d = ((x - px) ** 2 + (y - py) ** 2 + (z - pz) ** 2) ** 0.5
        scored.append((d, item))
    scored.sort(key=lambda pair: pair[0])
    out = []
    for d, item in scored[: max(1, limit)]:
        out.append({"name": item["name"], "pos": item["pos"], "distance": round(d, 2)})
    return out


def neighbours(index: dict, name: str) -> list[dict]:
    """Соседи вейпоинта по waynet'у: куда из него реально можно пройти.

    Рёбра — единственный источник правды о связности. Прямая линия до цели
    через гору в Gothic не работает, поэтому режиссёру нужен маршрут по графу,
    а не по координатам.
    """
    by_name = {item["name"]: i for i, item in enumerate(index["waypoints"])}
    start = by_name.get(normalize(name))
    if start is None:
        return []
    out, seen = [], {start}
    for a, b in index.get("links", []):
        if a == start:
            nxt = b
        elif b == start:
            nxt = a
        else:
            continue
        if nxt in seen:
            continue
        seen.add(nxt)
        item = index["waypoints"][nxt]
        out.append({"name": item["name"], "pos": item["pos"], "kind": item["kind"]})
    return out


def route(index: dict, start: str, goal: str, *, limit: int = 40) -> list[str] | None:
    """Кратчайший путь по waynet'у (BFS). `None`, если пути нет.

    Глубина ограничена: waynet — дерево на 3000 узлов, полный обход не нужен
    и стоит дорого на каждом ходу режиссёра.
    """
    by_name = {item["name"]: i for i, item in enumerate(index["waypoints"])}
    a, b = by_name.get(normalize(start)), by_name.get(normalize(goal))
    if a is None or b is None:
        return None
    if a == b:
        return [index["waypoints"][a]["name"]]

    graph: dict[int, list[int]] = {}
    for x, y in index.get("links", []):
        graph.setdefault(x, []).append(y)
        graph.setdefault(y, []).append(x)

    prev: dict[int, int] = {a: -1}
    queue = [a]
    while queue and len(prev) < limit * 50:
        node = queue.pop(0)
        for nxt in graph.get(node, []):
            if nxt in prev:
                continue
            prev[nxt] = node
            if nxt == b:
                path = [nxt]
                while prev[path[-1]] != -1:
                    path.append(prev[path[-1]])
                return [index["waypoints"][i]["name"] for i in reversed(path)]
            queue.append(nxt)
    return None


# --------------------------------------------------------------------------
# Источники
# --------------------------------------------------------------------------


def dump_waynet(source: str, world: str | None = None) -> dict:
    """Прочитать waynet из `.zen` или архива `.vdf/.mod` через ZenKit.

    `source` — либо `*.zen`, либо архив, внутри которого лежит `world`
    (например `worlds.vdf`). Требует `pip install zenkit`.
    """
    try:
        import zenkit  # type: ignore[import-not-found]
    except ImportError as exc:  # pragma: no cover - зависит от машины
        raise SystemExit(
            "нужен zenkit: python -m pip install zenkit (или передайте --raw с готовым дампом)"
        ) from exc

    path = pathlib.Path(source)
    if not path.exists():
        raise SystemExit(f"нет файла: {path}")

    wanted = normalize(world or "")
    if path.suffix.lower() == ".zen":
        blob: bytes = path.read_bytes()
        world_name = world_name_of(path.name)
    else:
        if not wanted:
            raise SystemExit("для архива нужен --world, например --world WORLD.ZEN")
        # Читаем архив своим VDF-ридером, а не zenkit.Vfs: VFS в zenkit 1.3
        # разбирает каталог в плоский список имён, и `find()` по пути
        # `_WORK/DATA/WORLDS/WORLD.ZEN` возвращает None. Свой ридер уже
        # используется для `Speech*.vdf`, так что второй парсер не нужен.
        archive = Vdf(path)
        entry = archive.find(wanted)
        if entry is None:
            hint = [n for n in archive.list() if n.upper().endswith(".ZEN")][:10]
            raise SystemExit(f"{wanted} не найден в {path.name}; есть: {hint}")
        blob = archive.read(wanted)
        world_name = world_name_of(pathlib.PurePosixPath(entry.path).name)

    parsed = zenkit.World.load(blob)
    net = parsed.way_net
    points = []
    for point in net.points:
        position = point.position
        points.append(
            {
                "name": point.name,
                "pos": [position.x, position.y, position.z],
                # в zenkit 1.3 свойство называется `free_point`
                "fp": bool(point.free_point),
            }
        )
    edges = [[edge.a, edge.b] for edge in net.edges]
    return {"world": world_name, "waypoints": points, "edges": edges}


def load_raw(path: str) -> dict:
    with open(path, encoding="utf-8") as handle:
        text = handle.read()
    if text.lstrip().startswith("{"):
        return json.loads(text)

    # terse-формат: по строке на вейпоинт, `ИМЯ|x|y|z` или `ИМЯ|x|y|z|fp`.
    # Так дамп в 300 КБ сжимается до 20 КБ и проходит через узкий канал
    # (мост режет ответы), не теряя ни одной точки.
    points = []
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split("|")
        if len(parts) < 4:
            raise SystemExit(f"не разобрал строку terse-дампа: {line!r}")
        points.append(
            {
                "name": parts[0],
                "pos": [float(parts[1]), float(parts[2]), float(parts[3])],
                "fp": bool(int(parts[4])) if len(parts) > 4 else False,
            }
        )
    return {"world": "", "waypoints": points, "edges": []}


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------


def write_index(index: dict, out_path: str, *, indent: int = 1) -> pathlib.Path:
    out = pathlib.Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(index, ensure_ascii=False, indent=indent)
    out.write_text(text + "\n", encoding="utf-8", newline="\n")
    return out


def describe(index: dict) -> str:
    kinds: dict[str, int] = {}
    for item in index["waypoints"]:
        kinds[item["kind"]] = kinds.get(item["kind"], 0) + 1
    top = ", ".join(f"{k}={v}" for k, v in sorted(kinds.items(), key=lambda kv: -kv[1]))
    lines = [
        f"{index['world_name']}: {index['waypoint_count']} вейпоинтов, "
        f"{index['link_count']} связей",
        f"  типы: {top}",
    ]
    if index["collisions"]:
        lines.append(f"  коллизии имён (схлопнуты): {', '.join(index['collisions'][:5])}")
    if index["waypoints"]:
        first = index["waypoints"][0]
        lines.append(f"  пример: {first['name']} @ {first['pos']}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Импорт waypoint'ов Gothic в карточный индекс")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_import = sub.add_parser("import", help="читать waynet через zenkit")
    p_import.add_argument("--zen", required=True, help=".zen или .vdf/.mod с мирами")
    p_import.add_argument("--world", help="WORLD.ZEN — обязателен, если --zen это архив")
    p_import.add_argument("--out", required=True)
    p_import.add_argument("--dump-raw", help="куда сложить сырой дамп (для машин без zenkit)")

    p_conv = sub.add_parser("convert", help="собрать индекс из готового дампа, без zenkit")
    p_conv.add_argument("--raw", required=True)
    p_conv.add_argument("--world", help="переопределить имя мира (по умолчанию из дампа)")
    p_conv.add_argument("--out", required=True)

    p_near = sub.add_parser("nearest", help="ближайшие вейпоинты к точке")
    p_near.add_argument("--index", required=True)
    p_near.add_argument("--pos", required=True, help="x,y,z в сантиметрах")
    p_near.add_argument("--limit", type=int, default=3)

    p_nb = sub.add_parser("neighbours", help="куда можно пройти из вейпоинта")
    p_nb.add_argument("--index", required=True)
    p_nb.add_argument("--name", required=True)

    p_route = sub.add_parser("route", help="маршрут по waynet'у между двумя точками")
    p_route.add_argument("--index", required=True)
    p_route.add_argument("--from", dest="start", required=True)
    p_route.add_argument("--to", dest="goal", required=True)

    args = parser.parse_args(argv)

    if args.cmd == "import":
        raw = dump_waynet(args.zen, args.world)
        if args.dump_raw:
            write_index(raw, args.dump_raw)
        index = build_index(raw["world"], raw["waypoints"], raw.get("edges"))
        out = write_index(index, args.out)
        print(describe(index))
        print(f"  → {out}")
        return 0

    if args.cmd == "convert":
        raw = load_raw(args.raw)
        world = args.world or raw.get("world") or ""
        if not world:
            raise SystemExit("в дампе нет имени мира — передайте --world WORLD.ZEN")
        index = build_index(world, raw["waypoints"], raw.get("edges"))
        out = write_index(index, args.out)
        print(describe(index))
        print(f"  → {out}")
        return 0

    if args.cmd == "nearest":
        index = load_raw(args.index)
        try:
            pos = [float(v) for v in str(args.pos).replace(";", ",").split(",")]
        except ValueError as exc:
            raise SystemExit(f"не разобрал --pos {args.pos!r}: нужен формат x,y,z") from exc
        for hit in nearest(index, pos, limit=args.limit):
            print(f"{hit['distance']:10.2f}  {hit['name']}  {hit['pos']}")
        return 0

    if args.cmd == "neighbours":
        index = load_raw(args.index)
        items = neighbours(index, args.name)
        if not items:
            print(f"{normalize(args.name)}: связей нет")
            return 1
        print(f"{normalize(args.name)}: {len(items)} соседей")
        for item in items:
            print(f"  {item['name']:32} {item['kind']:14} {item['pos']}")
        return 0

    if args.cmd == "route":
        index = load_raw(args.index)
        path = route(index, args.start, args.goal)
        if path is None:
            print(f"пути {normalize(args.start)} → {normalize(args.goal)} нет в этом waynet'е")
            return 1
        print(f"маршрут: {len(path)} шагов, {len(path) - 1} переходов")
        for step in path:
            print("  " + step)
        return 0

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
