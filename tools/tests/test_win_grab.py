"""Кадр окна без зависимостей: PNG-кодировщик и защита от чужих окон.

Модуль `tools/win_grab.py` работает только на Windows, но собирать PNG и
разбирать аргументы он умеет в любом окружении — это и проверяем. Захват
экрана здесь не тестируется: без живого окна проверять нечего.
"""
from __future__ import annotations

import struct
import sys
import tempfile
import unittest
import zlib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))
import tools.win_grab as grab  # noqa: E402


class PngEncoderTest(unittest.TestCase):
    def test_png_has_signature_chunks_and_pixels(self):
        """PNG валиден по структуре и содержит именно те пиксели, что дали."""
        w, h = 3, 2
        rgb = bytes([10, 20, 30] * (w * h))
        with tempfile.TemporaryDirectory() as tmp:
            self._check_png(Path(tmp) / "shot.png", w, h, rgb)

    def _check_png(self, path: Path, w: int, h: int, rgb: bytes) -> None:
        size = grab.write_png(str(path), w, h, rgb)

        data = path.read_bytes()
        self.assertEqual(size, len(data))
        self.assertTrue(data.startswith(b"\x89PNG\r\n\x1a\n"))
        self.assertEqual(data[-8:-4], b"IEND")

        width, height = struct.unpack(">II", data[16:24])
        self.assertEqual((width, height), (w, h))
        # Глубина 8, тип цвета 2 (RGB) — иначе кадр не прочитает просмотрщик.
        self.assertEqual(data[24:26], bytes([8, 2]))

        start = data.index(b"IDAT") - 4
        length = struct.unpack(">I", data[start:start + 4])[0]
        raw = zlib.decompress(data[start + 8:start + 8 + length])
        self.assertEqual(len(raw), h * (1 + w * 3))
        for y in range(h):
            row = raw[y * (1 + w * 3):(y + 1) * (1 + w * 3)]
            self.assertEqual(row[0], 0, "фильтр строки должен быть «нет»")
            self.assertEqual(row[1:], rgb[y * w * 3:(y + 1) * w * 3])

    def test_crc_of_each_chunk_is_valid(self):
        """Битый CRC — и файл не откроет ни один просмотрщик; пишем свой."""
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "shot.png"
            grab.write_png(str(path), 1, 1, b"\x01\x02\x03")
            self._check_crc(path)

    def _check_crc(self, path: Path) -> None:
        data = path.read_bytes()
        pos = 8
        seen = []
        while pos < len(data):
            length = struct.unpack(">I", data[pos:pos + 4])[0]
            tag = data[pos + 4:pos + 8]
            body = data[pos + 8:pos + 8 + length]
            crc = struct.unpack(">I", data[pos + 8 + length:pos + 12 + length])[0]
            self.assertEqual(crc, zlib.crc32(tag + body) & 0xFFFFFFFF, tag)
            seen.append(tag)
            pos += 12 + length
        self.assertEqual(seen, [b"IHDR", b"IDAT", b"IEND"])


class CommandLineTest(unittest.TestCase):
    def test_out_is_required(self):
        """Без --out скрипт не гадает, куда писать кадр."""
        with self.assertRaises(SystemExit):
            grab.main([])

    def test_foreign_platform_is_refused_not_crash(self):
        """На не-Windows — понятный код 2, а не трейсбек про user32."""
        if sys.platform == "win32":
            self.skipTest("на Windows проверяем реальное поведение")
        rc = grab.main(["--out", "/tmp/never.png"])
        self.assertEqual(rc, 2)


if __name__ == "__main__":
    unittest.main()


class EngineLogEvidenceTest(unittest.TestCase):
    """Подтверждение из лога движка: ищем последний переход нужного NPC."""

    def test_finds_last_transition_line(self):
        from tools.live_set_attitude import engine_log_evidence
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "log.txt"
            log.write_text(
                "[bridge] set_attitude NPC:13 (Торус): NEUTRAL -> HOSTILE\n"
                "[bridge] snapshot #41, npcs=1\n"
                "[bridge] set_attitude NPC:13 (Торус): HOSTILE -> FRIEND\n",
                encoding="utf-8")
            self.assertIn("HOSTILE -> FRIEND", engine_log_evidence(str(log), "NPC:13", "FRIEND"))
            # Ищем значение после стрелки: строка «HOSTILE -> FRIEND» не
            # должна подтверждать запрос на HOSTILE (его уже отменили).
            self.assertEqual(engine_log_evidence(str(log), "NPC:13", "NEUTRAL"), "")

    def test_unreadable_log_reports_reason(self):
        """Если лог не читается, отчёт говорит почему, а не молчит."""
        from tools.live_set_attitude import read_log
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "log.txt"
            log.write_text("x", encoding="utf-8")
            log.chmod(0o000)
            try:
                text, why = read_log(log)
            finally:
                log.chmod(0o644)
            self.assertEqual(text, "")
            self.assertIn("Permission", why)

    def test_readable_log_is_read_whole(self):
        from tools.live_set_attitude import read_log
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "log.txt"
            log.write_text("a\nb\n", encoding="utf-8")
            text, why = read_log(log)
            self.assertEqual((text, why), ("a\nb\n", ""))

    def test_missing_file_is_empty_not_exception(self):
        from tools.live_set_attitude import engine_log_evidence
        self.assertEqual(engine_log_evidence("/nonexistent/log.txt", "NPC:13", "HOSTILE"), "")
