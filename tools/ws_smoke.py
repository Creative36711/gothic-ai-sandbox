"""Минимальный WS-клиент для проверки моста без движка и без зависимостей.

    python tools/ws_smoke.py --host 127.0.0.1 --port 8770

Гоняет полный сценарий: hello → world_snapshot → событие → разбор ответа.
Полезен как «поверка связи» на ПК, где движок ещё не собран.
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import socket
import struct
import sys


class WsClient:
    def __init__(self, host: str, port: int, path: str = "/ws", timeout: float = 10.0):
        self.sock = socket.create_connection((host, port), timeout=timeout)
        key = base64.b64encode(os.urandom(16)).decode()
        req = (f"GET {path} HTTP/1.1\r\nHost: {host}:{port}\r\n"
               "Upgrade: websocket\r\nConnection: Upgrade\r\n"
               f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n")
        self.sock.sendall(req.encode())
        head = self.sock.recv(2048).decode("latin-1")
        if "101" not in head.split("\r\n")[0]:
            raise ConnectionError(f"handshake failed: {head.splitlines()[0] if head else 'no response'}")

    def send(self, obj: dict) -> None:
        data = json.dumps(obj, ensure_ascii=False).encode()
        mask = os.urandom(4)
        n = len(data)
        if n < 126:
            hdr = bytes([0x81, 0x80 | n])
        elif n < 1 << 16:
            hdr = bytes([0x81, 0x80 | 126]) + struct.pack(">H", n)
        else:
            hdr = bytes([0x81, 0x80 | 127]) + struct.pack(">Q", n)
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
        self.sock.sendall(hdr + mask + masked)

    def _read_exact(self, n: int) -> bytes:
        buf = b""
        while len(buf) < n:
            chunk = self.sock.recv(n - len(buf))
            if not chunk:
                raise ConnectionError("closed")
            buf += chunk
        return buf

    def recv(self) -> dict:
        b1, b2 = self._read_exact(2)
        n = b2 & 0x7F
        if n == 126:
            n = struct.unpack(">H", self._read_exact(2))[0]
        elif n == 127:
            n = struct.unpack(">Q", self._read_exact(8))[0]
        if b2 & 0x80:
            mask = self._read_exact(4)
            data = bytes(b ^ mask[i % 4] for i, b in enumerate(self._read_exact(n)))
        else:
            data = self._read_exact(n)
        return json.loads(data)

    def close(self) -> None:
        try:
            self.sock.sendall(bytes([0x88, 0x00]))
        except OSError:
            pass
        self.sock.close()


HELLO = {
    "type": "hello", "protocol": "0.1", "engine": {"name": "OpenGothic", "build": "smoke"},
    "profile_id": "smoke-profile",
    "worlds": [{"world_name": "WORLD.ZEN", "display": "Долина Рудников", "active": True}],
    "capabilities": ["npc_say", "set_attitude", "move_to_waypoint"],
}

SNAPSHOT = {
    "type": "world_snapshot", "seq": 1, "world_name": "WORLD.ZEN",
    "game_time": 735, "day": 1, "weather": "SUNNY",
    "player": {"npc_id": "PLAYER", "display_name": "Каторжник", "hp": 88, "mana": 0,
               "pos": [1240.5, -320.0, 8831.2],
               "inventory": [{"code": "ITAROCK", "count": 4}]},
    "npcs_nearby": [
        {"npc_id": "NPC:2211", "script_name": "SLD_101_Diego", "display_name": "Диего",
         "guild": "SLD", "attitude": "FRIEND", "pos": [1230.0, -320.0, 8820.0],
         "waypoint": "OC_GATE_GUARD", "routine": "Rtn_Start_1"},
        {"npc_id": "NPC:3001", "script_name": "OC_1201_THORUS", "display_name": "Торус",
         "guild": "OC", "attitude": "NEUTRAL", "pos": [1250.0, -320.0, 8815.0],
         "waypoint": "OC_GATE_GUARD", "routine": "Rtn_Start_2"},
    ],
    "world_flags": {"CHAPTER": 1},
}

EVENTS = [
    {"type": "event", "kind": "npc_focus", "world_name": "WORLD.ZEN",
     "npc_id": "NPC:2211", "distance": 13.4},
    {"type": "event", "kind": "player_line", "world_name": "WORLD.ZEN",
     "npc_id": "NPC:2211", "text": "Кто здесь главный?"},
]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8770)
    args = ap.parse_args(argv)

    c = WsClient(args.host, args.port)
    print(f"подключено к ws://{args.host}:{args.port}/ws")
    c.send(HELLO)
    ack = c.recv()
    print(f"hello_ack: protocol={ack.get('protocol')} tools={len(ack.get('tools', []))}")
    c.send(SNAPSHOT)
    print("на снимок:", c.recv().get("type"))
    c.sock.settimeout(30)
    for ev in EVENTS:
        c.send(ev)
        print(f"→ событие {ev['kind']}")
        try:
            frame = c.recv()
        except socket.timeout:
            print("  (нет ответа за 30 с — вероятно, ждёт LLM)")
            continue
        kind = frame.get("type")
        if kind == "commands":
            for cmd in frame.get("commands", []):
                print(f"  ← {cmd['tool']} {json.dumps(cmd['args'], ensure_ascii=False)[:100]}")
                c.send({"type": "command_result", "cmd_id": cmd["cmd_id"], "status": "ok"})
                if cmd["tool"] in ("npc_say", "npc_whisper_or_shout", "dialog_choice"):
                    line = c.recv()
                    print(f"  ← подтверждено: {line.get('type')} {line.get('text', '')}")
        elif kind == "dialog_line":
            print(f"  ← {frame.get('npc_id')}: {frame.get('text')}")
        else:
            print(f"  ← {kind}: {json.dumps(frame, ensure_ascii=False)[:200]}")
    c.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
