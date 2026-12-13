#!/usr/bin/env python3
"""Генератор `scripts_tools/tools.json` — атомарные примитивы режиссёра.

Формат — OpenAI function calling (`{"type":"function","function":{...}}`).
Держим источник правды здесь: таблица читается глазами и диффится по-человечески,
а JSON рядом с ней — то, что реально уходит в LLM.

Запуск:  python scripts_tools/gen_tools.py
"""
from __future__ import annotations

import json
import pathlib

S = {"type": "string"}
I = {"type": "integer"}
N = {"type": "number"}
B = {"type": "boolean"}
WORLD = {"type": "string", "description": "Имя .zen, например WORLD.ZEN или NEWWORLD.ZEN"}
WP = {"type": "string", "description": "Вейпоинт внутри указанного мира, например OC_GATE_GUARD"}
NPC = {"type": "string", "description": "npc_id из world_snapshot (например NPC:2211) или PLAYER"}
ITEM = {"type": "string", "description": "Код предмета Daedalus, например ITAROCK или ITMW_1H_SWORD"}
EMO = {
    "type": "string",
    "enum": ["NEUTRAL", "FRIENDLY", "ANGRY", "SUSPICIOUS", "AFRAID", "MOCKING", "TIRED", "THREAT"],
    "description": "Эмоция; маппится в анимацию и в TTS emotion_tag",
}


def tool(name: str, desc: str, props: dict, required: list[str], group: str, writes: bool = True):
    return {
        "type": "function",
        "x-group": group,
        "x-writes-world": writes,
        "function": {
            "name": name,
            "description": desc,
            "parameters": {
                "type": "object",
                "properties": props,
                "required": required,
                "additionalProperties": False,
            },
        },
    }


TOOLS = [
    # --- коммуникация -------------------------------------------------------
    tool("npc_say", "NPC произносит реплику игроку вслух. Основной инструмент диалога.",
         {"npc_id": NPC, "text": {"type": "string", "description": "Реплика, 1-2 предложения, без ремарок"},
          "emotion_anim": EMO}, ["npc_id", "text"], "communication"),

    # `ask_player` был добавлен в `tools.json` руками (шаг ③), а в генератор не
    # попал: `gen_tools.py` его не знал и стирал из файла при каждом прогоне.
    # CI это ловит («tools.json соответствует генератору»), но проверка гоняла
    # генератор на чистом дереве и диффа не видела — дефект жил тихо.
    # Держим источником правды здесь, рядом с остальными примитивами.
    tool("ask_player", "Открыть игроку поле ввода реплики. Игра ставится на паузу, "
                       "пока человек печатает; его ответ придёт событием player_say. "
                       "Зови после реплики NPC, когда ход за игроком.",
         {"npc_id": {"type": "string", "description": "С кем говорит игрок: npc_id из world_snapshot"},
          "hint": {"type": "string", "description": "Короткая подсказка над полем ввода (необязательно)"}},
         ["npc_id"], "communication", writes=False),

    tool("npc_whisper_or_shout", "Реплика с управляемой слышимостью: шёпот не слышат соседние NPC, крик слышат все в радиусе.",
         {"npc_id": NPC, "text": S, "radius": {"type": "number", "description": "Метры; <3 — шёпот, >15 — крик"},
          "emotion_anim": EMO}, ["npc_id", "text", "radius"], "communication"),

    tool("npc_emote", "Проиграть эмоцию/жест без реплики (смех, угроза, отступить).",
         {"npc_id": NPC, "emotion_anim": EMO, "duration_ms": I}, ["npc_id", "emotion_anim"], "communication"),

    tool("dialog_choice", "Показать игроку варианты ответа. Использовать, когда нужен выбор без свободного ввода.",
         {"npc_id": NPC, "prompt": S,
          "options": {"type": "array", "maxItems": 4, "items": S}}, ["npc_id", "options"], "communication"),

    tool("log_thought", "Записать рассуждение режиссёра в лог. Не влияет на мир и не тратит ход игрока.",
         {"text": S}, ["text"], "diagnostics", writes=False),

    # --- инвентарь и торговля ----------------------------------------------
    tool("transfer_item", "Передать предметы между игроком и NPC. Меняет суммы золота, если item_code = ITMI_GOLD.",
         {"from_id": NPC, "to_id": NPC, "item_code": ITEM, "count": I}, ["from_id", "to_id", "item_code", "count"], "inventory"),

    tool("open_trade_window", "Открыть у игрока окно торговли с NPC; multiplier масштабирует закупочные цены.",
         {"npc_id": NPC, "multiplier": {"type": "number", "description": "0.5 — щедро, 2.0 — грабёж"}},
         ["npc_id"], "inventory"),

    tool("equip_item", "Надеть/взять в руки предмет NPC или игрока.",
         {"npc_id": NPC, "item_code": ITEM,
          "slot": {"type": "string", "enum": ["melee", "ranged", "armor", "torch", "unequip"]}},
         ["npc_id", "item_code", "slot"], "inventory"),

    tool("spawn_item", "Положить предмет в мир или в сундук по вейпоинту.",
         {"world_name": WORLD, "waypoint_name": WP, "item_code": ITEM, "count": I},
         ["world_name", "waypoint_name", "item_code", "count"], "inventory"),

    # --- отношения и бой ----------------------------------------------------
    # Значения — ровно те, что есть в движке (Attitude: HOSTILE/ANGRY/NEUTRAL/
    # FRIENDLY). `FEAR` убран намеренно: модели нельзя предлагать то, что
    # движок не умеет, — она вызовет, получит `unknown_attitude` и потратит
    # ход. `target_id` пока может быть только PLAYER: личное отношение в порте
    # G1 работает парой с игроком, NPC↔NPC считается по таблице гильдий.
    tool("set_attitude", "Изменить отношение NPC к игроку: FRIEND / NEUTRAL / ANGRY / HOSTILE.",
         {"npc_id": NPC,
          "target_id": {"type": "string", "description": "Пока только PLAYER: личное отношение в этом порте задаётся парой с игроком"},
          "value": {"type": "string", "enum": ["FRIEND", "NEUTRAL", "ANGRY", "HOSTILE"]}},
         ["npc_id", "target_id", "value"], "relations"),

    tool("set_guild_relation", "Изменить отношение между фракциями (лагеря, гильдии).",
         {"guild_a": S, "guild_b": S,
          "value": {"type": "string", "enum": ["ALLY", "NEUTRAL", "HOSTILE"]}},
         ["guild_a", "guild_b", "value"], "relations"),

    tool("start_combat", "Начать бой. lethal=false — до нокаута (без смерти), true — до смерти.",
         {"npc_id": NPC, "target_id": NPC, "lethal": B}, ["npc_id", "target_id", "lethal"], "relations"),

    tool("stop_combat", "Остановить бой и убрать оружие у NPC.",
         {"npc_id": NPC}, ["npc_id"], "relations"),

    tool("flee_from", "NPC убегает от цели (страх, отступление, паника).",
         {"npc_id": NPC, "from_id": NPC}, ["npc_id", "from_id"], "relations"),

    # --- движение и распорядок ---------------------------------------------
    tool("move_to_waypoint", "Идти к вейпоинту. Ключ (world_name, waypoint_name) обязателен — миры разные.",
         {"world_name": WORLD, "waypoint_name": WP, "npc_id": NPC,
          "run": {"type": "boolean", "description": "true — бегом"}},
         ["world_name", "waypoint_name", "npc_id"], "movement"),

    tool("move_to_pos", "Идти в точку с координатами в указанном мире.",
         {"world_name": WORLD, "pos": {"type": "array", "minItems": 3, "maxItems": 3, "items": N}, "npc_id": NPC},
         ["world_name", "pos", "npc_id"], "movement"),

    tool("follow_target", "Сопровождать цель, держа дистанцию.",
         {"npc_id": NPC, "target_id": NPC, "distance": N}, ["npc_id", "target_id"], "movement"),

    tool("change_routine", "Сменить суточный распорядок NPC (Rtn_Start_*), например поставить стражника в патруль.",
         {"npc_id": NPC, "routine": {"type": "string", "description": "Имя Daedalus-функции, например Rtn_Start_2"},
          "from_hour": I, "to_hour": I}, ["npc_id", "routine"], "movement"),

    tool("play_anim", "Проиграть анимацию (стоит, сидит, куёт, молится, обыск трупа).",
         {"npc_id": NPC, "anim": S}, ["npc_id", "anim"], "movement"),

    # --- режиссура событий --------------------------------------------------
    tool("spawn_entity", "Создать NPC/монстра по шаблону Daedalus у вейпоинта.",
         {"world_name": WORLD, "template_code": {"type": "string", "description": "Например SLD_101_Diego или ORC_WARRIOR"},
          "waypoint_name": WP, "count": I, "attitude": {"type": "string", "enum": ["FRIEND", "NEUTRAL", "HOSTILE"]}},
         ["world_name", "template_code", "waypoint_name"], "director"),

    tool("despawn_entity", "Убрать NPC из мира (уход, побег в туман, смерть без трупа).",
         {"npc_id": NPC}, ["npc_id"], "director"),

    tool("set_world_flag", "Поставить флаг мира — моделирует ход интриги/глав без скриптовых квестов.",
         {"world_name": WORLD, "flag": S, "value": B}, ["world_name", "flag", "value"], "director"),

    tool("set_weather", "Погода мира: SUNNY / RAIN / STORM / FOG / NIGHT_FOG.",
         {"world_name": WORLD, "weather": {"type": "string", "enum": ["SUNNY", "RAIN", "STORM", "FOG", "NIGHT_FOG"]}},
         ["world_name", "weather"], "director"),

    tool("set_time", "Перевести игровое время (смена фазы, скачок на утро).",
         {"world_name": WORLD, "hour": I, "day": I}, ["world_name", "hour"], "director"),

    tool("play_sound_at", "Проиграть звук/шум в точке мира (шаги за спиной, крик в тумане).",
         {"world_name": WORLD, "waypoint_name": WP, "sound": S, "radius": N},
         ["world_name", "waypoint_name", "sound"], "director"),

    tool("spawn_particles", "Визуальный эффект в точке (пыль, искры, магия).",
         {"world_name": WORLD, "waypoint_name": WP, "fx": S}, ["world_name", "waypoint_name", "fx"], "director"),

    # --- прогресс и карта ---------------------------------------------------
    tool("set_quest_state", "Состояние квеста/интриги: OPEN / RUNNING / DONE / FAILED.",
         {"quest_code": S, "state": {"type": "string", "enum": ["OPEN", "RUNNING", "DONE", "FAILED"]}},
         ["quest_code", "state"], "progress"),

    tool("give_xp", "Начислить опыт (награда за сцену, красноречие, разоблачение).",
         {"npc_id": NPC, "amount": I}, ["npc_id", "amount"], "progress"),

    tool("reveal_map_area", "Открыть часть карты мира (выдал карту, слух о месте).",
         {"world_name": WORLD, "area": S}, ["world_name", "area"], "progress"),

    tool("teleport_player", "Телепорт игрока к вейпоинту в конкретном мире.",
         {"world_name": WORLD, "waypoint_name": WP}, ["world_name", "waypoint_name"], "progress"),

    tool("camera_hint", "Подсказка камере для сцены: LOOK_AT / SHAKE / SLOW_ORBIT.",
         {"kind": {"type": "string", "enum": ["LOOK_AT", "SHAKE", "SLOW_ORBIT"]}, "target_id": NPC},
         ["kind"], "progress", writes=False),
]


def main() -> int:
    names = [t["function"]["name"] for t in TOOLS]
    assert len(names) == len(set(names)), "дубли имён инструментов"
    payload = {
        "$comment": "Сгенерировано scripts_tools/gen_tools.py — не править руками.",
        "schema_version": "0.1-draft",
        "protocol": "0.1",
        "tools": TOOLS,
    }
    out = pathlib.Path(__file__).with_name("tools.json")
    out.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    groups: dict[str, int] = {}
    for t in TOOLS:
        groups[t["x-group"]] = groups.get(t["x-group"], 0) + 1
    print(f"{out}: {len(TOOLS)} tools")
    for g, n in groups.items():
        print(f"  {g:<14} {n}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
