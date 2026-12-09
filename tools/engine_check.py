#!/usr/bin/env python3
"""Проверка совместимости с upstream OpenGothic — без форка.

Зачем: мы не форкаем движок, а клонируем нужные каталоги и держим свои
изменения отдельным слоем. Значит нужен способ узнать, что upstream не уехал
из-под нас: не переименовали заголовок, не сменили стандарт C++, не сломали
цели сборки.

Команды:
    python tools/engine_check.py check            # локально/CI: версия, цели, тулчейн
    python tools/engine_check.py check --upstream  # + сравнение с пиннутым коммитом
    python tools/engine_check.py compile           # собрать нашу точку интеграции
    python tools/engine_check.py pin               # обновить engine/upstream_pin.json

Пин хранит commit SHA, на котором мы проверялись. Если upstream ушёл вперёд —
это не ошибка, это сигнал: прогнать `compile` и обновить пин.
"""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys

# Печать не-ASCII в консоль Windows (cp1252/cp437) роняет скрипт
# UnicodeEncodeError. Тот же приём, что в ai_director.console, но без импорта
# пакета: tools/ должен работать и без него.
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(errors="replace")  # type: ignore[union-attr]
    except (AttributeError, ValueError):
        pass

ROOT = pathlib.Path(__file__).resolve().parent.parent
INTEGRATION = ROOT / "engine" / "integration"
# Два файла — две разные проверки (docs/BUILD.md):
#   engine_probe.cpp — строгий -Werror, только заголовки движка, без внешних lib;
#   engine_json.cpp  — протокол на rapidjson, компилируется без -Werror
#                      (rapidjson в дереве движка старый и ругается на себя).
STRICT_ANCHOR = INTEGRATION / "engine_probe.cpp"   # строгий: только заголовки движка
JSON_ANCHOR = INTEGRATION / "engine_json.cpp"      # мягкий: рядом vendored rapidjson
# Собственно мост: эти файлы копируются в common/ai/ и собираются в игру.
BRIDGE_ANCHORS = (
    INTEGRATION / "bridge_game.cpp",
    INTEGRATION / "bridge_net.cpp",
    INTEGRATION / "gothic_ai_dev.cpp",
    )
PIN = ROOT / "engine" / "upstream_pin.json"
UPSTREAM_DIR = ROOT / "engine" / "upstream"

# Файлы, на которые опирается наш слой. Если хоть один исчез — интеграция сломана.
REQUIRED_HEADERS = [
    "common/world/objects/npc.h",
    "common/world/world.h",
    "common/gothic.h",
    "common/game/gamescript.h",
    "common/game/gamesession.h",
]
# Каталоги/файлы, которые мы клонируем (sparse checkout).
SPARSE = ["common", "game", "lib", "CMakeLists.txt", ".github"]
# Цели сборки, которыми пользуется официальный CI.
TARGETS = ["Gothic2Notr", "Spacer"]


def gh_annotation(level: str, message: str, title: str = "") -> None:
    """Печатает аннотацию GitHub Actions.

    Логи job-ов GitHub иногда недоступны (сеть, EOF, приватные артефакты), а
    аннотации check-run живут отдельно и всегда отдаются через API:
        gh api repos/<owner>/<repo>/check-runs/<id>/annotations --jq '.[] | .message'
    Так что диагностику дублируем сюда — это то же решение, что в
    supabase-local-bridge.
    """
    if os.environ.get("GITHUB_ACTIONS") != "true":
        return
    text = " ".join(message.split())[:900]
    msg = text.replace("%", "%25")
    # синтаксис: ::error <пробел> или ::error title=X::
    head = f" title={title}::" if title else "::"
    print(f"::{level}{head}{msg}", flush=True)


def run(cmd: list[str], cwd: pathlib.Path | None = None, check: bool = False) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, cwd=str(cwd) if cwd else None, capture_output=True,
                          text=True, check=check, shell=False)


def git(args: list[str], cwd: pathlib.Path) -> str:
    p = run(["git", *args], cwd=cwd)
    return p.stdout.strip() if p.returncode == 0 else ""


def clone_sparse(dest: pathlib.Path, upstream: str = "https://github.com/Try/OpenGothic.git") -> None:
    """Клон без форка: только нужные каталоги, без истории."""
    if dest.exists() and (dest / ".git").exists():
        print(f"  уже есть: {dest}")
        return
    dest.parent.mkdir(parents=True, exist_ok=True)
    print(f"  clone --depth 1 --filter=blob:none -> {dest}")
    run(["git", "clone", "--depth", "1", "--filter=blob:none", "--no-checkout",
         "--branch", "master", upstream, str(dest)], check=True)
    run(["git", "sparse-checkout", "init", "--cone"], cwd=dest, check=True)
    run(["git", "sparse-checkout", "set", *SPARSE], cwd=dest, check=True)
    run(["git", "checkout"], cwd=dest, check=True)
    # сабмодули движка нужны для сборки, но не для проверки заголовков
    if shutil.which("git"):
        # без этих субмодулей не находятся Tempest/*, zenkit/*, rapidjson/*
        run(["git", "submodule", "update", "--init", "--depth", "1",
             "lib/Tempest", "lib/ZenKit", "lib/rapidjson", "lib/TinySoundFont"], cwd=dest)


def cmd_check(args: argparse.Namespace) -> int:
    ok = True
    if args.upstream:
        clone_sparse(UPSTREAM_DIR)

    print("== upstream ==")
    if not (UPSTREAM_DIR / ".git").exists():
        print("  нет локальной копии (запустите с --upstream)")
    else:
        sha = git(["rev-parse", "HEAD"], UPSTREAM_DIR)
        info = git(["log", "-1", "--format=%ci %s"], UPSTREAM_DIR)
        print(f"  {sha[:12]} {info}")
        if PIN.exists():
            pinned = json.loads(PIN.read_text(encoding="utf-8"))
            same = pinned.get("commit", "").startswith(sha[:12]) or sha.startswith(pinned.get("commit", "")[:12])
            print(f"  пин: {pinned.get('commit', '?')[:12]} — "
                  f"{'совпадает' if same else 'upstream ушёл вперёд!'}")
            ok &= True   # расхождение — сигнал, не ошибка
        for h in REQUIRED_HEADERS:
            exists = (UPSTREAM_DIR / h).exists()
            ok &= exists
            print(f"  {'ok  ' if exists else 'НЕТ '}{h}")

        cmake_txt = UPSTREAM_DIR / "CMakeLists.txt"
        if cmake_txt.exists():
            text = cmake_txt.read_text(encoding="utf-8", errors="replace")
            std = re.search(r"CMAKE_CXX_STANDARD\s+(\d+)", text)
            print(f"  C++ стандарт: {std.group(1) if std else '?'}")
            if std and std.group(1) != "20":
                print("  ! стандарт изменился — наш слой писался под C++20")
                ok = False
            for t in TARGETS:
                has = bool(re.search(rf"add_executable\({t}\)|add_library\({t}", text))
                ok &= has
                print(f"  {'ok  ' if has else 'НЕТ '}цель {t}")
            print(f"  rapidjson в дереве: {'да' if (UPSTREAM_DIR / 'lib' / 'rapidjson').exists() else 'нет'}")

    gh_annotation("notice", f"python {sys.version.split()[0]} @ {sys.executable} "
                            f"platform={sys.platform}", title="engine env")
    print("== окружение ==")
    print(f"  shell: {os.environ.get('SHELL', '-')}  MSYSTEM: {os.environ.get('MSYSTEM', '-')}")
    print(f"  python: {sys.version.split()[0]}  платформа: {sys.platform}")
    print("== тулчейн ==")
    for exe, args in (("cmake", ["--version"]), ("g++", ["--version"]),
                      ("clang++", ["--version"]), ("ninja", ["--version"])):
        path = shutil.which(exe)
        if not path:
            print(f"  {exe}: нет")
            continue
        out = run([exe, *args]).stdout.splitlines()
        print(f"  {exe}: {out[0].strip() if out else path}")
    if os.environ.get("VULKAN_SDK"):
        print(f"  VULKAN_SDK: {os.environ['VULKAN_SDK']}")
    else:
        print("  VULKAN_SDK: не задан")

    print("== наш слой ==")
    for anchor in (STRICT_ANCHOR, JSON_ANCHOR):
        exists = anchor.exists()
        ok &= exists
        print(f"  {'ok  ' if exists else 'НЕТ '}{anchor.relative_to(ROOT)}")
    return 0 if ok else 1


def _find_compiler(preferred: str | None = None) -> tuple[list[str], str] | None:
    """Возвращает (argv, семейство). Проверяем не «есть в PATH», а что запускается.

    В MSYS2 `shutil.which("clang++")` может найти файл, который не компилятор
    (шим, битый симлинк). Лечится пробным `--version`: ошибка видна сразу, а не
    как «process exited with code 1» без вывода.
    """
    candidates = [preferred] if preferred else ["g++", "clang++", "c++"]
    for name in candidates:
        if not name:
            continue
        path = shutil.which(name)
        if not path:
            continue
        probe = run([path, "--version"])
        if probe.returncode != 0:
            print(f"  {name}: найден в {path}, но не запускается — пропускаю")
            continue
        # Семейство определяем по выводу, а не по имени: в MSYS2 `g++.EXE`
        # может быть драйвером clang, и тогда gcc-флаги молча игнорируются.
        out = (probe.stdout + probe.stderr).lower()
        if "clang version" in out or "clang++" in out:
            family = "clang"
        elif "free software foundation" in out or "gcc" in out or "g++" in out:
            family = "gcc"
        else:
            family = "unknown"
        print(f"  {name}: {path} (семейство: {family})")
        return [path], family
    return None


def _flags_for(family: str, strict: bool = True) -> list[str]:
    """Флаги под семейство и режим.

    strict=True  — наш код без внешних библиотек: -Werror обязателен.
    strict=False — рядом идут vendored rapidjson/Tempest: -Werror снят,
                   иначе «чужие» предупреждения маскируют наши ошибки.
    """
    common = ["-std=c++20", "-fsyntax-only", "-Wall", "-Wconversion",
              "-Wno-unused-parameter"]
    if strict:
        common.append("-Werror")
    # -isystem не всегда спасает: предупреждения из ШАБЛОНОВ vendored-библиотек
    # приписываются включающему файлу и валят наш -Werror. Проверено: MinGW
    # внутри MSYS2 — это на самом деле clang, и он ругался на rapidjson
    # (-Wtemplate-body) в bridge_game.cpp. Поэтому набор глушителей ставим
    # всегда, независимо от строгости: наш код ловят ошибки, а не чужой шум.
    vendored = ["-Wno-unknown-warning-option", "-Wno-deprecated-declarations",
                "-Wno-template-body", "-Wno-c++11-extensions", "-Wno-class-memaccess"]
    if family == "clang":
        return [*common, *vendored]
    if family == "gcc":
        return [*common, *vendored]
    # неизвестный компилятор: не тащим ничьи специфичные флаги
    return [*common, "-Wno-unknown-warning-option"]


def _vendored_flags(family: str) -> list[str]:
    """Глушим предупреждения vendored-библиотек в мягком режиме.

    rapidjson в дереве движка — C++11-эпохи: clang ругается на него
    (-Wtemplate-body), gcc — на memcpy (-Wclass-memaccess). Это не наш код
    и не наша ошибка, но при сборке в один файл оно ломает job.
    """
    # Набор «на всякий случай»: ставим флаги для ОБОИХ семейств. Компилятор
    # молча игнорирует неизвестные -Wno-* (и MSYS2 g++ может оказаться clang-ом),
    # поэтому угадывать семейство тут бессмысленно.
    return ["-Wno-unknown-warning-option", "-Wno-deprecated-declarations",
            "-Wno-template-body", "-Wno-c++11-extensions", "-Wno-class-memaccess"]


def cmd_compile(args: argparse.Namespace) -> int:
    """Компилируем наш слой рядом с upstream. Без --file — оба файла, по очереди."""
    if not (UPSTREAM_DIR / "common").exists():
        print("нет исходников upstream — сначала `check --upstream`")
        gh_annotation("error", "нет engine/upstream: сначала check --upstream", title="engine compile")
        return 2
    if args.file:
        anchors: list = [pathlib.Path(args.file)]
    else:
        # Мостовые файлы тоже строго: это наш код целиком, и до появления их
        # в этом списке `bridge_game.cpp` не собирался нигде — CI был зелёным,
        # а живая игра падала на компиляции.
        anchors = [(STRICT_ANCHOR, True), (JSON_ANCHOR, False),
                   *((f, True) for f in BRIDGE_ANCHORS)]
    gh_annotation("notice", "файлы: " + ", ".join(
        f"{a.name if isinstance(a, pathlib.Path) else a[0].name}"
        f"{'' if isinstance(a, pathlib.Path) else ('[strict]' if a[1] else '[soft]')}"
        for a in anchors), title="engine compile")
    rc = 0
    for anchor in anchors:
        strict = True
        if isinstance(anchor, tuple):
            anchor, strict = anchor
        rc |= _compile_one(args, anchor, strict=strict, werror=(not args.no_werror and strict))
    return rc


def _compile_one(args: argparse.Namespace, anchor: pathlib.Path, *, strict: bool, werror: bool) -> int:
    if not anchor.exists():
        gh_annotation("error", f"нет файла {anchor}", title="engine compile")
        return 2
    found = _find_compiler(preferred=args.cc)
    if found is None:
        msg = "нет рабочего компилятора C++ (g++/clang++); в MSYS2: pacman -S mingw-w64-x86_64-gcc"
        print(msg)
        gh_annotation("error", msg, title="engine compile")
        return 2
    cc, family = found
    print(f"компилятор: {' '.join(cc)} (семейство: {family})")

    includes = [
        "-I", str(UPSTREAM_DIR / "common"),
        "-I", str(UPSTREAM_DIR / "game"),
        "-I", str(UPSTREAM_DIR / "lib" / "edd-dbg" / "include"),
    ]
    # Флаги как в CMakeLists upstream: ошибки обязаны быть ошибками.
    print(f"\n=== {anchor.name} (strict={strict}, werror={werror}) ===")
    extra = [] if werror else _vendored_flags(family)
    cmd = [*cc, *_flags_for(family, strict=werror), *extra,
           # библиотеки внутри дерева движка (rapidjson, Tempest) — не наш код;
           # их предупреждения не должны маскировать наши ошибки
           "-isystem", str(UPSTREAM_DIR / "lib" / "rapidjson" / "include"),
           "-isystem", str(UPSTREAM_DIR / "lib" / "Tempest" / "Engine" / "include"),
           "-isystem", str(UPSTREAM_DIR / "lib" / "ZenKit" / "include"),
           *includes, str(anchor)]
    print(" ".join(cmd))
    p = run(cmd)
    if p.stdout:
        print(p.stdout)
    if p.stderr:
        print(p.stderr)
    if p.returncode != 0:
        print("СБОРКА НЕ ПРОШЛА")
        # самые информативные строки: ошибки и первые подсказки
        out = ((p.stderr or "") + "\n" + (p.stdout or "")).strip()
        lines = [ln for ln in out.splitlines() if ln.strip()]
        errs = [ln for ln in lines if "error" in ln.lower()] or lines[-15:]
        gh_annotation("error", f"exit={p.returncode} stderr={len(p.stderr or '')}b "
                               f"stdout={len(p.stdout or '')}b", title="engine compile")
        for ln in errs[:10]:
            gh_annotation("error", ln.strip()[:800], title="engine compile")
        if not lines:
            gh_annotation("error", "компилятор завершился молча (типично: не хватает DLL "
                                   "или неверный путь к exe)", title="engine compile")
        gh_annotation("notice", f"команда: {' '.join(cmd)}"[:800])
        return p.returncode
    print("ok: наша точка интеграции компилируется под заголовками upstream")
    return 0


def cmd_introspect(args: argparse.Namespace) -> int:
    """Показывает, что реально есть в типах движка, которые нам нужны.

    Гадать по чужому коду бессмысленно: компилятор отвечает точнее. Берём
    интересующие методы из SPARQL-подобного списка и ищем их в заголовках, а
    затем подтверждаем пробной компиляцией (--verify).
    """
    targets = {
        "common/world/objects/npc.h": ["hp", "position", "isDead", "guild", "changeRoutine",
                                       "setPosition", "interactObject", "currentWaypoint",
                                       "takeDamage", "weapon", "isInFight"],
        "common/world/world.h": ["npc", "vob", "wayPoint", "npcs"],
        "common/game/gamesession.h": ["world", "player", "dialogue"],
    }
    rc = 0
    for rel, names in targets.items():
        path = UPSTREAM_DIR / rel
        if not path.exists():
            print(f"нет {rel} — сначала check --upstream")
            rc = 1
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        print(f"\n== {rel}")
        for name in names:
            hits = [ln.strip() for ln in text.splitlines()
                    if name in ln and ("(" in ln or "auto" in ln or "bool" in ln)]
            mark = "ok   " if hits else "НЕТ  "
            sample = hits[0][:110] if hits else ""
            print(f"  {mark}{name:<18} {sample}")
            if not hits:
                rc = 0   # отсутствие — не ошибка: это информация для нашего слоя
    return rc


def cmd_pin(args: argparse.Namespace) -> int:
    if not (UPSTREAM_DIR / ".git").exists():
        print("нет локальной копии upstream")
        return 2
    payload = {
        "repo": "https://github.com/Try/OpenGothic",
        "branch": "master",
        "commit": git(["rev-parse", "HEAD"], UPSTREAM_DIR),
        "commit_date": git(["log", "-1", "--format=%cI"], UPSTREAM_DIR),
        "commit_subject": git(["log", "-1", "--format=%s"], UPSTREAM_DIR),
        "sparse": SPARSE,
        "targets": TARGETS,
        "checked_at": __import__("datetime").datetime.now(
            __import__("datetime").timezone.utc).isoformat(timespec="seconds"),
    }
    PIN.parent.mkdir(parents=True, exist_ok=True)
    PIN.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"пин обновлён: {PIN.relative_to(ROOT)} -> {payload['commit'][:12]}")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Совместимость с upstream OpenGothic")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check")
    c.add_argument("--upstream", action="store_true", help="клонировать/обновить upstream")
    c.set_defaults(func=cmd_check)
    cc = sub.add_parser("compile")
    cc.add_argument("--cc", default=None, help="конкретный компилятор (g++, clang++)")
    cc.add_argument("--file", default=None, help="только один файл")
    cc.add_argument("--no-werror", action="store_true", help="не считать предупреждения ошибками")
    cc.set_defaults(func=cmd_compile)
    i = sub.add_parser("introspect", help="что реально есть в типах движка")
    i.set_defaults(func=cmd_introspect)
    p = sub.add_parser("pin")
    p.set_defaults(func=cmd_pin)
    args = ap.parse_args(argv)
    try:
        return int(args.func(args))
    except SystemExit:
        raise
    except Exception as exc:  # noqa: BLE001 — диагностика важнее формы
        import traceback
        traceback.print_exc()
        gh_annotation("error", f"{type(exc).__name__}: {exc}", title=f"engine {args.cmd}")
        for ln in traceback.format_exc().splitlines()[-6:]:
            gh_annotation("error", ln, title=f"engine {args.cmd} trace")
        return 3


if __name__ == "__main__":
    raise SystemExit(main())
