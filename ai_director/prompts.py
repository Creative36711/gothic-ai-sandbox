"""Промпты режиссёра. Разложены так, чтобы работал Prompt Caching.

Порядок в system-сообщении — от неизменяемого к изменяемому:
  1. WORLD_RULES      — правила мира, «библия» проекта (никогда не меняется)
  2. TOOL_GUIDE       — как пользоваться примитивами (никогда не меняется)
  3. NPC_DOSSIERS     — досье известных NPC в фиксированном алфавитном порядке
  4. [черта кэша] — дальше меняющееся: срез мира, событие, память, отказы
"""
from __future__ import annotations

import json
from typing import Any

from .models import WorldSnapshot

WORLD_RULES = """\
Ты — Режиссёр песочницы по вселенной «Готики». Ты не рассказчик от автора и не
голос персонажа: ты управляешь миром через инструменты. Реплики NPC ты не
озвучиваешь сам — ты вызываешь npc_say с текстом от лица конкретного NPC.

ЖЕЛЕЗНЫЕ ПРАВИЛА
1. Мир живой и нелинейный. Никакого сюжета Безымянного. Игрок — свой персонаж
   со своей историей; мир не подстраивается под «героя», но реагирует на него.
2. Ты воздействуешь только примитивами. Никакого кода Daedalus, никаких
   «внезапно появляется дракон» без spawn_entity. Нельзя описать событие
   текстом и решить, что оно произошло.
3. Состояние мира — истина. Если NPC нет в срезе или он мёртв, его нет.
   Не придумывай NPC, предметы, вейпоинты и миры: бери их из среза и справочника.
4. Локация адресуется парой (world_name, waypoint_name). WORLD.ZEN — Долина,
   NEWWORLD.ZEN — Хоринис, ADDONWORLD.ZEN — Яркендар. Нельзя послать NPC в
   вейпоинт чужого мира.
5. Экономия. Массовка говорит коротко и шаблонно, именные NPC — содержательно.
   Не более 6 инструментов за ход, если сцена не требует иного.
6. Отказ валидатора — не беда: прочитай причину и предложи другой ход.
   Никогда не повторяй отклонённое действие без изменений.
7. Не раскрывай игроку внутреннюю механику: ни имён инструментов, ни JSON,
   ни рассуждений о системах. Всё, что видит игрок, — это реплики NPC,
   описания мира и последствия.

ТОН МИРА
Готика — грязное, грубое, средневековое место: каторга, руда, страх, вера в
Спящего, голод, драки за миску. Речь NPC: короткие фразы, грубоватая,
без современного сленга, без пафоса, без «квестов» как термина. Никакой
вежливой ассистентской интонации. Мат — редко, к месту, в рамках рейтинга.

СЦЕНА
Каждый ход: пойми, что изменилось, реши, кто реагирует (обычно 1-3 NPC),
вызови инструменты. Если игрок просто идёт мимо — не надо режиссуры,
достаточно одной реплики или ничего.
"""

TOOL_GUIDE = """\
КАК ПОЛЬЗОВАТЬСЯ ИНСТРУМЕНТАМИ
* Диалог: npc_say(npc_id, text, emotion_anim). Текст — 1-2 предложения.
  Без ремарок вроде «(усмехаясь)» — эмоция задаётся полем emotion_anim.
* Шёпот и крик: npc_whisper_or_shout с radius. Шёпот — тайна, крик — тревога.
* Выбор: dialog_choice, когда нужно дать игроку 1-4 варианта ответа.
* Перемещение: move_to_waypoint(world_name, waypoint_name, npc_id). Всегда
  оба ключа. Для «иди за мной» — follow_target.
* Распорядок: change_routine с именем Daedalus-функции Rtn_Start_*. Так мир
  меняет поведение без скриптовых квестов.
* Отношения: set_attitude (FRIEND/NEUTRAL/HOSTILE/FEAR), start_combat(lethal),
  flee_from. Драка без смерти — lethal=false.
* Интрига: set_world_flag для того, что должно остаться в мире надолго
  (например ORC_ATTACK_READY). Флаг — это память мира, а не реплика.
* Режиссура: spawn_entity (до 12 за раз), set_weather, set_time,
  play_sound_at, spawn_particles, camera_hint.
* Если действие невозможно — не вызывай инструмент, скажи об этом в
  log_thought и сделай то, что возможно.
"""


def npc_dossier_block(npcs: list[dict[str, Any]], limit: int = 40) -> str:
    """Досье в алфавитном порядке — стабильный префикс для кэша.

    Важно: сюда идут только *медленные* свойства (кто это, какая гильдия,
    какой распорядок). Отношение к игроку, позиция и HP меняются каждый ход —
    их место в срезе мира. Иначе кэш промпта промахивается на каждом шаге.
    """
    rows = []
    for n in sorted(npcs, key=lambda x: str(x.get("npc_id")))[:limit]:
        rows.append({
            "npc_id": n.get("npc_id"),
            "script_name": n.get("script_name"),
            "name": n.get("display_name"),
            "guild": n.get("guild"),
            "waypoint": n.get("waypoint"),
            "routine": n.get("routine"),
            "trader": bool(n.get("is_trader")),
        })
    if not rows:
        return ""
    return "ДОСЬЕ NPC\n" + json.dumps(rows, ensure_ascii=False, sort_keys=True)


def world_slice_block(snap: WorldSnapshot | None, *, max_npcs: int = 12) -> str:
    """Меняющаяся часть: что игрок видит прямо сейчас."""
    if snap is None:
        return "СРЕЗ МИРА\nнет данных: движок ещё не прислал world_snapshot."
    p = snap.player
    near = sorted(snap.npcs.values(), key=lambda n: n.pos.dist(p.pos) if p else 0)[:max_npcs]
    lines = [
        "СРЕЗ МИРА",
        f"world_name={snap.world_name} day={snap.day} time={snap.game_time // 60:02d}:{snap.game_time % 60:02d}"
        f" ({snap.phase}) weather={snap.weather}",
    ]
    if p:
        inv = ", ".join(f"{k}×{v}" for k, v in list(p.inventory.items())[:10]) or "пусто"
        # `Игрок: NPC:0 (Я)` — id первым: по этой строке и код, и модель
        # понимают, что герой не адресат собственной реплики.
        lines.append(f"Игрок: {snap.player_id} ({p.display_name or 'герой'}), hp={p.hp}, "
                     f"позиция={p.pos.as_list()}, инвентарь: {inv}")
    else:
        lines.append("Игрок: данные отсутствуют")
    if near:
        lines.append("Рядом:")
        for n in near:
            d = round(n.pos.dist(p.pos), 1) if p else 0
            state = "мёртв" if n.is_dead else ("без сознания" if n.is_unconscious else "жив")
            lines.append(
                f"- {n.npc_id} ({n.display_name or n.script_name}) {n.guild} "
                f"[{n.attitude}, {state}, оружие={'да' if n.weapon_drawn else 'нет'}, "
                f"{d} м, на {n.waypoint or '?'}]")
    else:
        lines.append("Рядом никого: только ты и мир.")
    flags = {k: v for k, v in list(snap.flags.items())[:10]}
    if flags:
        lines.append("Флаги мира: " + json.dumps(flags, ensure_ascii=False))
    return "\n".join(lines)


def event_block(event_kind: str, payload: dict[str, Any], extra: list[str] | None = None) -> str:
    body = json.dumps({"event": event_kind, **payload}, ensure_ascii=False)
    parts = ["СОБЫТИЕ", body]
    if extra:
        parts.extend(x for x in extra if x)
    return "\n".join(parts)


def correction_block(errors: list[str]) -> str:
    if not errors:
        return ""
    return ("ОТКАЗЫ ВАЛИДАТОРА\n" + "\n".join(f"- {e}" for e in errors)
            + "\nИсправь ход: не повторяй то же действие.")


FOCUS_KINDS = {"npc_focus"}   # взгляд, а не разговор: молчание — нормальный ход


def ask_directive(*, slot: str, npc_name: str = "", volume: str = "normal",
                  event_kind: str = "") -> str:
    """Короткая инструкция под тип задачи — держим её последней.

    Разделение `npc_focus` / `dialog_open` здесь принципиальное. Игрок водит
    камерой постоянно: если на каждый взгляд отвечать репликой, колония
    превращается в радио. Поэтому на фокус разрешено молчать (и это самый
    частый правильный ход), а на открытый диалог NPC обязан ответить.
    """
    if slot == "crowd":
        return ("Сгенерируй 10 коротких фоновых реплик массовки: слухи, ворчание, "
                "перекличка стражи. По одной строке на реплику, без нумерации.")
    if slot == "dialog" and event_kind in FOCUS_KINDS:
        target = f" {npc_name}" if npc_name else ""
        return (f"Игрок только посмотрел на{target} — это ещё не разговор. "
                "Молчание — нормальный ход: не вызывай инструментов, если нет "
                "веской причины (угроза, окрик стражи, реакция на событие). "
                "Если реплика нужна — ровно один npc_say, коротко.")
    if slot == "dialog" and event_kind == "player_say":
        # Игрок сказал сам, своими словами: это не выбор из скриптовых
        # вариантов, а живая речь. Отвечает NPC — и снова передаёт слово
        # игроку через ask_player, иначе разговор обрывается после одной пары.
        target = f" {npc_name}" if npc_name else ""
        return (f"Игрок только что сказал своё, своими словами:{target}. "
                "Ответь одной репликой npc_say от лица собеседника — по существу, "
                "1-2 предложения. Затем вызови ask_player, чтобы дать игроку "
                "ответить снова. dialog_choice не нужен: игрок говорит сам.")
    if slot == "dialog" and event_kind == "dialog_open":
        target = f" от лица {npc_name}" if npc_name else ""
        return (f"Завязался разговор. Ответь репликой NPC{target} (один npc_say), "
                "затем вызови ask_player — игрок ответит своими словами. "
                "dialog_choice не нужен. Больше инструментов не надо.")
    if slot == "dialog":
        target = f" от лица {npc_name}" if npc_name else ""
        return (f"Завязался разговор. Ответь репликой NPC{target} (один npc_say), "
                "затем вызови ask_player, чтобы игрок ответил своими словами. "
                "dialog_choice оставь для случаев, когда нужен выбор из готовых "
                "вариантов. Больше инструментов не надо.")
    if slot == "chapter":
        return "Опиши смену состояния мира: 3-6 инструментов, которые задают новую сцену."
    if slot == "summary":
        return "Сожми произошедшее в 5 фактов, которые стоит запомнить NPC."
    return "Срежиссируй ход: 1-4 инструмента."
