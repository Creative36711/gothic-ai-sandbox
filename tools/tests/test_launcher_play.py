"""Лаунчер: команда `play` — единственная кнопка для человека.

Тест держит главное свойство, которое легко потерять: мост, поднятый
лаунчером, лаунчер же и гасит. Иначе после «нет игры» в порту остаётся
висеть сирота, и следующий `play` молча подключится к нему вместо того,
чтобы сказать правду.
"""
from __future__ import annotations

import importlib.util
import pathlib
import socket
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

_spec = importlib.util.spec_from_file_location("launcher_mod", ROOT / "launcher" / "launcher.py")
launcher = importlib.util.module_from_spec(_spec)
assert _spec.loader
_spec.loader.exec_module(launcher)


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class TestPlay(unittest.TestCase):
    def test_bridge_alive_is_false_on_free_port(self):
        self.assertFalse(launcher.bridge_alive(free_port()))

    def test_play_stops_its_own_bridge_when_game_is_missing(self):
        port = free_port()
        rc = launcher.main(["play", "--port", str(port), "--fake",
                            "--exe", str(ROOT / "no-such-game.exe")])
        self.assertEqual(rc, 1)
        self.assertFalse(launcher.bridge_alive(port), "мост остался висеть сиротой")

    def test_play_returns_error_when_exe_is_not_configured(self):
        rc = launcher.main(["play", "--port", str(free_port()), "--exe", str(ROOT / "nope.exe")])
        self.assertEqual(rc, 1)


class TestKeyFile(unittest.TestCase):
    """Ключ из файла: пользователь кладёт его как удобно, читаем однозначно."""

    def test_key_file_with_note_line(self):
        with tempfile.TemporaryDirectory() as d:
            f = pathlib.Path(d) / "OpenRouter.txt"
            f.write_text("ключ для OpenRouter\n\nsk-or-v1-abcdef123456\n", encoding="utf-8")
            self.assertEqual(launcher._read_key_file(f), "sk-or-v1-abcdef123456")

    def test_key_file_without_prefix(self):
        with tempfile.TemporaryDirectory() as d:
            f = pathlib.Path(d) / "k.txt"
            f.write_text("\n\nAQVN-secret\n", encoding="utf-8")
            self.assertEqual(launcher._read_key_file(f), "AQVN-secret")

    def test_empty_file_is_reported_not_saved(self):
        with tempfile.TemporaryDirectory() as d:
            f = pathlib.Path(d) / "empty.txt"
            f.write_text("   \n\n", encoding="utf-8")
            self.assertEqual(launcher._read_key_file(f), "")
            rc = launcher.main(["key", "set", "--provider", "openrouter", "--from-file", str(f)])
            self.assertEqual(rc, 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
