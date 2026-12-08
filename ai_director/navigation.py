"""Навигация по waynet'у: «куда можно пройти» и «как дойти».

Зачем это режиссёру: он принимает решения вида «NPC идёт к замку» и должен
понимать, что прямая через гору не работает. Единственный источник правды о
связности — waynet из `.zen`, упакованный `tools/waynet_pack.py`
(`worlds/<локация>/waynet.txt.gz`).

Модуль намеренно на stdlib и без импорта `tools/`: игровой пакет не должен
зависеть от инструментов разработчика. Поэтому чтение gzip и BFS живут здесь,
а `tools/waynet_pack.py` — сборщик, который пишет тот же формат.

Пустой/отсутствующий пакет — не ошибка: без него режиссёр просто не предлагает
маршруты, а валидатор не даёт команд «иди в недостижимое».
"""
from __future__ import annotations

import gzip
import pathlib
from dataclasses import dataclass

SEPARATOR = "--"


@dataclass(slots=True)
class WayPoint:
    name: str
    pos: tuple[float, float, float]
    freepoint: bool = False


class WayNet:
    """Граф проходимости одного мира."""

    __slots__ = ("world", "points", "edges", "_index", "_graph")

    def __init__(self, world: str, points: list[WayPoint], edges: list[tuple[int, int]]):
        self.world = world.upper()
        self.points = points
        self.edges = edges
        self._index: dict[str, int] = {p.name: i for i, p in enumerate(points)}
        self._graph: dict[int, list[int]] = {}
        for a, b in edges:
            self._graph.setdefault(a, []).append(b)
            self._graph.setdefault(b, []).append(a)

    # -- сборка ------------------------------------------------------------
    @classmethod
    def from_text(cls, text: str, world: str) -> "WayNet":
        points: list[WayPoint] = []
        edges: list[tuple[int, int]] = []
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
                edges.append((int(a), int(b)))
                continue
            parts = line.split("|")
            if len(parts) < 4:
                raise ValueError(f"битая строка waynet: {line!r}")
            points.append(
                WayPoint(
                    name=parts[0],
                    pos=(float(parts[1]), float(parts[2]), float(parts[3])),
                    freepoint=bool(int(parts[4])) if len(parts) > 4 else False,
                )
            )
        return cls(world, points, edges)

    @classmethod
    def load(cls, path: str | pathlib.Path, world: str | None = None) -> "WayNet":
        p = pathlib.Path(path)
        name = world or p.parent.name.upper() + ".ZEN"
        return cls.from_text(gzip.decompress(p.read_bytes()).decode("utf-8"), name)

    # -- запросы -----------------------------------------------------------
    def __len__(self) -> int:
        return len(self.points)

    def has(self, name: str) -> bool:
        return name.strip().upper() in self._index

    def point(self, name: str) -> WayPoint | None:
        i = self._index.get(name.strip().upper())
        return self.points[i] if i is not None else None

    def neighbours(self, name: str) -> list[WayPoint]:
        i = self._index.get(name.strip().upper())
        if i is None:
            return []
        return [self.points[j] for j in sorted(set(self._graph.get(i, [])))]

    def route(self, start: str, goal: str, *, max_visited: int = 50_000) -> list[str] | None:
        """Кратчайший путь по графу. `None`, если пройти нельзя."""
        a = self._index.get(start.strip().upper())
        b = self._index.get(goal.strip().upper())
        if a is None or b is None:
            return None
        if a == b:
            return [self.points[a].name]

        prev: dict[int, int] = {a: -1}
        queue = [a]
        head = 0
        while head < len(queue) and len(prev) < max_visited:
            node = queue[head]
            head += 1
            for nxt in self._graph.get(node, []):
                if nxt in prev:
                    continue
                prev[nxt] = node
                if nxt == b:
                    path = [nxt]
                    while prev[path[-1]] != -1:
                        path.append(prev[path[-1]])
                    return [self.points[i].name for i in reversed(path)]
                queue.append(nxt)
        return None

    def reachable(self, start: str, *, limit: int = 5000) -> set[str]:
        """Компонента связности стартовой точки — «остров», где можно ходить."""
        a = self._index.get(start.strip().upper())
        if a is None:
            return set()
        seen = {a}
        queue = [a]
        head = 0
        while head < len(queue) and len(seen) < limit:
            node = queue[head]
            head += 1
            for nxt in self._graph.get(node, []):
                if nxt in seen:
                    continue
                seen.add(nxt)
                queue.append(nxt)
        return {self.points[i].name for i in seen}


class Navigation:
    """Все загруженные миры: `(world_name, waypoint_name)`, как везде в проекте."""

    def __init__(self) -> None:
        self.worlds: dict[str, WayNet] = {}

    def add(self, net: WayNet) -> None:
        self.worlds[net.world] = net

    @classmethod
    def load_dir(cls, root: str | pathlib.Path) -> "Navigation":
        """Загрузить все `*.txt.gz` из `worlds/<локация>/`.

        Имя `.ZEN` берём из файла рядом (`waypoints.json` → `world_name`),
        потому что имя каталога — это локация, а не мир: в одном каталоге может
        лежать и Долина, и её мод-вариант.
        """
        import json

        nav = cls()
        root = pathlib.Path(root)
        if not root.exists():
            return nav
        for pack in sorted(root.glob("*/waynet*.txt.gz")):
            world = None
            card = pack.parent / "waypoints.json"
            if card.exists():
                try:
                    world = json.loads(card.read_text(encoding="utf-8")).get("world_name")
                except (OSError, ValueError):
                    world = None
            if not world:
                world = pack.parent.name.upper() + ".ZEN"
            try:
                nav.load_file(pack, world)
            except (OSError, ValueError) as exc:  # битый пакет не должен ронять мост
                print(f"! waynet {pack}: {exc}")
        return nav

    def load_file(self, path: str | pathlib.Path, world: str) -> WayNet:
        net = WayNet.load(path, world)
        self.add(net)
        return net

    def get(self, world: str) -> WayNet | None:
        return self.worlds.get(world.strip().upper())

    def route(self, world: str, start: str, goal: str) -> list[str] | None:
        net = self.get(world)
        return net.route(start, goal) if net else None

    def detect_world(self, path: str | pathlib.Path) -> str | None:
        """По каталогу `worlds/<локация>/` угадать `.ZEN` — подсказка, не истина."""
        p = pathlib.Path(path)
        name = p.parent.name.upper()
        for world in self.worlds:
            if world.split(".")[0].lower() in name.lower():
                return world
        return None

    def summary(self) -> dict[str, dict]:
        return {
            world: {"points": len(net), "edges": len(net.edges)}
            for world, net in sorted(self.worlds.items())
        }
