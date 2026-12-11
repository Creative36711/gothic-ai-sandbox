"""Мост: WebSocket-сервер, который слушает движок.

Реализация на stdlib (RFC 6455, только текст, без расширений) — намеренно:
игрок не должен ставить `pip install websockets`, чтобы поиграть.
Для прод-нагрузки тот же интерфейс подключается к `uvicorn`+`websockets`,
но контракт (`protocols/bridge.md`) не меняется.

Эндпоинты:
  WS  /ws        — основной канал (движок → director → движок)
  GET /health    — проверка живости
  GET /metrics   — usage, кэш TTS, состояние мира (без секретов)
  POST /event    — HTTP-фолбэк для отладки, отвечает батчем команд
"""
from __future__ import annotations

import base64
import hashlib
import json
import pathlib
import socket
import socketserver
import struct
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable
from urllib.parse import parse_qs

from .director import Director
from .memory import Memory
from .navigation import Navigation  # noqa: F401  (тип в подписи)
from .models import Event, WorldSnapshot
from .tts import TtsEngine
from .worldstate import WorldStateStore

GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"

# Какой слот модели брать под какое событие.
SLOT_FOR_EVENT = {
    "npc_focus": "dialog",
    "dialog_open": "dialog",
    "player_line": "dialog",
    "player_say": "dialog",
    "trade_open": "dialog",
    "theft": "director",
    "damage": "director",
    "death": "director",
    "zone_enter": "director",
    "world_transition": "chapter",
    "time_of_day": "crowd",
    "weapon_drawn": "crowd",
    "item_taken": "crowd",
    "item_given": "crowd",
}


def _voice_key(npc_id: str) -> str:
    """Стабильный ключ голоса NPC.

    Модель может назначить голос в поле `voice_id`, но путь к файлу кэша
    строится от этого ключа, поэтому по умолчанию он выводится из npc_id —
    одинаковые NPC звучат одинаково от запуска к запуску.
    """
    return "npc_" + "".join(ch for ch in npc_id if ch.isalnum() or ch in "_-")


def slot_for(kind: str) -> str:
    return SLOT_FOR_EVENT.get(kind, "dialog")


@dataclass
class Session:
    """Одно подключение движка."""
    sock: socket.socket
    addr: tuple[str, int]
    connected_at: float = field(default_factory=time.time)
    world_name: str = "WORLD.ZEN"
    profile_id: str = ""
    sent_frames: int = 0
    recv_frames: int = 0
    turn_ms: list[int] = field(default_factory=list)
    lock: threading.Lock = field(default_factory=threading.Lock)

    def send_text(self, payload: dict[str, Any]) -> None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        header = bytearray([0x81])
        n = len(data)
        if n < 126:
            header.append(n)
        elif n < 1 << 16:
            header.append(126)
            header += struct.pack(">H", n)
        else:
            header.append(127)
            header += struct.pack(">Q", n)
        with self.lock:
            self.sock.sendall(bytes(header) + data)
            self.sent_frames += 1


def _read_exact(sock: socket.socket, n: int) -> bytes:
    buf = b""
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise ConnectionError("peer closed")
        buf += chunk
    return buf


def read_frame(sock: socket.socket) -> tuple[int, bytes]:
    """Читает один кадр клиента (маскирование обязательно по RFC)."""
    b1, b2 = _read_exact(sock, 2)
    opcode = b1 & 0x0F
    masked = bool(b2 & 0x80)
    length = b2 & 0x7F
    if length == 126:
        length = struct.unpack(">H", _read_exact(sock, 2))[0]
    elif length == 127:
        length = struct.unpack(">Q", _read_exact(sock, 8))[0]
    mask = _read_exact(sock, 4) if masked else b"\x00" * 4
    data = bytearray(_read_exact(sock, length))
    if masked:
        for i in range(length):
            data[i] ^= mask[i % 4]
    return opcode, bytes(data)


def handshake(sock: socket.socket, request: str) -> bool:
    headers = {}
    for line in request.split("\r\n")[1:]:
        if ":" in line:
            k, v = line.split(":", 1)
            headers[k.strip().lower()] = v.strip()
    key = headers.get("sec-websocket-key")
    if not key or headers.get("upgrade", "").lower() != "websocket":
        return False
    accept = base64.b64encode(hashlib.sha1((key + GUID).encode()).digest()).decode()
    sock.sendall(
        ("HTTP/1.1 101 Switching Protocols\r\n"
         "Upgrade: websocket\r\n"
         "Connection: Upgrade\r\n"
         f"Sec-WebSocket-Accept: {accept}\r\n\r\n").encode())
    return True


class Bridge:
    """Транспорт-независимое ядро: кадр пришёл → кадры ушли.

    Держим его отдельно от сокетов, чтобы тесты гоняли протокол без сети.
    """

    def __init__(self, store: WorldStateStore, director: Director, tts: TtsEngine,
                 memory: Memory, send: Callable[[dict[str, Any]], None],
                 navigation: "Navigation | None" = None):
        self.store = store
        self.director = director
        self.tts = tts
        self.memory = memory
        # граф проходимости: без него просто нет маршрутов, остальное работает
        self.navigation = navigation
        self.send = send
        self.seq = 0
        # Возможности относятся к соединению, а не к общей базе/прошлой сессии.
        self.capabilities: set[str] = set()
        self.profile_id = ""
        self.stats = {"frames_in": 0, "frames_out": 0, "events": 0, "turns": 0, "errors": 0,
                      "deferred": 0}
        # События, пришедшие пока висели неподтверждённые команды. Их нельзя
        # выбрасывать: движок шлёт снимок и события пачкой, и первый же
        # `dialog_open` терялся — разговор обрывался, не начавшись.
        self._deferred: list[dict[str, Any]] = []
        # Ждём ответа игрока: пока это так, NPC не должен говорить снова. Иначе
        # реплики валятся одна за другой, и человек не успевает печатать.
        self._awaiting_player = False

    # ------------------------------------------------------------------
    def feed(self, frame: dict[str, Any]) -> None:
        """Один кадр от движка. Сериализуем: SQLite-соединение одно на процесс,
        а подключений может быть несколько (кооп, отладка)."""
        with self.store.lock:
            self._feed(frame)

    def _feed(self, frame: dict[str, Any]) -> None:
        self.stats["frames_in"] += 1
        kind = frame.get("type")
        if kind == "hello":
            self._on_hello(frame)
        elif kind == "world_snapshot":
            self._on_snapshot(frame)
        elif kind == "event":
            self._on_event(frame)
        elif kind == "command_result":
            self._on_command_result(frame)
        elif kind == "ack":
            return
        elif kind == "bye":
            raise ConnectionError(str(frame.get("reason", "bye")))
        else:
            self._out({"type": "error", "reason": "unknown_frame", "detail": str(kind)})

    # ------------------------------------------------------------------
    def _on_hello(self, frame: dict[str, Any]) -> None:
        profile_id = frame.get("profile_id")
        if not isinstance(profile_id, str) or not profile_id.strip():
            self.profile_id = ""
            self.capabilities = set()
            self._out({"type": "error", "reason": "missing_profile_id"})
            return
        self.profile_id = profile_id
        self.store.set_setting("profile_id", profile_id)
        raw_caps = frame.get("capabilities")
        self.capabilities = {c for c in raw_caps if isinstance(c, str)} if isinstance(raw_caps, list) else set()
        self.store.set_setting("engine_capabilities", json.dumps(sorted(self.capabilities)))
        worlds = [w.get("world_name") for w in frame.get("worlds", []) if w.get("world_name")]
        if worlds:
            self.store.set_setting("engine_worlds", json.dumps(sorted(worlds)))
        # `pending_cmd_ids` — единственный способ узнать, что прошлая сессия не
        # успела подтвердить команды. Сами по себе они блокируют ВСЕ события
        # (`reason: pending_commands`), поэтому движок сразу закрывает их
        # результатом `failed`: см. `bridge_game.cpp`, разбор `hello_ack`.
        self._out({"type": "hello_ack", "protocol": "0.1",
                   "tools": [t["function"]["name"] for t in self.director.tools
                             if t["function"]["name"] in self.capabilities],
                   "pending_cmd_ids": [c["cmd_id"] for c in self.store.pending_commands(profile_id)]})

    def _on_snapshot(self, frame: dict[str, Any]) -> None:
        snap = WorldSnapshot.from_raw(frame)
        self.store.apply_snapshot(snap)
        self._out({"type": "ack", "seq": snap.seq})

    def _on_event(self, frame: dict[str, Any]) -> None:
        if not self.profile_id:
            self._out({"type": "error", "reason": "hello_required"})
            return
        if self.store.pending_commands(self.profile_id):
            # Не теряем событие: держим его до тех пор, пока движок не
            # подтвердит команды (см. `_drain_deferred`).
            if len(self._deferred) < 8:
                self._deferred.append(frame)
                self.stats["deferred"] += 1
            return
        ev = Event.from_raw(frame)
        world = str(frame.get("world_name") or self.store.active_world())
        self.store.log_event(ev, world_name=world)
        self.stats["events"] += 1
        if ev.kind == "player_say":
            # Слово снова у NPC — и теперь он может говорить.
            self._awaiting_player = False
            npc_id = str(ev.payload.get("npc_id") or "")
            if npc_id and str(ev.payload.get("text", "")).strip():
                # Реплику игрока до сих пор нигде не хранили: в истории
                # разговора был только один голос. Без неё модель не может
                # ссылаться на сказанное игроком.
                self.store.log_dialogue(npc_id, "player", str(ev.payload["text"]), world_name=world)

        slot = slot_for(ev.kind)
        t0 = time.perf_counter()
        res = self.director.handle(slot=slot, world_name=world, event=ev,
                                   capabilities=self.capabilities)
        self.stats["turn_ms"] = int((time.perf_counter() - t0) * 1000)  # type: ignore[assignment]

        if res.error:
            self.stats["errors"] += 1
            self._out({"type": "error", "reason": "director", "detail": res.error})
            return

        self.stats["turns"] += 1
        if not res.commands:
            # Модель промолчала (или сказала не реплику). Молчащий NPC — не
            # «баг», но игрок в этот момент смотрит в пустое поле ввода и не
            # понимает, услышали ли его. Одна короткая заготовка держит
            # разговор живым, пока бесплатный шлюз не ответил как надо.
            self._fallback_line(ev, world, capabilities=self.capabilities)
        if res.commands:
            batch = res.as_batch()
            self.store.queue_commands(self.profile_id, world, batch["commands"])
            self._out(batch)
        # Событие произошло независимо от результата команд; реплики пока не факт.
        self.director.remember_turn(world, [], ev)

    # Заготовки на случай молчания модели. Нарочно короткие и грубоватые: это
    # не «характер NPC», а подпорка на один ход. В историю разговора они не
    # идут, чтобы не портить память NPC.
    _FALLBACKS = {
        "dialog_open": "{name}: Чего тебе? Говори, да поживее.",
        "player_say": "{name}: Хм. Я тебя услышал.",
    }

    def _fallback_line(self, ev: Event, world: str, *, capabilities: set[str]) -> None:
        """NPC не должен молчать, когда к нему обратились.

        Правило простое: заготовка уходит только в разговор и только если
        слово у NPC. Иначе получается ровно то, на что жаловался игрок —
        три реплики подряд, пока он ещё печатает первую.
        """
        if "npc_say" not in capabilities:
            return
        if self._awaiting_player or ev.kind not in self._FALLBACKS:
            return
        npc_id = str(ev.payload.get("npc_id") or "")
        if not npc_id:
            return
        recent = self.store.recent_dialogues(npc_id, 1)
        if recent and recent[0]["speaker"] == "npc":
            # NPC уже говорил последним: ждём игрока, а не добавляем ещё.
            return
        name = str(ev.payload.get("display_name") or "").strip()
        text = self._FALLBACKS[ev.kind].format(name=name or "Незнакомец")
        self.director.log.append(f"fallback: модель промолчала, подпорка {npc_id}")
        batch = {"type": "commands", "cmd_batch_id": "fb_" + str(self.seq),
                 "commands": [{"cmd_id": "fb_" + str(self.seq), "tool": "npc_say",
                               "args": {"npc_id": npc_id, "text": text}}]}
        self.seq += 1
        self.store.queue_commands(self.profile_id, world, batch["commands"])
        self._out(batch)

    def _drain_deferred(self) -> None:
        """Отдать отложенные события, когда очередь команд опустела."""
        if not self.profile_id or not self._deferred:
            return
        if self.store.pending_commands(self.profile_id):
            return
        frame = self._deferred.pop(0)
        self._on_event(frame)

    def _on_command_result(self, frame: dict[str, Any]) -> None:
        if not self.profile_id:
            self._out({"type": "error", "reason": "hello_required"})
            return
        cmd_id, status = frame.get("cmd_id"), frame.get("status")
        if not isinstance(cmd_id, str) or not cmd_id or status not in ("ok", "rejected", "failed"):
            self._out({"type": "error", "reason": "invalid_command_result"})
            return
        result, command = self.store.resolve_command(
            self.profile_id, cmd_id, status, str(frame.get("reason") or ""),
            str(frame.get("detail") or ""))
        if result in ("unknown", "conflict"):
            self._out({"type": "error", "cmd_id": cmd_id, "reason": result + "_command_result"})
        self._drain_deferred()
        if result != "applied" or status != "ok" or command is None:
            return
        args, tool = command["args"], command["tool"]
        if tool in ("npc_say", "npc_whisper_or_shout"):
            line = {"type": "dialog_line", "cmd_id": cmd_id, "npc_id": args["npc_id"],
                    "text": args["text"], "emotion": args.get("emotion_anim", "NEUTRAL"),
                    "anim": "TALK"}
            line.update(self._voice(args["npc_id"], args["text"], line["emotion"]))
            self._out(line)
        elif tool == "dialog_choice":
            self._out({"type": "dialog_choice", "cmd_id": cmd_id, "npc_id": args["npc_id"],
                       "prompt": args.get("prompt", ""), "options": args.get("options", [])})
        elif tool == "ask_player":
            # Игра открыла человеку поле ввода и ждёт Enter. Отмечаем это в
            # состоянии: пока ждём, режиссёру нельзя слать новый ход, иначе
            # `npc_say` прилетит в открытое поле и потеряется.
            self._out({"type": "awaiting_player", "cmd_id": cmd_id,
                       "npc_id": args.get("npc_id", ""),
                       "hint": args.get("hint", "")})
            self._awaiting_player = True

    # ------------------------------------------------------------------
    def _voice(self, npc_id: str, text: str, emotion: str) -> dict[str, Any]:
        """Озвучка для реплики: путь к готовому файлу или запрос на синтез.

        Почему так, а не «сгенерировать и отдать байты в WebSocket»: звук
        кодируется в ogg/opus, кадр вырос бы до сотен килобайт, а движку всё
        равно нужен файл — он играет его через Sound без перекодирования.

        Движку отдаётся только то, что лежит в кэше. Если файла нет и ключа
        TTS нет, реплика уходит без звука: субтитр важнее озвучки, игра не
        должна ждать сеть. Синтез в один ход с разговором — следующий шаг.
        """
        key = _voice_key(npc_id)
        try:
            utt = self.tts.split(npc_id, text, key, emotion)[0]
        except Exception:                    # кривой текст — не повод молчать
            return {}
        path = self.tts.cache_dir / f"{utt.key}.ogg"
        if path.exists():
            return {"voice_id": key, "voice_file": str(path), "voice_ready": True}
        return {"voice_id": key, "voice_file": "", "voice_ready": False}

    def _out(self, payload: dict[str, Any]) -> None:
        self.stats["frames_out"] += 1
        self.send(payload)

    def metrics(self) -> dict[str, Any]:
        usage = getattr(self.director.client, "usage", None)
        files, size = self.tts.cache_size()
        return {
            "stats": self.stats,
            "llm_usage": usage.as_dict() if usage else {},
            "tts": {**self.tts.stats.as_dict(), "files": files, "disk_kb": round(size / 1024, 1)},
            "worlds": [w["world_name"] for w in self.store.worlds()],
            "active_world": self.store.active_world(),
            "navigation": self.navigation.summary() if self.navigation else {},
        }

    def route(self, world: str, start: str, goal: str) -> dict[str, Any]:
        """Маршрут по waynet'у — источник правды для «дойти до X».

        Пустая навигация — не ошибка, а честный ответ: `reason` объяснит, чего
        не хватает, и режиссёр не придумает путь через гору.
        """
        if self.navigation is None:
            return {"ok": False, "reason": "навигация не загружена", "steps": []}
        net = self.navigation.get(world)
        if net is None:
            return {"ok": False, "reason": f"нет waynet для {world}", "steps": []}
        for label, name in (("start", start), ("goal", goal)):
            if not net.has(name):
                return {"ok": False, "reason": f"{label} {name} нет в {net.world}", "steps": []}
        steps = net.route(start, goal)
        if steps is None:
            return {"ok": False, "reason": "точки в разных компонентах waynet", "steps": []}
        return {"ok": True, "world": net.world, "steps": steps, "hops": len(steps) - 1}


class BridgeServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, addr: tuple[str, int], make_bridge: Callable[[Callable], Bridge]):
        self.make_bridge = make_bridge
        self.bridge: Bridge | None = None
        super().__init__(addr, _Handler)

    def bridge_for(self, send: Callable[[dict[str, Any]], None]) -> Bridge:
        return self.make_bridge(send)

    @property
    def session_bridge(self) -> Bridge | None:
        """Bridge без сокета — чтобы /metrics и /route отвечали до подключения движка."""
        if self.bridge is None:
            self.bridge = self.make_bridge(lambda _frame: None)
        return self.bridge


class _Handler(socketserver.BaseRequestHandler):
    server: BridgeServer

    def handle(self) -> None:
        sock: socket.socket = self.request
        sock.settimeout(240)
        try:
            head = sock.recv(4096).decode("latin-1")
        except OSError:
            return
        if not head.startswith("GET"):
            self._http(head, sock)
            return
        if "upgrade: websocket" not in head.lower():
            self._http(head, sock)      # /health, /metrics обычным GET
            return
        if not handshake(sock, head):
            return
        session = Session(sock=sock, addr=self.client_address)
        bridge = self.server.bridge_for(session.send_text)
        self.server.bridge = bridge
        try:
            while True:
                opcode, data = read_frame(sock)
                if opcode == 0x8:
                    break
                if opcode == 0x9:      # ping
                    with session.lock:
                        sock.sendall(bytes([0x8A, len(data)]) + data)
                    continue
                if opcode not in (0x1, 0x2):
                    continue
                frame = json.loads(data.decode("utf-8"))
                bridge.feed(frame)
        except (ConnectionError, OSError, json.JSONDecodeError):
            pass
        finally:
            try:
                sock.close()
            except OSError:
                pass

    def _http(self, head: str, sock: socket.socket) -> None:
        line = head.split("\r\n", 1)[0]
        path = line.split(" ")[1] if " " in line else "/"
        # /metrics и /route живут и до подключения движка: waynet загружен,
        # так что маршрут можно спросить заранее (и из CI, и руками).
        bridge = self.server.bridge
        if bridge is None and (path.startswith("/metrics") or path.startswith("/route")):
            bridge = self.server.session_bridge
        if path.startswith("/health"):
            body = json.dumps({"ok": True, "ts": time.time()}).encode()
            ctype = "application/json"
        elif path.startswith("/metrics") and bridge is not None:
            body = json.dumps(bridge.metrics(), ensure_ascii=False).encode()
            ctype = "application/json"
        elif path.startswith("/route") and bridge is not None:
            # GET /route?world=WORLD.ZEN&from=GAME_START&to=CASTLE
            # Ручная проверка маршрутов без движка: удобно и в игре, и в CI.
            query = parse_qs(path.split("?", 1)[1]) if "?" in path else {}
            got = {k: (v[0] if v else "") for k, v in query.items()}
            body = json.dumps(
                bridge.route(got.get("world", ""), got.get("from", ""), got.get("to", "")),
                ensure_ascii=False,
            ).encode()
            ctype = "application/json"
        else:
            body = b'{"ok":false,"detail":"use GET /health, /metrics, /route or WS /ws"}'
            ctype = "application/json"
        sock.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: " + ctype.encode()
                     + b"\r\nContent-Length: " + str(len(body)).encode()
                     + b"\r\nConnection: close\r\n\r\n" + body)


def serve(store: WorldStateStore, director: Director, tts: TtsEngine, memory: Memory,
          host: str = "127.0.0.1", port: int = 8770,
          navigation_dir: str | pathlib.Path = "worlds") -> BridgeServer:
    """Поднять мост. `navigation_dir` — где лежат `waynet.txt.gz` по локациям."""
    navigation = Navigation.load_dir(pathlib.Path(navigation_dir))
    server = BridgeServer(
        (host, port),
        lambda send: Bridge(store, director, tts, memory, send, navigation=navigation),
    )
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server
