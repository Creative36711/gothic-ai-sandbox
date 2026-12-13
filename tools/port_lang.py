"""Какой язык у порта «G1 в G2»: польский, русский или что-то ещё — по данным.

Зачем отдельный модуль. На двух ПК стоял «один и тот же» порт, но тексты были
разные: на личном — русские, на рабочем — польские (жалоба 2026-12-13). Гадать
по названию архива нельзя: `G1 in G2.zip` и `G1-G2-rus.zip` раскладываются в
одну и ту же папку `Data/modvdf`, а имя файла `.MOD` на языке не написано.
Язык виден только в содержимом: в скомпилированном `GOTHIC.DAT` лежат строки
диалогов и имена NPC в кодировке cp1251.

Проверено на живой машине 2026-12-13:

* `G1_Scripts.mod` (PL, 9 828 670 Б) — нет ни одного русского маркера,
  есть `Szkodnik`, `Zbieracz`, `Strażnik`;
* `G1_Scripts.MOD` (RU, 11 155 796 Б) — есть `Стражник`, `Падальщик`;
  при этом польские имена тоже остаются (перевод неполный), поэтому решает
  **перевес** маркеров, а не первый найденный.

Модуль только читает файлы. Установка русского порта — `launcher.py lang --ru`.
"""
from __future__ import annotations

import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# Маркеры в cp1251: так они лежат в GOTHIC.DAT (Windows-кодировка времён G1).
# Слова выбраны «сценические»: они есть в любом переводе мира и почти не
# встречаются в именах переменных скрипта.
MARKERS: dict[str, tuple[bytes, ...]] = {
    "pl": (b"Szkodnik", b"Zbieracz", b"Stra\xbfnik", b"Straznik", b"Kopalnia"),
    "ru": ("Стражник".encode("cp1251"), "Падальщик".encode("cp1251"),
           "Копатель".encode("cp1251"), "Рудник".encode("cp1251")),
    "de": (b"Schatten", b"Schwert", b"Schmied"),
}

LANG_NAMES = {"pl": "польский", "ru": "русский", "de": "немецкий",
              "?": "неизвестен"}

# Где может лежать GOTHIC.DAT, который читает движок. Порядок = порядок, в
# котором это стоит проверять: сначала мод (он монтируется поверх _work).
DAT_IN_MODS = ("gothic.dat",)
DAT_ON_DISK = ("_work/Data/Scripts/_compiled/GOTHIC.DAT",
               "_WORK/DATA/Scripts/_compiled/GOTHIC.DAT")

# Больше этого файла в память не читаем: `tools/vdf.py` держит содержимое
# целиком, а `G1_Sounds.mod` — 700 МБ. Скрипты порта — 10–12 МБ.
MAX_MOD_BYTES = 64 * 1024 * 1024


def dat_lang(data: bytes | str) -> str:
    """Язык скомпилированного GOTHIC.DAT по перевесу маркеров."""
    # Модуль читают и тестом, и лаунчером: пусть принимает и путь — тогда
    # `dat_lang("GOTHIC.DAT")` не падает с AttributeError на `count`.
    if not isinstance(data, (bytes, bytearray)):
        data = pathlib.Path(data).read_bytes()
    score = {lang: sum(data.count(m) for m in marks) for lang, marks in MARKERS.items()}
    best = max(score, key=lambda k: score[k])
    # Ноль везде — это не «немецкий», а «не нашли»: пусть вызывающий скажет
    # «неизвестен», а не придумает язык.
    if score[best] == 0:
        return "?"
    return best


def dat_lang_of(path: str | pathlib.Path) -> str:
    """Язык по файлу на диске (маленькие .DAT читаем целиком)."""
    try:
        return dat_lang(pathlib.Path(path).read_bytes())
    except OSError:
        return "?"


def mod_dat_langs(path: str | pathlib.Path) -> list[tuple[str, str]]:
    """[(имя внутри .mod, язык)] для всех GOTHIC.DAT внутри VDF-мода.

    Ошибку чтения не пробрасываем: битый или огромный мод — это не повод
    падать проверке языка, он просто не даст ответа.
    """
    out: list[tuple[str, str]] = []
    path = pathlib.Path(path)
    try:
        # Большие моды (G1_Sounds — 700 МБ) не читаем: в них нет GOTHIC.DAT,
        # а цена ошибки — секунды ожидания при каждом `play`.
        if path.stat().st_size > MAX_MOD_BYTES:
            return out
        from tools.vdf import Vdf, VdfError
    except Exception:                                   # pragma: no cover
        return out
    try:
        v = Vdf(path)
    except (OSError, VdfError, Exception):
        return out
    for name in v.list(""):
        base = name.rsplit("/", 1)[-1].lower()
        if base in DAT_IN_MODS:
            try:
                out.append((name, dat_lang(v.read(name))))
            except Exception:
                out.append((name, "?"))
    return out


def report(game_dir: str | pathlib.Path) -> dict:
    """Что за язык в этой копии игры и откуда он берётся.

    Возвращает словарь: `lang` (итог), `sources` (список «где что»),
    `port` (найден ли порт), `game_dir`. Итог — по мод-скриптам, потому что
    именно они дают диалоги Колонии; если мода нет, по `_work`.
    """
    root = pathlib.Path(game_dir)
    res: dict = {"game_dir": str(root), "lang": "?", "port": False,
                 "sources": []}
    if not root.is_dir():
        res["error"] = "нет такой папки"
        return res

    mods = root / "Data" / "modvdf"
    port_langs: list[str] = []
    if mods.is_dir():
        for path in sorted(mods.iterdir()):
            if path.suffix.lower() not in (".mod", ".vdf"):
                continue
            if not path.name.upper().startswith("G1_"):
                # нас интересуют скрипты порта: в G1_Scripts лежит GOTHIC.DAT,
                # в G1_Worlds — миры (там языка нет, только геометрия)
                continue
            res["port"] = True
            for inner, lang in mod_dat_langs(path):
                res["sources"].append({"where": f"modvdf/{path.name} :: {inner}",
                                       "lang": lang})
                port_langs.append(lang)

    for rel in DAT_ON_DISK:
        p = root / rel
        if p.is_file():
            res["sources"].append({"where": rel, "lang": dat_lang_of(p)})

    known = [x for x in port_langs if x != "?"]
    if known:
        # Перевес голосов, а не первый попавшийся: в RU-порте остаются
        # польские строки, но русских больше.
        res["lang"] = max(set(known), key=known.count)
    else:
        disk = [s["lang"] for s in res["sources"] if "modvdf" not in s["where"]]
        known = [x for x in disk if x != "?"]
        if known:
            res["lang"] = known[0]
    return res


def ru_archives(dirs: list[pathlib.Path] | None = None) -> list[pathlib.Path]:
    """Архивы русского порта рядом с игрой и на съёмных дисках.

    Ищем по маске, а не по одному имени: люди качают `G1-G2-rus.zip`,
    `G1_in_G2_RU.zip`, `Port_rus.zip` — важно, что это архив порта.
    """
    roots = dirs or [pathlib.Path(p) for p in ("D:/Gothic", "C:/Games", "C:/Temp")]
    out: list[pathlib.Path] = []
    for root in roots:
        try:
            if not root.is_dir():
                continue
            for p in sorted(root.iterdir()):
                if p.suffix.lower() != ".zip":
                    continue
                name = p.name.lower()
                if "rus" in name or "ru" in name.split("-")[-1] or "\u0440\u0443\u0441" in name:
                    out.append(p)
        except OSError:
            continue
    return out


def human(res: dict) -> str:
    """Строка для человека: что нашли и что с этим делать."""
    lang = LANG_NAMES.get(res.get("lang", "?"), res.get("lang", "?"))
    if not res.get("port"):
        return ("порт G1 не установлен (нет G1_*.mod в Data/modvdf) — "
                "сначала `install-port`")
    if res.get("lang") == "ru":
        return "порт русский — так и должно быть"
    return (f"порт {lang}. Поставить русский: взять архив RU-порта "
            "(например `D:/Gothic/G1-G2-rus.zip`) и выполнить "
            "`launcher.py lang --ru <архив>`")


# ---------------------------------------------------------------------------
# Отпечаток того, что на самом деле запускается
# ---------------------------------------------------------------------------
def engine_fingerprint(exe_path: str | pathlib.Path) -> dict:
    """Сборка движка по exe: размер, sha256 и компилятор из `CMakeCache.txt`.

    Зачем. Две машины могут иметь побайтово одинаковые данные игры и всё равно
    звучать по-разному: 2026-12-13 на рабочем ПК `Gothic2Notr.exe` весил
    25 186 253 Б (MinGW, `-O3`), на личном — 19 978 752 Б (MSVC). Остальные
    файлы установки совпали до sha256, так что «разная музыка» — это разный
    **исполняемый файл**, и без этой строки в отчёте разницу не видно.

    `CMakeCache.txt` ищем рядом с exe и на два уровня выше (`build/opengothic/
    Gothic2Notr.exe` при сборке в подкаталоге).
    """
    exe = pathlib.Path(exe_path)
    res: dict = {"exe": str(exe), "size": 0, "sha256": "", "compiler": "",
                 "build_type": "", "flags": ""}
    if not exe.is_file():
        res["error"] = "нет файла"
        return res
    res["size"] = exe.stat().st_size
    import hashlib
    h = hashlib.sha256()
    with open(exe, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    res["sha256"] = h.hexdigest()
    for up in (".", "..", "../.."):
        cache = (exe.parent / up / "CMakeCache.txt").resolve()
        if not cache.is_file():
            continue
        text = cache.read_text(encoding="utf-8", errors="replace")
        for line in text.splitlines():
            if ":" not in line:
                continue
            key, val = line.split("=", 1) if "=" in line else (line, "")
            key = key.split(":", 1)[0]
            if key == "CMAKE_CXX_COMPILER":
                res["compiler"] = pathlib.PurePath(val.replace("\\", "/")).name
            elif key == "CMAKE_BUILD_TYPE":
                res["build_type"] = val
            elif key in ("CMAKE_CXX_FLAGS_RELEASE",):
                res["flags"] = val.strip()
        break
    return res


def fingerprint_diff(a: dict, b: dict) -> list[str]:
    """Чем отличаются две установки — по строкам, для человека."""
    out: list[str] = []
    if not a or not b:
        return out
    if a.get("sha256") and b.get("sha256") and a["sha256"] != b["sha256"]:
        out.append(f"движок: {a.get('compiler') or '?'} {a.get('size')} Б ≠ "
                   f"{b.get('compiler') or '?'} {b.get('size')} Б")
    return out
