"""Схема работы «разработка на одном ПК, игра на другом».

Задача, с которой это появилось (2026-12-13): разработка идёт на рабочем
ПК, а запускать игру удобнее на личном. Человек хочет «подтянуть актуальные
файлы через GitHub Desktop, запустить `play.bat` и свободно тестировать».
Сам по себе `pull` этого не даёт, и дело не в GitHub Desktop, а в трёх вещах:

1. **Состояние игры живёт вне репозитория.** `Gothic.INI`, `Data/modvdf/*.mod`,
   `_work/` — это гигабайты и личные настройки; в git они не попадают. Две
   машины расходятся именно здесь (2026-12-13: `scaleVideos=-1` на рабочем ПК
   дал «две темы в загрузке», хотя код и данные музыки совпадали до sha256).
2. **Версии сборки движка тоже вне git.** `Gothic2Notr.exe` — MinGW на одном
   ПК и MSVC на другом; одинаковый код играет по-разному.
3. **`pull` может перезаписать чужое.** Скрипт обновления двигает файлы, а не
   коммиты, поэтому перед ним нужен отпечаток установки и предупреждения.

Модуль только читает и печатает. Он не тянет, не коммитит и не правит INI —
это делает человек своей обычной кнопкой в GitHub Desktop.
"""
from __future__ import annotations

import hashlib
import json
import pathlib
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent

# Что в установке игры меняется от машины к машине и на что смотреть при
# сравнении. Список маленький намеренно: полный обход `_work` — это 128 МБ
# музыки и тысячи файлов, а расходится всегда что-то из этого.
GAME_FILES = (
    "System/Port.ini",
    "System/Gothic.INI",
    "Data/modvdf",
)

# Лежит не в папке игры, а рядом с exe сборки: может отсутствовать, и это
# нормально (тогда движок берёт дефолты из `System/Gothic.INI`).
OPTIONAL_FILES = ("Gothic.ini",)

# Ключи, которые «личные» и не должны совпадать на двух ПК.
PERSONAL_INI_KEYS = ("idComputerName", "vidResIndex", "zVidResFullscreenX",
                     "zVidResFullscreenY", "gameStarts")

# Ключи, которые меняют то, что видит и слышит человек. Разошлись — будет
# «на одном ПК работает, на другом нет».
BEHAVIOUR_INI_KEYS = ("scaleVideos", "soundProviderIndex", "musicEnabled",
                      "soundEnabled", "language", "voice", "playLogoVideos")


def _sha256(path: pathlib.Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def fingerprint(game_dir: str | pathlib.Path,
                exe: str | pathlib.Path | None = None) -> dict:
    """Отпечаток установки: что реально запускается на этой машине.

    `mods` — имя и размер каждого мода (хэшировать 700-мегабайтные не нужно:
    имя и размер ловят подмену файла, а полное сравнение делает `diff`).
    """
    root = pathlib.Path(game_dir)
    res: dict = {"game_dir": str(root), "missing": [], "files": {}, "mods": {},
                 "ini": {}, "exe": {}}
    for rel in (*GAME_FILES, *OPTIONAL_FILES):
        p = root / rel
        if p.is_dir():
            for m in sorted(p.iterdir()):
                if m.is_file():
                    res["mods"][m.name] = m.stat().st_size
            continue
        if not p.is_file():
            if rel not in OPTIONAL_FILES:
                res["missing"].append(rel)
            continue
        res["files"][rel] = _sha256(p)
        if p.suffix.lower() == ".ini":
            res["ini"].update(read_ini_keys(p))
    if exe:
        exe_path = pathlib.Path(exe)
        if exe_path.is_file():
            res["exe"] = {"size": exe_path.stat().st_size,
                          "sha256": _sha256(exe_path)}
    return res


def read_ini_keys(path: pathlib.Path) -> dict:
    """Плоский словарь `СЕКЦИЯ/ключ` → значение (INI игры в cp1251)."""
    out: dict[str, str] = {}
    try:
        text = path.read_bytes().decode("cp1251", errors="replace")
    except OSError:
        return out
    sec = ""
    for line in text.replace("\r\n", "\n").splitlines():
        st = line.strip()
        if not st or st.startswith(";"):
            continue
        if st.startswith("[") and st.endswith("]"):
            sec = st[1:-1].strip()
            continue
        if "=" in st:
            k, v = st.split("=", 1)
            out[f"{sec}/{k.strip()}"] = v.strip()
    return out


def compare(a: dict, b: dict, *, name_a: str = "рабочий", name_b: str = "личный") -> dict:
    """Чем две установки отличаются — по группам, как для человека.

    Возвращает `{"personal": [...], "behaviour": [...], "other": [...],
    "mods": [...], "exe": [...]}`. Личные отличия — норма (имя ПК, разрешение);
    `behaviour` — то, что ломает жалобы «тут работает, там нет».
    """
    res: dict = {"personal": [], "behaviour": [], "other": [], "mods": [], "exe": []}
    keys = set(a.get("ini", {})) | set(b.get("ini", {}))
    for key in sorted(keys):
        va = a.get("ini", {}).get(key)
        vb = b.get("ini", {}).get(key)
        if va == vb:
            continue
        item = (f"{key}: {name_a}={va!r}  {name_b}={vb!r}")
        short = key.split("/")[-1]
        if short in PERSONAL_INI_KEYS:
            res["personal"].append(item)
        elif short in BEHAVIOUR_INI_KEYS:
            res["behaviour"].append(item)
        else:
            res["other"].append(item)
    mods = set(a.get("mods", {})) | set(b.get("mods", {}))
    for m in sorted(mods):
        sa = a.get("mods", {}).get(m)
        sb = b.get("mods", {}).get(m)
        if sa != sb:
            res["mods"].append(f"{m}: {name_a}={sa}  {name_b}={sb}")
    ea, eb = a.get("exe", {}), b.get("exe", {})
    if ea.get("sha256") and eb.get("sha256") and ea["sha256"] != eb["sha256"]:
        res["exe"].append(
            f"движок: {name_a}={ea['size']} Б ({ea['sha256'][:12]}), "
            f"{name_b}={eb['size']} Б ({eb['sha256'][:12]})")
    for rel in set(a.get("files", {})) | set(b.get("files", {})):
        if a.get("files", {}).get(rel) != b.get("files", {}).get(rel):
            if rel.lower().endswith(".ini"):
                continue                      # разобрано по ключам выше
            res["other"].append(f"{rel}: файлы различаются")
    return res


def git_state(repo: str | pathlib.Path = ROOT) -> dict:
    """Локальная ветка, её upstream, «на сколько отстали/убежали» и грязь."""
    repo = pathlib.Path(repo)

    def run(*argv: str) -> str:
        # Тесты подменяют `subprocess.run` целиком, поэтому любая неожиданность
        # здесь должна давать «нет git», а не падение всей команды.
        try:
            out = subprocess.run(["git", "-C", str(repo), *argv],
                                 capture_output=True, text=True, check=False)
            return (getattr(out, "stdout", "") or "").strip()
        except Exception:                              # noqa: BLE001
            return ""

    branch = run("rev-parse", "--abbrev-ref", "HEAD")
    res: dict = {"repo": str(repo), "branch": branch, "head": run("rev-parse", "--short", "HEAD"),
                 "dirty": bool(run("status", "--porcelain")), "behind": 0,
                 "ahead": 0, "upstream": "", "error": ""}
    if not branch or branch == "HEAD":
        res["error"] = "нет git-репозитория или отсоединённая HEAD"
        return res
    up = run("rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}")
    res["upstream"] = up
    if not up:
        res["error"] = "у ветки нет upstream — `git push -u origin <ветка>`"
        return res
    counts = run("rev-list", "--left-right", "--count", f"{up}...HEAD").split()
    if len(counts) == 2:
        res["behind"], res["ahead"] = int(counts[0]), int(counts[1])
    return res


def pull_plan(state: dict, install: dict | None = None) -> list[str]:
    """Что случится при `pull` и чего нельзя терять. Возвращает предупреждения.

    Пустой список — можно тянуть спокойно. Каждая строка — причина сначала
    посмотреть, а не жать кнопку.
    """
    warn: list[str] = []
    if state.get("error"):
        warn.append(state["error"])
    if state.get("dirty"):
        warn.append("в рабочей копии есть незакоммиченные правки — pull их "
                    "может перетереть: сначала закоммить или убери (git stash)")
    if state.get("ahead"):
        warn.append(f"локальная ветка ушла вперёд на {state['ahead']} коммит(ов): "
                    "pull сделает merge/rebase, а не просто догонит")
    if install:
        if install.get("missing"):
            warn.append("в установке нет: " + ", ".join(install["missing"]))
        if not install.get("mods"):
            warn.append("в Data/modvdf нет модов: игра запустится ванильной")
    return warn


def print_report(install: dict, state: dict, *, log=print) -> None:
    """Отчёт для человека: что за машина, что в игре, что с git."""
    log(f"ПК: {install.get('game_dir')}")
    if install.get("exe"):
        e = install["exe"]
        log(f"  движок: {e['size'] / (1024 * 1024):.1f} МБ, sha256 {e['sha256'][:12]}")
    log(f"  модов в Data/modvdf: {len(install.get('mods', {}))}")
    for name, size in sorted(install.get("mods", {}).items()):
        log(f"    {name}: {size / (1024 * 1024):.1f} МБ")
    log(f"  git: {state.get('branch') or '?'} @ {state.get('head') or '?'}, "
        f"отстали {state.get('behind', 0)}, убежали {state.get('ahead', 0)}")
    if state.get("dirty"):
        log("  ! в рабочей копии незакоммиченные правки")


def main(argv: list[str]) -> int:
    """CLI: `machine_sync.py state --game <папка> [--exe <файл>]`,
    `machine_sync.py compare <a.json> <b.json>`. Отпечатки — JSON, чтобы
    переносить их между машинами вручную, без общего диска."""
    import argparse
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    st = sub.add_parser("state", help="отпечаток этой машины + состояние ветки")
    st.add_argument("--game", required=True)
    st.add_argument("--exe")
    st.add_argument("--json", help="куда записать отпечаток")
    cmp_ = sub.add_parser("compare", help="сравнить два отпечатка")
    cmp_.add_argument("a")
    cmp_.add_argument("b")
    cmp_.add_argument("--name-a", default="рабочий")
    cmp_.add_argument("--name-b", default="личный")
    args = ap.parse_args(argv)

    if args.cmd == "state":
        inst = fingerprint(args.game, args.exe)
        state = git_state()
        print_report(inst, state)
        for w in pull_plan(state, inst):
            print(f"  ! {w}")
        payload = {"install": inst, "git": state}
        if args.json:
            pathlib.Path(args.json).write_text(
                json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            print(f"отпечаток: {args.json}")
        return 0

    a = json.loads(pathlib.Path(args.a).read_text(encoding="utf-8"))["install"]
    b = json.loads(pathlib.Path(args.b).read_text(encoding="utf-8"))["install"]
    diff = compare(a, b, name_a=args.name_a, name_b=args.name_b)
    titles = {"behaviour": "ВЛИЯЕТ НА ИГРУ", "exe": "СБОРКА ДВИЖКА",
              "mods": "МОДЫ", "other": "ПРОЧЕЕ", "personal": "личное (норма)"}
    for key in ("exe", "behaviour", "mods", "other", "personal"):
        if not diff[key]:
            continue
        print(f"== {titles[key]} ==")
        for line in diff[key]:
            print(f"  {line}")
    if diff["behaviour"] or diff["exe"]:
        print("\nэто и есть причина «на одном ПК работает, на другом нет»")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main(sys.argv[1:]))
