"""Консольный вывод на Windows: без UnicodeEncodeError.

Классическая ловушка: `print("Долина")` падает с `UnicodeEncodeError`, если
поток перенаправлен в файл или в чужой пайп (GitHub Actions, CI-логгер,
`start.bat` с `> log.txt`). На Linux/macOS почти всегда UTF-8, поэтому баг
виден только на Windows — ровно там, где играют.

Лечим в одном месте: при импорте модуля пакета подменяем ошибки кодирования
на замену символов, чтобы диагностика печаталась всегда.
"""
from __future__ import annotations

import os
import sys


def make_output_safe() -> None:
    """Идемпотентно разрешает печать не-ASCII в любой консоли."""
    for stream in (sys.stdout, sys.stderr):
        if stream is None:
            continue
        try:
            stream.reconfigure(errors="replace")  # type: ignore[attr-defined]
        except (AttributeError, ValueError):
            continue
    if os.name == "nt":
        # 65001 — UTF-8 в консоли; не критично, но улучшает читаемость
        try:
            import ctypes
            ctypes.windll.kernel32.SetConsoleOutputCP(65001)
        except Exception:
            pass
