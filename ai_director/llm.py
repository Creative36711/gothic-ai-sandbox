"""Клиент LLM через OpenAI-совместимый HTTP. Только stdlib.

Особенности, которые нам нужны:
* tool calling (`tools` + `tool_choice: auto`);
* **Prompt Caching** — неизменяемые блоки (правила мира, справочник функций,
  досье NPC) кладутся в начало system-сообщения, байт-в-байт одинаково,
  чтобы провайдер попал в кэш префикса;
* учёт usage с `cached_tokens`, чтобы пресеты «стоимость за 10 часов» можно
  было считать по факту, а не на глаз.
"""
from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Callable

from .presets import KEYLESS_PROVIDERS, Provider


@dataclass(slots=True)
class Usage:
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cached_tokens: int = 0
    calls: int = 0

    def add(self, other: "Usage") -> None:
        self.prompt_tokens += other.prompt_tokens
        self.completion_tokens += other.completion_tokens
        self.cached_tokens += other.cached_tokens
        self.calls += other.calls

    def as_dict(self) -> dict[str, int]:
        return {
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "cached_tokens": self.cached_tokens,
            "calls": self.calls,
        }

    def cache_hit_rate(self) -> float:
        if not self.prompt_tokens:
            return 0.0
        return self.cached_tokens / self.prompt_tokens


@dataclass(slots=True)
class LlmReply:
    text: str = ""
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    usage: Usage = field(default_factory=Usage)
    raw: dict[str, Any] = field(default_factory=dict)
    error: str = ""

    @property
    def ok(self) -> bool:
        return not self.error


class LlmError(RuntimeError):
    pass


class ChatClient:
    """Тонкая обёртка над /chat/completions."""

    def __init__(self, provider: Provider, model: str, *, timeout: float = 60.0,
                 temperature: float = 0.7, max_retries: int = 2,
                 transport: Callable[[urllib.request.Request, float], bytes] | None = None):
        self.provider = provider
        self.model = model
        self.timeout = timeout
        self.temperature = temperature
        self.max_retries = max_retries
        self._transport = transport or self._default_transport
        self.usage = Usage()

    # -- транспорт --------------------------------------------------------
    @staticmethod
    def _default_transport(req: urllib.request.Request, timeout: float) -> bytes:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read()

    def _headers(self) -> dict[str, str]:
        h = {"Content-Type": "application/json"}
        if self.provider.api_key:
            h["Authorization"] = f"Bearer {self.provider.api_key}"
        if self.provider.id == "openrouter":
            h.setdefault("HTTP-Referer", "https://github.com/Creative36711/gothic-ai-sandbox")
            h.setdefault("X-Title", "Gothic AI Sandbox")
        h.update(self.provider.extra_headers)
        return h

    # -- основной вызов ----------------------------------------------------
    def complete(self, messages: list[dict[str, Any]], *, tools: list[dict[str, Any]] | None = None,
                 tool_choice: str | dict[str, Any] = "auto", temperature: float | None = None,
                 max_tokens: int = 900) -> LlmReply:
        # Ключ нужен не всем: local и публичные шлюзы (ovh, pollinations)
        # принимают запросы анонимно. Список — в presets.KEYLESS_PROVIDERS,
        # чтобы «нужен ли ключ» решалось в одном месте.
        if not self.provider.api_key and self.provider.id not in KEYLESS_PROVIDERS:
            return LlmReply(error="no_api_key: укажите ключ в лаунчере "
                                  "(launcher.py key set --provider <id>)")
        body: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "temperature": self.temperature if temperature is None else temperature,
            "max_tokens": max_tokens,
            "stream": False,
        }
        if tools:
            body["tools"] = tools
            body["tool_choice"] = tool_choice

        raw_bytes = json.dumps(body, ensure_ascii=False).encode()
        last_err = ""
        for attempt in range(self.max_retries + 1):
            req = urllib.request.Request(self.provider.chat_url(), data=raw_bytes,
                                         headers=self._headers(), method="POST")
            try:
                data = json.loads(self._transport(req, self.timeout))
                return self._parse(data)
            except urllib.error.HTTPError as e:
                try:
                    raw = e.read()
                    detail = raw.decode("utf-8", "replace")[:500] if isinstance(raw, bytes) else str(raw)[:500]
                except Exception:
                    detail = str(e.reason) if hasattr(e, "reason") else "http error"
                last_err = f"HTTP {e.code}: {detail}"
                if e.code in (400, 401, 403, 404):
                    break                      # повтор не поможет
            except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as e:
                last_err = f"{type(e).__name__}: {e}"
            if attempt < self.max_retries:
                time.sleep(0.8 * (attempt + 1))
        return LlmReply(error=last_err or "unknown llm error")

    def _parse(self, data: dict[str, Any]) -> LlmReply:
        usage = Usage(calls=1)
        u = data.get("usage") or {}
        usage.prompt_tokens = int(u.get("prompt_tokens", 0) or 0)
        usage.completion_tokens = int(u.get("completion_tokens", 0) or 0)
        details = u.get("prompt_tokens_details") or {}
        usage.cached_tokens = int(details.get("cached_tokens", 0) or 0)
        if not usage.cached_tokens:
            usage.cached_tokens = int(u.get("cache_read_input_tokens", 0) or 0)
        self.usage.add(usage)

        choices = data.get("choices") or []
        if not choices:
            return LlmReply(error="empty choices", usage=usage, raw=data)
        msg = choices[0].get("message") or {}
        calls = []
        for i, tc in enumerate(msg.get("tool_calls") or []):
            fn = tc.get("function") or {}
            args = fn.get("arguments")
            if isinstance(args, str):
                try:
                    args = json.loads(args or "{}")
                except json.JSONDecodeError:
                    args = {"__raw": args}
            calls.append({"id": tc.get("id") or f"call_{i}", "type": "function",
                          "function": {"name": fn.get("name", ""), "arguments": args or {}}})
        return LlmReply(text=str(msg.get("content") or ""), tool_calls=calls, usage=usage, raw=data)


class FailoverLlm:
    """Несколько шлюзов подряд: лимит одного — не приговор разговору.

    Публичные шлюзы без ключа живут по лимиту на IP: OVH отдаёт
    `429 API rate limit exceeded` ровно тогда, когда игрок заговорил с NPC,
    и режиссёр молчит, хотя рядом работает второй бесплатный шлюз.
    Переключение — это другой сервис, а не повтор того же запроса: история
    диалога и инструменты уходят туда целиком, поэтому ответ остаётся
    осмысленным.

    Первый ответивший выигрывает; ошибки собираются в текст, чтобы в логе
    было видно, почему не ответил ни один.
    """

    def __init__(self, chain: list["ChatClient"]):
        self.chain = [c for c in chain if c is not None]
        self.usage = self.chain[0].usage if self.chain else Usage()

    def complete(self, messages: list[dict[str, Any]], **kw: Any) -> LlmReply:
        errors: list[str] = []
        for client in self.chain:
            reply = client.complete(messages, **kw)
            if reply.ok:
                if errors:
                    # Пишем в stdout моста: без этой строки в логе виден
                    # только «медленно», а не «первый шлюз упёрся в лимит».
                    print("[llm] переключился на", client.provider.id,
                          "после:", " | ".join(errors), flush=True)
                return reply
            errors.append(f"{client.provider.id}: {reply.error}")
            # 401/403 у одного шлюза ничего не говорят про следующий: у него
            # свой ключ (или его нет вовсе), поэтому пробуем дальше всегда.
        return LlmReply(error="; ".join(errors) or "no llm providers")


def build_client(routing: Any) -> "FailoverLlm | ChatClient":
    """Клиент под Routing: основной шлюз плюс бесплатные запасные.

    Запасные подключаются только к шлюзам без ключа. Если человек заплатил
    за ProxyAPI, тихая подмена на бесплатный шлюз была бы сюрпризом: он
    платит за качество и должен видеть именно свой провайдер.
    """
    from .presets import KEYLESS_MODELS, fallback_providers

    primary = ChatClient(routing.provider, routing.model_for("dialog"))
    if routing.provider.id not in KEYLESS_PROVIDERS:
        return primary
    chain = [primary]
    for prov in fallback_providers(routing):
        model = KEYLESS_MODELS.get(prov.id)
        if model:
            chain.append(ChatClient(prov, model))
    return FailoverLlm(chain) if len(chain) > 1 else primary


class ScriptedLlm:
    """Заглушка для симулятора: отдаёт заранее заданные ответы.

    Позволяет прогонять режиссёра, валидатор и TTS-кэш без сети и без ключей.
    """

    def __init__(self, replies: list[LlmReply] | None = None):
        self.replies = list(replies or [])
        self.calls: list[list[dict[str, Any]]] = []
        self.usage = Usage()

    def complete(self, messages, *, tools=None, tool_choice="auto", temperature=None, max_tokens=900) -> LlmReply:
        self.calls.append(messages)
        if self.replies:
            reply = self.replies.pop(0)
        else:
            reply = LlmReply(text="...")
        self.usage.add(reply.usage)
        return reply


_NPC_ID_RE = re.compile(r"NPC:\d+")


# Строка списка «Рядом»: `- NPC:13 (Торус) 2 [NEUTRAL, жив, ...]`.
# Регулярка намеренно строгая: раньше брался первый попавшийся `NPC:<n>`, и
# если рядом никого не было, это оказывался сам игрок из строки «Игрок: ...».
_NEARBY_ROW_RE = re.compile(r"^-\s*(NPC:\d+)\s", re.MULTILINE)
# Строка игрока в срезе мира.
_PLAYER_ROW_RE = re.compile(r"^Игрок:\s*(NPC:\d+)", re.MULTILINE)


def player_npc_id(messages) -> str:
    """Id самого игрока, если он есть в контексте (строка «Игрок: …»)."""
    for msg in messages or []:
        content = msg.get("content") if isinstance(msg, dict) else None
        if not isinstance(content, str):
            continue
        m = _PLAYER_ROW_RE.search(content)
        if m:
            return m.group(1)
    return ""


def first_npc_id(messages) -> str:
    """Id NPC, с которым можно говорить прямо сейчас.

    Нужен живой заглушке: на настоящей игре id персонажа заранее неизвестен, а
    валидатор справедливо отклоняет реплики несуществующим адресатам.

    Порядок поиска важен и был причиной живого бага `npc_say NPC:0`:

    1. блок «Рядом:» — только строки списка (`- NPC:13 (…)`), а не любое
       упоминание id. Раньше при пустом срезе поиск проваливался дальше и
       цеплял «Игрок: NPC:0 …» — герой говорил сам с собой;
    2. если рядом никого, но в контексте есть СОБЫТИЕ с `npc_id` (фокус на
       персонаже, диалог) — говорим с ним;
    3. досье — самый последний вариант: там лежат все, кого мир когда-либо
       показывал, включая игрока, поэтому герой исключается явно.

    Пустая строка — честный ответ «говорить не с кем»: лучше промолчать, чем
    выдать реплику не тому.
    """
    player = player_npc_id(messages)

    # 1. Кто реально стоит рядом.
    for msg in messages or []:
        content = msg.get("content") if isinstance(msg, dict) else None
        if not isinstance(content, str) or "Рядом" not in content:
            continue
        tail = content[content.index("Рядом"):]
        for m in _NEARBY_ROW_RE.finditer(tail):
            if m.group(1) != player:
                return m.group(1)

    # 2. Событие прямо называет адресата (фокус/диалог).
    for msg in messages or []:
        content = msg.get("content") if isinstance(msg, dict) else None
        if not isinstance(content, str) or "СОБЫТИЕ" not in content:
            continue
        tail = content[content.index("СОБЫТИЕ"):]
        m = re.search(r'"npc_id"\s*:\s*"(NPC:\d+)"', tail)
        if m and m.group(1) != player:
            return m.group(1)

    # 3. Досье — но герой не адресат собственной реплики.
    for msg in messages or []:
        content = msg.get("content") if isinstance(msg, dict) else None
        if not isinstance(content, str):
            continue
        for m in _NPC_ID_RE.finditer(content):
            if m.group(0) != player:
                return m.group(0)
    return ""


class SnapshotEchoLlm:
    """Заглушка для проверки моста на живой игре.

    Отвечает репликой первому NPC из контекста. Позволяет прогнать полный круг
    «движок → режиссёр → команда → субтитр в игре» без ключа и без сети.
    """

    def __init__(self, text: str = "Я тебя слушаю, странник. Говори коротко."):
        self.text = text
        self.calls: list[Any] = []
        self.usage = Usage()

    def complete(self, messages, *, tools=None, tool_choice="auto",
                 temperature=None, max_tokens=900) -> LlmReply:
        self.calls.append(messages)
        npc_id = first_npc_id(messages)
        if not npc_id:
            # Говорить не с кем. Пустой tool_calls — честный ответ: режиссёр
            # промолчит, а не отдаст реплику герою (`NPC:0` в живом прогоне).
            return LlmReply(text="(рядом никого, реплики нет)", usage=Usage(calls=1))
        return LlmReply(
            text="(эхо-заглушка)",
            usage=Usage(calls=1),
            tool_calls=[{"id": "echo1", "type": "function", "function": {
                "name": "npc_say",
                "arguments": {"npc_id": npc_id, "text": self.text,
                              "emotion_anim": "NEUTRAL"}}}],
        )


def build_system_prompt(immutable_blocks: list[str], dynamic_blocks: list[str]) -> list[dict[str, Any]]:
    """Собирает messages так, чтобы кэшировался префикс.

    Порядок жёсткий и стабильный:
      1) правила мира (не меняется никогда),
      2) справочник инструментов (тот же tools.json),
      3) досье NPC в фиксированном порядке,
      4) — и только потом меняющееся: срез мира, событие, память.
    Всё, что выше черты, не должно содержать времени, id сессии, случайных
    ключей — иначе кэш промахивается каждый ход.
    """
    frozen = "\n\n".join(immutable_blocks).strip()
    moving = "\n\n".join(dynamic_blocks).strip()
    messages: list[dict[str, Any]] = []
    if frozen:
        messages.append({"role": "system", "content": frozen})
    if moving:
        messages.append({"role": "user", "content": moving})
    return messages
