"""Все .ps1 с русским текстом обязаны быть с BOM.

PowerShell 5.1 (а на ПК пользователя именно он) читает файл без BOM как
cp1251. Байты UTF-8 тогда попадают на 0x91–0x94 — в cp1251 это типографские
кавычки, PowerShell принимает их за начало строки и падает с «Missing closing
'}'» на посторонней строке. Так уже случилось с tools/dev/live_check.ps1:
скрипт не запускался вообще, а сообщение указывало на `if (...) {`.
"""
import pathlib
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
BOM = b"\xef\xbb\xbf"


def scripts() -> list[pathlib.Path]:
    return sorted(p for p in ROOT.rglob("*.ps1") if ".git" not in p.parts)


class TestPs1Bom(unittest.TestCase):
    def test_non_ascii_scripts_have_bom(self):
        bad = []
        for path in scripts():
            raw = path.read_bytes()
            if raw.startswith(BOM):
                continue
            if all(b < 0x80 for b in raw):
                continue                       # чистый ASCII читается одинаково
            bad.append(str(path.relative_to(ROOT)))
        self.assertEqual(bad, [], "добавь BOM (UTF-8 with BOM) — иначе PowerShell 5.\
1 не разберёт файл: " + ", ".join(bad))

    def test_scripts_are_valid_utf8(self):
        for path in scripts():
            with self.subTest(path=str(path)):
                path.read_bytes().decode("utf-8")


if __name__ == "__main__":
    unittest.main()
