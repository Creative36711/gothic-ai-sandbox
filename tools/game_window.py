"""Окно игры, INI-настройки и языки порта — то, что «на личном ПК работало».

Этот модуль появился из трёх жалоб на рабочем ПК (2026-12-13), у которых одна
природа: **на личном ПК это «просто работало», а на рабочем — нет**, потому что
состояние жило в файлах вне репозитория (`Gothic.INI`, `Data/modvdf`), а не в
коде.

1. `play.bat` не переключал на игру — консоль оставалась сверху. Окно в полном
   экране само наверх не выходит, если процесс запущен из `cmd` не в
   фокусе; Windows не даёт фоновому процессу сменить активное окно
   (`SetForegroundWindow` → `False`). Лечится «Alt-хаком» + перебором окон
   процесса: `activate_game_window`.
2. Звук «как будто Г1 и Г2 смешались». `Gothic2Notr.exe` в этой сборке
   собирается **без изменений**, значит уровень громкости и выбор
   синтезатора музыки задаёт `Gothic.INI`. Проверено в логе игры (живой прогон
   2026-12-13): провайдер один (`Switching music provider to 'GothicKit'`
   встречается ровно один раз), но `menu.sgt` у порта свой — если настройки
   меню/громкости остались от G2, игрок слышит две темы. Лечится
   `repair_music` — привести звук к «одной музыке» и предупредить, если два
   разных `G1_Scripts` лежат в `modvdf`.
3. Польский язык вместо русского — это `G1_Scripts`/`G1_Textures` другого
   перевода в `Data/modvdf`, а не настройка. Ставится `launcher.py lang --ru`.
   Решение — по содержимому `GOTHIC.DAT` (`tools/port_lang.py`), потому что в
   `Gothic.INI` ключа языка нет: `[GAME] language` движок читает как флаг
   доп. каталога `Scripts_<LANG>`, которого у порта нет, и по умолчанию там
   `-1`.

Модуль импортируется на любой платформе: `ctypes.windll` здесь только внутри
функций, поэтому тесты гоняются и на Linux.
"""
from __future__ import annotations

import pathlib
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

VK_MENU = 0x12                 # Alt
VK_F4 = 0x73
SW_RESTORE = 9
SW_SHOW = 5
SW_MINIMIZE = 6                # свернуть, не трогая фокус
KEYEVENTF_KEYUP = 0x0002

# Значения «одной музыки»: провайдер GothicKit (индекс 1 — так ставит сам
# движок, когда ключа нет), включённые звук и музыка, нормальная громкость.
# Ключ лежит в том `Gothic.INI`, который читает движок: `<gpath>/System/`
# (baseIniFile в `common/gothic.cpp`). Файл рядом с exe — вторая копия, её
# движок правит сам; её тоже синхронизируем, иначе значения «прыгают».
MUSIC_FIXES = {
    "SOUND": {"musicEnabled": "1", "soundEnabled": "1",
              "musicVolume": "0.5", "soundVolume": "0.8"},
    "INTERNAL": {"soundProviderIndex": "1"},
}


# ---------------------------------------------------------------- окно игры

def _user32():
    """`user32` или None (не Windows). Отдельная функция — её подменяют тесты."""
    if sys.platform != "win32":                 # pragma: no cover - не наш случай
        return None
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    # HWND — pointer-sized. Без argtypes ctypes может передать handle как
    # 32-битный int и обрезать его на 64-битной Windows, из-за чего
    # SetForegroundWindow/ShowWindow возвращают False или адресуют не то окно.
    user32.GetForegroundWindow.argtypes = []
    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.IsWindowVisible.restype = wintypes.BOOL
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    user32.GetWindowRect.restype = wintypes.BOOL
    user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.ShowWindow.restype = wintypes.BOOL
    user32.BringWindowToTop.argtypes = [wintypes.HWND]
    user32.BringWindowToTop.restype = wintypes.BOOL
    user32.SetForegroundWindow.argtypes = [wintypes.HWND]
    user32.SetForegroundWindow.restype = wintypes.BOOL
    user32.keybd_event.argtypes = [wintypes.BYTE, wintypes.BYTE,
                                   wintypes.DWORD, ctypes.c_size_t]
    user32.keybd_event.restype = None
    return user32


def _window_candidates(pid: int, user32) -> list[int]:
    """Видимые окна процесса — сверху вниз по Z-порядку (как их видит человек).

    Перебирать надо именно список: у OpenGothic есть окно-заглушка и настоящее
    окно Vulkan, и `MainWindowHandle` у процесса может указывать не на то, что
    видит игрок.
    """
    hwnds: list[int] = []
    import ctypes
    from ctypes import wintypes

    def cb(hwnd, _lparam):
        owner = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        if owner.value != pid or not user32.IsWindowVisible(hwnd):
            return True
        # Пустые по размеру окна (0x0) — служебные, фокус им не нужен.
        rect = wintypes.RECT()
        user32.GetWindowRect(hwnd, ctypes.byref(rect))
        if rect.right - rect.left <= 0 or rect.bottom - rect.top <= 0:
            return True
        hwnds.append(int(hwnd))
        return True

    # `WINFUNCTYPE` есть только на Windows; в тестах с подменой `user32`
    # обходимся обычной функцией — так поведение проверяется и на Linux.
    enum_proc = getattr(ctypes, "WINFUNCTYPE", None)
    user32.EnumWindows(enum_proc(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)(cb)
                       if enum_proc is not None else cb, 0)
    return hwnds


def foreground_hwnd(user32=None) -> int:
    u = user32 or _user32()
    if u is None:                               # pragma: no cover
        return 0
    return int(u.GetForegroundWindow())


def _alt_tap(user32) -> None:
    """Нажать и отпустить Alt.

    Windows не разрешает фоновому процессу менять активное окно, но после
    «свежего» нажатия клавиши в текущей сессии `SetForegroundWindow` проходит.
    Это тот самый обход, который уже используется в `tools/game_shot.ps1`;
    здесь он нужен не для снимка, а для игрока.
    """
    user32.keybd_event(VK_MENU, 0, 0, 0)
    time.sleep(0.04)
    user32.keybd_event(VK_MENU, 0, KEYEVENTF_KEYUP, 0)


def activate_game_window(pid: int, *, timeout: float = 12.0,
                         user32=None, sleep=time.sleep) -> bool:
    """Вывести окно игры наверх и на полный экран. True — получилось.

    Порядок важен: `ShowWindow(SW_RESTORE)` (иначе окно, свёрнутое в trey,
    «активируется» невидимым), затем `BringWindowToTop`, затем Alt и
    `SetForegroundWindow`. Возвращаем именно факт фокуса: `True` без проверки
    — это ложная надежда, а игрок видит консоль поверх игры.
    """
    u = user32 or _user32()
    if u is None:                               # pragma: no cover
        return False
    deadline = time.time() + timeout
    while time.time() < deadline:
        for hwnd in _window_candidates(pid, u):
            u.ShowWindow(hwnd, SW_RESTORE)
            u.BringWindowToTop(hwnd)
            _alt_tap(u)
            u.SetForegroundWindow(hwnd)
            sleep(0.15)
            if foreground_hwnd(u) == hwnd:
                return True
        sleep(0.5)
    return False


def game_pid_by_exe(exe_name: str = "Gothic2Notr.exe") -> int:
    """pid процесса игры по имени exe (0 — не нашли). Windows: через tasklist.

    Не `psutil`: на ПК его нет, а тянуть зависимость ради двух чисел — лишний
    шаг в среде, которую потом восстанавливают.
    """
    if sys.platform != "win32":
        return 0
    import subprocess
    try:
        out = subprocess.run(["tasklist", "/FI", f"IMAGENAME eq {exe_name}", "/FO", "CSV", "/NH"],
                             capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return 0
    for line in out.splitlines():
        parts = [p.strip('"') for p in line.split('","')]
        if len(parts) >= 2 and parts[0].lower().endswith(exe_name.lower()):
            try:
                return int(parts[1])
            except ValueError:
                continue
    return 0


# ------------------------------------------------------------- Gothic.INI

def ini_paths(game_dir: str | pathlib.Path,
              exe: str | pathlib.Path | None = None) -> list[pathlib.Path]:
    """Все `Gothic.INI`, которые стоит держать согласованными.

    Движок читает два: `<gpath>/System/Gothic.INI` (настройки игры, база) и
    `Gothic.INI` рядом с exe (туда пишутся изменения из меню). Если у них
    разные значения, «настройка не применяется» — это не баг движка, а два
    файла.
    """
    out: list[pathlib.Path] = []
    if game_dir:
        out.append(pathlib.Path(game_dir) / "System" / "Gothic.INI")
    if exe:
        cand = pathlib.Path(exe).with_name("Gothic.INI")
        if cand not in out:
            out.append(cand)
    return out


def _read_ini(path: pathlib.Path) -> tuple[str, str]:
    """Текст и кодировка файла. `Gothic.INI` бывает в cp1251 и в utf-8.

    Кодировку не угадываем: пробуем utf-8, при ошибке берём cp1251 — так файл
    читается и после правки блокнотом, и после правки PowerShell 5.1.
    """
    raw = path.read_bytes()
    for enc in ("utf-8-sig", "cp1251"):
        try:
            return raw.decode(enc), enc
        except UnicodeDecodeError:
            continue
    return raw.decode("latin-1"), "latin-1"


def set_ini_values(path: pathlib.Path, values: dict[str, dict[str, str]],
                   *, dry_run: bool = False) -> list[str]:
    """Проставить ключи по секциям, не ломая остальной файл.

    Свой крошечный парсер, а не `configparser`: в `Gothic.INI` сотни строк
    комментариев `;`, повторяющиеся секции `[KEYS]`/`[KEYS_DEFAULT1]` и
    значения с пробелами — `configparser` на этом либо падает, либо
    переформатирует файл целиком, и диффом становится невозможно
    пользоваться.
    """
    if not path.is_file():
        return []
    text, enc = _read_ini(path)
    lines = text.splitlines()
    changed: list[str] = []
    current = ""
    pending = {sec: dict(kv) for sec, kv in values.items()}
    seen: set[tuple[str, str]] = set()
    out: list[str] = []
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            current = stripped[1:-1].strip().upper()
            out.append(line)
            continue
        if current in pending:
            key = stripped.split("=", 1)[0].strip().lower() if "=" in stripped else ""
            for want, val in pending[current].items():
                if key == want.lower():
                    seen.add((current, want))
                    new = f"{want}={val}"
                    if stripped.lower() != new.lower():
                        changed.append(f"[{current}] {stripped} → {new}")
                        out.append(new)
                    else:
                        out.append(line)
                    break
            else:
                out.append(line)
            continue
        out.append(line)
    # Чего в файле не было — дописываем в конец нужной секции; если и секции
    # нет, создаём её. Иначе «настройка применена» останется только на словах.
    for sec, kv in pending.items():
        missing = {k: v for k, v in kv.items() if (sec, k) not in seen}
        if not missing:
            continue
        idx = None
        for i, line in enumerate(out):
            s = line.strip()
            if s.startswith("[") and s.endswith("]") and s[1:-1].strip().upper() == sec:
                idx = i
        if idx is None:
            out.append("")
            out.append(f"[{sec}]")
            idx = len(out) - 1
        # конец секции: следующая секция или конец файла
        end = len(out)
        for j in range(idx + 1, len(out)):
            s = out[j].strip()
            if s.startswith("[") and s.endswith("]"):
                end = j
                break
        # перед концом секции может быть пустая строка-разделитель
        while end > idx + 1 and not out[end - 1].strip():
            end -= 1
        for k, v in missing.items():
            out.insert(end, f"{k}={v}")
            changed.append(f"[{sec}] +{k}={v}")
            end += 1
    if changed and not dry_run:
        path.write_bytes(("\n".join(out)).encode(enc))
    return changed


def hide_own_console(*, user32=None) -> bool:
    """Свернуть консоль этого процесса. True — свернулось.

    Зачем в лаунчере, если `play.bat` уже сворачивает своё окно: `play.bat`
    делает это перед стартом, но `python launcher.py play` запускают и руками,
    и тогда окно остаётся перед игрой. Сворачивание до старта игры — не
    косметика: окно OpenGothic появляется через несколько секунд, и всё это
    время человек смотрит на чёрный `cmd`.

    `user32` подменяется в тестах; на не-Windows возвращает False, не падая.
    """
    u = user32
    if u is None:
        if sys.platform != "win32":                # pragma: no cover
            return False
        try:
            u = ctypes.windll.user32
        except Exception:                          # pragma: no cover
            return False
    try:
        hwnd = u.GetConsoleWindow()
        if not hwnd:
            return False
        u.ShowWindow(hwnd, SW_MINIMIZE)
        return True
    except Exception:
        return False


def read_ini_value(path: str | pathlib.Path, section: str, key: str) -> str | None:
    """Значение ключа из INI или None. Нужен для проверок, которые не чинят."""
    path = pathlib.Path(path)
    try:
        text = path.read_bytes().decode("cp1251", errors="replace")
    except OSError:
        return None
    cur = ""
    for line in text.replace("\r\n", "\n").splitlines():
        st = line.strip()
        if st.startswith("[") and st.endswith("]"):
            cur = st[1:-1].strip().lower()
            continue
        if cur != section.lower() or "=" not in st or st.startswith(";"):
            continue
        k, v = st.split("=", 1)
        if k.strip().lower() == key.lower():
            return v.strip()
    return None


def repair_music(game_dir: str | pathlib.Path, exe: str | pathlib.Path | None = None,
                 *, dry_run: bool = False, log=print) -> dict:
    """Звук «как в одной игре»: один провайдер музыки и нормальная громкость.

    Возвращает `{"changed": [...], "warnings": [...]}`. Предупреждения — про
    то, что настройкой не лечится: два разных `G1_Scripts` в `modvdf` (это
    «смесь Г1 и Г2» в чистом виде) и отсутствие мода.
    """
    res: dict = {"changed": [], "warnings": []}
    for path in ini_paths(game_dir, exe):
        if not path.is_file():
            continue
        # `scaleVideos=-1` — наш же отладочный рецепт (docs/DEV_MODE.md).
        # С ним катсцены пропускаются, но тема загрузки уже играет, а следом
        # стартует тема мира: на слух это «Г1 и Г2 одновременно». Дефолт игры
        # 1, поэтому отрицательное значение — всегда чья-то правка, и её надо
        # увидеть, а не гадать про музыку.
        bad = read_ini_value(path, "GAME", "scaleVideos")
        if bad is not None and bad.strip().lstrip("+-").isdigit() and int(bad) < 0:
            res["warnings"].append(
                f"{path.name}: scaleVideos={bad} — катсцены выключены отладкой, "
                "из-за этого в загрузке слышны две темы; верни 1")
        for line in set_ini_values(path, MUSIC_FIXES, dry_run=dry_run):
            res["changed"].append(f"{path.name}: {line}")
            if not dry_run:
                log(f"  {path.name}: {line}")
    mods = pathlib.Path(game_dir) / "Data" / "modvdf" if game_dir else None
    if mods is not None and mods.is_dir():
        scripts = [p for p in mods.iterdir()
                   if p.suffix.lower() in (".mod", ".vdf")
                   and p.name.lower().startswith("g1_scripts")]
        if len(scripts) > 1:
            res["warnings"].append(
                "в Data/modvdf несколько G1_Scripts — движок смонтирует их все, "
                "и строки/музыка возьмутся вперемешку: "
                + ", ".join(p.name for p in scripts)
                + ". Оставить один (лишний перенести в modvdf/_old).")
    return res
