#!/usr/bin/env python3
"""Применить правки моста `supabase-local-bridge` (запуск на ПК, не в песочнице).

Зачем такой путь. Пуш из песочницы в `supabase-local-bridge` GitHub отклоняет
(`403`: у токена сессии нет права записи в этот репозиторий). А обычный патч
`git apply` не переносится: `.gitattributes` держит `.ps1` как `-text`, и при
клонировании патч с CRLF перестаёт совпадать с файлом. Поэтому изменения
описаны в `patch-manifest.json` как **операции над строками**: файл
собирается заново с BOM и CRLF, как того требует PowerShell 5.1.

    py -3 docs/bridge/apply_bridge_fix.py            # применить и проверить
    py -3 docs/bridge/apply_bridge_fix.py --check    # только проверить манифест
    py -3 docs/bridge/apply_bridge_fix.py --push     # применить и отправить
    py -3 docs/bridge/apply_bridge_fix.py --undo     # вернуть origin/main

Репозиторий моста по умолчанию `C:/projects/supabase-local-bridge`;
другой путь — переменной окружения `RELAY_BRIDGE_REPO`.
"""
from __future__ import annotations

import json
import os
import pathlib
import subprocess
import sys

BRANCH = "fix/task-child-cleanup-and-repo"
DEFAULT_REPO = "C:/projects/supabase-local-bridge"
HERE = pathlib.Path(__file__).resolve().parent
MANIFEST = HERE / "patch-manifest.json"

COMMIT_MSG = """Гасить процессы шагов до отчёта и не трогать предков агента

Живой случай 2026-12-13: шаг теста вызывал taskkill /IM cmd.exe, под фильтр
попал наш же агент — ПК ушёл в offline, задача осталась в claimed на 10 минут,
и новые задачи перестали выдаваться (no available computer).

Stop-TaskChildren(): после шагов гасим только свои дочерние процессы, а свой
PID и его предков исключаем явно. Без этого шаг с play.bat держит задачу в
claimed, пока жива игра.

exec: поле repo подставляет -C <repo> перед args — больше не нужно
экранировать кавычки в JSON (источник ошибок 22P02).
"""


def ascii_(text: str) -> str:
    """Только ASCII: консоль ПК в cp1251 падает на остальном."""
    return text.encode("ascii", "replace").decode("ascii")


def run(repo: pathlib.Path, *argv: str) -> tuple[int, str]:
    p = subprocess.run(argv, cwd=str(repo), capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    return p.returncode, ((p.stdout or "") + (p.stderr or "")).strip()


def already_applied(repo: pathlib.Path, rel: str, markers: list[str]) -> bool:
    """Правки уже в файле? Проверяем по маркерам, а не по номерам строк.

    Номера строк для этого не годятся: после первой вставки все следующие
    сдвигаются, и повторная проверка «строка at совпадает» даёт ложное «нет».
    Живой случай: прогон упал на `check.py` (на ПК нет tree_sitter), файлы
    остались изменёнными, и повторный запуск не понял, что работа сделана.
    """
    text = (repo / rel).read_bytes().decode("utf-8-sig")
    return all(marker in text for marker in markers)


def apply_ops(repo: pathlib.Path, rel: str, ops: list[dict]) -> int:
    """Переписать файл по операциям. Возвращает число применённых."""
    path = repo / rel
    text = path.read_bytes().decode("utf-8-sig")
    lines = text.replace("\r\n", "\n").split("\n")
    # с конца: иначе номера строк ниже правки сдвигаются
    for op in sorted(ops, key=lambda o: o["at"], reverse=True):
        at, ndel = op["at"], op["del"]
        lines[at:at + ndel] = op["ins"]
    body = "\n".join(lines).replace("\n", "\r\n")
    data = ("\ufeff" + body).encode("utf-8") if rel.endswith((".ps1", ".bat")) else body.encode("utf-8")
    path.write_bytes(data)
    return len(ops)


def main(argv: list[str]) -> int:
    repo = pathlib.Path(os.environ.get("RELAY_BRIDGE_REPO", DEFAULT_REPO))
    if not (repo / ".git").exists():
        print(ascii_(f"нет репозитория: {repo}"))
        return 1
    if not MANIFEST.is_file():
        print(ascii_(f"нет манифеста: {MANIFEST}"))
        return 1
    raw_manifest: dict = json.loads(MANIFEST.read_text(encoding="utf-8"))
    markers: dict[str, list[str]] = raw_manifest.pop("_markers", {})
    raw_manifest.pop("_note", None)
    manifest: dict[str, list[dict]] = raw_manifest
    check_only = "--check" in argv

    if "--undo" in argv:
        code, out = run(repo, "git", "checkout", "-B", BRANCH, "origin/main")
        print("== вернул origin/main: " + ("ok" if code == 0 else "ОШИБКА"))
        print(ascii_(out[-300:]))
        return 0 if code == 0 else 1

    code, out = run(repo, "git", "status", "--porcelain")
    if code != 0:
        print(ascii_(out))
        return 1
    if out and not check_only:
        # Грязное дерево — это может быть наш же предыдущий прогон, который
        # остановился на проверках. Если правки уже на месте — продолжаем.
        ours = all(already_applied(repo, rel, markers.get(rel, []))
                   for rel in manifest)
        if not ours:
            print("в рабочей копии посторонние правки — не трогаю, чтобы не смешать:")
            print(ascii_(out[:500]))
            print("разобраться: --undo (вернуть origin/main) или закоммитить вручную")
            return 1
        print("== правки уже применены (прошлый прогон) — продолжаю с проверок")

    for rel, ops in manifest.items():
        target = repo / rel
        if not target.is_file():
            print(ascii_(f"нет файла {rel} в репозитории моста"))
            return 1
        print(ascii_(f"== {rel}: {len(ops)} операций" + (" (проверка)" if check_only else "")))

    if check_only:
        print("манифест на месте, файлы есть")
        return 0

    code, out = run(repo, "git", "fetch", "-q", "origin")
    code, out = run(repo, "git", "checkout", "-B", BRANCH, "origin/main")
    print("== ветка от origin/main: " + ("ok" if code == 0 else "ОШИБКА"))
    if code != 0:
        print(ascii_(out[-400:]))
        return 1

    for rel, ops in manifest.items():
        if already_applied(repo, rel, markers.get(rel, [])):
            print(ascii_(f"== {rel}: уже применено — пропускаю"))
            continue
        count = apply_ops(repo, rel, ops)
        print(ascii_(f"== {rel}: применено {count}"))

    # PowerShell 5.1 читает .ps1 без BOM как ANSI — кириллица ломает парсер.
    raw = (repo / "bridge" / "bridge.ps1").read_bytes()
    bom = raw.startswith(b"\xef\xbb\xbf")
    lf_only = raw.count(b"\n") - raw.count(b"\r\n")
    print(ascii_(f"== кодировка: BOM={bom}, строк без CRLF={lf_only}"))
    if not bom or lf_only:
        print("кодировка не та (.ps1 должен быть BOM + CRLF) — останавливаюсь")
        return 1

    code, out = run(repo, sys.executable, "tools/check.py")
    if code != 0 and "tree_sitter" in out:
        # tree_sitter — необязательный pip-пакет для проверки синтаксиса .ps1.
        # На рабочем ПК его нет, и без него падают все .ps1 скопом: это про
        # окружение, а не про правки. Остальные проверки (BOM, CRLF, бюджет
        # ядра, доменные слова) работают и так.
        print("== tree_sitter не установлен: повторяю check.py --no-syntax")
        print("   (позже можно поставить: pip install tree_sitter tree_sitter_powershell)")
        code, out = run(repo, sys.executable, "tools/check.py", "--no-syntax")
    print("== check.py: " + ("ok" if code == 0 else "ОШИБКА"))
    for line in out.splitlines()[-4:]:
        print("   " + ascii_(line))
    if code != 0:
        print("правки не прошли проверки — ветка осталась локальной, разберись")
        return 1

    code, out = run(repo, "git", "diff", "--stat")
    print("== изменения:\n" + ascii_(out))

    code, out = run(repo, "git", "-c", "user.name=Creative36711",
                    "-c", "user.email=creative36711@users.noreply.github.com",
                    "commit", "-am", COMMIT_MSG)
    print("== коммит: " + ("ok" if code == 0 else "ОШИБКА"))
    if code != 0:
        print(ascii_(out[-400:]))
        return 1

    if "--push" in argv:
        code, out = run(repo, "git", "push", "-u", "origin", BRANCH)
        print("== push: " + ("ok" if code == 0 else "ОШИБКА"))
        print(ascii_(out[-400:]))
        if code == 0:
            print("\nдальше: GitHub -> Pull request, или git checkout main && git pull")
        return 0 if code == 0 else 1

    code, out = run(repo, "git", "log", "--oneline", "-2")
    print("== ветка:\n" + ascii_(out))
    print("\nготово. отправить: py -3 docs/bridge/apply_bridge_fix.py --push")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
