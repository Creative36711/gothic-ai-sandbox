"""WorldState — SQLite-хранилище состояния мира.

Главное архитектурное правило проекта: **всё адресуется парой**
`(world_name, waypoint_name)`. Нет ни одного места, где локация неявная.
Поэтому Хоринис, Яркендар и Долина живут в одной базе бок о бок, а подключение
нового `.zen` — это строка в `worlds`, а не правка кода.

Таблицы:
  worlds(world_name, display, mod_source, enabled)
  waypoints(world_name, name, x, y, z)          -- карта вейпоинтов из .zen
  npcs(npc_id, world_name, script_name, ...)    -- живые NPC
  flags(world_name, name, value)                -- мировые флаги/главы
  events(id, world_name, kind, payload, seq, ts) -- журнал для режиссёра
  memories(npc_id, world_name, kind, text, vec)  -- долговременная память (RAG)
  dialogues(id, world_name, npc_id, speaker, text, ts)
"""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

from .models import Event, NpcState, Vec3, WorldSnapshot

SCHEMA = """
PRAGMA journal_mode=WAL;

CREATE TABLE IF NOT EXISTS worlds (
  world_name TEXT PRIMARY KEY,
  display    TEXT NOT NULL DEFAULT '',
  mod_source TEXT NOT NULL DEFAULT '',
  enabled    INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS waypoints (
  world_name TEXT NOT NULL,
  name       TEXT NOT NULL,
  x REAL NOT NULL DEFAULT 0,
  y REAL NOT NULL DEFAULT 0,
  z REAL NOT NULL DEFAULT 0,
  PRIMARY KEY (world_name, name)
);

CREATE TABLE IF NOT EXISTS npcs (
  npc_id       TEXT NOT NULL,
  world_name   TEXT NOT NULL,
  script_name  TEXT NOT NULL DEFAULT '',
  display_name TEXT NOT NULL DEFAULT '',
  guild        TEXT NOT NULL DEFAULT '',
  attitude     TEXT NOT NULL DEFAULT 'NEUTRAL',
  hp           INTEGER NOT NULL DEFAULT 100,
  x REAL NOT NULL DEFAULT 0, y REAL NOT NULL DEFAULT 0, z REAL NOT NULL DEFAULT 0,
  waypoint     TEXT NOT NULL DEFAULT '',
  routine      TEXT NOT NULL DEFAULT '',
  is_dead      INTEGER NOT NULL DEFAULT 0,
  is_unconscious INTEGER NOT NULL DEFAULT 0,
  is_in_combat INTEGER NOT NULL DEFAULT 0,
  weapon_drawn INTEGER NOT NULL DEFAULT 0,
  is_trader    INTEGER NOT NULL DEFAULT 0,
  inventory    TEXT NOT NULL DEFAULT '{}',
  updated_at   REAL NOT NULL DEFAULT 0,
  PRIMARY KEY (npc_id, world_name)
);

CREATE TABLE IF NOT EXISTS flags (
  world_name TEXT NOT NULL,
  name       TEXT NOT NULL,
  value      TEXT NOT NULL,
  PRIMARY KEY (world_name, name)
);

CREATE TABLE IF NOT EXISTS events (
  id         TEXT PRIMARY KEY,
  world_name TEXT NOT NULL DEFAULT '',
  kind       TEXT NOT NULL,
  payload    TEXT NOT NULL DEFAULT '{}',
  seq        INTEGER NOT NULL DEFAULT 0,
  ts         REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS events_recent ON events(ts DESC);

-- Письмо в outbox фиксируется до отправки; результат и эффекты — одной транзакцией.
CREATE TABLE IF NOT EXISTS command_outbox (
  cmd_id TEXT PRIMARY KEY,
  profile_id TEXT NOT NULL,
  world_name TEXT NOT NULL,
  command_json TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'pending',
  reason TEXT NOT NULL DEFAULT '',
  detail TEXT NOT NULL DEFAULT '',
  created_at REAL NOT NULL,
  resolved_at REAL
);
CREATE INDEX IF NOT EXISTS command_outbox_pending ON command_outbox(profile_id, status, created_at);

CREATE TABLE IF NOT EXISTS memories (
  id         INTEGER PRIMARY KEY AUTOINCREMENT,
  npc_id     TEXT NOT NULL,
  world_name TEXT NOT NULL DEFAULT '',
  kind       TEXT NOT NULL DEFAULT 'fact',
  text       TEXT NOT NULL,
  vec        TEXT NOT NULL DEFAULT '[]',
  ts         REAL NOT NULL DEFAULT 0,
  importance REAL NOT NULL DEFAULT 0.5
);
CREATE INDEX IF NOT EXISTS memories_npc ON memories(npc_id, ts DESC);

CREATE TABLE IF NOT EXISTS dialogues (
  id         INTEGER PRIMARY KEY AUTOINCREMENT,
  world_name TEXT NOT NULL DEFAULT '',
  npc_id     TEXT NOT NULL,
  speaker    TEXT NOT NULL,
  text       TEXT NOT NULL,
  ts         REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS dialogues_recent ON dialogues(ts DESC);

CREATE TABLE IF NOT EXISTS settings (
  k TEXT PRIMARY KEY,
  v TEXT NOT NULL
);
"""

DEFAULT_WORLDS = [
    # (world_name, display, mod_source)
    ("WORLD.ZEN", "Долина Рудников", "G1onG2 / G2NoTR Gothic Content Scripts v0.8"),
    ("NEWWORLD.ZEN", "Хоринис", "G2: Ночь Ворона"),
    ("ADDONWORLD.ZEN", "Яркендар", "G2: Ночь Ворона"),
]


class WorldStateStore:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # check_same_thread=False: мост обслуживает каждое подключение движка в
        # своём потоке. Доступ сериализует self.lock (см. Bridge.feed).
        self.lock = threading.RLock()
        self.db = sqlite3.connect(str(self.path), check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        for w, d, m in DEFAULT_WORLDS:
            self.db.execute(
                "INSERT OR IGNORE INTO worlds(world_name, display, mod_source) VALUES(?,?,?)",
                (w, d, m),
            )
        self.db.commit()
        self._snapshots: dict[str, WorldSnapshot] = {}

    # -- локации -----------------------------------------------------------
    def add_world(self, world_name: str, display: str, mod_source: str = "") -> None:
        self.db.execute(
            "INSERT INTO worlds(world_name, display, mod_source) VALUES(?,?,?) "
            "ON CONFLICT(world_name) DO UPDATE SET display=excluded.display, mod_source=excluded.mod_source",
            (world_name.upper(), display, mod_source),
        )
        self.db.commit()

    def worlds(self) -> list[dict[str, Any]]:
        return [dict(r) for r in self.db.execute("SELECT * FROM worlds ORDER BY world_name")]

    def has_waypoint(self, world_name: str, name: str) -> bool:
        row = self.db.execute(
            "SELECT 1 FROM waypoints WHERE world_name=? AND name=?", (world_name.upper(), name)
        ).fetchone()
        return row is not None

    def waypoint_count(self, world_name: str) -> int:
        r = self.db.execute("SELECT COUNT(*) AS n FROM waypoints WHERE world_name=?",
                            (world_name.upper(),)).fetchone()
        return int(r["n"]) if r else 0

    def add_waypoint(self, world_name: str, name: str, pos: Vec3 | None = None) -> None:
        p = pos or Vec3()
        self.db.execute(
            "INSERT OR REPLACE INTO waypoints(world_name, name, x, y, z) VALUES(?,?,?,?,?)",
            (world_name.upper(), name, p.x, p.y, p.z),
        )
        self.db.commit()

    def waypoint_pos(self, world_name: str, name: str) -> Vec3 | None:
        r = self.db.execute(
            "SELECT x,y,z FROM waypoints WHERE world_name=? AND name=?", (world_name.upper(), name)
        ).fetchone()
        return Vec3(r["x"], r["y"], r["z"]) if r else None

    # -- снимки ------------------------------------------------------------
    def apply_snapshot(self, snap: WorldSnapshot) -> None:
        """Снимок — не «правда», а «наблюдение». Сливаем его в базу."""
        self._snapshots[snap.world_name] = snap
        world = snap.world_name.upper()
        self.db.execute(
            "INSERT OR IGNORE INTO worlds(world_name, display) VALUES(?,?)",
            (world, world.replace(".ZEN", "").title()),
        )
        now = time.time()
        for n in snap.npcs.values():
            self._upsert_npc(world, n, now)
        if snap.player:
            self._upsert_npc(world, snap.player, now)
        for k, v in snap.flags.items():
            self.db.execute(
                "INSERT OR REPLACE INTO flags(world_name, name, value) VALUES(?,?,?)",
                (world, k, json.dumps(v, ensure_ascii=False)),
            )
        self._set_setting("active_world", world)
        self.db.commit()

    def _upsert_npc(self, world: str, n: NpcState, now: float) -> None:
        self.db.execute(
            """INSERT INTO npcs(npc_id, world_name, script_name, display_name, guild, attitude, hp,
                                x, y, z, waypoint, routine, is_dead, is_unconscious, is_in_combat,
                                weapon_drawn, is_trader, inventory, updated_at)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(npc_id, world_name) DO UPDATE SET
                 script_name=excluded.script_name, display_name=excluded.display_name,
                 guild=excluded.guild, attitude=excluded.attitude, hp=excluded.hp,
                 x=excluded.x, y=excluded.y, z=excluded.z, waypoint=excluded.waypoint,
                 routine=excluded.routine, is_dead=excluded.is_dead,
                 is_unconscious=excluded.is_unconscious, is_in_combat=excluded.is_in_combat,
                 weapon_drawn=excluded.weapon_drawn, is_trader=excluded.is_trader,
                 inventory=excluded.inventory, updated_at=excluded.updated_at""",
            (n.npc_id, world, n.script_name, n.display_name, n.guild, n.attitude, n.hp,
             n.pos.x, n.pos.y, n.pos.z, n.waypoint, n.routine,
             int(n.is_dead), int(n.is_unconscious), int(n.is_in_combat),
             int(n.weapon_drawn), int(n.is_trader),
             json.dumps(n.inventory, ensure_ascii=False), now),
        )

    def snapshot(self, world_name: str) -> WorldSnapshot | None:
        return self._snapshots.get(world_name.upper())

    def active_world(self) -> str:
        return self._get_setting("active_world", "WORLD.ZEN")

    # -- NPC ---------------------------------------------------------------
    def npc(self, npc_id: str, world_name: str | None = None,
            *, any_world: bool = False) -> dict[str, Any] | None:
        """NPC ищется строго в своём мире: один и тот же npc_id в Хоринисе и
        Долине — разные люди. `any_world=True` — только для отладки."""
        w = (world_name or self.active_world()).upper()
        r = self.db.execute(
            "SELECT * FROM npcs WHERE npc_id=? AND world_name=?", (npc_id, w)
        ).fetchone()
        if r is None and any_world:
            r = self.db.execute("SELECT * FROM npcs WHERE npc_id=? LIMIT 1", (npc_id,)).fetchone()
        return dict(r) if r else None

    def npcs(self, world_name: str | None = None) -> list[dict[str, Any]]:
        w = (world_name or self.active_world()).upper()
        return [dict(r) for r in self.db.execute(
            "SELECT * FROM npcs WHERE world_name=? ORDER BY display_name", (w,))]

    def set_attitude(self, npc_id: str, value: str, world_name: str | None = None) -> bool:
        w = (world_name or self.active_world()).upper()
        cur = self.db.execute(
            "UPDATE npcs SET attitude=? WHERE npc_id=? AND world_name=?", (value, npc_id, w))
        self.db.commit()
        if cur.rowcount and (s := self._snapshots.get(w)) and (n := s.npcs.get(npc_id)):
            n.attitude = value
        return cur.rowcount > 0

    # -- флаги -------------------------------------------------------------
    def set_flag(self, world_name: str, name: str, value: Any) -> None:
        w = world_name.upper()
        self.db.execute(
            "INSERT OR REPLACE INTO flags(world_name, name, value) VALUES(?,?,?)",
            (w, name, json.dumps(value, ensure_ascii=False)),
        )
        self.db.commit()
        if (s := self._snapshots.get(w)):
            s.flags[name] = value

    def get_flag(self, world_name: str, name: str, default: Any = None) -> Any:
        r = self.db.execute(
            "SELECT value FROM flags WHERE world_name=? AND name=?", (world_name.upper(), name)
        ).fetchone()
        if not r:
            return default
        try:
            return json.loads(r["value"])
        except json.JSONDecodeError:
            return r["value"]

    def flags(self, world_name: str) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for r in self.db.execute("SELECT name, value FROM flags WHERE world_name=?", (world_name.upper(),)):
            try:
                out[r["name"]] = json.loads(r["value"])
            except json.JSONDecodeError:
                out[r["name"]] = r["value"]
        return out

    # -- события -----------------------------------------------------------
    def log_event(self, ev: Event, world_name: str = "") -> None:
        self.db.execute(
            "INSERT OR REPLACE INTO events(id, world_name, kind, payload, seq, ts) VALUES(?,?,?,?,?,?)",
            (ev.id, world_name.upper(), ev.kind, json.dumps(ev.payload, ensure_ascii=False), ev.seq, ev.ts / 1000),
        )
        self.db.commit()

    def recent_events(self, limit: int = 12, world_name: str | None = None) -> list[dict[str, Any]]:
        if world_name:
            rows = self.db.execute(
                "SELECT * FROM events WHERE world_name=? ORDER BY ts DESC LIMIT ?",
                (world_name.upper(), limit))
        else:
            rows = self.db.execute("SELECT * FROM events ORDER BY ts DESC LIMIT ?", (limit,))
        return [dict(r) for r in rows]

    # -- память ------------------------------------------------------------
    def remember(self, npc_id: str, text: str, *, world_name: str = "", kind: str = "fact",
                 importance: float = 0.5, vec: Iterable[float] = ()) -> int:
        cur = self.db.execute(
            "INSERT INTO memories(npc_id, world_name, kind, text, vec, ts, importance) VALUES(?,?,?,?,?,?,?)",
            (npc_id, world_name.upper(), kind, text, json.dumps(list(vec)), time.time(), importance),
        )
        self.db.commit()
        return int(cur.lastrowid or 0)

    def memories(self, npc_id: str, limit: int = 5) -> list[dict[str, Any]]:
        return [dict(r) for r in self.db.execute(
            "SELECT * FROM memories WHERE npc_id=? ORDER BY ts DESC LIMIT ?", (npc_id, limit))]

    # -- диалоги -----------------------------------------------------------
    def log_dialogue(self, npc_id: str, speaker: str, text: str, world_name: str = "") -> None:
        self.db.execute(
            "INSERT INTO dialogues(world_name, npc_id, speaker, text, ts) VALUES(?,?,?,?,?)",
            (world_name.upper(), npc_id, speaker, text, time.time()))
        self.db.commit()

    def recent_dialogues(self, npc_id: str, limit: int = 8) -> list[dict[str, Any]]:
        return [dict(r) for r in self.db.execute(
            "SELECT * FROM dialogues WHERE npc_id=? ORDER BY id DESC LIMIT ?", (npc_id, limit))]

    # -- команды движка ----------------------------------------------------
    def queue_commands(self, profile_id: str, world_name: str, commands: list[dict[str, Any]]) -> None:
        """Сохранить весь пакет до отправки. cmd_id не переиспользуется."""
        with self.db:
            for command in commands:
                self.db.execute(
                    "INSERT INTO command_outbox(cmd_id, profile_id, world_name, command_json, created_at) "
                    "VALUES(?,?,?,?,?)",
                    (command["cmd_id"], profile_id, world_name.upper(),
                     json.dumps(command, ensure_ascii=False), time.time()))

    def pending_commands(self, profile_id: str) -> list[dict[str, Any]]:
        return [json.loads(r["command_json"]) for r in self.db.execute(
            "SELECT command_json FROM command_outbox WHERE profile_id=? AND status='pending' "
            "ORDER BY rowid", (profile_id,))]

    def resolve_command(self, profile_id: str, cmd_id: str, status: str,
                        reason: str = "", detail: str = "") -> tuple[str, dict[str, Any] | None]:
        """Первый результат фиксируется атомарно с локальными эффектами.

        Возвращает applied / duplicate / conflict / unknown. Чужой профиль не
        может подтвердить команду. Повтор не приводит к повторному эффекту.
        """
        if status not in {"ok", "rejected", "failed"}:
            raise ValueError("invalid command status")
        snapshot_update = None
        with self.lock, self.db:
            # SELECT не начинает транзакцию в sqlite3: берём write-lock до чтения,
            # чтобы два процесса не подтвердили один cmd_id одновременно.
            self.db.execute("BEGIN IMMEDIATE")
            row = self.db.execute(
                "SELECT * FROM command_outbox WHERE cmd_id=? AND profile_id=?",
                (cmd_id, profile_id)).fetchone()
            if row is None:
                return "unknown", None
            if row["status"] != "pending":
                return ("duplicate" if row["status"] == status else "conflict"), None
            cmd = json.loads(row["command_json"])
            args = cmd["args"]
            tool, world = cmd["tool"], row["world_name"]
            if status == "ok":
                if tool == "set_world_flag":
                    target = str(args["world_name"]).upper()
                    self.db.execute("INSERT OR REPLACE INTO flags(world_name,name,value) VALUES(?,?,?)",
                                    (target, str(args["flag"]), json.dumps(args["value"], ensure_ascii=False)))
                    snapshot_update = ("flag", target, str(args["flag"]), args["value"])
                elif tool == "set_quest_state":
                    name = f"quest:{args['quest_code']}"
                    self.db.execute("INSERT OR REPLACE INTO flags(world_name,name,value) VALUES(?,?,?)",
                                    (world, name, json.dumps(args["state"], ensure_ascii=False)))
                    snapshot_update = ("flag", world, name, args["state"])
                elif tool == "set_attitude" and args.get("target_id") == "PLAYER":
                    self.db.execute("UPDATE npcs SET attitude=? WHERE npc_id=? AND world_name=?",
                                    (args["value"], args["npc_id"], world))
                    snapshot_update = ("attitude", world, args["npc_id"], args["value"])
                elif tool in {"npc_say", "npc_whisper_or_shout"}:
                    self.db.execute("INSERT INTO dialogues(world_name,npc_id,speaker,text,ts) VALUES(?,?,?,?,?)",
                                    (world, str(args["npc_id"]), "npc", str(args["text"]), time.time()))
            self.db.execute("UPDATE command_outbox SET status=?,reason=?,detail=?,resolved_at=? WHERE cmd_id=?",
                            (status, reason, detail, time.time(), cmd_id))
        if snapshot_update:
            kind, world, key, value = snapshot_update
            snap = self._snapshots.get(world)
            if snap and kind == "flag":
                snap.flags[key] = value
            elif snap and kind == "attitude" and key in snap.npcs:
                snap.npcs[key].attitude = value
        return "applied", cmd

    # -- служебное ---------------------------------------------------------
    def _set_setting(self, k: str, v: str) -> None:
        self.db.execute("INSERT OR REPLACE INTO settings(k, v) VALUES(?,?)", (k, v))

    def _get_setting(self, k: str, default: str = "") -> str:
        r = self.db.execute("SELECT v FROM settings WHERE k=?", (k,)).fetchone()
        return r["v"] if r else default

    def set_setting(self, k: str, v: str) -> None:
        self._set_setting(k, v)
        self.db.commit()

    def get_setting(self, k: str, default: str = "") -> str:
        return self._get_setting(k, default)

    def close(self) -> None:
        self.db.close()


@dataclass(slots=True)
class ChangeLog:
    """Что реально изменилось после применения команд — для отладки и логов."""
    applied: int = 0
    rejected: int = 0
    notes: list[str] = None  # type: ignore[assignment]

    def __post_init__(self) -> None:
        if self.notes is None:
            self.notes = []
