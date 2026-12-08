"""Точка входа: python -m ai_director serve|sim|ingest|selftest

`serve`  — поднимает мост (WS + HTTP), ждёт движок;
`sim`    — консольный симулятор без C++;
`ingest` — импорт картотеки миров (вейпоинты, NPC) в базу;
`selftest` — прогон без сети: проверка валидатора, кэша, протокола.
"""
from __future__ import annotations

import argparse
import json
import pathlib
import sys
import time

from . import __version__


def _load_config(path: pathlib.Path) -> dict:
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        print(f"конфиг {path} битый: {e}")
        return {}


def cmd_serve(args: argparse.Namespace) -> int:
    from .bridge import serve
    from .director import Director
    from .llm import ChatClient
    from .memory import HashingEmbedder, Memory
    from .presets import load_routing
    from .tts import TtsEngine
    from .worldstate import WorldStateStore

    cfg = _load_config(pathlib.Path(args.config))
    routing = load_routing(cfg)
    if not routing.provider.api_key:
        print("! в конфиге нет ключа провайдера — режиссёр не сможет звать LLM")
    store = WorldStateStore(cfg.get("db", ".cache/world.sqlite3"))
    memory = Memory(store, HashingEmbedder())
    if args.fake:
        from .llm import LlmReply, ScriptedLlm
        client = ScriptedLlm([
            LlmReply(text="(фейк-режиссёр) NPC реагирует на игрока.",
                     tool_calls=[{"id": "f1", "function": {
                         "name": "npc_say", "arguments": {
                             "npc_id": "NPC:2211",
                             "text": "Ты кто такой? Здесь чужих не любят.",
                             "emotion_anim": "SUSPICIOUS"}}}]),
        ] * 64)
        print("  режим --fake: LLM заменена заглушкой, ключ не нужен")
    else:
        client = ChatClient(routing.provider, routing.model_for("dialog"))
    director = Director(store, memory, client)
    tts = TtsEngine(cache_dir=pathlib.Path(cfg.get("storage", {}).get("cache_dir", ".cache/tts")))

    server = serve(store, director, tts, memory, host=args.host, port=args.port)
    print(f"Gothic AI Sandbox {__version__} — мост на ws://{args.host}:{args.port}/ws")
    print(f"  модели: {routing.describe()}")
    print(f"  состояние: {store.path}")
    print("  Ctrl+C — остановить")
    try:
        while True:
            time.sleep(1.0)
    except KeyboardInterrupt:
        print("\nостановлено")
        server.shutdown()
        return 0


def cmd_sim(args: argparse.Namespace) -> int:
    from .simulator import main as sim_main
    argv = ["--db", args.db]
    if args.interactive:
        argv.append("--interactive")
    if args.live:
        argv += ["--live", "--config", args.config]
    return sim_main(argv)


def cmd_ingest(args: argparse.Namespace) -> int:
    """Слить картотеки миров в базу.

    Читаем **рекурсивно**: картотека одного мира лежит в своей папке
    (`worlds/valley_of_mines/waypoints.json`), потому что рядом появятся
    NPC, сундуки и прочая статика — и всё это тоже ключуется по `world_name`.
    Два формата файлов равноправны:

    * ручной `scripts_tools/worlds/*.json` — `world_name` + `display` + заметки;
    * машинный `worlds/<локация>/waypoints.json` от `tools/zen_waypoints.py` —
      `schema_version` + только имена и координаты.
    """
    from .models import Vec3
    from .worldstate import WorldStateStore

    store = WorldStateStore(args.db)
    root = pathlib.Path(args.worlds_dir)
    files = sorted(root.rglob("*.json"))
    if not files:
        print(f"нет картотек в {root}")
        return 1
    seen: dict[str, int] = {}
    for f in files:
        data = json.loads(f.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or "world_name" not in data:
            print(f"  пропуск {f.relative_to(root)}: нет world_name")
            continue
        world = str(data["world_name"]).upper()
        store.add_world(world, str(data.get("display", world)), str(data.get("mod_source", "")))
        added = 0
        for wp in data.get("waypoints", []):
            pos = wp.get("pos") or [0, 0, 0]
            store.add_waypoint(world, str(wp["name"]).upper(), Vec3(*pos))
            added += 1
        # один мир может быть описан несколькими файлами (ручная картотека +
        # машинный импорт) — суммируем, а не затираем счётчик
        seen[world] = seen.get(world, 0) + added
        extra = f", {len(data.get('npc_templates', []))} шаблонов NPC" if data.get("npc_templates") else ""
        print(f"  {f.relative_to(root)}: {world} +{added} вейпоинтов{extra}")
    for world, count in sorted(seen.items()):
        print(f"{world}: {count} вейпоинтов, в базе {store.waypoint_count(world)}")
    print(f"итого миров: {len(store.worlds())}")
    return 0


def cmd_selftest(args: argparse.Namespace) -> int:
    import subprocess
    here = pathlib.Path(__file__).resolve().parent
    rc = subprocess.call([sys.executable, "-m", "unittest", "discover",
                          "-s", str(here / "tests"), "-t", str(here.parent)])
    print("selftest:", "OK" if rc == 0 else "FAILED")
    return rc


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="ai_director", description="ИИ-режиссёр Gothic AI Sandbox")
    ap.add_argument("--version", action="version", version=__version__)
    sub = ap.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("serve", help="поднять мост для движка")
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--port", type=int, default=8770)
    s.add_argument("--config", default="launcher/config.json")
    s.add_argument("--fake", action="store_true",
                   help="без ключа и без сети: режиссёр отвечает заглушкой")
    s.set_defaults(func=cmd_serve)

    m = sub.add_parser("sim", help="консольный симулятор")
    m.add_argument("--db", default=".cache/sim.sqlite3")
    m.add_argument("--interactive", action="store_true")
    m.add_argument("--live", action="store_true")
    m.add_argument("--config", default="launcher/config.json")
    m.set_defaults(func=cmd_sim)

    i = sub.add_parser("ingest", help="импорт картотеки миров")
    i.add_argument("--db", default=".cache/world.sqlite3")
    i.add_argument("--worlds-dir", default="scripts_tools/worlds")
    i.set_defaults(func=cmd_ingest)

    t = sub.add_parser("selftest", help="прогон тестов без сети")
    t.set_defaults(func=cmd_selftest)

    args = ap.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
