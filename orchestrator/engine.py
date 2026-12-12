# -*- coding: utf-8 -*-
"""Движок процесса оркестратора.

Перенос идеи FMC (tools/orchestrator/engine.py) на транспорт
«человек вставляет промпт в новую сессию Arena»:
  * детерминированная state machine — чей следующий ход решает код, не LLM;
  * валидация плана (калька validate_mission, упрощённая);
  * ветвления попыток: pass / rework / dispute -> арбитр -> HARD_BLOCKED;
  * генерация промпта текущей роли (см. prompts.py).

Только stdlib. Никакой сети и никаких LLM — сеть и рендер живут в
store.py и window.py.
"""
from __future__ import annotations

import copy
import datetime
from typing import Any, Dict, List, Optional, Tuple

PHASES = (
    "idle",          # ждём плана от сессии Reviewer
    "await_plan",    # план записан, ждём валидации движком (кнопка)
    "await_exec",    # карточка назначена, ждём сессию Executor
    "await_audit",   # исполнитель закончил, ждём сессию Auditor
    "await_arbiter", # спор, ждём сессию Arbiter
    "await_final",   # все карточки Done, ждём финальную приёмку
    "blocked",       # HARD_BLOCKED: лимит попыток или отказ валидации
    "done",          # миссия принята
)

ROLES = ("reviewer", "executor", "auditor", "arbiter")

MAX_LOG = 200


class ProcessError(Exception):
    """Ошибка перехода/валидации: сообщение уходит в лог и в промпт."""


def now_iso() -> str:
    return datetime.datetime.utcnow().isoformat(timespec="seconds") + "Z"


def new_state() -> Dict[str, Any]:
    return {
        "phase": "idle",
        "mission": None,
        "plan": None,
        "current": None,
        "attempt": 1,
        "attempts_max": 3,
        "log": [],
        "blocked_reason": None,
        "final": None,
    }


def log(state: Dict[str, Any], event: str, note: str = "") -> None:
    state.setdefault("log", []).append(
        {"at": now_iso(), "event": event, "note": note}
    )
    if len(state["log"]) > MAX_LOG:
        del state["log"][: len(state["log"]) - MAX_LOG]


# --------------------------------------------------------------------------- #
#  Валидация плана (lite validate_mission)
# --------------------------------------------------------------------------- #

def validate_plan(plan: Any) -> List[str]:
    """Список ошибок; пустой список = план годен.

    Правила (да/нет, без трактовок):
      * plan — dict с непустым списком cards;
      * у каждой карточки: id (уникальный), title, role из ROLES,
        criteria — непустой список непустых строк;
      * depends_on ссылается на существующие id, без self-loop и циклов;
      * evidence (если есть) — список строк.
    """
    errors: List[str] = []
    if not isinstance(plan, dict):
        return ["план — не объект (нужен dict с ключом cards)"]
    cards = plan.get("cards")
    if not isinstance(cards, list) or not cards:
        return ["в плане нет списка cards или он пуст"]

    seen: Dict[str, dict] = {}
    for i, card in enumerate(cards):
        where = f"cards[{i}]"
        if not isinstance(card, dict):
            errors.append(f"{where}: карточка — не объект")
            continue
        cid = card.get("id")
        if not isinstance(cid, str) or not cid.strip():
            errors.append(f"{where}: нет id")
            continue
        if cid in seen:
            errors.append(f"{where}: дублирующийся id {cid!r}")
        seen[cid] = card
        if not isinstance(card.get("title"), str) or not card.get("title", "").strip():
            errors.append(f"{cid}: нет title")
        if card.get("role") not in ROLES:
            errors.append(f"{cid}: role должна быть одной из {ROLES}")
        crit = card.get("criteria")
        if (
            not isinstance(crit, list)
            or not crit
            or any(not isinstance(c, str) or not c.strip() for c in crit)
        ):
            errors.append(f"{cid}: criteria — непустой список строк")
        ev = card.get("evidence", [])
        if not isinstance(ev, list) or any(not isinstance(e, str) for e in ev):
            errors.append(f"{cid}: evidence — список строк")
        deps = card.get("depends_on", [])
        if not isinstance(deps, list) or any(not isinstance(d, str) for d in deps):
            errors.append(f"{cid}: depends_on — список id")
            continue
        if cid in deps:
            errors.append(f"{cid}: depends_on ссылается на саму себя")

    ids = set(seen)
    for cid, card in seen.items():
        for d in card.get("depends_on", []) or []:
            if d not in ids:
                errors.append(f"{cid}: depends_on ссылается на неизвестный id {d!r}")

    # циклы: топологическая сортировка Кана; если не удалось — цикл есть
    if not errors:
        indeg = {cid: 0 for cid in ids}
        children: Dict[str, List[str]] = {cid: [] for cid in ids}
        for cid, card in seen.items():
            for d in card.get("depends_on", []) or []:
                if d in indeg:
                    indeg[cid] += 1
                    children[d].append(cid)
        queue = [cid for cid, deg in indeg.items() if deg == 0]
        visited = 0
        while queue:
            node = queue.pop()
            visited += 1
            for ch in children[node]:
                indeg[ch] -= 1
                if indeg[ch] == 0:
                    queue.append(ch)
        if visited != len(ids):
            errors.append("в depends_on есть цикл")
    return errors


def ready_cards(state: Dict[str, Any]) -> List[dict]:
    """Карточки со статусом todo, чьи зависимости уже done, в порядке плана."""
    plan = state.get("plan") or {}
    cards = plan.get("cards") or []
    done = {c["id"] for c in cards if c.get("status") == "done"}
    ready = []
    for card in cards:
        if card.get("status") != "todo":
            continue
        deps = card.get("depends_on") or []
        if all(d in done for d in deps):
            ready.append(card)
    return ready


def _card(state: Dict[str, Any], card_id: Optional[str]) -> Optional[dict]:
    if not card_id:
        return None
    for c in (state.get("plan") or {}).get("cards") or []:
        if c["id"] == card_id:
            return c
    return None


def _all_done(state: Dict[str, Any]) -> bool:
    cards = (state.get("plan") or {}).get("cards") or []
    return bool(cards) and all(c.get("status") == "done" for c in cards)


# --------------------------------------------------------------------------- #
#  Переходы (их вызывает кнопка «Обработать результат» в window.py)
# --------------------------------------------------------------------------- #

def apply_plan(state: Dict[str, Any]) -> None:
    """await_plan -> await_exec: валидация плана, назначение первой карточки."""
    if state.get("phase") != "await_plan":
        raise ProcessError(f"план принимается только из await_plan, сейчас {state['phase']}")
    plan = state.get("plan")
    errors = validate_plan(plan)
    if errors:
        # Фидбек уходит в лог — следующий промпт Reviewer несёт его с собой.
        log(state, "plan_invalid", "; ".join(errors))
        raise ProcessError("план не прошёл валидацию: " + "; ".join(errors))
    for card in plan["cards"]:
        card.setdefault("status", "todo")
        card.setdefault("evidence_log", [])
    plan["validated"] = True
    ready = ready_cards(state)
    if not ready:
        raise ProcessError("после валидации нет готовых карточек (все ждут зависимостей?)")
    state["current"] = ready[0]["id"]
    state["attempt"] = 1
    state["phase"] = "await_exec"
    log(state, "plan_accepted", f"карточек: {len(plan['cards'])}, первая: {state['current']}")


def apply_exec_done(state: Dict[str, Any], note: str = "") -> None:
    """await_exec -> await_audit: Executor пометил карточку review."""
    if state.get("phase") != "await_exec":
        raise ProcessError(f"нет перехода из {state['phase']}")
    card = _card(state, state.get("current"))
    if card is None:
        raise ProcessError("текущая карточка не найдена в плане")
    if card.get("status") != "review":
        raise ProcessError(
            f"карточка {card['id']} ещё не в статусе review (сейчас {card.get('status')})"
        )
    state["phase"] = "await_audit"
    log(state, "exec_done", note or card["id"])


def apply_verdict(
    state: Dict[str, Any],
    verdict: str,
    findings: str = "",
    evidence: str = "",
) -> None:
    """await_audit/await_arbiter -> pass | rework | dispute.

    pass     -> карточка done; либо следующая готовая, либо await_final
    rework   -> попытка+1; при исчерпании attempts_max -> blocked
    dispute  -> await_arbiter (ждём вердикт арбитра: pass/rework)
    """
    phase = state.get("phase")
    if phase not in ("await_audit", "await_arbiter"):
        raise ProcessError(f"вердикт принимается из await_audit/await_arbiter, сейчас {phase}")
    if verdict not in ("pass", "rework", "dispute"):
        raise ProcessError(f"неизвестный вердикт {verdict!r}")
    card = _card(state, state.get("current"))
    if card is None:
        raise ProcessError("текущая карточка не найдена")

    if verdict == "dispute":
        if phase == "await_arbiter":
            raise ProcessError("повторный dispute из await_arbiter — ждём pass/rework арбитра")
        state["phase"] = "await_arbiter"
        log(state, "dispute", findings or card["id"])
        return

    if verdict == "pass":
        card["status"] = "done"
        card.setdefault("evidence_log", []).append(
            {"at": now_iso(), "attempt": state["attempt"], "note": findings or "pass"}
        )
        log(state, "card_done", f"{card['id']} (попытка {state['attempt']})")
        if _all_done(state):
            state["phase"] = "await_final"
            state["current"] = None
            log(state, "all_cards_done", "ждём финальную приёмку")
        else:
            ready = ready_cards(state)
            if not ready:
                state["phase"] = "blocked"
                state["blocked_reason"] = "нет готовых карточек: цикл в зависимостях?"
                log(state, "hard_blocked", state["blocked_reason"])
            else:
                state["current"] = ready[0]["id"]
                state["attempt"] = 1
                state["phase"] = "await_exec"
                log(state, "next_card", state["current"])
        return

    # rework
    if state["attempt"] >= state["attempts_max"]:
        card["status"] = "failed"
        state["phase"] = "blocked"
        state["blocked_reason"] = (
            f"лимит попыток: {card['id']} не сдан за {state['attempts_max']} попыток; "
            f"findings: {findings or '—'}"
        )
        log(state, "hard_blocked", state["blocked_reason"])
        return
    state["attempt"] += 1
    card["status"] = "doing"
    card.setdefault("evidence_log", []).append(
        {"at": now_iso(), "attempt": state["attempt"] - 1, "note": f"rework: {findings}"}
    )
    state["phase"] = "await_exec"
    log(state, "rework", f"{card['id']} -> попытка {state['attempt']}: {findings}")


def apply_final(state: Dict[str, Any], accepted: bool, note: str = "") -> None:
    """await_final -> done | blocked (финальный Reviewer записал value.final)."""
    if state.get("phase") != "await_final":
        raise ProcessError(f"приёмка только из await_final, сейчас {state['phase']}")
    state["final"] = {"accepted": bool(accepted), "at": now_iso(), "note": note}
    if accepted:
        state["phase"] = "done"
        log(state, "mission_accepted", note)
    else:
        state["phase"] = "blocked"
        state["blocked_reason"] = f"финальная приёмка отклонена: {note or '—'}"
        log(state, "mission_rejected", note)


def reset(state: Dict[str, Any]) -> Dict[str, Any]:
    """Новый цикл: свежее состояние, история уходит в events (store)."""
    old_log = state.get("log", [])[-5:]
    fresh = new_state()
    fresh["log"] = old_log
    log(fresh, "reset", "новый цикл")
    return fresh


# --------------------------------------------------------------------------- #
#  Какая роль рисует промпт для текущей фазы
# --------------------------------------------------------------------------- #

def phase_role(phase: str) -> Optional[str]:
    return {
        "idle": "reviewer",
        "await_plan": "reviewer",
        "await_exec": "executor",
        "await_audit": "auditor",
        "await_arbiter": "arbiter",
        "await_final": "reviewer",
    }.get(phase)


def snapshot(state: Dict[str, Any]) -> Dict[str, Any]:
    """Глубокая копия — для рендера и логов, без сюрпризов из-за ссылок."""
    return copy.deepcopy(state)
