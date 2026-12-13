#!/usr/bin/env python3
"""Что на самом деле происходит с диалогом: сборка, лог и база моста.

Зачем отдельный скрипт: жалобы «открывается инвентарь», «Esc не закрывает
диалог», «NPC говорит инструкции вместо реплик» звучат одинаково, а причины
разные — сборка без хука, старый exe, режиссёр, показавший свои рассуждения.
Проверять это руками на ПК через канал дорого, поэтому здесь один прогон,
который отвечает на все вопросы сразу и печатает только ASCII (кириллица в
выводе relay превращается в мусор).

Запуск на ПК:

    python tools/dev/dialog_diag.py            # кратко
    python tools/dev/dialog_diag.py --tail 40  # больше строк лога
"""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import sqlite3
import sys
import time

REPO = pathlib.Path(__file__).resolve().parents[2]
DEV = pathlib.Path(os.environ.get("GOTHIC_AI_DEV_ROOT", pathlib.Path.home() / "gothic-ai-dev"))

# Кандидаты в клон upstream: хуки ищем в исходниках, которые реально собраны.
SRC_CANDIDATES = [
    # Имя по умолчанию из update-upstream.ps1 — иначе диагностика говорила
    # «no-src» и вопрос «есть ли хук в сборке» оставался без ответа.
    DEV / "OpenGothic-upstream",
    DEV / "opengothic",
    DEV / "upstream",
    DEV / "OpenGothic",
    DEV / "gothic-ai-upstream",
]

HOOKS = {
    # имя хука           файл                              маркер в файле
    "hook_dialog":    ("common/ui/dialogmenu.cpp",       "gothic-ai: hook dialog"),
    "hook_keys":      ("common/mainwindow.cpp",          "gothic-ai: hook keys"),
    # Отпускание клавиши: меню/инвентарь открываются там, а не в keyDown.
    "hook_keys_up":   ("common/mainwindow.cpp",          "gothic-ai: hook keys_up"),
    "hook_talk":      ("common/game/playercontrol.cpp",  "gothic-ai: hook talk"),
    "hook_talkrails": ("common/game/gamescript.cpp",     "gothic-ai: hook talk_rails"),
    "hook_main":      ("game/main.cpp",                  "gothic-ai: hook main"),
}

# Что искать в log.txt. Ключи — ASCII, значения — подстроки из нашего лога.
LOG_NEEDLES = {
    "ask_player":      "ask_player",
    "subtitr":         "\u0441\u0443\u0431\u0442\u0438\u0442\u0440",          # subtitr
    "vvod_done":       "\u0432\u0432\u043e\u0434 \u0437\u0430\u0432\u0435\u0440\u0448\u0451\u043d",  # vvod zavershon
    "pole_open":       "\u043f\u043e\u043b\u0435 \u043e\u0442\u043a\u0440\u044b\u0442",               # pole otkryt
    "hochet":          "\u0445\u043e\u0447\u0435\u0442 \u0433\u043e\u0432\u043e\u0440\u0438\u0442\u044c",  # hochet govorit
    "dialog_open":     "dialog_open",
    "rejected_tool":   "rejected tool",
    "otmena":          "\u043e\u0442\u043c\u0435\u043d\u044f\u044e",          # otmenyayu
    "scripts_rail":    "\u0441\u043a\u0440\u0438\u043f\u0442\u043e\u0432\u044b\u0439",  # skriptovyj
    "keys_guard":      "inputCaptured",
}


def find_exe() -> pathlib.Path | None:
    cfg = REPO / "launcher" / "config.json"
    try:
        game = json.loads(cfg.read_text(encoding="utf-8-sig")).get("game", {})
    except (OSError, json.JSONDecodeError):
        game = {}
    raw = game.get("opengothic_exe", "")
    if raw and pathlib.Path(raw).is_file():
        return pathlib.Path(raw)
    for p in DEV.glob("OpenGothic-build*/opengothic/Gothic2Notr.exe"):
        return p
    return None


def find_src() -> pathlib.Path | None:
    for c in SRC_CANDIDATES:
        if (c / "common" / "mainwindow.cpp").is_file():
            return c
    return None


def hooks_state(src: pathlib.Path | None) -> dict[str, str]:
    out: dict[str, str] = {}
    for key, (rel, needle) in HOOKS.items():
        if src is None:
            out[key] = "no-src"
            continue
        p = src / rel
        if not p.is_file():
            out[key] = "no-file"
            continue
        try:
            out[key] = "yes" if needle in p.read_text(encoding="utf-8", errors="replace") else "NO"
        except OSError:
            out[key] = "err"
    return out


def log_state(exe: pathlib.Path | None, tail: int) -> dict[str, object]:
    out: dict[str, object] = {}
    if exe is None:
        out["log"] = "no exe"
        return out
    log = exe.parent / "log.txt"
    if not log.is_file():
        out["log"] = "missing"
        return out
    out["log_mtime"] = time.strftime("%Y-%m-%d %H:%M", time.localtime(log.stat().st_mtime))
    try:
        lines = log.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError as e:
        out["log"] = f"locked/unreadable: {e}"
        return out
    out["log_lines"] = len(lines)
    for key, needle in LOG_NEEDLES.items():
        out[key] = sum(1 for ln in lines if needle in ln)
    ours = [ln for ln in lines if "[bridge]" in ln]
    out["tail"] = [ln[:220] for ln in ours[-tail:]]
    return out


def db_state(limit: int = 14) -> list[tuple]:
    db = REPO / ".cache" / "world.sqlite3"
    if not db.is_file():
        return []
    try:
        con = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True)
        rows = con.execute(
            "select npc_id, speaker, text, ts from dialogues order by id desc limit ?",
            (limit,)).fetchall()
        con.close()
        return rows
    except sqlite3.Error as e:
        return [("db-error", "", str(e), "")]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tail", type=int, default=16, help="сколько строк лога показать")
    a = ap.parse_args(argv)

    exe = find_exe()
    src = find_src()
    report = {
        "exe": str(exe) if exe else "none",
        "exe_mtime": time.strftime("%Y-%m-%d %H:%M", time.localtime(exe.stat().st_mtime)) if exe else "none",
        "src": str(src) if src else "none",
        "hooks": hooks_state(src),
        **log_state(exe, a.tail),
    }
    # Всё печатаем ASCII-экранированным: relay портит кириллицу в выводе.
    print(json.dumps(report, ensure_ascii=True, indent=1))
    rows = db_state()
    print("DIALOGUES (last %d)" % len(rows))
    for npc, speaker, text, ts in rows:
        print(json.dumps({"npc": npc, "who": speaker, "text": text, "ts": ts}, ensure_ascii=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
