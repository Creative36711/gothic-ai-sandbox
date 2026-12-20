"""Окно игры наверх, звук «одной игры» и язык порта — по данным, а не по вере.

Три жалобы с рабочего ПК 2026-12-13, у которых общая причина: состояние жило в
файлах вне репозитория (`Gothic.INI`, `Data/modvdf`), поэтому «на личном ПК
работало» ничего не доказывало. Тесты держат ровно то, что проверялось живьём:

* окно выводится наверх и фокус **проверяется** (иначе `True` без проверки —
  ложная надежда, а игрок видит консоль поверх игры);
* `Gothic.INI` правится по секциям, не переформатируется, кодировка (cp1251 и
  utf-8 с BOM) сохраняется — иначе PowerShell 5.1 читает файл как мусор;
* язык порта определяется по содержимому `GOTHIC.DAT`, а не по имени архива:
  RU-порт содержит и польские строки, решает перевес;
* русский архив — **дополнение** к установке, а не замена: в `G1-G2-rus.zip`
  нет `Port.ini` и миров, и `replace` стёр бы Колонию;
* лишние моды уходят **из `Data`**, а не в `Data/modvdf/_old`: движок обходит
  `Data` рекурсивно и нашёл бы их там.
"""
from __future__ import annotations

import pathlib
import struct
import sys
import tempfile
import unittest
import zipfile

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from tools import game_window, install_port, port_lang  # noqa: E402


class FakeUser32:
    """Подмена user32: запоминает вызовы, «фокус» отдаёт по команде."""

    def __init__(self, hwnds: list[int] | None = None):
        self.hwnds = hwnds if hwnds is not None else [111, 222]
        self.foreground = 999
        self.calls: list[str] = []

    # --- окна -------------------------------------------------------
    def EnumWindows(self, proc, _lparam):
        for h in self.hwnds:
            proc(h, 0)

    def GetWindowThreadProcessId(self, hwnd, ref):
        ref._obj.value = 4242                      # тот же pid
        return 1

    def IsWindowVisible(self, hwnd):
        return 1

    def GetWindowRect(self, hwnd, ref):
        ref._obj.left, ref._obj.top = 0, 0
        ref._obj.right, ref._obj.bottom = 1920, 1080
        return 1

    def GetForegroundWindow(self):
        return self.foreground

    # --- действия ---------------------------------------------------
    def ShowWindow(self, hwnd, cmd):
        self.calls.append(f"show:{hwnd}:{cmd}")
        return 1

    def BringWindowToTop(self, hwnd):
        self.calls.append(f"top:{hwnd}")
        return 1

    def SetForegroundWindow(self, hwnd):
        self.calls.append(f"fg:{hwnd}")
        self.foreground = hwnd                     # «получилось»
        return 1

    def keybd_event(self, vk, scan, flags, extra):
        self.calls.append(f"key:{vk}:{flags}")


class ActivateWindowTest(unittest.TestCase):
    def test_returns_true_only_when_focus_really_moved(self):
        u = FakeUser32()
        ok = game_window.activate_game_window(4242, user32=u, timeout=1,
                                             sleep=lambda s: None)
        self.assertTrue(ok)
        self.assertIn("fg:111", u.calls)
        # без Alt Windows не отдаёт фокус фоновому процессу — проверяем, что жали
        self.assertTrue(any(c.startswith("key:18:") for c in u.calls))
        # окно разворачивают до вывода наверх, иначе свёрнутое «активируется» молча
        self.assertLess(u.calls.index("show:111:9"), u.calls.index("top:111"))

    def test_returns_false_when_focus_stays_elsewhere(self):
        class Stubborn(FakeUser32):
            def SetForegroundWindow(self, hwnd):
                self.calls.append(f"fg:{hwnd}")
                return 0                            # Windows отказала

        ok = game_window.activate_game_window(4242, user32=Stubborn(), timeout=0.01,
                                             sleep=lambda s: None)
        self.assertFalse(ok, "без фокуса нельзя отвечать «готово»")

    def test_ignores_foreign_and_empty_windows(self):
        class Foreign(FakeUser32):
            def GetWindowThreadProcessId(self, hwnd, ref):
                ref._obj.value = 1                      # чужой процесс
                return 1

        u = Foreign()
        ok = game_window.activate_game_window(4242, user32=u, timeout=0.01,
                                             sleep=lambda s: None)
        self.assertFalse(ok)
        self.assertEqual([c for c in u.calls if c.startswith("fg:")], [])


INI_SAMPLE = """; Gothic INI
[GAME]
subTitles=1

[SOUND]
musicVolume=0.800000012
; ... volume
musicEnabled=1
soundEnabled=1

[INTERNAL]
idComputerName=DESKTOP-TEST
soundProviderIndex=0
"""


class IniTest(unittest.TestCase):
    def _write(self, tmp: pathlib.Path, text: str, enc: str) -> pathlib.Path:
        p = tmp / "Gothic.INI"
        p.write_bytes(text.encode(enc))
        return p

    def test_changes_only_target_keys_and_keeps_comments(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._write(pathlib.Path(d), INI_SAMPLE, "utf-8")
            changed = game_window.set_ini_values(p, game_window.MUSIC_FIXES)
            text = p.read_text(encoding="utf-8")
            self.assertIn("soundProviderIndex=1", text)
            self.assertIn("musicVolume=0.5", text)
            self.assertIn("; ... volume", text, "комментарии не должны исчезать")
            self.assertIn("subTitles=1", text, "чужие секции не трогаем")
            self.assertTrue(any("soundProviderIndex" in c for c in changed))

    def test_second_run_is_idempotent(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._write(pathlib.Path(d), INI_SAMPLE, "utf-8")
            game_window.set_ini_values(p, game_window.MUSIC_FIXES)
            again = game_window.set_ini_values(p, game_window.MUSIC_FIXES)
            self.assertEqual(again, [], "повторная правка не должна ничего менять")

    def test_cp1251_ini_stays_cp1251(self):
        # PowerShell 5.1 и сам Gothic пишут cp1251; перевести файл в utf-8 —
        # значит получить «мусор» на следующем открытии.
        with tempfile.TemporaryDirectory() as d:
            p = self._write(pathlib.Path(d), INI_SAMPLE.replace("; Gothic INI", "; Готика"),
                            "cp1251")
            game_window.set_ini_values(p, game_window.MUSIC_FIXES)
            self.assertIn("Готика", p.read_bytes().decode("cp1251"))

    def test_utf8_bom_is_preserved(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._write(pathlib.Path(d), INI_SAMPLE, "utf-8-sig")
            game_window.set_ini_values(p, game_window.MUSIC_FIXES)
            self.assertTrue(p.read_bytes().startswith(b"\xef\xbb\xbf"))

    def test_missing_key_is_added_to_its_section(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._write(pathlib.Path(d), "[INTERNAL]\nidComputerName=X\n", "utf-8")
            game_window.set_ini_values(p, game_window.MUSIC_FIXES)
            text = p.read_text(encoding="utf-8")
            self.assertIn("[SOUND]", text, "секции не было — её надо создать")
            self.assertIn("soundProviderIndex=1", text)
            # ключ попал именно в свою секцию, а не в конец файла
            sound = text.split("[SOUND]", 1)[1].split("[", 1)[0]
            self.assertIn("musicEnabled=1", sound)

    def test_repair_music_warns_about_two_scripts(self):
        with tempfile.TemporaryDirectory() as d:
            game = pathlib.Path(d)
            (game / "System").mkdir()
            self._write(game / "System", INI_SAMPLE, "utf-8")
            mods = game / "Data" / "modvdf"
            mods.mkdir(parents=True)
            (mods / "G1_Scripts.mod").write_bytes(b"x")
            (mods / "G1_Scripts.MOD").write_bytes(b"y")
            rep = game_window.repair_music(game, log=lambda *_: None)
            self.assertTrue(any("G1_Scripts" in w for w in rep["warnings"]))


class LangTest(unittest.TestCase):
    def test_ru_dat_is_ru(self):
        data = "Стражник Падальщик Копатель Рудник".encode("cp1251") + b"Szkodnik"
        self.assertEqual(port_lang.dat_lang(data), "ru")

    def test_partial_translation_still_counts_by_weight(self):
        # RU-порт переводит не всё: польские имена остаются, но русских больше
        data = (b"Szkodnik Zbieracz Straznik "
                + "Стражник Падальщик Копатель Рудник Рудник".encode("cp1251"))
        self.assertEqual(port_lang.dat_lang(data), "ru")

    def test_polish_dat_is_pl(self):
        self.assertEqual(port_lang.dat_lang(b"Szkodnik Zbieracz Stra\xbfnik"), "pl")

    def test_unknown_when_no_markers(self):
        self.assertEqual(port_lang.dat_lang(b"nothing here"), "?")

    def test_human_says_what_to_do(self):
        self.assertIn("русский",
                      port_lang.human({"port": True, "lang": "pl"}))
        self.assertIn("не установлен",
                      port_lang.human({"port": False, "lang": "?"}))


def _vdf_bytes(entries: dict[str, bytes]) -> bytes:
    """Минимальный VDF (PSVDSC_V2.00) — чтобы проверить чтение мода без игры.

    Формат: заголовок 296 байт, каталог (80 байт на запись) в начале файла,
    данные в конце. `tools/vdf.py` уже умеет его читать; здесь нужен только
    корректный каталог с одним файлом.
    """
    catalog = b""
    data_offset = 296 + 80 * len(entries)
    for name, body in entries.items():
        entry = struct.pack("<64sIIII", name.encode("ascii"), data_offset, len(body), 0, 0)
        catalog += entry
        data_offset += len(body)
    header = struct.pack("<256s16sIIIIII", b"test", b"PSVDSC_V2.00",
                         len(entries), len(entries), 0, 0, 296, 0)
    blob = header + catalog
    for body in entries.values():
        blob += body
    return blob


class PortLangFromModTest(unittest.TestCase):
    def test_lang_read_from_gothic_dat_inside_mod(self):
        with tempfile.TemporaryDirectory() as d:
            mod = pathlib.Path(d) / "G1_Scripts.MOD"
            ru = "Стражник Падальщик Копатель".encode("cp1251")
            mod.write_bytes(_vdf_bytes({"_WORK/DATA/GOTHIC.DAT": ru}))
            langs = port_lang.mod_dat_langs(mod)
            self.assertEqual(langs and langs[0][1], "ru")


class InstallPortMergeTest(unittest.TestCase):
    """Русский архив — дополнение: в нём нет Port.ini и миров."""

    def _zip(self, tmp: pathlib.Path, name: str, files: dict[str, bytes]) -> pathlib.Path:
        p = tmp / name
        with zipfile.ZipFile(p, "w") as z:
            for n, body in files.items():
                z.writestr(n, body)
        return p

    def test_replace_requires_port_ini_but_merge_does_not(self):
        with tempfile.TemporaryDirectory() as d:
            tmp = pathlib.Path(d)
            game = tmp / "game"
            (game / "System").mkdir(parents=True)
            ru = self._zip(tmp, "G1-G2-rus.zip",
                           {"Data/modvdf/G1_Scripts.MOD": b"ru"})
            with self.assertRaises(install_port.PortError):
                install_port.install(ru, game, replace=True, log=lambda *_: None)
            rep = install_port.install(ru, game, replace=False, log=lambda *_: None)
            self.assertEqual(rep["mode"], "merge")
            self.assertTrue((game / "Data/modvdf/G1_Scripts.MOD").is_file())

    def test_replace_retires_foreign_mods_outside_data(self):
        # Два GOTHIC.DAT = два реестра строк и музыки: движок монтирует всё,
        # что найдёт под Data, рекурсивно.
        with tempfile.TemporaryDirectory() as d:
            tmp = pathlib.Path(d)
            game = tmp / "game"
            (game / "System").mkdir(parents=True)
            (game / "Data/modvdf").mkdir(parents=True)
            (game / "Data/modvdf/G1_Scripts.mod").write_bytes(b"pl")
            (game / "Data/modvdf/G1_Worlds.mod").write_bytes(b"pl-worlds")
            full = self._zip(tmp, "G1 in G2.zip", {
                "System/Port.ini": b"[FILES]\nVDF=G1_Scripts.mod\n",
                "Data/modvdf/G1_Scripts.mod": b"en",
            })
            rep = install_port.install(full, game, replace=True, log=lambda *_: None)
            self.assertIn("modvdf/G1_Worlds.mod", rep["retired"])
            self.assertFalse((game / "Data/modvdf/G1_Worlds.mod").exists())
            # и не в Data: иначе движок найдёт его и там
            found = [p for p in (game / "Data").rglob("*.mod")
                     if p.name.lower() == "g1_worlds.mod"]
            self.assertEqual(found, [])
            self.assertTrue(any((game / "_retired_mods").rglob("G1_Worlds.mod")))

    def test_vdf_names_follow_actual_files(self):
        with tempfile.TemporaryDirectory() as d:
            game = pathlib.Path(d) / "game"
            (game / "System").mkdir(parents=True)
            (game / "Data/modvdf").mkdir(parents=True)
            (game / "Data/modvdf/G1_Anims.mod").write_bytes(b"a")
            ini = game / "System/Port.ini"
            ini.write_text("[FILES]\nVDF=G1_Anims.MOD\n", encoding="utf-8")
            changes = install_port.fix_vdf_names(ini, game, log=lambda *_: None)
            self.assertTrue(changes)
            self.assertIn("G1_Anims.mod", ini.read_text(encoding="utf-8"))


class DocsMentionCommandsTest(unittest.TestCase):
    """Человек читает docs, а не исходники: команды должны быть там."""

    def test_play_doc_has_window_and_lang(self):
        text = (ROOT / "docs" / "PLAY.md").read_text(encoding="utf-8")
        self.assertIn("lang --ru", text)
        self.assertIn("--no-focus", text)


if __name__ == "__main__":
    unittest.main(verbosity=2)


class AddVdfNames(unittest.TestCase):
    """`VDF=` пополняется модами, которые пришли с архивом, но в нём не указаны."""

    def setUp(self):
        import tempfile
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.game = pathlib.Path(self.tmp.name)
        (self.game / "System").mkdir()
        (self.game / "Data" / "modvdf").mkdir(parents=True)
        for n in ("G1_Scripts.MOD", "G1_ORCTEMPEL.MOD", "G1_Worlds.mod"):
            (self.game / "Data" / "modvdf" / n).write_bytes(b"x")
        self.ini = self.game / "System" / "Port.ini"
        self.ini.write_text("SETTINGS\nVDF=System\\GOTHIC.dat  G1_Scripts.MOD\n",
                            encoding="utf-8")

    def test_adds_missing_and_keeps_existing(self):
        from tools.install_port import add_missing_vdf_names
        added = add_missing_vdf_names(
            self.ini, self.game, ["G1_Scripts.MOD", "G1_ORCTEMPEL.MOD", "G1_Worlds.mod"],
            log=lambda *_: None)
        self.assertEqual(added, ["G1_ORCTEMPEL.MOD", "G1_Worlds.mod"])
        text = self.ini.read_text(encoding="utf-8")
        self.assertIn("G1_Scripts.MOD", text)
        self.assertEqual(text.count("G1_Scripts.MOD"), 1)   # не задвоилось
        self.assertIn("G1_ORCTEMPEL.MOD", text)
        self.assertIn("G1_Worlds.mod", text)

    def test_idempotent(self):
        from tools.install_port import add_missing_vdf_names
        names = ["G1_ORCTEMPEL.MOD"]
        add_missing_vdf_names(self.ini, self.game, names, log=lambda *_: None)
        self.assertEqual(add_missing_vdf_names(self.ini, self.game, names,
                                               log=lambda *_: None), [])

    def test_skips_absent_files_and_dry_run(self):
        from tools.install_port import add_missing_vdf_names
        before = self.ini.read_text(encoding="utf-8")
        self.assertEqual(add_missing_vdf_names(
            self.ini, self.game, ["G1_Nope.mod"], dry_run=True,
            log=lambda *_: None), [])
        self.assertEqual(add_missing_vdf_names(
            self.ini, self.game, ["G1_ORCTEMPEL.MOD"], dry_run=True,
            log=lambda *_: None), ["G1_ORCTEMPEL.MOD"])
        self.assertEqual(self.ini.read_text(encoding="utf-8"), before)

    def test_install_merge_fills_vdf(self):
        """`lang --ru` = install(replace=False): архив без Port.ini, но список пополнился."""
        import zipfile
        from tools.install_port import install
        z = self.game / "rus.zip"
        with zipfile.ZipFile(z, "w") as zf:
            zf.writestr("Data/modvdf/G1_ORCTEMPEL.MOD", b"orcs")
            zf.writestr("Data/modvdf/G1_Scripts.MOD", b"ru")
        install(z, self.game, replace=False, log=lambda *_: None)
        text = self.ini.read_text(encoding="utf-8")
        self.assertIn("G1_ORCTEMPEL.MOD", text)
        self.assertEqual(text.count("G1_Scripts.MOD"), 1)


class BigModsHaveNoLanguage(unittest.TestCase):
    def test_sounds_is_not_reported_as_unknown(self):
        import tempfile
        from tools import port_lang
        with tempfile.TemporaryDirectory() as d:
            game = pathlib.Path(d)
            (game / "modvdf").mkdir()
            (game / "modvdf" / "G1_Sounds.mod").write_bytes(b"\0" * 16)
            self.assertEqual(port_lang.dat_lang(game / "modvdf" / "G1_Sounds.mod"), "?")
            res = port_lang.report(game)
            self.assertEqual([s["where"] for s in res["sources"]], [])


class EngineFingerprint(unittest.TestCase):
    """Сборка движка видна в отчёте — иначе разницу двух ПК не увидеть."""

    def test_reads_size_hash_and_compiler(self):
        import tempfile
        from tools import port_lang
        with tempfile.TemporaryDirectory() as d:
            build = pathlib.Path(d) / "build"
            (build / "opengothic").mkdir(parents=True)
            exe = build / "opengothic" / "Gothic2Notr.exe"
            exe.write_bytes(b"MZ" + b"\0" * 1000)
            (build / "CMakeCache.txt").write_text(
                "CMAKE_BUILD_TYPE:STRING=Release\n"
                "CMAKE_CXX_COMPILER:FILEPATH=C:/msys64/mingw64/bin/c++.exe\n"
                "CMAKE_CXX_FLAGS_RELEASE:STRING=-O3 -DNDEBUG\n", encoding="utf-8")
            fp = port_lang.engine_fingerprint(exe)
            self.assertEqual(fp["size"], 1002)
            self.assertEqual(len(fp["sha256"]), 64)
            self.assertEqual(fp["compiler"], "c++.exe")
            self.assertEqual(fp["build_type"], "Release")

    def test_missing_exe_is_reported_not_raised(self):
        from tools import port_lang
        fp = port_lang.engine_fingerprint(pathlib.Path("/nope/Gothic2Notr.exe"))
        self.assertEqual(fp["error"], "нет файла")
        self.assertEqual(fp["sha256"], "")

    def test_diff_names_both_compilers(self):
        from tools import port_lang
        a = {"sha256": "aa", "size": 25186253, "compiler": "c++.exe"}
        b = {"sha256": "bb", "size": 19978752, "compiler": "cl.exe"}
        diff = port_lang.fingerprint_diff(a, b)
        self.assertEqual(len(diff), 1)
        self.assertIn("c++.exe", diff[0])
        self.assertIn("cl.exe", diff[0])
        # одинаковые сборки — молчим
        self.assertEqual(port_lang.fingerprint_diff(a, dict(a)), [])

    def test_doctor_prints_engine_line(self):
        """`describe_engine` не падает и упоминает размер."""
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "launcher_mod", pathlib.Path(__file__).resolve().parents[2] / "launcher" / "launcher.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            exe = pathlib.Path(d) / "Gothic2Notr.exe"
            exe.write_bytes(b"MZ" + b"\0" * 2048)
            line = mod.describe_engine(exe)
            self.assertIn("движок:", line)
            self.assertIn("МБ", line)


class CutscenesWarning(unittest.TestCase):
    """`scaleVideos=-1` виден в отчёте: он и даёт «две темы в загрузке»."""

    def _game(self, scale):
        import tempfile
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        game = pathlib.Path(self.tmp.name)
        (game / "System").mkdir()
        (game / "Data" / "modvdf").mkdir(parents=True)
        (game / "System" / "Gothic.INI").write_bytes(
            ("[GAME]\r\nscaleVideos=" + scale + "\r\n[SOUND]\r\nmusicEnabled=1\r\n")
            .encode("cp1251"))
        return game

    def test_negative_scale_is_warned(self):
        from tools.game_window import repair_music
        game = self._game("-1")
        res = repair_music(game, dry_run=True, log=lambda *_: None)
        self.assertTrue(any("scaleVideos=-1" in w for w in res["warnings"]))

    def test_normal_scale_is_silent(self):
        from tools.game_window import repair_music
        game = self._game("1")
        res = repair_music(game, dry_run=True, log=lambda *_: None)
        self.assertEqual(res["warnings"], [])

    def test_read_ini_value_is_section_aware(self):
        from tools.game_window import read_ini_value
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            p = pathlib.Path(d) / "Gothic.INI"
            p.write_bytes(b"[SOUND]\r\nmusicEnabled=0\r\n[GAME]\r\nmusicEnabled=1\r\n")
            self.assertEqual(read_ini_value(p, "GAME", "musicEnabled"), "1")
            self.assertEqual(read_ini_value(p, "SOUND", "musicEnabled"), "0")
            self.assertIsNone(read_ini_value(p, "GAME", "nope"))


class SyncCommand(unittest.TestCase):
    """Команда `sync` есть в лаунчере и описана в доке."""

    def test_documented(self):
        text = (pathlib.Path(__file__).resolve().parents[2]
                / "docs" / "PLAY.md").read_text(encoding="utf-8")
        self.assertIn("launcher.py sync", text)

    def test_registered_in_cli(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "launcher_mod2", pathlib.Path(__file__).resolve().parents[2]
            / "launcher" / "launcher.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        self.assertTrue(hasattr(mod, "cmd_sync"))
        parser = mod.build_parser() if hasattr(mod, "build_parser") else None
        if parser is not None:
            acts = {a.dest for a in parser._actions}
            self.assertIn("func", acts)


class HideOwnConsole(unittest.TestCase):
    """Консоль сворачивается до старта игры и не падает без Windows."""

    def test_calls_show_window_on_console_handle(self):
        from tools.game_window import hide_own_console, SW_MINIMIZE
        calls = []

        class FakeUser32:
            def GetConsoleWindow(self):
                return 4242

            def ShowWindow(self, hwnd, cmd):
                calls.append((hwnd, cmd))
                return True

        self.assertTrue(hide_own_console(user32=FakeUser32()))
        self.assertEqual(calls, [(4242, SW_MINIMIZE)])

    def test_no_console_window_is_false(self):
        from tools.game_window import hide_own_console

        class NoConsole:
            def GetConsoleWindow(self):
                return 0

            def ShowWindow(self, *a):        # pragma: no cover
                raise AssertionError("не должно вызываться")

        self.assertFalse(hide_own_console(user32=NoConsole()))

    def test_broken_user32_does_not_raise(self):
        from tools.game_window import hide_own_console

        class Broken:
            def GetConsoleWindow(self):
                raise OSError("нет доступа")

        self.assertFalse(hide_own_console(user32=Broken()))

    def test_play_bat_keeps_console_visible(self):
        """Обычный запуск не сворачивает консоль до появления окна игры."""
        text = (pathlib.Path(__file__).resolve().parents[2] / "play.bat").read_text(encoding="utf-8")
        self.assertNotIn("ShowWindow", text)
        self.assertNotIn("powershell", text.lower())
