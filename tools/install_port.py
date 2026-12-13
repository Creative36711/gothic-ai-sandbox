"""Поставить порт «Gothic 1 в Gothic 2» в копию игры — без ручных шагов.

Зачем: `play.bat` на чистой установке G2 грузит **ванильный Хоринис**
(`newworld.zen`), потому что порт не подключён: нет `System/Port.ini`, нет
`Data/modvdf/G1_*.MOD`, и в конфиге пусто `game.mod_ini`. Со стороны игрока
это выглядит как «запустилась не та игра» (жалоба 2026-12-13, скриншот).

Инструмент делает ровно то, что описано в `docs/STAGE2_PORT.md`:

  1. берёт архив порта (`G1 in G2.zip` — порт Siemekk v0.8a с `Port.ini`)
     либо уже распакованную папку порта;
  2. раскладывает `Data/modvdf/G1_*.MOD`, `System/Port.ini` и `_work/data/*`
     в **копию** игры (рабочую установку не трогаем);
  3. прописывает в `launcher/config.json` `game.gothic2_path` и
     `game.mod_ini = Port.ini`.

Признак успеха — `ready.json` с `"world": "World.zen"` (колония), а не
`newworld.zen` (Хоринис). Проверка уже есть в лаунчере:

    python launcher/launcher.py install-port --zip "D:/Gothic/G1 in G2.zip"
    python launcher/launcher.py play

Только stdlib: `zipfile` из Python читает эти архивы без 7-Zip.
"""
from __future__ import annotations

import json
import pathlib
import shutil
import sys
import zipfile

# Что из архива обязательно. Порты в сети встречаются двух видов:
# «G1 in G2» (v0.8a: G1_*.mod + _work/data) и старый MEG@VOLT (G1_*.MOD +
# _work/Data). Раскладываем по фактическим записям архива, а не по шаблону.
NEED_INI = "System/Port.ini"        # без него нет `-game:Port.ini`
WORK_DIRS = ("_work/data/", "_work/Data/")


class PortError(RuntimeError):
    pass


def _norm(name: str) -> str:
    return name.replace("\\", "/").lstrip("./")


def inspect_zip(zip_path: pathlib.Path) -> dict:
    """Что внутри архива: считаем моды, ищем Port.ini и _work."""
    if not zip_path.exists():
        raise PortError(f"нет архива: {zip_path}")
    with zipfile.ZipFile(zip_path) as z:
        names = [_norm(n) for n in z.namelist()]
    ini = [n for n in names if n.lower() == NEED_INI.lower()]
    mods = [n for n in names if n.lower().startswith("data/modvdf/")
            and n.lower().endswith((".mod", ".vdf"))]
    work = [n for n in names if any(n.startswith(d) for d in WORK_DIRS)
            and not n.endswith("/")]
    return {"ini": ini, "mods": mods, "work": work, "total": len(names)}


def install(zip_path: pathlib.Path, game_dir: pathlib.Path, *,
            dry_run: bool = False, log=print) -> dict:
    """Разложить порт в `game_dir`. Возвращает отчёт (для тестов и лога)."""
    info = inspect_zip(zip_path)
    if not info["ini"]:
        raise PortError(
            f"{zip_path.name}: нет System/Port.ini — это не порт G1 (нужен "
            "архив с Port.ini, например «G1 in G2.zip»)")
    if not info["mods"]:
        raise PortError(f"{zip_path.name}: нет Data/modvdf/G1_*.MOD — "
                        "подключать нечего")
    game_dir = pathlib.Path(game_dir)
    if not (game_dir / "System").is_dir():
        raise PortError(f"{game_dir}: нет System/ — это не папка игры G2")
    report = {"game": str(game_dir), "ini": info["ini"][0],
              "mods": len(info["mods"]), "work": len(info["work"]),
              "copied": 0, "skipped": 0}
    if dry_run:
        log(f"[dry] разложил бы {report['mods']} модов, "
            f"{report['work']} файлов _work, {report['ini']}")
        return report
    with zipfile.ZipFile(zip_path) as z:
        for name in z.namelist():
            n = _norm(name)
            if not n or n.endswith("/"):
                continue
            keep = (n.lower() == NEED_INI.lower()
                    or (n.lower().startswith("data/modvdf/")
                        and n.lower().endswith((".mod", ".vdf")))
                    or any(n.startswith(d) for d in WORK_DIRS))
            if not keep:
                # GStarter.exe, SystemPack.ini, Union.patch и прочее — от
                # другого лаунчера; наш exe их не использует.
                report["skipped"] += 1
                continue
            dst = game_dir / n
            dst.parent.mkdir(parents=True, exist_ok=True)
            with z.open(name) as src, open(dst, "wb") as out:
                shutil.copyfileobj(src, out, 1024 * 1024)
            report["copied"] += 1
    report["vdf_fixed"] = fix_vdf_names(game_dir / info["ini"][0], game_dir,
                                        dry_run=dry_run, log=log)
    return report



def fix_vdf_names(ini_path: pathlib.Path, game_dir: pathlib.Path,
                 *, dry_run: bool = False, log=print) -> list[str]:
    """`VDF=` в Port.ini — по фактическим именам файлов.

    Движок (`GameModDescriptor::detectVdf`, `modname==file`) сравнивает имена
    **посимвольно**: в `Port.ini` написано `G1_Anims.MOD`, а в архиве лежит
    `G1_Anims.mod` — совпадения нет, мод молча выкидывается, и мир не
    находится: `unable to open Zen-file: "World.zen"` (живой прогон
    2026-12-13). Windows такое имя прощает, движок — нет.

    Возвращает список правок (`было→стало`) для лога и тестов.
    """
    ini_path = pathlib.Path(ini_path)
    if not ini_path.exists():
        raise PortError(f"нет {ini_path} — порт не установлен")
    text = ini_path.read_text(encoding="utf-8", errors="replace")
    mods_dir = pathlib.Path(game_dir) / "Data" / "modvdf"
    on_disk = {p.name.lower(): p.name for p in mods_dir.iterdir()
               if p.suffix.lower() in (".mod", ".vdf")} if mods_dir.is_dir() else {}
    changes: list[str] = []
    out_lines: list[str] = []
    for line in text.splitlines():
        if line.strip().lower().startswith("vdf="):
            names = line.split("=", 1)[1].split()
            fixed = []
            for n in names:
                real = on_disk.get(n.lower())
                if real is None:
                    # файла нет вовсе — оставляем как есть, пусть движок
                    # сам скажет; молча выкинуть имя хуже, чем оставить
                    fixed.append(n)
                else:
                    if real != n:
                        changes.append(f"{n} → {real}")
                    fixed.append(real)
            line = "VDF=" + "  ".join(fixed)
        out_lines.append(line)
    if changes and not dry_run:
        ini_path.write_text("\n".join(out_lines) + "\n", encoding="utf-8")
    for c in changes:
        log(f"Port.ini: VDF {c}")
    return changes


def write_config(config_path: pathlib.Path, game_dir: pathlib.Path,
                 *, dry_run: bool = False, log=print) -> dict:
    """Прописать копию с портом в конфиг лаунчера."""
    cfg = json.loads(pathlib.Path(config_path).read_text(encoding="utf-8"))
    game = cfg.setdefault("game", {})
    game["gothic2_path"] = str(game_dir)
    game["mod_ini"] = "Port.ini"
    if not dry_run:
        pathlib.Path(config_path).write_text(
            json.dumps(cfg, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8")
    log(f"конфиг: gothic2_path={game_dir}, mod_ini=Port.ini")
    return game


def main(argv: list[str] | None = None) -> int:
    import argparse
    p = argparse.ArgumentParser(
        prog="install_port.py",
        description="Поставить порт G1-in-G2 и прописать его в конфиг")
    p.add_argument("--zip", default="", help="архив порта (например "
                   "'D:/Gothic/G1 in G2.zip') или папка с ним")
    p.add_argument("--game", default="", help="папка игры G2 (копия); "
                   "по умолчанию берётся game.gothic2_path из конфига")
    p.add_argument("--config", default="launcher/config.json")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--fix-only", action="store_true",
                   help="не распаковывать, только привести VDF= в Port.ini "
                        "к фактическим именам файлов (лечение «World.zen не "
                        "найден» на уже установленном порте)")
    a = p.parse_args(argv)

    if not a.zip and not a.fix_only:
        print("нужен --zip (или --fix-only)", file=sys.stderr)
        return 2
    cfg_path = pathlib.Path(a.config)
    game = pathlib.Path(a.game)
    if not a.game:
        try:
            game = pathlib.Path(json.loads(
                cfg_path.read_text(encoding="utf-8"))["game"]["gothic2_path"])
        except Exception:
            print("не нашёл game.gothic2_path — укажи --game", file=sys.stderr)
            return 2
    try:
        if a.fix_only:
            ini = game / "System" / "Port.ini"
            changed = fix_vdf_names(ini, game, dry_run=a.dry_run)
            print(f"исправлено имён: {len(changed)}" if changed
                  else "VDF= уже совпадает с файлами")
            return 0
        rep = install(pathlib.Path(a.zip), game, dry_run=a.dry_run)
        print(json.dumps(rep, ensure_ascii=False, indent=2))
        if not a.dry_run:
            write_config(cfg_path, game)
        print("готово. Дальше: python launcher\\launcher.py play")
        print("признак порта: .cache/dev/ready.json → \"world\":\"World.zen\"")
        return 0
    except PortError as e:
        print(f"ошибка: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
