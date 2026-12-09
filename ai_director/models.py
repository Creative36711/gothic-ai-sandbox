"""Типы протокола моста (см. protocols/bridge.md).

Только stdlib: пакет должен запускаться у игрока без pip install.
"""
from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from typing import Any


def new_id(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:10]}"


def now_ms() -> int:
    return int(time.time() * 1000)


@dataclass(slots=True)
class Vec3:
    x: float = 0.0
    y: float = 0.0
    z: float = 0.0

    @classmethod
    def from_raw(cls, raw: Any) -> "Vec3":
        if isinstance(raw, dict):
            return cls(float(raw.get("x", 0)), float(raw.get("y", 0)), float(raw.get("z", 0)))
        if isinstance(raw, (list, tuple)) and len(raw) == 3:
            return cls(float(raw[0]), float(raw[1]), float(raw[2]))
        return cls()

    def dist(self, other: "Vec3") -> float:
        return ((self.x - other.x) ** 2 + (self.y - other.y) ** 2 + (self.z - other.z) ** 2) ** 0.5

    def as_list(self) -> list[float]:
        return [round(self.x, 2), round(self.y, 2), round(self.z, 2)]


@dataclass(slots=True)
class NpcState:
    npc_id: str
    script_name: str = ""
    display_name: str = ""
    guild: str = ""
    attitude: str = "NEUTRAL"
    hp: int = 100
    pos: Vec3 = field(default_factory=Vec3)
    waypoint: str = ""
    routine: str = ""
    is_dead: bool = False
    is_unconscious: bool = False
    is_in_combat: bool = False
    weapon_drawn: bool = False
    is_trader: bool = False
    inventory: dict[str, int] = field(default_factory=dict)

    @classmethod
    def from_raw(cls, raw: dict[str, Any]) -> "NpcState":
        inv: dict[str, int] = {}
        for it in raw.get("inventory", []) or []:
            if isinstance(it, dict) and it.get("code"):
                inv[str(it["code"])] = int(it.get("count", 1))
        return cls(
            npc_id=str(raw.get("npc_id", "")),
            script_name=str(raw.get("script_name", "")),
            display_name=str(raw.get("display_name", "")),
            guild=str(raw.get("guild", "")),
            attitude=str(raw.get("attitude", "NEUTRAL")),
            hp=int(raw.get("hp", 100)),
            pos=Vec3.from_raw(raw.get("pos")),
            waypoint=str(raw.get("waypoint", "")),
            routine=str(raw.get("routine", "")),
            is_dead=bool(raw.get("is_dead", False)),
            is_unconscious=bool(raw.get("is_unconscious", False)),
            is_in_combat=bool(raw.get("is_in_combat", False)),
            weapon_drawn=bool(raw.get("weapon_drawn", False)),
            is_trader=bool(raw.get("is_trader", False)),
            inventory=inv,
        )

    def alive(self) -> bool:
        return not self.is_dead and not self.is_unconscious and self.hp > 0


@dataclass(slots=True)
class WorldSnapshot:
    """Срез мира. Один мир = один WORLD.ZEN, состояние копится по world_name."""
    world_name: str
    seq: int = 0
    day: int = 1
    game_time: int = 0  # минуты от 00:00
    weather: str = "SUNNY"
    player_id: str = "PLAYER"
    player: NpcState | None = None
    npcs: dict[str, NpcState] = field(default_factory=dict)
    flags: dict[str, Any] = field(default_factory=dict)

    @property
    def hour(self) -> int:
        return (self.game_time // 60) % 24

    @property
    def phase(self) -> str:
        h = self.hour
        if 5 <= h < 10:
            return "УТРО"
        if 10 <= h < 18:
            return "ДЕНЬ"
        if 18 <= h < 22:
            return "ВЕЧЕР"
        return "НОЧЬ"

    @classmethod
    def from_raw(cls, raw: dict[str, Any]) -> "WorldSnapshot":
        snap = cls(
            world_name=str(raw.get("world_name", "WORLD.ZEN")),
            seq=int(raw.get("seq", 0)),
            day=int(raw.get("day", 1)),
            game_time=int(raw.get("game_time", 0)),
            weather=str(raw.get("weather", "SUNNY")),
            player_id=str((raw.get("player") or {}).get("npc_id", "PLAYER")),
            flags=dict(raw.get("world_flags", {}) or {}),
        )
        p = raw.get("player")
        if p:
            snap.player = NpcState.from_raw({**p, "npc_id": snap.player_id})
        for n in raw.get("npcs_nearby", []) or []:
            st = NpcState.from_raw(n)
            if st.npc_id:
                snap.npcs[st.npc_id] = st
        return snap


@dataclass(slots=True)
class Event:
    kind: str
    payload: dict[str, Any]
    id: str = field(default_factory=lambda: new_id("e"))
    seq: int = 0
    ts: int = field(default_factory=now_ms)

    @classmethod
    def from_raw(cls, raw: dict[str, Any]) -> "Event":
        kind = str(raw.get("kind", "unknown"))
        return cls(
            kind=kind,
            payload={k: v for k, v in raw.items() if k not in ("type", "kind", "event_id", "seq")},
            id=str(raw.get("event_id") or new_id("e")),
            seq=int(raw.get("seq", 0)),
        )

    def summary(self) -> str:
        return f"{self.kind}: " + ", ".join(f"{k}={v}" for k, v in self.payload.items() if k != "text")


@dataclass(slots=True)
class ToolCall:
    call_id: str
    tool: str
    args: dict[str, Any]

    @classmethod
    def from_raw(cls, raw: dict[str, Any]) -> "ToolCall":
        fn = raw.get("function", {}) if "function" in raw else raw
        args = fn.get("arguments", {})
        if isinstance(args, str):
            import json
            try:
                args = json.loads(args or "{}")
            except json.JSONDecodeError:
                args = {"__invalid_arguments__": args}
        if not isinstance(args, dict):
            args = {"__invalid_arguments__": args}
        return cls(
            call_id=str(raw.get("id") or new_id("c")),
            tool=str(fn.get("name", "")),
            args=dict(args or {}),
        )


@dataclass(slots=True)
class Command:
    """Команда, готовая к отправке в движок."""
    tool: str
    args: dict[str, Any]
    cmd_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    delay_ms: int = 0

    def as_raw(self) -> dict[str, Any]:
        out: dict[str, Any] = {"cmd_id": self.cmd_id, "tool": self.tool, "args": self.args}
        if self.delay_ms:
            out["delay_ms"] = self.delay_ms
        return out


@dataclass(slots=True)
class ValidationResult:
    ok: bool
    reason: str = ""
    detail: str = ""
    corrected: dict[str, Any] | None = None

    def as_tool_error(self) -> str:
        msg = f"{self.reason}: {self.detail}" if self.detail else self.reason
        return msg
