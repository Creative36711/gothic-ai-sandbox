"""Режиссёр: из события и среза мира — в валидный набор команд.

Цикл одного хода:
    event + world_snapshot
      → собрать промпт (кэшируемый префикс + меняющийся хвост)
      → LLM с tools
      → разобрать tool_calls
      → провалидировать пакет (невалидные → отказы модели, один ретрай)
      → вернуть Command[] и предварительные реплики без изменения мира
      → после command_result мост фиксирует подтверждённые эффекты
"""
from __future__ import annotations

import json
import pathlib
import re
from dataclasses import dataclass, field
from typing import Any

from .llm import ChatClient, LlmReply, ScriptedLlm, Usage, build_system_prompt
from .memory import Memory
from .models import Command, Event, ToolCall, WorldSnapshot
from .prompts import (DIALOG_RULES, TOOL_GUIDE, WORLD_RULES, ask_directive,
                      correction_block, dialog_history_block, event_block,
                      npc_dossier_block, world_slice_block)
from .validator import Validator
from .worldstate import WorldStateStore

TOOLS_FILE = pathlib.Path(__file__).resolve().parent.parent / "scripts_tools" / "tools.json"


def load_tools_spec() -> list[dict[str, Any]]:
    if not TOOLS_FILE.exists():
        return []
    payload = json.loads(TOOLS_FILE.read_text(encoding="utf-8"))
    return [{"type": "function", "function": t["function"]} for t in payload.get("tools", [])]


@dataclass
class TurnResult:
    commands: list[Command] = field(default_factory=list)
    lines: list[dict[str, Any]] = field(default_factory=list)   # что сказать/озвучить
    rejects: list[str] = field(default_factory=list)
    thoughts: list[str] = field(default_factory=list)
    usage: Usage = field(default_factory=Usage)
    error: str = ""

    def as_batch(self) -> dict[str, Any]:
        from .models import new_id
        return {"type": "commands", "cmd_batch_id": new_id("batch"),
                "commands": [c.as_raw() for c in self.commands]}


_LINE_PREFIX = ("npc:", "реплика:", "ответ:", "ответ npc:", "текст:", "say:")

# Модель иногда отвечает не tool_call, а текстом вызова — `npc_say(npc_id="…",
# text="…") ask_player()`. Если принять это за реплику, игрок увидит в диалоге
# строчку кода (живой кадр 2026-12-11). Такой текст не реплика: из него можно
# только вынуть `text="…"`, остальное выбрасываем.
_TOOL_CALL_RE = re.compile(r"\b(npc_say|npc_whisper_or_shout|npc_emote|dialog_choice|"
                           r"ask_player|player_say|log_thought|say|whisper)\s*\(")
_TOOL_TEXT_RE = re.compile(r"""text\s*=\s*(["'])(.*?)\1""", re.S)


_ASK_PLAYER_RE = re.compile(r"\bask_player\s*\(")

# Имена инструментов: если они попали в текст реплики, это точно не речь NPC.
_TOOL_NAMES = ("npc_say", "ask_player", "dialog_choice", "log_thought",
               "npc_emote", "player_say", "npc_whisper")


def _wants_player_input(text: str) -> bool:
    """Просил ли текст модели открыть поле игроку (`ask_player()`)."""
    return bool(_ASK_PLAYER_RE.search(text))


def _strip_tool_calls(text: str) -> tuple[str, bool]:
    """Похоже ли на вызов инструмента и что из него можно спасти.

    Возвращает (текст реплики, был ли вызов). Если `text=` в вызове есть —
    берём его содержимое (это и есть то, что модель хотела сказать). Если нет —
    реплики нет вовсе, и лучше промолчать, чем показать игроку код.
    """
    if not _TOOL_CALL_RE.search(text):
        return text, False
    found = _TOOL_TEXT_RE.search(text)
    if not found:
        return "", True
    return " ".join(found.group(2).split()), True


# Служебные обороты, которые модель вставляет в реплику. Живой кадр
# 2026-12-11: в диалоговом окне стояло «Диего сказал: "Ты, что ли…"? Теперь
# нужно вызвать ask_player, чтобы игрок ответил» — это режиссёрский текст,
# а не речь NPC. Игроку такое показывать нельзя ни при каких условиях.
_META_MARKERS = (
    "ask_player", "npc_say", "dialog_choice", "log_thought", "npc_emote",
    "player_say", "dialog_open",
    "теперь нужно", "теперь вызвать", "нужно вызвать", "чтобы игрок ответил",
    "чтобы игрок мог ответить", "чтобы продолжить разговор",
    "вызвать ", "вызываю ", "вызываем ", "вызывается ",
    # Модель пересказывает саму инструкцию — из директивы в речь.
    "инструмент", "функци", "вызов ", "вызова ",
    "реплика npc", "ответ npc",
    # Эхо результата инструмента (живой прогон 2026-12-12): «Возвращаемое
    # слово: "Кто"» — это не речь, а выгрузка из протокола.
    "возвращаемое слово", "возвращаю ", "возвращаем ", "результат:",
    "result:", "аргумент", "параметр",
    # Служебные пометки в скобках и «роль».
    "(npc)", "[npc]", "npc:",
)


def _strip_speaker_prefix(text: str, npc_name: str = "") -> str:
    """Убрать имя говорящего в начале реплики.

    Живой прогон 2026-12-12: пришло «Ксардас: Дай бог, молчи!» — движок сам
    добавляет имя в журнал, и оно задваивалось. Режем только когда слева
    действительно имя (из досье или одно слово с большой буквы) и после него
    двоеточие: «Ксардас: …» — да, «Он сказал: …» — тоже пересказ.
    """
    if not text:
        return text
    known = npc_name.strip().lower()
    m = re.match(r"^\s*([^:\n]{1,24}?)\s*[:\uFF1A]\s*(.+)$", text, re.S)
    if not m:
        return text
    head = m.group(1).strip()
    rest = m.group(2).strip()
    if not rest:
        return text
    low = head.lower()
    if low == known or (head[:1].isupper() and len(head.split()) <= 2
                        and low not in ("npc", "замечание", "примечание")):
        return rest
    return text


def _trim_to_speech(text: str) -> str:
    """Вырезать из ответа собственно речь NPC.

    Два частых вида брака у слабых моделей:
      * `Диего сказал: "…"` — пересказ в третьем лице (его и видно на кадре);
      * `… Теперь нужно вызвать ask_player, чтобы игрок ответил` — режиссёрская
        инструкция, попавшая в субтитр.
    Возвращает только то, что похоже на реплику, иначе пусто.
    """
    t = " ".join(str(text).split())
    if not t:
        return ""
    low = t.lower()
    # Служебный оборот всегда идёт хвостом: отрезаем от него и до конца.
    cut = len(t)
    for marker in _META_MARKERS:
        pos = low.find(marker)
        if pos == 0:
            # Инструкция начинается с самого служебного слова: речи тут нет.
            return ""
        if pos > 0:
            cut = min(cut, pos)
    if cut < len(t):
        t = t[:cut].rstrip(" ,.;:—-")
        # От служебного оборота остался огрызок в одно-два слова без знака
        # конца («Использую», «Сейчас ») — это не реплика, а обрубок мысли.
        if len(t.split()) < 3 and not t.endswith((".", "!", "?", "…")):
            return ""
    # Сначала ремарки в скобках: «(усмехаясь)» — не речь, эмоция задаётся
    # полем emotion_anim, и в субтитре скобки выглядят как брак.
    t = re.sub(r"\s*\([^)]{0,40}\)\s*", " ", t).strip()
    # Хвост-пересказ после реплики: «… — сказал он, и замолчал».
    for sep in (" — ", " – ", " - "):
        pos = t.find(sep)
        if 8 < pos < len(t) - 3:
            tail = t[pos:].lower()
            if any(w in tail for w in ("сказал", "сказала", "добавил", "молч",
                                       "инструмент", "npc", "игрок", "и всё")):
                t = t[:pos].rstrip(" ,;:—-")
                break
    # `Имя сказал: "…"` / `Имя говорит: «…»` — берём то, что в кавычках.
    m = re.search(r'[:\uFF1A]\s*["\u00ab\u201c]([^"\u00bb\u201d]{2,})["\u00bb\u201d]', t)
    if m:
        head = t[:m.start()].lower()
        if any(w in head for w in ("сказал", "говорит", "ответил", "спросил")):
            t = m.group(1)
    return t.strip()


def _looks_like_line(text: str) -> bool:
    """Похоже ли это на речь человека.

    Свободные шлюзы иногда отвечают мусором: `X...`, `{"text": …}`, кусками
    кода. Показать такое в диалоговом окне хуже, чем промолчать (живой кадр
    2026-12-11), поэтому репликой считаем только текст, где есть буквы и нет
    признаков разметки.
    """
    letters = sum(ch.isalpha() for ch in text)
    if letters < 2:
        return False
    if any(sym in text for sym in ("{", "}", "```", "<|", "\n\n", "()", "=>")):
        return False
    low = text.lower()
    if any(m in low for m in _TOOL_NAMES):
        return False
    return True


def _one_say_per_turn(calls: list[ToolCall], slot: str) -> list[ToolCall]:
    """В диалоге — одна реплика на ход.

    Живой прогон 2026-12-12 с бесплатной моделью: на одно событие пришло пять
    `npc_say` подряд, и все ушли в движок одним пакетом. На экране это выглядит
    как «NPC выпалил монолог из пяти фраз без паузы» — ровно то, на что игрок
    жалуется: не заваливать текстом. Оставляем ПОСЛЕДНЮЮ реплику — модель к
    ней шла, первые обычно разогрев, — и сохраняем порядок с остальными
    инструментами (npc_say должен идти до ask_player).
    """
    if slot != "dialog":
        return calls
    says = [c for c in calls if c.tool in ("npc_say", "npc_whisper_or_shout")]
    if len(says) <= 1:
        return calls
    keep = says[-1]
    out: list[ToolCall] = []
    for c in calls:
        if c.tool in ("npc_say", "npc_whisper_or_shout") and c is not keep:
            continue
        out.append(c)
    return out


def _as_npc_line(thoughts: list[str], npc_name: str = "") -> str:
    """Вытащить реплику из свободного текста модели.

    Слабая бесплатная модель любит обрамлять ответ: «Реплика: «...»»,
    кавычки, markdown, пояснения после. Лишнее отрезаем — субтитр должен
    выглядеть как речь NPC, а не как выгрузка из чата.
    """
    for raw in reversed(thoughts):
        text = " ".join(str(raw).split())
        if not text:
            continue
        text, was_call = _strip_tool_calls(text)
        if was_call:
            # Модель написала вызов вместо вызова. Реквизит `text="…"` уже
            # вынут, дальше чистим его как обычную реплику.
            if not text:
                continue
        lowered = text.lower()
        for prefix in _LINE_PREFIX:
            if lowered.startswith(prefix):
                text = text[len(prefix):].strip()
                break
        for quote in ('"', "«", "“"):
            if text.startswith(quote):
                closing = {'"': '"', "«": "»", "“": "”"}[quote]
                end = text.rfind(closing)
                if end > 0:
                    text = text[1:end]
                break
        text = text.replace("**", "").replace("*", "").strip()
        text = _trim_to_speech(text)
        text = _strip_speaker_prefix(text, npc_name)
        if not _looks_like_line(text):
            continue
        if len(text) > 220:
            # Обрыв по слову: многоточие посреди слова выглядит как баг.
            text = text[:220].rsplit(" ", 1)[0].rstrip(" ,.;:") + "…"
        if text:
            return text
    return ""


class Director:
    def __init__(self, store: WorldStateStore, memory: Memory, client: ChatClient | ScriptedLlm,
                *, validator: Validator | None = None, tools: list[dict[str, Any]] | None = None,
                 max_tools_per_turn: int = 6):
        self.store = store
        self.memory = memory
        self.client = client
        self.validator = validator or Validator(store)
        self.tools = tools if tools is not None else load_tools_spec()
        self.max_tools = max_tools_per_turn
        self.log: list[str] = []

    # ------------------------------------------------------------------
    def build_messages(self, *, slot: str, event: Event | None, world_name: str,
                       extra_dynamic: list[str] | None = None,
                       rejects: list[str] | None = None) -> list[dict[str, Any]]:
        # В разговоре «библия мира» и каталог примитивов только мешают: модель
        # начинает режиссировать вслух («теперь нужно вызвать…»). Ей нужны
        # правила разговора и один инструмент — npc_say.
        dialoging = slot == "dialog" or slot == "focus" or (
            event is not None and event.kind in {"dialog_open", "player_say", "npc_focus"})
        frozen = [WORLD_RULES, DIALOG_RULES if dialoging else TOOL_GUIDE]
        dossiers = npc_dossier_block(self.store.npcs(world_name))
        if dossiers:
            frozen.append(dossiers)

        snap = self.store.snapshot(world_name)
        moving = [world_slice_block(snap)]
        if event is not None:
            extra: list[str] = []
            npc_id = str(event.payload.get("npc_id") or "")
            # Движок присылает в событии только id. Имя берём из снимка: без
            # него модель пишет реплику «безымянному NPC:17» и путает роли.
            if npc_id and not event.payload.get("display_name"):
                if row := self.store.npc(npc_id, world_name):
                    event.payload["display_name"] = row.get("display_name") or ""
            if npc_id:
                ctx = self.memory.context_block(npc_id, event.payload.get("text", "") or event.kind,
                                                name=str(event.payload.get("display_name", "")))
                if ctx:
                    extra.append(ctx)
                # История разговора: без неё модель на каждом ходу знакомится
                # заново и повторяет одни и те же вопросы. 12 реплик — это
                # примерно один разговор целиком, и он ещё дешёвый.
                recent = self.store.recent_dialogues(npc_id, 12)
                if recent:
                    extra.append(dialog_history_block(
                        [{"speaker": r["speaker"], "text": r["text"]} for r in reversed(recent)],
                        npc_name=str(event.payload.get("display_name", ""))))
            moving.append(event_block(event.kind, event.payload, extra))
        moving.append(ask_directive(slot=slot,
                                    npc_name=str((event.payload.get("display_name") if event else "") or ""),
                                    event_kind=str(event.kind if event else "")))
        if rejects:
            moving.append(correction_block(rejects))
        if extra_dynamic:
            moving.extend(extra_dynamic)
        return build_system_prompt(frozen, moving)

    # ------------------------------------------------------------------
    def handle(self, *, slot: str, world_name: str, event: Event | None = None,
               extra_dynamic: list[str] | None = None,
               capabilities: set[str] | None = None) -> TurnResult:
        result = TurnResult()
        tools = [t for t in self.tools if capabilities is None or
                 t["function"]["name"] in capabilities]
        rejects: list[str] = []       # отказы текущей попытки — уходят модели
        all_rejects: list[str] = []   # копятся для отчёта: видно, что модель лечилась
        calls: list[ToolCall] = []

        for attempt in range(2):
            messages = self.build_messages(slot=slot, event=event, world_name=world_name,
                                          extra_dynamic=extra_dynamic, rejects=rejects)
            reply: LlmReply = self.client.complete(messages, tools=tools)
            result.usage.add(reply.usage)
            if not reply.ok:
                result.error = reply.error
                return result
            if reply.text.strip():
                result.thoughts.append(reply.text.strip())
            calls = [ToolCall.from_raw(tc) for tc in reply.tool_calls]
            if not calls:
                # Модель ответила обычным текстом, без tool_call. Бесплатные шлюзы
                # так делают регулярно: реплика есть, а движок её не видит.
                # Принимаем текст как npc_say — но только если он похож на речь,
                # и с одной повторной попыткой: иначе в диалоге оказывается
                # `X...` или строчка кода (живой кадр 2026-12-11).
                if slot == "dialog" and event is not None \
                        and event.kind in {"dialog_open", "player_say"}:
                    npc = str(event.payload.get("npc_id") or "").strip()
                    speaker = str((event.payload.get("display_name") if event else "") or "")
                    line = _as_npc_line([reply.text], speaker)
                    asked = bool(npc) and _wants_player_input(reply.text)
                    if npc and line:
                        calls = [ToolCall(call_id="fallback-text", tool="npc_say",
                                          args={"npc_id": npc, "text": line})]
                        self.log.append(f"fallback: текст модели принят как реплика {npc}")
                    if asked:
                        calls.append(ToolCall(call_id="fallback-ask", tool="ask_player",
                                              args={"npc_id": npc}))
                        self.log.append(f"fallback: модель просила ответ игрока — "
                                        f"открываю поле ({npc})")
                    if line or asked:
                        break
                    if attempt == 0 and reply.text.strip():
                        rejects = [f"ответ не похож на реплику NPC: {reply.text.strip()[:60]!r}. "
                                   f"Ответь ровно одним вызовом npc_say с текстом 1-2 предложения."]
                        all_rejects.extend(rejects)
                        continue
                    self.log.append(f"fallback: ответ модели не реплика, промолчали: "
                                    f"{reply.text.strip()[:80]!r}")
                break

            good, bad = self.validator.filter_batch(calls, world_name)
            rejects = [msg for _, msg in bad]
            if capabilities is not None:
                unsupported = [c for c in good if c.tool not in capabilities]
                good = [c for c in good if c.tool in capabilities]
                rejects.extend(f"unsupported_tool: {c.tool} не поддерживается движком" for c in unsupported)
            all_rejects.extend(rejects)
            if rejects and attempt == 0:
                continue                       # дали модели шанс исправиться
            calls = good  # даже если все вызовы отклонены, в движок ничего не уйдёт
            break

        calls = _one_say_per_turn(calls, slot)
        if len(calls) > self.max_tools:
            calls = calls[: self.max_tools]
        for c in calls:
            cmd, line = self._materialize(c, world_name)
            if cmd:
                result.commands.append(cmd)
            if line:
                result.lines.append(line)
        result.rejects = all_rejects
        return result

    # ------------------------------------------------------------------
    def _materialize(self, call: ToolCall, world_name: str) -> tuple[Command | None, dict[str, Any] | None]:
        """Строим команду без изменения состояния: результат подтвердит движок."""
        tool, args = call.tool, dict(call.args)
        line = None

        if tool == "log_thought":
            self.log.append(str(args.get("text", "")))
            return None, None

        if tool == "npc_say":
            line = {"kind": "say", "npc_id": args["npc_id"], "text": args["text"],
                    "emotion": args.get("emotion_anim", "NEUTRAL")}
        elif tool == "npc_whisper_or_shout":
            line = {"kind": "say", "npc_id": args["npc_id"], "text": args["text"],
                    "emotion": args.get("emotion_anim", "NEUTRAL"),
                    "radius": args.get("radius", 5)}
        elif tool == "dialog_choice":
            line = {"kind": "choice", "npc_id": args["npc_id"],
                    "prompt": args.get("prompt", ""), "options": args.get("options", [])}

        return Command(tool=tool, args=args, delay_ms=int(args.pop("_delay_ms", 0) or 0)), line

    # ------------------------------------------------------------------
    def remember_turn(self, world_name: str, lines: list[dict[str, Any]],
                      event: Event | None = None) -> None:
        """После хода — в долговременную память. Важное, не всё подряд."""
        for ln in lines:
            if ln["kind"] != "say":
                continue
            npc_id = str(ln["npc_id"])
            text = str(ln["text"])
            importance = 0.8 if event and event.kind in ("death", "theft", "damage") else 0.4
            self.memory.remember(npc_id, f"Сказал игроку: «{text}»", world_name=world_name,
                                 kind="speech", importance=importance)
        if event and event.kind in ("death", "theft", "damage", "zone_enter"):
            for npc in self.store.npcs(world_name)[:20]:
                self.memory.remember(str(npc["npc_id"]),
                                     f"Свидетелем события {event.summary()}",
                                     world_name=world_name, kind="witness", importance=0.7)


class Balancer:
    """Пакетная генерация фона: 10-15 слухов одним вызовом, раз в N игровых часов."""

    def __init__(self, director: Director):
        self.director = director

    def crowd_batch(self, world_name: str, n: int = 12) -> list[str]:
        res = self.director.handle(slot="crowd", world_name=world_name,
                                   extra_dynamic=[f"Нужно ровно {n} реплик."])
        text = "\n".join(res.thoughts + [l.get("text", "") for l in res.lines])
        return [ln.strip(" -—•") for ln in text.splitlines() if ln.strip()][:n]

    def summarize(self, world_name: str, npc_id: str) -> str:
        res = self.director.handle(slot="summary", world_name=world_name,
                                   event=Event(kind="summarize", payload={"npc_id": npc_id}))
        return "\n".join(res.thoughts)


def estimate_cost(usage: Usage, *, preset_price_10h: int, hours: float = 10.0) -> dict[str, Any]:
    """Грубая проверка пресета: сколько токенов ушло и на сколько это часов.

    Цифры пресетов — ориентир, а не биллинг. Смысл функции: поймать момент,
    когда пресет «Путник» вдруг жрёт как «Избранный» (например, кэш промпта
    перестал попадать).
    """
    total = usage.prompt_tokens + usage.completion_tokens
    per_hour = total / hours if hours else 0
    return {
        "usage": usage.as_dict(),
        "cache_hit_rate": round(usage.cache_hit_rate(), 3),
        "tokens_per_hour": int(per_hour),
        "preset_price_10h": preset_price_10h,
        "budget_tokens_10h": int(per_hour * 10),
    }
