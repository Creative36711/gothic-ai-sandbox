# -*- coding: utf-8 -*-
"""Сборка промптов ролей для сессий Arena.

Принципы (в т.ч. для роутера Max, см. README):
  * свежий агент без контекста — каждая строка контекста самодостаточна;
  * явная РОЛЬ, ЗАДАЧА, КРИТЕРИИ (да/нет), ДОКАЗАТЕЛЬСТВА, ОГРАНИЧЕНИЯ,
    контракт записи результата — структура сама по себе сигнал «сложной
    задачи» роутеру и дисциплинирует слабую модель;
  * только текст: Max в Direct Chat не принимает файлы — агент читает
    файлы сам через инструменты;
  * никакой воды: каждое слово либо контекст, либо требование.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from engine import PHASES

SUPABASE_PROJECT = "exkecvzxmlqkerrgngfp"

_HEAD = """\
РОЛЬ: {role_title}
Ты работаешь в новой сессии Arena без предыдущего контекста — весь контекст ниже, файлы читай сам через инструменты (репозиторий: {repo}, ветка {branch}).

ПРОЕКТ: {project}
МИССИЯ: {mission_title}
ЦЕЛЬ: {mission_goal}
"""

_SQL_STATE = """
ФИКСАЦИЯ РЕЗУЛЬТАТА (Supabase-коннектор, проект {project_ref}):
  1. select value from process_state where id=1;
  2. собери обновлённое value (JSON) по контракту выше;
  3. update process_state set value='<<JSON>>'::jsonb, updated_by='{author}' where id=1;
Пиши только нужные поля, остальные переноси без изменений. Если что-то не удалось —
не выдумывай: зафиксируй блокер в value.log (event=blocked_note) и остановись.
"""

_SQL_VERDICT = """
ФИКСАЦИЯ ВЕРДИКТА (Supabase-коннектор, проект {project_ref}):
  insert into process_verdicts (mission_id, card_id, attempt, verdict, findings, evidence, author)
  values ('{mission_id}', '{card_id}', {attempt}, '<pass|rework|dispute>', '<<json-массив находок>>', '<<что проверил/команды>>', '{author}');
Больше в state не пиши — состояние двигает оркестратор по твоему вердикту.
"""


def _mission_bits(state: Dict[str, Any], config: Dict[str, Any]) -> Dict[str, str]:
    mission = state.get("mission") or {}
    return {
        "project": config.get("project_name", "Gothic AI"),
        "repo": mission.get("repo") or config.get("repo_url", ""),
        "branch": mission.get("branch") or config.get("branch", "main"),
        "mission_title": mission.get("title") or "(миссия не задана)",
        "mission_goal": mission.get("goal")
        or config.get("mission_goal")
        or "(цель не задана — заполни поле «Цель миссии» в окне оркестратора)",
        "project_ref": config.get("project_ref", SUPABASE_PROJECT),
        "author": config.get("author", "agent"),
    }


def _criteria_block(card: Dict[str, Any]) -> str:
    return "\n".join(f"  - {c}" for c in card.get("criteria") or [])


def _evidence_block(card: Dict[str, Any]) -> str:
    items = card.get("evidence") or ["тесты/проверки по критериям"]
    return "\n".join(f"  - {e}" for e in items)


def _last_validation_errors(state: Dict[str, Any]) -> str:
    errs = [
        e["note"]
        for e in state.get("log") or []
        if e.get("event") == "plan_invalid"
    ]
    if not errs:
        return ""
    return "\nПРЕДЫДУЩИЕ ОШИБКИ ПЛАНА (исправь их):\n" + errs[-1] + "\n"


def _role_head(role_title: str, bits: Dict[str, str]) -> str:
    return _HEAD.format(role_title=role_title, **bits)


# --------------------------------------------------------------------------- #
#  Reviewer: план миссии (фазы idle / await_plan)
# --------------------------------------------------------------------------- #

def plan_prompt(state: Dict[str, Any], config: Dict[str, Any]) -> str:
    bits = _mission_bits(state, config)
    return (
        _role_head("РЕВЬЮЕР-ПЛАНИРОВЩИК (сессия планирования миссии)", bits)
        + """
ЗАДАЧА: спланируй миссию и запиши план в состояние процесса.
План — это последовательность карточек: каждая карточка = одна связная задача
одной сессии-исполнителя. Порядок задаёшь через depends_on (топология, без циклов).

ФОРМАТ карточки:
  {{"id": "C1", "title": "...", "role": "executor",
    "criteria": ["критерий 1 (да/нет, проверяемый)", "..."],
    "evidence": ["какая команда/файл докажет выполнение", "..."],
    "depends_on": []}}

ТРЕБОВАНИЯ К ПЛАНУ:
  - 2..12 карточек; id уникальны (C1, C2, ...);
  - role: executor для работы с кодом; auditor/arbitrатор в план НЕ включаются
    (их сессии запускает оркестратор автоматически);
  - criteria — только проверяемые «да/нет» формулировки, без «красиво»;
  - depends_on только на реальные id earlier-карточек, циклов нет;
  - сначала посмотри репозиторий (список файлов, docs/), чтобы план
    опирался на реальное состояние, а не на выдумки.
""" + _last_validation_errors(state) + """
ЧТО ЗАПИСАТЬ В СОСТОЯНИЕ (поле plan целиком и mission):
  - mission: {{"id": "M<число>", "title": "<коротко>", "goal": "<цель из шапки>",
               "repo": "<repo>", "branch": "<branch>"}};
  - plan: {{"cards": [ ...карточки... ]}}; (поле validated НЕ трогай);
  - phase оставь как есть ('idle' или 'await_plan') — движок перехватит план
    кнопкой «Обработать результат».
""" + _SQL_STATE.format(**bits)
        + """
Ответом пользователю — короткий итог: сколько карточек, порядок, риски.
"""
    )


# --------------------------------------------------------------------------- #
#  Executor (await_exec)
# --------------------------------------------------------------------------- #

def exec_prompt(state: Dict[str, Any], config: Dict[str, Any]) -> str:
    bits = _mission_bits(state, config)
    cards = (state.get("plan") or {}).get("cards") or []
    card: Dict[str, Any] = {}
    for c in cards:
        if c.get("id") == state.get("current"):
            card = c
            break
    attempt = state.get("attempt", 1)
    attempt_note = (
        "\nВНИМАНИЕ: это ПОВТОРНАЯ попытка. Предыдущие находки аудитора:\n"
        + "\n".join(
            f"  - {e.get('note')}"
            for e in card.get("evidence_log") or []
            if "rework" in str(e.get("note", ""))
        )
        + "\nСначала устрани находки, потом двигайся дальше.\n"
        if attempt > 1
        else ""
    )
    return (
        _role_head("ИСПОЛНИТЕЛЬ (сессия работы с кодом)", bits)
        + f"""
ЗАДАЧА (карточка {card.get('id', '?')}, попытка {attempt}/{state.get('attempts_max', 3)}):
  {card.get('title', '(карточка не найдена)')}
""" + attempt_note + f"""
КРИТЕРИИ ПРИЁМКИ (аудитор проверит строго по ним):
{_criteria_block(card)}

ДОКАЗАТЕЛЬСТВА (без них — не сдано):
{_evidence_block(card)}

ОГРАНИЧЕНИЯ:
  - трогай только то, что нужно для этой карточки; чужой код не переписывай;
  - если для проверки нужна сборка C++/запуск игры/кадр — задача в мост Supabase
    (коннектор supabase, проект {bits['project_ref']}, таблица relay_tasks),
    результат (вывод/кадр) приложи к доказательствам;
  - работаешь последовательно: ничего не параллелишь, чужие ветки не трогаешь;
  - если упёрся в блокер дважды — не крути дальше: зафиксируй блокер
    (см. контракт ниже) и завершай сессию, двигать будет аудитор/арбитр.

КОНТРАКТ ЗАВЕРШЕНИЯ (когда все критерии закрыты и доказательства собраны):
  в value карточки {card.get('id', '?')} поставь status='review', добавь в
  evidence_log запись {{"at": "<iso>", "attempt": {attempt}, "note": "<что сделано и
  какими командами проверил>"}}; phase и остальные поля не трогай.
  Если критерии НЕ закрыты — status оставь 'doing', в evidence_log опиши
  blocker, чем именно уперся.
""" + _SQL_STATE.format(**bits)
        + """
Ответом пользователю — что сделано, чем проверил, что осталось.
"""
    )


# --------------------------------------------------------------------------- #
#  Auditor (await_audit)
# --------------------------------------------------------------------------- #

def audit_prompt(state: Dict[str, Any], config: Dict[str, Any]) -> str:
    bits = _mission_bits(state, config)
    cards = (state.get("plan") or {}).get("cards") or []
    card: Dict[str, Any] = {}
    for c in cards:
        if c.get("id") == state.get("current"):
            card = c
            break
    mission_id = (state.get("mission") or {}).get("id", "?")
    return (
        _role_head("АУДИТОР (независимая сессия проверки)", bits)
        + f"""
ЗАДАЧА: проверь карточку {card.get('id', '?')} (попытка {state.get('attempt', 1)}).
Ты — НЕЗАВИСИМЫЙ проверяющий: не верь самоотчёту, воспроизводи сам.

  {card.get('title', '')}

КРИТЕРИИ (каждый — отдельный да/нет):
{_criteria_block(card)}

ПОРЯДОК ПРОВЕРКИ:
  1. прочитай diff/изменения текущей ветки относительно базовой;
  2. сверь изменения с критериями и ОГРАНИЧЕНИЯМИ карточки (scope);
  3. воспроизводи доказательства своими руками (команды из evidence);
  4. найденное — в findings, каждая находка: файл, что не так, какой критерий нарушен.

ВЕРДИКТ (один из трёх):
  pass    — все критерии закрыты, доказательства воспроизводятся;
  rework  — есть нарушения (даже мелкие): в findings — конкретика по файлам;
  dispute — ты и исполнитель расходитесь по факту (например, критерий
            двусмысленен или исполнитель трактовал иначе): объясни позицию.
""" + _SQL_VERDICT.format(
        project_ref=bits["project_ref"],
        mission_id=mission_id,
        card_id=card.get("id", "?"),
        attempt=state.get("attempt", 1),
        author=bits["author"],
    )
        + """
Ответом пользователю — вердикт одним словом и главные находки.
"""
    )


# --------------------------------------------------------------------------- #
#  Arbiter (await_arbiter)
# --------------------------------------------------------------------------- #

def arbiter_prompt(state: Dict[str, Any], config: Dict[str, Any]) -> str:
    bits = _mission_bits(state, config)
    cards = (state.get("plan") or {}).get("cards") or []
    card: Dict[str, Any] = {}
    for c in cards:
        if c.get("id") == state.get("current"):
            card = c
            break
    mission_id = (state.get("mission") or {}).get("id", "?")
    dispute_log = [
        e for e in card.get("evidence_log") or [] if "dispute" in str(e.get("note", ""))
    ]
    return (
        _role_head("АРБИТР (разрешает спор исполнителя и аудитора)", bits)
        + f"""
СИТУАЦИЯ: по карточке {card.get('id', '?')} аудитор вынес вердикт dispute —
исполнитель и проверяющий расходятся. Ты решаешь спор по существу.

  Карточка: {card.get('title', '')}
  Критерии:
{_criteria_block(card)}

ПОРЯДОК:
  1. прочитай изменения и аргументы обеих сторон (в findings последнего
     вердикта и в evidence_log карточки);
  2. опирайся на текст критериев, а не на авторитет;
  3. вынеси вердикт pass (спор в пользу исполнителя — критерии закрыты)
     или rework (в пользу аудитора — есть нарушения) с обоснованием в findings.
""" + _SQL_VERDICT.format(
        project_ref=bits["project_ref"],
        mission_id=mission_id,
        card_id=card.get("id", "?"),
        attempt=state.get("attempt", 1),
        author=bits["author"],
    )
        + """
Ответом пользователю — кто прав и почему, одним абзацем.
"""
    )


# --------------------------------------------------------------------------- #
#  Финальная приёмка (await_final)
# --------------------------------------------------------------------------- #

def final_prompt(state: Dict[str, Any], config: Dict[str, Any]) -> str:
    bits = _mission_bits(state, config)
    cards = (state.get("plan") or {}).get("cards") or []
    done = sum(1 for c in cards if c.get("status") == "done")
    lines = "\n".join(
        f"  [{c.get('status', '?'):>6}] {c.get('id')}: {c.get('title', '')}"
        for c in cards
    )
    return (
        _role_head("РЕВЬЮЕР-ПРИЁМЩИК (финальная приёмка миссии)", bits)
        + f"""
ЗАДАЧА: финальная приёмка миссии. Все карточки в статусе done ({done}/{len(cards)}).

СОСТОЯНИЕ КАРТОЧЕК:
{lines}

ПРОВЕРЬ:
  1. цель миссии достигнута (а не «карточки закрыты»);
  2. сквозной конфликт: изменения разных карточек не ломают друг друга
     (собери/прогони итоговые проверки сам или через мост);
  3. доказательства по каждой карточке реальны.

ВЕРДИКТ: accepted=true — миссия принята; false — с причиной (попадёт в blocked).
""" + """
ФИКСАЦИЯ (Supabase-коннектор, проект {project_ref}):
  1. select value from process_state where id=1;
  2. в value выстави final={{"accepted": true|false, "note": "<причина>", "at": "<iso>"}}
     (phase НЕ трогай — движок сделает переход сам);
  3. update process_state set value='<<JSON>>'::jsonb, updated_by='{author}' where id=1;
""".format(**bits)
        + """
Ответом пользователю — итог миссии: что получено, что осталось, риски.
"""
    )


# --------------------------------------------------------------------------- #
#  Сводка blocked (остановка)
# --------------------------------------------------------------------------- #

def blocked_prompt(state: Dict[str, Any], config: Dict[str, Any]) -> str:
    bits = _mission_bits(state, config)
    reason = state.get("blocked_reason") or "причина не указана"
    return (
        _role_head("СТОП: миссия заблокирована", bits)
        + f"""
Причина: {reason}

Оркестратор не двигает состояние дальше. Решение принимает человек:
  - если блокер снимаемый — поправь причину и нажми «Новый цикл»,
    затем запусти новую миссию;
  - если нужен разбор — опиши ситуацию в чат следующей сессии вручную.
"""
    )


PROMPT_BY_PHASE = {
    "idle": plan_prompt,
    "await_plan": plan_prompt,
    "await_exec": exec_prompt,
    "await_audit": audit_prompt,
    "await_arbiter": arbiter_prompt,
    "await_final": final_prompt,
    "blocked": blocked_prompt,
    "done": final_prompt,
}


def render(state: Dict[str, Any], config: Dict[str, Any]) -> str:
    phase = state.get("phase", "idle")
    if phase not in PHASES:
        return f"(неизвестная фаза {phase!r} — состояние повреждено)"
    fn = PROMPT_BY_PHASE.get(phase)
    if fn is None:
        return "(нет промпта для этой фазы)"
    return fn(state, config)
