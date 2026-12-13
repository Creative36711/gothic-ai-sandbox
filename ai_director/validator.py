"""Валидатор действий — главный барьер против галлюцинаций.

Модель может выдумать: несуществующего NPC, предмет, вейпоинт, чужой мир,
далёкую цель, мёртвого собеседника, действие «в прошлом». Всё это отсекается
здесь, до отправки в движок, и возвращается модели как `tool_error`, чтобы она
перегенерировала ход — а не как исключение, которое рвёт сцену.

Проверки делятся на три класса:
  * структурные (типы, обязательные поля, enum) — по tools.json;
  * семантические (есть ли такой NPC/предмет/вейпоинт в этом мире);
  * физические (дистанция, живость, «нельзя говорить трупу»).
"""
from __future__ import annotations

import json
import math
import pathlib
from typing import Any

from .models import ToolCall, ValidationResult
from .worldstate import WorldStateStore

TOOLS_FILE = pathlib.Path(__file__).resolve().parent.parent / "scripts_tools" / "tools.json"

# Насколько близко цель должна быть для разных действий (метры).
RANGE = {
    "npc_say": 20.0,
    "npc_whisper_or_shout": 25.0,
    "npc_emote": 25.0,
    "dialog_choice": 25.0,
    "transfer_item": 4.0,
    "open_trade_window": 4.0,
    "equip_item": 6.0,
    "start_combat": 40.0,
    "flee_from": 60.0,
    "follow_target": 80.0,
    "move_to_pos": 20000.0,
}

# Действия, которые нельзя делать с мёртвым NPC.
NEEDS_ALIVE = {
    "npc_say", "npc_whisper_or_shout", "npc_emote", "dialog_choice",
    "transfer_item", "open_trade_window", "equip_item", "start_combat",
    "stop_combat", "flee_from", "follow_target", "move_to_waypoint",
    "move_to_pos", "change_routine", "play_anim", "ask_player",
}

# Ровно то, что есть в движке (Attitude: HOSTILE/ANGRY/NEUTRAL/FRIENDLY).
# `FEAR` не существует в порте G1: раньше значение принималось валидатором,
# уходило в движок и отклонялось там — модель теряла ход на «ненастоящий»
# инструмент. Отсекаем здесь, до отправки.
ATTITUDES = {"FRIEND", "NEUTRAL", "ANGRY", "HOSTILE"}
EMOTIONS = {"NEUTRAL", "FRIENDLY", "ANGRY", "SUSPICIOUS", "AFRAID", "MOCKING", "TIRED", "THREAT"}
SLOTS = {"melee", "ranged", "armor", "torch", "unequip"}
WEATHERS = {"SUNNY", "RAIN", "STORM", "FOG", "NIGHT_FOG"}
QUEST_STATES = {"OPEN", "RUNNING", "DONE", "FAILED"}


class Validator:
    def __init__(self, store: WorldStateStore, tools_file: pathlib.Path = TOOLS_FILE):
        self.store = store
        self.specs: dict[str, dict[str, Any]] = {}
        self.writes: dict[str, bool] = {}
        self.known_items: set[str] = set()
        if tools_file.exists():
            payload = json.loads(tools_file.read_text(encoding="utf-8"))
            for t in payload.get("tools", []):
                fn = t.get("function", {})
                if fn.get("name"):
                    self.specs[fn["name"]] = fn
                    self.writes[fn["name"]] = bool(t.get("x-writes-world", True))
        self.errors: list[str] = []   # последние отказы — уходят модели в контекст

    # ------------------------------------------------------------------
    def known_tool(self, name: str) -> bool:
        return name in self.specs

    def validate(self, call: ToolCall, *, world_name: str) -> ValidationResult:
        spec = self.specs.get(call.tool)
        if spec is None:
            return ValidationResult(False, "unknown_tool", f"нет инструмента {call.tool!r}")

        struct = self._check_structure(spec, call.args)
        if not struct.ok:
            return struct

        fn = getattr(self, f"_check_{call.tool}", None)
        # Кто говорит — проверяем до текста. Адресат-игрок отсекается по снимку,
        # и делать это после разбора текста значит возвращать менее точную
        # причину (`empty_speech`) вместо настоящей (`speaker_is_player`).
        if call.tool in ("npc_say", "npc_whisper_or_shout", "npc_emote"):
            r = self._check_not_player_speaker(call, world_name)
            if not r.ok:
                return r
        if call.tool in ("npc_say", "npc_whisper_or_shout", "npc_emote", "dialog_choice"):
            r = self._check_talk(call)
            if not r.ok:
                return r
        if fn is not None:
            return fn(call, world_name)
        if call.tool in NEEDS_ALIVE:
            return self._check_targets_alive(call, world_name)
        return ValidationResult(True)

    # ------------------------------------------------------------------
    def _check_structure(self, spec: dict[str, Any], args: dict[str, Any]) -> ValidationResult:
        params = spec.get("parameters", {})
        props: dict[str, Any] = params.get("properties", {})
        required: list[str] = params.get("required", [])
        missing = [r for r in required if args.get(r) in (None, "")]
        if missing:
            return ValidationResult(False, "missing_args", f"нет полей: {', '.join(missing)}")
        extra = [k for k in args if k not in props]
        if extra:
            return ValidationResult(False, "unknown_args", f"лишние поля: {', '.join(extra)}")
        for key, val in args.items():
            schema = props[key]
            typ = schema.get("type")
            if typ == "string" and not isinstance(val, str):
                return ValidationResult(False, "type_error", f"{key}: ожидалась строка")
            if typ == "integer" and (not isinstance(val, int) or isinstance(val, bool)):
                return ValidationResult(False, "type_error", f"{key}: ожидалось целое")
            if typ == "number" and (not isinstance(val, (int, float)) or isinstance(val, bool)
                                    or not math.isfinite(val)):
                return ValidationResult(False, "type_error", f"{key}: ожидалось конечное число")
            if typ == "boolean" and not isinstance(val, bool):
                return ValidationResult(False, "type_error", f"{key}: ожидался bool")
            if typ == "array" and not isinstance(val, list):
                return ValidationResult(False, "type_error", f"{key}: ожидался список")
            enum = schema.get("enum")
            if enum and val not in enum:
                return ValidationResult(False, "bad_enum", f"{key}={val!r}, допустимо: {', '.join(enum)}")
        return ValidationResult(True)

    def _npc(self, npc_id: str, world_name: str) -> dict[str, Any] | None:
        if npc_id == "PLAYER":
            return self.store.npc("PLAYER", world_name) or {"npc_id": "PLAYER", "hp": 100,
                                                            "is_dead": 0, "x": 0, "y": 0, "z": 0}
        return self.store.npc(npc_id, world_name)

    def _check_targets_alive(self, call: ToolCall, world_name: str) -> ValidationResult:
        ids = [v for k, v in call.args.items() if k in ("npc_id", "target_id", "from_id", "to_id")]
        for npc_id in dict.fromkeys(ids):
            if not isinstance(npc_id, str):
                continue
            row = self._npc(npc_id, world_name)
            if row is None:
                return ValidationResult(False, "unknown_npc", f"{npc_id} нет в {world_name}")
            if call.tool in NEEDS_ALIVE and (row.get("is_dead") or row.get("hp", 1) <= 0):
                return ValidationResult(False, "npc_dead", f"{npc_id} мёртв")
        return ValidationResult(True)

    def _check_range(self, npc_id: str, world_name: str, limit: float) -> ValidationResult:
        snap = self.store.snapshot(world_name)
        if snap is None or snap.player is None:
            return ValidationResult(True)   # нет наблюдения — не выдумываем ошибку
        target = snap.npcs.get(npc_id)
        if target is None:
            return ValidationResult(True)
        d = snap.player.pos.dist(target.pos)
        if d > limit:
            return ValidationResult(False, "out_of_range", f"дистанция {d:.1f} м > {limit:.0f} м")
        return ValidationResult(True)

    # --- отдельные инструменты -----------------------------------------
    def _check_talk(self, call: ToolCall) -> ValidationResult:
        text = str(call.args.get("text", ""))
        if call.tool != "dialog_choice":
            if not text.strip():
                return ValidationResult(False, "empty_speech", "пустая реплика")
            if len(text) > 600:
                return ValidationResult(False, "speech_too_long", f"{len(text)} символов > 600")
            if any(ch in text for ch in "{}[]<>*_|"):
                return ValidationResult(False, "speech_has_markup",
                                        "в реплике разметка; эмоция задаётся emotion_anim")
            if text.lstrip().startswith("("):
                return ValidationResult(False, "speech_has_markup",
                                        "ремарка в скобках: нужен чистый текст реплики")
        return ValidationResult(True)

    def _check_not_player_speaker(self, call: ToolCall, world_name: str) -> ValidationResult:
        """Реплика NPC не может исходить от героя.

        Живой прогон 2026-12-09: настоящая модель (gpt-oss-20b через шлюз без
        ключа) на событии `session_started` вызвала `npc_say NPC:0` — то есть
        сказала реплику от лица игрока. Валидатор пропустил: `NPC:0` есть в
        таблице npcs, жив, рядом с собой. Реплика ушла и растворилась.

        Проверяем по факту: id текущего игрока приходит в снимке как
        `player.npc_id` и хранится в `snap.player_id`. Если он совпал с
        адресатом — это не «NPC заговорил», а модель перепутала роли.
        """
        npc_id = call.args.get("npc_id")
        if not isinstance(npc_id, str):
            return ValidationResult(True)
        snap = self.store.snapshot(world_name)
        if snap is None:
            return ValidationResult(True)   # нечем проверить — не выдумываем ошибку
        if npc_id in (snap.player_id, "PLAYER"):
            return ValidationResult(False, "speaker_is_player",
                                    f"{npc_id} — это игрок, а не собеседник")
        return ValidationResult(True)

    def _check_npc_say(self, call: ToolCall, world_name: str) -> ValidationResult:
        r = self._check_not_player_speaker(call, world_name)
        if not r.ok:
            return r
        r = self._check_targets_alive(call, world_name)
        return r if not r.ok else self._check_range(call.args["npc_id"], world_name, RANGE["npc_say"])

    def _check_npc_whisper_or_shout(self, call: ToolCall, world_name: str) -> ValidationResult:
        r = self._check_not_player_speaker(call, world_name)
        if not r.ok:
            return r
        r = self._check_targets_alive(call, world_name)
        if not r.ok:
            return r
        radius = float(call.args.get("radius", 5))
        if not 0.5 <= radius <= 60:
            return ValidationResult(False, "bad_radius", f"radius={radius}, допустимо 0.5..60")
        return self._check_range(call.args["npc_id"], world_name, RANGE["npc_whisper_or_shout"])

    def _check_npc_emote(self, call: ToolCall, world_name: str) -> ValidationResult:
        r = self._check_not_player_speaker(call, world_name)
        if not r.ok:
            return r
        r = self._check_targets_alive(call, world_name)
        return r if not r.ok else self._check_range(call.args["npc_id"], world_name, RANGE["npc_emote"])

    def _check_dialog_choice(self, call: ToolCall, world_name: str) -> ValidationResult:
        r = self._check_targets_alive(call, world_name)
        if not r.ok:
            return r
        opts = call.args.get("options") or []
        if not isinstance(opts, list) or not 1 <= len(opts) <= 4:
            return ValidationResult(False, "bad_options", "нужно 1..4 варианта")
        return ValidationResult(True)

    def _check_transfer_item(self, call: ToolCall, world_name: str) -> ValidationResult:
        r = self._check_targets_alive(call, world_name)
        if not r.ok:
            return r
        count = int(call.args.get("count", 0))
        if count <= 0 or count > 5000:
            return ValidationResult(False, "bad_count", f"count={count}")
        code = str(call.args["item_code"])
        holder = self._npc(str(call.args["from_id"]), world_name)
        inv: dict[str, int] = {}
        if holder:
            try:
                inv = json.loads(holder.get("inventory") or "{}")
            except json.JSONDecodeError:
                inv = {}
        if holder and holder.get("npc_id") != "PLAYER" and inv and code not in inv:
            return ValidationResult(False, "no_item", f"у {holder['npc_id']} нет {code}")
        if holder and inv and inv.get(code, 0) < count:
            return ValidationResult(False, "not_enough_items",
                                    f"у {holder['npc_id']} {inv.get(code, 0)}×{code}, просят {count}")
        return self._check_range(str(call.args["from_id"]), world_name, RANGE["transfer_item"])

    def _check_open_trade_window(self, call: ToolCall, world_name: str) -> ValidationResult:
        r = self._check_targets_alive(call, world_name)
        if not r.ok:
            return r
        row = self._npc(call.args["npc_id"], world_name) or {}
        if not row.get("is_trader"):
            return ValidationResult(False, "not_a_trader", f"{call.args['npc_id']} не торговец")
        mult = float(call.args.get("multiplier", 1.0))
        if not 0.2 <= mult <= 5.0:
            return ValidationResult(False, "bad_multiplier", f"multiplier={mult}")
        return self._check_range(call.args["npc_id"], world_name, RANGE["open_trade_window"])

    def _check_equip_item(self, call: ToolCall, world_name: str) -> ValidationResult:
        r = self._check_targets_alive(call, world_name)
        if not r.ok:
            return r
        slot = call.args.get("slot")
        if slot not in SLOTS:
            return ValidationResult(False, "bad_slot", f"slot={slot}")
        code = str(call.args.get("item_code") or "")
        if slot == "unequip":
            return ValidationResult(True)
        if not code:
            return ValidationResult(False, "missing_args", "item_code обязателен для equip")
        return self._check_range(call.args["npc_id"], world_name, RANGE["equip_item"])

    def _check_move_to_waypoint(self, call: ToolCall, world_name: str) -> ValidationResult:
        r = self._check_targets_alive(call, world_name)
        if not r.ok:
            return r
        w = str(call.args["world_name"]).upper()
        wp = str(call.args["waypoint_name"])
        known = {x["world_name"] for x in self.store.worlds()}
        if w not in known:
            return ValidationResult(False, "unknown_world",
                                    f"мир {w} не подключён; есть: {', '.join(sorted(known))}")
        if self.store.waypoint_count(w) == 0:
            # WayNet ещё не импортирован из .zen (первый запуск) — не выдумываем отказ
            return ValidationResult(True)
        if not self.store.has_waypoint(w, wp):
            return ValidationResult(False, "unknown_waypoint",
                                    f"в {w} нет вейпоинта {wp}")
        return ValidationResult(True)

    def _check_move_to_pos(self, call: ToolCall, world_name: str) -> ValidationResult:
        pos = call.args.get("pos") or []
        if len(pos) != 3 or not all(isinstance(v, (int, float)) and not isinstance(v, bool)
                                    and math.isfinite(v) for v in pos):
            return ValidationResult(False, "bad_pos", "pos должен быть [x,y,z]")
        snap = self.store.snapshot(str(call.args["world_name"]).upper())
        if snap and snap.player:
            from .models import Vec3
            if snap.player.pos.dist(Vec3(*pos)) > 4000:
                return ValidationResult(False, "too_far", "цель дальше 4 км — нужен переход мира")
        return ValidationResult(True)

    def _check_follow_target(self, call: ToolCall, world_name: str) -> ValidationResult:
        r = self._check_targets_alive(call, world_name)
        if not r.ok:
            return r
        dist = float(call.args.get("distance", 3.0))
        if not 1.0 <= dist <= 20.0:
            return ValidationResult(False, "bad_distance", f"distance={dist}")
        return ValidationResult(True)

    def _check_change_routine(self, call: ToolCall, world_name: str) -> ValidationResult:
        routine = str(call.args.get("routine", ""))
        if not routine.startswith("Rtn_Start"):
            return ValidationResult(False, "bad_routine",
                                    "распорядок должен быть Daedalus-функцией Rtn_Start_*")
        frm, to = call.args.get("from_hour"), call.args.get("to_hour")
        for h in (frm, to):
            if h is not None and not 0 <= int(h) <= 23:
                return ValidationResult(False, "bad_hour", f"час={h}")
        return self._check_targets_alive(call, world_name)

    def _check_spawn_entity(self, call: ToolCall, world_name: str) -> ValidationResult:
        w = str(call.args["world_name"]).upper()
        known = {x["world_name"] for x in self.store.worlds()}
        if w not in known:
            return ValidationResult(False, "unknown_world", f"мир {w} не подключён")
        count = int(call.args.get("count", 1))
        if not 1 <= count <= 12:
            return ValidationResult(False, "bad_count", f"count={count}, допустимо 1..12")
        tpl = str(call.args["template_code"])
        if not tpl.isupper() and not tpl[:1].isalpha():
            return ValidationResult(False, "bad_template", f"template_code={tpl!r}")
        return ValidationResult(True)

    def _check_set_attitude(self, call: ToolCall, world_name: str) -> ValidationResult:
        r = self._check_targets_alive(call, world_name)
        if not r.ok:
            return r
        if call.args.get("value") not in ATTITUDES:
            return ValidationResult(False, "bad_attitude", str(call.args.get("value")))
        return ValidationResult(True)

    def _check_start_combat(self, call: ToolCall, world_name: str) -> ValidationResult:
        r = self._check_targets_alive(call, world_name)
        if not r.ok:
            return r
        if call.args.get("npc_id") == call.args.get("target_id"):
            return ValidationResult(False, "self_combat", "NPC не может драться сам с собой")
        return ValidationResult(True)

    def _check_set_weather(self, call: ToolCall, world_name: str) -> ValidationResult:
        if call.args.get("weather") not in WEATHERS:
            return ValidationResult(False, "bad_weather", str(call.args.get("weather")))
        return ValidationResult(True)

    def _check_set_time(self, call: ToolCall, world_name: str) -> ValidationResult:
        hour = call.args.get("hour")
        if not isinstance(hour, int) or not 0 <= hour <= 23:
            return ValidationResult(False, "bad_hour", f"hour={hour}")
        return ValidationResult(True)

    def _check_set_quest_state(self, call: ToolCall, world_name: str) -> ValidationResult:
        if call.args.get("state") not in QUEST_STATES:
            return ValidationResult(False, "bad_state", str(call.args.get("state")))
        return ValidationResult(True)

    def _check_give_xp(self, call: ToolCall, world_name: str) -> ValidationResult:
        amount = int(call.args.get("amount", 0))
        if not 0 < amount <= 5000:
            return ValidationResult(False, "bad_amount", f"amount={amount}")
        return self._check_targets_alive(call, world_name)

    def _check_teleport_player(self, call: ToolCall, world_name: str) -> ValidationResult:
        w = str(call.args["world_name"]).upper()
        known = {x["world_name"] for x in self.store.worlds()}
        if w not in known:
            return ValidationResult(False, "unknown_world", f"мир {w} не подключён")
        return ValidationResult(True)

    def _check_spawn_item(self, call: ToolCall, world_name: str) -> ValidationResult:
        count = int(call.args.get("count", 1))
        if not 1 <= count <= 50:
            return ValidationResult(False, "bad_count", f"count={count}")
        w = str(call.args["world_name"]).upper()
        known = {x["world_name"] for x in self.store.worlds()}
        if w not in known:
            return ValidationResult(False, "unknown_world", f"мир {w} не подключён")
        return ValidationResult(True)

    # ------------------------------------------------------------------
    def filter_batch(self, calls: list[ToolCall], world_name: str) -> tuple[list[ToolCall], list[tuple[ToolCall, str]]]:
        """Возвращает (что отправляем, [(отказ, причина)]) — отказы идут модели."""
        good: list[ToolCall] = []
        bad: list[tuple[ToolCall, str]] = []
        for c in calls:
            r = self.validate(c, world_name=world_name)
            if r.ok:
                good.append(c)
            else:
                bad.append((c, r.as_tool_error()))
        self.errors = [f"{c.tool}: {e}" for c, e in bad]
        return good, bad
