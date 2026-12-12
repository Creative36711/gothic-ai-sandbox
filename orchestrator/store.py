# -*- coding: utf-8 -*-
"""Хранилище состояния процесса.

Два бэкенда с одинаковым API:
  * SupabaseStore — боевой: Supabase REST (rest/v1) на чистом urllib,
    реквизиты берёт из config.json либо из config/channel.json моста
    (тот же файл читает bridge.ps1; ключ никуда не печатается);
  * LocalStore — разработка/тесты: один JSON-файл, сеть не нужна.

Сессии Arena работают ТОЛЬКО с Supabase через свой коннектор — LocalStore
видит только программа на ПК.
"""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, List, Optional

HERE = os.path.dirname(os.path.abspath(__file__))


class StoreError(Exception):
    pass


# --------------------------------------------------------------------------- #
#  Конфигурация
# --------------------------------------------------------------------------- #

def _read_json(path: str) -> Dict[str, Any]:
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


def load_config() -> Dict[str, Any]:
    """config.json рядом с программой; url/key добирается из канала моста."""
    cfg_path = os.path.join(HERE, "config.json")
    config: Dict[str, Any] = {}
    if os.path.exists(cfg_path):
        config = _read_json(cfg_path)

    if not config.get("supabase_url") or not config.get("supabase_key"):
        channel = config.get("channel_config") or os.path.join(
            HERE, "..", "supabase-local-bridge", "config", "channel.json"
        )
        # На ПК путь по умолчанию — рядом с мостом:
        if not os.path.exists(channel):
            channel = r"C:\Projects\supabase-local-bridge\config\channel.json"
        if os.path.exists(channel):
            doc = _read_json(channel)
            config.setdefault("supabase_url", (doc.get("url") or "").rstrip("/"))
            config.setdefault("supabase_key", doc.get("key") or "")
    config.setdefault("project_ref", "exkecvzxmlqkerrgngfp")
    config.setdefault("repo_url", "https://github.com/Creative36711/gothic-ai")
    config.setdefault("branch", "main")
    config.setdefault("project_name", "Gothic AI")
    config.setdefault("mission_goal", "")
    config.setdefault("author", "agent")
    return config


# --------------------------------------------------------------------------- #
#  Supabase REST
# --------------------------------------------------------------------------- #

class SupabaseStore:
    def __init__(self, url: str, key: str):
        if not url or not key:
            raise StoreError("нет supabase_url/supabase_key (config.json или channel.json)")
        self.base = url.rstrip("/")
        self.key = key

    def _request(
        self,
        method: str,
        path: str,
        body: Optional[Any] = None,
        params: Optional[Dict[str, str]] = None,
    ) -> Any:
        url = self.base + path
        if params:
            url += "?" + urllib.parse.urlencode(params)
        data = None
        headers = {
            "apikey": self.key,
            "Authorization": "Bearer " + self.key,
            "Accept": "application/json",
        }
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                raw = resp.read().decode("utf-8")
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")[:500]
            raise StoreError(f"{method} {path} -> HTTP {exc.code}: {detail}") from exc
        except urllib.error.URLError as exc:
            raise StoreError(f"{method} {path} -> сеть недоступна: {exc.reason}") from exc
        if not raw:
            return None
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            return raw

    # -- состояние ---------------------------------------------------------- #
    def get_state(self) -> Dict[str, Any]:
        rows = self._request(
            "GET", "/rest/v1/process_state", params={"id": "eq.1", "select": "value,updated_at,updated_by"}
        )
        if not rows:
            raise StoreError("process_state: строка id=1 не найдена (запусти schema.sql)")
        row = rows[0]
        return {
            "value": row["value"],
            "updated_at": row.get("updated_at"),
            "updated_by": row.get("updated_by"),
        }

    def save_state(self, value: Dict[str, Any], by: str) -> None:
        self._request(
            "PATCH",
            "/rest/v1/process_state",
            body={"value": value, "updated_by": by},
            params={"id": "eq.1"},
        )

    # -- события/вердикты --------------------------------------------------- #
    def add_event(self, kind: str, payload: Optional[Dict[str, Any]] = None) -> None:
        self._request(
            "POST",
            "/rest/v1/process_events",
            body={"kind": kind, "payload": payload or {}},
        )

    def latest_verdict(self, mission_id: str, card_id: str, attempt: int) -> Optional[Dict[str, Any]]:
        rows = self._request(
            "GET",
            "/rest/v1/process_verdicts",
            params={
                "mission_id": f"eq.{mission_id}",
                "card_id": f"eq.{card_id}",
                "attempt": f"eq.{attempt}",
                "order": "created_at.desc",
                "limit": "1",
            },
        )
        return rows[0] if rows else None

    def recent_events(self, limit: int = 15) -> List[Dict[str, Any]]:
        rows = self._request(
            "GET",
            "/rest/v1/process_events",
            params={"order": "created_at.desc", "limit": str(limit)},
        )
        return list(reversed(rows or []))


# --------------------------------------------------------------------------- #
#  Локальный файл (разработка)
# --------------------------------------------------------------------------- #

class LocalStore:
    def __init__(self, path: Optional[str] = None):
        self.path = path or os.path.join(HERE, "local_state.json")
        self._ensure()

    def _ensure(self) -> None:
        if not os.path.exists(self.path):
            from engine import new_state

            doc = {"value": new_state(), "updated_at": "", "updated_by": "local", "events": []}
            self._write(doc)

    def _read(self) -> Dict[str, Any]:
        return _read_json(self.path)

    def _write(self, doc: Dict[str, Any]) -> None:
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(doc, fh, ensure_ascii=False, indent=2)
        os.replace(tmp, self.path)

    def get_state(self) -> Dict[str, Any]:
        doc = self._read()
        return {
            "value": doc["value"],
            "updated_at": doc.get("updated_at"),
            "updated_by": doc.get("updated_by"),
        }

    def save_state(self, value: Dict[str, Any], by: str) -> None:
        import datetime

        doc = self._read()
        doc["value"] = value
        doc["updated_by"] = by
        doc["updated_at"] = datetime.datetime.utcnow().isoformat(timespec="seconds") + "Z"
        self._write(doc)

    def add_event(self, kind: str, payload: Optional[Dict[str, Any]] = None) -> None:
        import datetime

        doc = self._read()
        doc.setdefault("events", []).append(
            {"at": datetime.datetime.utcnow().isoformat(timespec="seconds") + "Z",
             "kind": kind, "payload": payload or {}}
        )
        self._write(doc)

    def latest_verdict(self, mission_id: str, card_id: str, attempt: int) -> Optional[Dict[str, Any]]:
        # В локальном режиме вердикты кладём в events вида 'verdict'.
        for ev in reversed(self._read().get("events", [])):
            p = ev.get("payload") or {}
            if (
                ev.get("kind") == "verdict"
                and p.get("mission_id") == mission_id
                and p.get("card_id") == card_id
                and p.get("attempt") == attempt
            ):
                return p
        return None

    def recent_events(self, limit: int = 15) -> List[Dict[str, Any]]:
        return self._read().get("events", [])[-limit:]


def make_store(config: Dict[str, Any]):
    if config.get("storage") == "local":
        return LocalStore()
    return SupabaseStore(config.get("supabase_url", ""), config.get("supabase_key", ""))
