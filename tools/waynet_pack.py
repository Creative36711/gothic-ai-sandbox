#!/usr/bin/env python3
"""Сжатый waynet: полная топология мира без игровых ассетов.

Зачем отдельный формат, если есть `worlds/<локация>/waypoints.json`:

* **картотека** (`waypoints.json`) — курируемая, читаемая глазами, для режиссёра:
  342 ориентира, у которых есть имена-достопримечательности (`CASTLE`, `OC_GATE`);
* **топология** (`waynet.txt.gz`) — машинная, полная: все 2784 вейпоинта и
  3500 рёбер. Нужна, чтобы честно строить маршруты: между `GAME_START` и
  `CASTLE` в курируемом наборе пути нет, а в полном графе он есть.

Формат (текст, gzip):

    NAME|x|y|z|fp
    ...
    --
    1 4
    4 7
    ...

`--` отделяет точки от рёбер; ребро — пара индексов в списке точек.
Координаты в сантиметрах, как в движке (`zCWaypoint::position`).

Лицензия данных: имена вейпоинтов и координаты — не ассеты, а факты о структуре
мира; в репозиторий попадает только эта выжимка, никаких моделей и текстур.

    # собрать из полного дампа
    python tools/waynet_pack.py pack --raw waynet_WORLD.json \
        --world WORLD.ZEN --out worlds/valley_of_mines/waynet.txt.gz

    # проверить маршрут по полной топологии
    python tools/waynet_pack.py route --pack worlds/valley_of_mines/waynet.txt.gz \
        --from GAME_START --to CASTLE
"""
from __future__ import annotations

import argparse
import gzip
import json
import pathlib
import sys

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(errors="replace")  # type: ignore[union-attr]
    except (AttributeError, ValueError):
        pass

FORMAT_VERSION = 1
SEPARATOR = "--"


def clean_edges(edges: list) -> list[list[int]]:
    """Убрать самопетли и дубли, привести к (меньший, больший).

    В настоящем `WORLD.ZEN` 3500 рёбер, из них 3 самопетли и 11 дублей —
    движку это безразлично, а маршрутизатору мусор только мешает.
    """
    out: list[list[int]] = []
    seen: set[tuple[int, int]] = set()
    for edge in edges or []:
        a, b = int(edge[0]), int(edge[1])
        if a == b:
            continue
        key = (a, b) if a < b else (b, a)
        if key in seen:
            continue
        seen.add(key)
        out.append([key[0], key[1]])
    return out


def pack(points: list[dict], edges: list) -> str:
    """Точки и рёбра → текст формата waynet."""
    out = [f"# waynet v{FORMAT_VERSION}", "# NAME|x|y|z|fp"]
    for item in points:
        x, y, z = item["pos"]
        out.append(f"{item['name']}|{x:.2f}|{y:.2f}|{z:.2f}|{1 if item.get('fp') else 0}")
    out.append(SEPARATOR)
    for a, b in clean_edges(edges):
        out.append(f"{a} {b}")
    return "\n".join(out) + "\n"


def parse(text: str) -> dict:
    """Текст формата waynet → {points, edges}."""
    points: list[dict] = []
    edges: list[list[int]] = []
    in_edges = False
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line == SEPARATOR:
            in_edges = True
            continue
        if in_edges:
            a, b = line.split()
            edges.append([int(a), int(b)])
            continue
        parts = line.split("|")
        if len(parts) < 4:
            raise SystemExit(f"не разобрал строку waynet: {line!r}")
        points.append(
            {
                "name": parts[0],
                "pos": [float(parts[1]), float(parts[2]), float(parts[3])],
                "fp": bool(int(parts[4])) if len(parts) > 4 else False,
            }
        )
    return {"points": points, "edges": edges, "version": FORMAT_VERSION}


def save(points: list[dict], edges: list, path: str | pathlib.Path) -> pathlib.Path:
    target = pathlib.Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    data = pack(points, edges).encode("utf-8")
    # mtime=0 — файл побайтово воспроизводим, иначе каждый прогон меняет байты
    target.write_bytes(gzip.compress(data, 9, mtime=0))
    return target


def load(path: str | pathlib.Path) -> dict:
    return parse(gzip.decompress(pathlib.Path(path).read_bytes()).decode("utf-8"))


def _graph(points: list[dict], edges: list[list[int]]) -> dict[int, list[int]]:
    graph: dict[int, list[int]] = {}
    for a, b in edges:
        graph.setdefault(a, []).append(b)
        graph.setdefault(b, []).append(a)
    return graph


def find_point(net: dict, name: str) -> dict | None:
    """Точка по имени или по началу имени (без учёта регистра).

    Возвращает `None`, если не нашлось, и словарь с `matches`, если неоднозначно:
    в Долине есть `BRIDGE_*` из двух точек и `PSI_TEMPLE_*` из десятка.
    """
    wanted = name.strip().upper()
    exact = [item for item in net["points"] if item["name"].upper() == wanted]
    if exact:
        return exact[0]
    prefix = [item for item in net["points"] if item["name"].upper().startswith(wanted)]
    if len(prefix) == 1:
        return prefix[0]
    if not prefix:
        return None
    return {"ambiguous": True, "matches": [item["name"] for item in prefix[:10]]}


def route(net: dict, start: str, goal: str, *, max_visited: int = 200_000) -> list[str] | None:
    """Кратчайший путь по полному waynet'у (BFS). `None` — пути нет.

    Гулять по 2784 узлам дёшево; ограничение на посещённые — защита от
    испорченного дампа, а не от размера мира.
    """
    points = net["points"]
    index = {item["name"].upper(): i for i, item in enumerate(points)}
    a, b = index.get(start.upper()), index.get(goal.upper())
    if a is None or b is None:
        return None
    if a == b:
        return [points[a]["name"]]

    graph = _graph(points, net["edges"])
    prev: dict[int, int] = {a: -1}
    queue = [a]
    head = 0
    while head < len(queue) and len(prev) < max_visited:
        node = queue[head]
        head += 1
        for nxt in graph.get(node, []):
            if nxt in prev:
                continue
            prev[nxt] = node
            if nxt == b:
                path = [nxt]
                while prev[path[-1]] != -1:
                    path.append(prev[path[-1]])
                return [points[i]["name"] for i in reversed(path)]
            queue.append(nxt)
    return None


def describe_point(net: dict, name: str) -> str | None:
    """Строка «точка → что рядом», чтобы человек сверил смысл с координатами."""
    found = find_point(net, name)
    if found is None or found.get("ambiguous"):
        return None
    index = {item["name"]: i for i, item in enumerate(net["points"])}
    here = index[found["name"]]
    near = []
    for a, b in net["edges"]:
        other = b if a == here else (a if b == here else None)
        if other is None:
            continue
        near.append(net["points"][other]["name"])
    tail = ", ".join(near[:6]) + (" …" if len(near) > 6 else "")
    return f"{found['name']} {found['pos']} → {len(near)} связей: {tail}"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="сжатый waynet: упаковка и маршруты")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_pack = sub.add_parser("pack", help="собрать .txt.gz из полного JSON-дампа")
    p_pack.add_argument("--raw", required=True, help="JSON от tools/zen_waypoints.py --dump-raw")
    p_pack.add_argument("--out", required=True)
    p_pack.add_argument("--world", help="проверить, что дамп именно этого мира")

    p_info = sub.add_parser("info", help="что внутри пакета")
    p_info.add_argument("--pack", required=True)

    p_route = sub.add_parser("route", help="маршрут между двумя вейпоинтами")
    p_route.add_argument("--pack", required=True)
    p_route.add_argument("--from", dest="start", required=True)
    p_route.add_argument("--to", dest="goal", required=True)

    args = ap.parse_args(argv)

    if args.cmd == "pack":
        raw = json.loads(pathlib.Path(args.raw).read_text(encoding="utf-8"))
        if args.world and raw.get("world", "").upper() != args.world.upper():
            raise SystemExit(f"дамп не того мира: {raw.get('world')!r} вместо {args.world!r}")
        out = save(raw["waypoints"], raw.get("edges", []), args.out)
        size = out.stat().st_size
        print(f"{out}: {len(raw['waypoints'])} точек, {len(raw.get('edges') or [])} рёбер, {size} байт")
        return 0

    if args.cmd == "info":
        net = load(args.pack)
        print(f"точек: {len(net['points'])}, рёбер: {len(net['edges'])}, формат v{net['version']}")
        kinds: dict[str, int] = {}
        for item in net["points"]:
            prefix = item["name"].split("_")[0]
            kinds[prefix] = kinds.get(prefix, 0) + 1
        top = ", ".join(f"{k}={v}" for k, v in sorted(kinds.items(), key=lambda kv: -kv[1])[:10])
        print(f"префиксы: {top}")
        return 0

    if args.cmd == "route":
        net = load(args.pack)
        for label, value in (("--from", args.start), ("--to", args.goal)):
            found = find_point(net, value)
            if found is not None and found.get("ambiguous"):
                raise SystemExit(f"{label} {value!r} неоднозначно: {', '.join(found['matches'])}")
            if found is None:
                raise SystemExit(f"{label} {value!r} нет в waynet'е")
            print("  " + describe_point(net, found["name"]))
        path = route(net, args.start, args.goal)
        if path is None:
            print(f"пути {args.start} → {args.goal} нет")
            return 1
        print(f"маршрут: {len(path)} точек, {len(path) - 1} переходов")
        print("  " + " → ".join(path))
        return 0

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
