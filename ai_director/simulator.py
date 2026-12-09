"""Мок движка: консольная Долина Рудников без C++ и без игры.

Задача — отладить режиссёра, валидатор и TTS до того, как OpenGothic вообще
скомпилирован. Мок не «прикидывается» игрой: он честно проигрывает те же
кадры, что пришлёт движок (`world_snapshot`, `event`, `command_result`).

Запуск:
    python -m ai_director.simulator                 # сценарный прогон
    python -m ai_director.simulator --interactive   # ручной ввод реплик
    python -m ai_director.simulator --live          # реальная LLM (нужен ключ)
"""
from __future__ import annotations

import argparse
import json
import pathlib
import sys
import textwrap
from typing import Any

from .director import Director
from .llm import ChatClient, LlmReply, ScriptedLlm
from .memory import HashingEmbedder, Memory
from .models import Event, NpcState, Vec3, WorldSnapshot
from .presets import load_routing
from .tts import TtsEngine, normalize, split_sentences
from .worldstate import WorldStateStore

SEED_NPCS = [
    # Диего — проводник новичков у ворот Старого лагеря
    dict(npc_id="NPC:2211", script_name="SLD_101_Diego", display_name="Диего", guild="SLD",
         attitude="FRIEND", hp=120, pos=Vec3(1230.0, -320.0, 8820.0), waypoint="OC_GATE_GUARD",
         routine="Rtn_Start_1", inventory={"ITMW_1H_SWORD": 1, "ITAROCK": 6}),
    # Стражник у ворот — фон
    dict(npc_id="NPC:3001", script_name="OC_1201_THORUS", display_name="Торус", guild="OC",
         attitude="NEUTRAL", hp=150, pos=Vec3(1250.0, -320.0, 8815.0), waypoint="OC_GATE_GUARD",
         routine="Rtn_Start_2", inventory={"ITMW_2H_SWORD": 1}),
    # Торговец в Старом лагере
    dict(npc_id="NPC:3002", script_name="OC_1202_FISK", display_name="Фиск", guild="OC",
         attitude="NEUTRAL", hp=80, pos=Vec3(1330.0, -321.0, 8790.0), waypoint="OC_MARKET",
         routine="Rtn_Start_3", is_trader=True, inventory={"ITMI_GOLD": 120, "ITFO_APPLE": 6}),
]

SEED_PLAYER = dict(npc_id="PLAYER", display_name="Каторжник", hp=88, mana=0, gold=12,
                   pos=Vec3(1240.5, -320.0, 8831.2),
                   inventory=[{"code": "ITAROCK", "count": 4}, {"code": "ITMISWORD", "count": 1}])

SEED_WAYPOINTS = [
    ("OC_GATE_GUARD", Vec3(1230.0, -320.0, 8820.0)),
    ("OC_MARKET", Vec3(1330.0, -321.0, 8790.0)),
    ("OC_SMITHY", Vec3(1360.0, -321.0, 8810.0)),
    ("OC_BAR", Vec3(1290.0, -321.0, 8850.0)),
    ("OC_OLD_CAMP", Vec3(1400.0, -322.0, 8700.0)),
]


def make_snapshot(seq: int = 1, game_time: int = 720, weather: str = "SUNNY") -> WorldSnapshot:
    raw = {
        "world_name": "WORLD.ZEN", "seq": seq, "day": 1, "game_time": game_time,
        "weather": weather, "player": SEED_PLAYER,
        "npcs_nearby": [dict(n) for n in SEED_NPCS],
        "world_flags": {"CHAPTER": 1, "OC_ORC_ATTACK": False},
    }
    return WorldSnapshot.from_raw(raw)


def seed(store: WorldStateStore) -> None:
    for name, pos in SEED_WAYPOINTS:
        store.add_waypoint("WORLD.ZEN", name, pos)
    snap = make_snapshot()
    store.apply_snapshot(snap)


# --- сценарий демонстрации -------------------------------------------------

# Каждый шаг: событие + цепочка ответов модели.
# Цепочка из двух ответов — это ретрай после отказа валидатора: сначала
# «плохой» ход с галлюцинациями, затем исправленный.
DEMO: list[tuple[str, dict[str, Any], list[LlmReply]]] = [
    (
        "npc_focus",
        {"npc_id": "NPC:2211", "distance": 13.4},
        [LlmReply(text="Новичок у ворот. Диего оценивает его, стражник держит дистанцию.",
                  tool_calls=[
                      {"id": "c1", "function": {"name": "npc_say", "arguments": {
                          "npc_id": "NPC:2211",
                          "text": "Ты новенький? Держись меня, здесь не любят тех, кто один.",
                          "emotion_anim": "FRIENDLY"}}},
                      {"id": "c2", "function": {"name": "set_attitude", "arguments": {
                          "npc_id": "NPC:2211", "target_id": "PLAYER", "value": "FRIEND"}}},
                  ])],
    ),
    (
        "player_line",
        {"npc_id": "NPC:2211", "text": "Я сюда не по своей воле попал. Что за место?"},
        [
            # первая попытка — с галлюцинациями, валидатор обязан отклонить обе
            LlmReply(text="Пробую позвать того, кого нет в мире.",
                     tool_calls=[
                         {"id": "c3", "function": {"name": "npc_say", "arguments": {
                             "npc_id": "NPC:9999", "text": "Я тебя знаю!", "emotion_anim": "ANGRY"}}},
                         {"id": "c4", "function": {"name": "move_to_waypoint", "arguments": {
                             "world_name": "WORLD.ZEN", "waypoint_name": "NW_CITY_ENTRANCE",
                             "npc_id": "NPC:2211"}}},
                     ]),
            # вторая попытка — модель прочитала отказы и исправилась
            LlmReply(text="Диего отвечает по существу и не даёт уйти в сторону.",
                     tool_calls=[
                         {"id": "c5", "function": {"name": "npc_say", "arguments": {
                             "npc_id": "NPC:2211",
                             "text": "Это Колония. Сюда сбрасывают всех, кому не повезло. "
                                     "Хочешь выжить — не спорь со стражей.",
                             "emotion_anim": "NEUTRAL"}}},
                     ]),
        ],
    ),
    (
        "theft",
        {"owner_id": "NPC:3002", "item_code": "ITFO_APPLE", "witness_ids": ["NPC:3001"]},
        [LlmReply(text="Кражу видел стражник — нужна тихая угроза, а не драка.",
                  tool_calls=[
                      {"id": "c6", "function": {"name": "npc_whisper_or_shout", "arguments": {
                          "npc_id": "NPC:2211",
                          "text": "Тихо. Фиск заметил, как ты шарил по прилавку. Верни — и никто не узнает.",
                          "radius": 2.5, "emotion_anim": "SUSPICIOUS"}}},
                      {"id": "c7", "function": {"name": "set_world_flag", "arguments": {
                          "world_name": "WORLD.ZEN", "flag": "OC_THEFT_SEEN", "value": True}}},
                  ])],
    ),
    (
        "time_of_day",
        {"day": 1, "hour": 22, "phase": "НОЧЬ"},
        [LlmReply(text="Ночь. Пора менять распорядок стражи.",
                  tool_calls=[
                      {"id": "c8", "function": {"name": "set_time", "arguments": {
                          "world_name": "WORLD.ZEN", "hour": 22}}},
                      {"id": "c9", "function": {"name": "change_routine", "arguments": {
                          "npc_id": "NPC:3001", "routine": "Rtn_Start_3",
                          "from_hour": 22, "to_hour": 6}}},
                      {"id": "c10", "function": {"name": "npc_say", "arguments": {
                          "npc_id": "NPC:3001",
                          "text": "Смена. Пошёл я на стену, тут нечего ловить.",
                          "emotion_anim": "TIRED"}}},
                  ])],
    ),
]


def confirm_simulated_commands(store: WorldStateStore, world: str, commands) -> None:
    """Мок считает каждую валидную команду исполненной, как command_result: ok."""
    raw = [cmd.as_raw() for cmd in commands]
    store.queue_commands("simulator", world, raw)
    for command in raw:
        store.resolve_command("simulator", command["cmd_id"], "ok")


def run_demo(store: WorldStateStore, memory: Memory, client, out=sys.stdout) -> dict[str, Any]:
    director = Director(store, memory, client)
    tts = TtsEngine(cache_dir=pathlib.Path(".cache/tts"))
    report: dict[str, Any] = {"turns": []}

    for kind, payload, replies in DEMO:
        if isinstance(client, ScriptedLlm):
            client.replies = list(replies)
        ev = Event(kind=kind, payload=payload)
        store.log_event(ev, world_name="WORLD.ZEN")
        res = director.handle(slot="dialog", world_name="WORLD.ZEN", event=ev)
        confirm_simulated_commands(store, "WORLD.ZEN", res.commands)
        director.remember_turn("WORLD.ZEN", res.lines, ev)

        print(f"\n=== событие: {kind} {json.dumps(payload, ensure_ascii=False)}", file=out)
        for th in res.thoughts:
            print(f"  · мысль: {textwrap.shorten(th, 100)}", file=out)
        for ln in res.lines:
            if ln["kind"] == "say":
                name = (store.npc(ln["npc_id"]) or {}).get("display_name", ln["npc_id"])
                print(f"  {name} [{ln['emotion']}]: {ln['text']}", file=out)
                for utt in tts.split(ln["npc_id"], ln["text"], voice_id=f"{ln['npc_id']}_v1",
                                     emotion=ln["emotion"]):
                    print(f"     └ tts {utt.key[:10]}… «{textwrap.shorten(utt.sentence, 60)}»", file=out)
        for cmd in res.commands:
            print(f"  → {cmd.tool} {json.dumps(cmd.args, ensure_ascii=False)[:110]}", file=out)
        for r in res.rejects:
            print(f"  ✗ отказ: {r}", file=out)
        if res.error:
            print(f"  !! ошибка LLM: {res.error}", file=out)
        report["turns"].append({
            "event": kind,
            "commands": [c.as_raw() for c in res.commands],
            "lines": res.lines,
            "rejects": res.rejects,
            "usage": res.usage.as_dict(),
        })
    return report


def interactive(store: WorldStateStore, memory: Memory, client) -> None:
    director = Director(store, memory, client)
    print("Реплики за игрока. Пустая строка — выход. Команда /state — срез мира.")
    while True:
        try:
            text = input("\nВы> ").strip()
        except (EOFError, KeyboardInterrupt):
            return
        if not text:
            return
        if text == "/state":
            snap = store.snapshot("WORLD.ZEN")
            print(json.dumps({"world": snap.world_name if snap else None,
                              "player": snap.player.display_name if snap and snap.player else None,
                              "npcs": [n.display_name for n in (snap.npcs.values() if snap else [])]},
                             ensure_ascii=False, indent=2))
            continue
        ev = Event(kind="player_line", payload={"npc_id": "NPC:2211", "text": text, "display_name": "Диего"})
        store.log_event(ev, "WORLD.ZEN")
        res = director.handle(slot="dialog", world_name="WORLD.ZEN", event=ev)
        confirm_simulated_commands(store, "WORLD.ZEN", res.commands)
        if res.error:
            print(f"! {res.error}")
        for ln in res.lines:
            if ln["kind"] == "say":
                print(f"Диего: {ln['text']}")
            elif ln["kind"] == "choice":
                print("Варианты: " + " | ".join(ln["options"]))
        for r in res.rejects:
            print(f"✗ {r}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Мок движка для отладки режиссёра")
    ap.add_argument("--db", default=".cache/sim.sqlite3", help="файл состояния")
    ap.add_argument("--interactive", action="store_true", help="ручной ввод реплик")
    ap.add_argument("--live", action="store_true", help="реальная LLM по ключу из конфига")
    ap.add_argument("--config", default="launcher/config.json")
    args = ap.parse_args(argv)

    pathlib.Path(args.db).parent.mkdir(parents=True, exist_ok=True)
    store = WorldStateStore(args.db)
    if not store.npcs("WORLD.ZEN"):
        seed(store)
    memory = Memory(store, HashingEmbedder())

    if args.live:
        cfg_path = pathlib.Path(args.config)
        if not cfg_path.exists():
            print(f"нет конфига {cfg_path}: сначала запустите лаунчер или создайте его")
            return 2
        routing = load_routing(json.loads(cfg_path.read_text(encoding="utf-8")))
        client = ChatClient(routing.provider, routing.model_for("dialog"))
        print(f"модель: {routing.describe()}")
    else:
        client = ScriptedLlm()

    if args.interactive:
        interactive(store, memory, client)
        return 0

    report = run_demo(store, memory, client)
    out = pathlib.Path(".cache/sim-report.json")
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nотчёт: {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
