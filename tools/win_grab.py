#!/usr/bin/env python3
"""Кадр окна игры и запуск exe — только стандартная библиотека (Windows).

Зачем не `tools/dev/snap.ps1` и не `tools/live_set_attitude.py`:

* `snap.ps1` снимает `PrintWindow`, а на Vulkan-окне OpenGothic он отдаёт
  белый прямоугольник (проверено раньше, см. `docs/ENVIRONMENT.md`);
* `CopyFromScreen` работает, но если снимать в отдельном процессе, нужны
  DPI-awareness и физические координаты клиентской области — иначе на
  масштабе 150 % кадр уезжает. Здесь это делается в одном месте;
* PowerShell с кириллицей в `.ps1` требует BOM, а этот скрипт ещё и
  запускается из моста, где важно не зависеть от кодировки консоли.

Модуль намеренно без зависимостей: на ПК нет Pillow, а ставить его ради
одного снимка — лишний шаг в среде, которую мы потом восстанавливаем.

Два способа получить кадр:

    python tools/win_grab.py --out before.png            # текущее окно
    python tools/win_grab.py --out after.png --pid 1234  # конкретный процесс

PNG кодируется вручную (zlib + struct): 24-битный цвет без фильтров — этого
достаточно для диагностики, и не тянет за собой ни одной библиотеки.
"""
from __future__ import annotations

import argparse
import ctypes
import struct
import sys
import time
import zlib
from ctypes import wintypes

# На не-Windows модуль должен импортироваться (его грузят тесты), поэтому
# библиотеки поднимаем только на месте и только на win32.
if sys.platform == "win32":
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
    shcore = ctypes.WinDLL("shcore", use_last_error=True)
else:                                        # pragma: no cover - не наш случай
    user32 = gdi32 = shcore = None

SRCCOPY = 0x00CC0020
VK_MENU = 0x12                     # Alt
KEYEVENTF_KEYUP = 0x0002
DIB_RGB_COLORS = 0
BI_RGB = 0
PROCESS_PER_MONITOR_DPI_AWARE = 2


class RECT(ctypes.Structure):
    _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long),
                ("right", ctypes.c_long), ("bottom", ctypes.c_long)]


class POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [("biSize", wintypes.DWORD), ("biWidth", ctypes.c_long),
                ("biHeight", ctypes.c_long), ("biPlanes", wintypes.WORD),
                ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
                ("biSizeImage", wintypes.DWORD),
                ("biXPelsPerMeter", ctypes.c_long), ("biYPelsPerMeter", ctypes.c_long),
                ("biClrUsed", wintypes.DWORD), ("biClrImportant", wintypes.DWORD)]


class BITMAPINFO(ctypes.Structure):
    _fields_ = [("bmiHeader", BITMAPINFOHEADER), ("bmiColors", wintypes.DWORD * 3)]


def dpi_aware() -> str:
    """Физические пиксели вместо «логических»: иначе кадр обрезан на 150 %."""
    try:
        if user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):
            return "per-monitor-v2"
    except (AttributeError, OSError):
        pass
    try:
        if shcore.SetProcessDpiAwareness(PROCESS_PER_MONITOR_DPI_AWARE) == 0:
            return "per-monitor"
    except (AttributeError, OSError):
        pass
    return "unchanged"


def focus_window(hwnd: int) -> bool:
    """Поднять окно игры наверх.

    `BitBlt` с экранного DC копирует то, что реально видно: если игру
    перекрыла консоль или другое окно, кадр будет из чужого окна. Windows не
    даёт фоновому процессу менять активное окно, поэтому сначала «нажимаем»
    Alt — это снимает запрет (приём из docs/ENVIRONMENT.md).
    """
    user32.keybd_event(VK_MENU, 0, 0, None)
    user32.BringWindowToTop(hwnd)
    ok = user32.SetForegroundWindow(hwnd)
    return bool(ok)


def find_window(pid: int | None, title_part: str) -> tuple[int, int]:
    """(hwnd, pid) главного окна игры. 0 — не нашли."""
    found: list[tuple[int, int]] = []
    proto = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def cb(hwnd, _):
        if not user32.IsWindowVisible(hwnd):
            return True
        owner = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        if pid is not None and owner.value != pid:
            return True
        r = RECT()
        user32.GetClientRect(hwnd, ctypes.byref(r))
        if r.right - r.left < 200 or r.bottom - r.top < 150:
            return True
        if title_part:
            buf = ctypes.create_unicode_buffer(256)
            user32.GetWindowTextW(hwnd, buf, 256)
            if title_part.lower() not in buf.value.lower():
                return True
        found.append((int(hwnd), int(owner.value)))
        return False

    user32.EnumWindows(proto(cb), 0)
    return found[0] if found else (0, 0)


def grab(hwnd: int) -> tuple[int, int, bytes]:
    """Пиксели клиентской области: (ширина, высота, RGB-строки сверху вниз)."""
    r = RECT()
    if not user32.GetClientRect(hwnd, ctypes.byref(r)):
        raise OSError(ctypes.get_last_error(), "GetClientRect")
    w, h = r.right - r.left, r.bottom - r.top
    if w <= 0 or h <= 0:
        raise OSError("пустая клиентская область")
    origin = POINT(0, 0)
    if not user32.ClientToScreen(hwnd, ctypes.byref(origin)):
        raise OSError(ctypes.get_last_error(), "ClientToScreen")

    src = user32.GetDC(0)
    mem = gdi32.CreateCompatibleDC(src)
    bmp = gdi32.CreateCompatibleBitmap(src, w, h)
    old = gdi32.SelectObject(mem, bmp)
    try:
        ok = gdi32.BitBlt(mem, 0, 0, w, h, src, origin.x, origin.y, SRCCOPY)
        if not ok:
            raise OSError(ctypes.get_last_error(), "BitBlt")
        bi = BITMAPINFO()
        bi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        bi.bmiHeader.biWidth = w
        bi.bmiHeader.biHeight = -h          # минус — строки сверху вниз
        bi.bmiHeader.biPlanes = 1
        bi.bmiHeader.biBitCount = 24
        bi.bmiHeader.biCompression = BI_RGB
        stride = ((w * 3 + 3) // 4) * 4
        buf = ctypes.create_string_buffer(stride * h)
        lines = gdi32.GetDIBits(mem, bmp, 0, h, buf, ctypes.byref(bi), DIB_RGB_COLORS)
        if lines != h:
            raise OSError(ctypes.get_last_error(), "GetDIBits")
        # DIB отдаёт BGR — переводим в RGB, заодно срезаем выравнивание строк.
        raw = buf.raw
        out = bytearray(w * h * 3)
        for y in range(h):
            row = raw[y * stride:y * stride + w * 3]
            out[y * w * 3:(y + 1) * w * 3] = bytes(
                b for x in range(0, len(row), 3) for b in (row[x + 2], row[x + 1], row[x]))
        return w, h, bytes(out)
    finally:
        gdi32.SelectObject(mem, old)
        gdi32.DeleteObject(bmp)
        gdi32.DeleteDC(mem)
        user32.ReleaseDC(0, src)


def write_png(path: str, w: int, h: int, rgb: bytes) -> int:
    """PNG вручную: без фильтров, zlib. Возвращает размер файла."""
    raw = bytearray()
    for y in range(h):
        raw.append(0)                       # фильтр «нет»
        raw += rgb[y * w * 3:(y + 1) * w * 3]

    def chunk(tag: bytes, data: bytes) -> bytes:
        return (struct.pack(">I", len(data)) + tag + data
                + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF))

    png = (b"\x89PNG\r\n\x1a\n"
           + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
           + chunk(b"IDAT", zlib.compress(bytes(raw), 6))
           + chunk(b"IEND", b""))
    with open(path, "wb") as f:
        f.write(png)
    return len(png)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="кадр окна игры (Windows, без зависимостей)")
    ap.add_argument("--out", required=True)
    ap.add_argument("--pid", type=int, default=None, help="процесс игры; по умолчанию ищем по имени")
    ap.add_argument("--title", default="", help="подстрока заголовка окна")
    ap.add_argument("--process", default="Gothic2Notr", help="имя процесса для поиска pid")
    ap.add_argument("--wait", type=int, default=800,
                    help="пауза после подъёма окна, мс")
    ap.add_argument("--no-focus", action="store_true",
                    help="не поднимать окно (тогда кадр может поймать чужое окно)")
    args = ap.parse_args(argv)

    if sys.platform != "win32":
        print("только Windows", file=sys.stderr)
        return 2
    print("dpi:", dpi_aware())
    pid = args.pid
    if pid is None:
        # Ищем pid по имени процесса: без psutil — через tasklist.
        import subprocess
        out = subprocess.run(["tasklist", "/FI", f"IMAGENAME eq {args.process}.exe", "/FO", "CSV"],
                             capture_output=True, text=True).stdout
        for line in out.splitlines():
            parts = [p.strip('"') for p in line.split('","')]
            if len(parts) > 1 and parts[0].lower() == f"{args.process}.exe".lower():
                pid = int(parts[1])
                break
    hwnd, owner = find_window(pid, args.title)
    if not hwnd:
        print("окно игры не найдено", file=sys.stderr)
        return 1
    if not args.no_focus:
        print("фокус:", "ок" if focus_window(hwnd) else "не дали (кадр может быть чужим)")
        time.sleep(args.wait / 1000.0)
    w, h, rgb = grab(hwnd)
    size = write_png(args.out, w, h, rgb)
    # Доля «живых» пикселей: если кадр почти чёрный, окно перекрыто или игра
    # ещё не отрисовала мир. Такой кадр нельзя предъявлять как доказательство.
    step = 3 * 7                      # смотрим каждый седьмой пиксель
    total = alive = 0
    for i in range(0, len(rgb) - 2, step):
        total += 1
        if rgb[i] + rgb[i + 1] + rgb[i + 2] > 72:
            alive += 1
    live_pct = 100.0 * alive / max(1, total)
    print(f"кадр={args.out} hwnd={hwnd} pid={owner} {w}x{h} байт={size} "
          f"живых={live_pct:.0f}%")
    if live_pct < 5:
        print("! кадр почти чёрный: окно перекрыто или мир не отрисован", file=sys.stderr)
        return 3
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
