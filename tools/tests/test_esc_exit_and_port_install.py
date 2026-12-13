"""Esc после ответа игрока закрывает разговор, а не открывает меню игры.

Две регрессии, обе видны только в живом прогоне, поэтому ловим их здесь по
исходнику и по поведению установщика порта:

1. `bridge_game.cpp`: после Enter/Esc окно «мы в диалоге» взводилось на 4 с
   (`aiDialogUntilMs = nowMs() + 4000`). Всё это время `onWindowKey` не ловил
   Esc, клавиша уходила в движок и открывала главное меню — игрок жал Esc
   через секунду после ответа и получал меню (скриншот 2026-12-13).
2. Журнал разговора остаётся на экране дольше окна диалога: если окно уже
   истекло, Esc должен хотя бы погасить журнал, а не открывать меню.
3. `tools/install_port.py`: без `Port.ini` и `G1_*.MOD` лаунчер подаёт пустой
   `-game:`, движок грузит ванильный `newworld.zen` вместо Колонии.
"""

import json
import pathlib
import tempfile
import unittest
import zipfile

ROOT = pathlib.Path(__file__).resolve().parents[2]
ENGINE = ROOT / "engine" / "integration"


class EscClosesDialogueTest(unittest.TestCase):
    def setUp(self):
        self.src = (ENGINE / "bridge_game.cpp").read_text(encoding="utf-8")

    def test_window_after_line_is_short(self):
        # Короткая пауза после реплики, а не 4 с: именно в ней Esc терялся.
        self.assertIn("s.aiDialogUntilMs = nowMs() + 1500;", self.src)
        self.assertNotIn("s.aiDialogUntilMs = nowMs() + 4000;", self.src)

    def test_esc_while_journal_visible_is_swallowed(self):
        hook = self.src.split("bool onWindowKey", 1)[1]
        self.assertIn("lineBoard.visible()", hook)
        self.assertIn("lineBoard.hide()", hook)

    def test_second_esc_soon_after_exit_does_not_open_menu(self):
        """Esc ставит паузу В ОБОИХ случаях, а не только при живом разговоре.

        Живой прогон 2026-12-13: игрок ответил, реплики остались на экране,
        первый Esc погасил журнал — и паузу не поставил, потому что она
        ставилась лишь в `endDialogueByPlayer`. Второй Esc через полсекунды
        открывал главное меню. Со стороны это «нет выхода из диалога».
        """
        self.assertIn("quietAfterEscMs", self.src)
        hook = self.src.split("bool onWindowKey", 1)[1].split("bool onWindowKeyUp", 1)[0]
        self.assertIn("nowMs() < s.quietAfterEscMs", hook)
        # Ветка «журнал виден» обязана ставить окно сама.
        hide_branch = hook.split("st().lineBoard.visible()", 1)[1].split("e.accept()", 1)[0]
        self.assertIn("quietAfterEscMs = nowMs() + 8000", hide_branch)
        end = self.src.split("static void endDialogueByPlayer", 1)[1].split("\n  }", 1)[0]
        self.assertIn("quietAfterEscMs = nowMs() + 8000", end)

    def test_key_up_is_hooked_too(self):
        """Меню и инвентарь открываются при ОТПУСКАНИИ клавиши.

        В upstream `MainWindow::keyUpEvent` есть `rootMenu.setMenu(...)` и
        `inventory.open(...)`, а в `keyDownEvent` — только `onKeyPressed`.
        Пока хук стоял лишь на нажатии, отпускание Esc открывало меню (отсюда
        «Esc не закрывает диалог»), а отпускание `i`/`j` — инвентарь и журнал
        во время набора реплики.
        """
        self.assertIn("bool onWindowKeyUp", self.src)
        up = self.src.split("bool onWindowKeyUp", 1)[1].split("bool railsOff", 1)[0]
        self.assertIn("inputCaptured()", up, "отпускание должно отсекаться тем же условием")
        self.assertIn("e.accept()", up)

    def test_key_up_hook_is_installed_in_upstream_script(self):
        script = (ROOT / "tools" / "dev" / "update-upstream.ps1").read_text(encoding="utf-8-sig")
        self.assertIn("hook keys_up", script)
        self.assertIn("MainWindow::keyUpEvent", script)
        self.assertIn("GothicAi::onWindowKeyUp(event)", script)

    def test_esc_paths_are_logged(self):
        hook = self.src.split("bool onWindowKey", 1)[1]
        self.assertIn("[bridge] Esc: диалог=", hook)
        self.assertIn("[bridge] Esc: клавиатура захвачена", hook)

    def test_ending_dialogue_hides_visible_line(self):
        end = self.src.split("static void endDialogueByPlayer", 1)[1].split("bool onWindowKey", 1)[0]
        self.assertIn("s.lineBoard.hide();", end)
        board = (ENGINE / "line_board.cpp").read_text(encoding="utf-8")
        hide = board.split("void LineBoard::hide()", 1)[1].split("\n  }", 1)[0]
        self.assertIn("lines.clear();", hide)

    def test_live_esc_check_shows_a_test_line(self):
        script = (ROOT / "tools" / "dev" / "input_check.ps1").read_text(encoding="utf-8-sig")
        self.assertIn("if ($Phase -eq 'esc') { $playArgs += '--test-line' }", script)


class InstallPortTest(unittest.TestCase):
    def _zip(self, tmp: pathlib.Path, *, ini: bool) -> pathlib.Path:
        z = tmp / "port.zip"
        with zipfile.ZipFile(z, "w") as f:
            f.writestr("Data/modvdf/G1_Scripts.MOD", b"x" * 64)
            f.writestr("System/GStarter.exe", b"y" * 8)
            f.writestr("_work/data/Presets/lensflare.zen", b"l")
            if ini:
                f.writestr("System/Port.ini",
                           "[FILES]\nVDF=G1_Scripts.MOD\n"
                           "[SETTINGS]\nWorld=World.zen\n")
        return z

    def _game(self, tmp: pathlib.Path) -> pathlib.Path:
        g = tmp / "game"
        (g / "System").mkdir(parents=True)
        (g / "Data").mkdir()
        return g

    def test_zip_with_port_installs_ini_and_mods(self):
        from tools.install_port import install
        with tempfile.TemporaryDirectory() as d:
            tmp = pathlib.Path(d)
            rep = install(self._zip(tmp, ini=True), self._game(tmp))
            game = tmp / "game"
            self.assertEqual(rep["mods"], 1)
            self.assertTrue((game / "System" / "Port.ini").exists())
            self.assertTrue((game / "Data/modvdf/G1_Scripts.MOD").exists())
            self.assertTrue((game / "_work/data/Presets/lensflare.zen").exists())
            # чужой лаунчер (GStarter) в игру не тащим
            self.assertFalse((game / "System" / "GStarter.exe").exists())

    def test_zip_without_port_ini_is_refused(self):
        from tools.install_port import PortError, install
        with tempfile.TemporaryDirectory() as d:
            tmp = pathlib.Path(d)
            with self.assertRaises(PortError):
                install(self._zip(tmp, ini=False), self._game(tmp))

    def test_config_gets_copy_and_mod_ini(self):
        from tools.install_port import write_config
        with tempfile.TemporaryDirectory() as d:
            tmp = pathlib.Path(d)
            cfg = tmp / "config.json"
            cfg.write_text(json.dumps({"game": {"gothic2_path": "old"}}))
            write_config(cfg, tmp / "copy", log=lambda *_: None)
            game = json.loads(cfg.read_text(encoding="utf-8"))["game"]
            self.assertEqual(game["mod_ini"], "Port.ini")
            self.assertTrue(game["gothic2_path"].endswith("copy"))


class PlayWarnsAboutMissingPortTest(unittest.TestCase):
    """`play` говорит заранее, что грузится не Колония, а Хоринис."""

    def test_warning_when_no_port_ini(self):
        import sys
        sys.path.insert(0, str(ROOT))
        from launcher.launcher import play_warnings
        cfg = {"game": {"gothic2_path": "C:/no-such-gothic"},
               "provider": {"id": "pollinations"}, "preset": "anonym"}
        msgs = play_warnings(cfg, fake=True)
        self.assertTrue(any("порт G1 не подключён" in m for m in msgs), msgs)

    def test_no_warning_when_port_ini_present(self):
        import sys
        sys.path.insert(0, str(ROOT))
        from launcher.launcher import port_status
        with tempfile.TemporaryDirectory() as d:
            g = pathlib.Path(d) / "copy"
            (g / "System").mkdir(parents=True)
            (g / "System" / "Port.ini").write_text("[FILES]", encoding="utf-8")
            ini, why = port_status({"game": {"gothic2_path": str(g)}})
            self.assertEqual((ini, why), ("Port.ini", ""))


class PortVdfNamesTest(unittest.TestCase):
    """`VDF=` должен совпадать с именами файлов посимвольно (регистр!).

    Живой прогон 2026-12-13: в Port.ini `G1_Anims.MOD`, в архиве
    `G1_Anims.mod` — движок выбрасывал мод и писал
    `unable to open Zen-file: "World.zen"`, между прочим открывая меню вместо
    Колонии. Windows такие имена прощает, движок — нет.
    """

    def test_install_fixes_ini_vdf_case(self):
        from tools.install_port import install
        with tempfile.TemporaryDirectory() as d:
            tmp = pathlib.Path(d)
            z = tmp / "port.zip"
            with zipfile.ZipFile(z, "w") as f:
                f.writestr("Data/modvdf/G1_Anims.mod", b"a" * 32)
                f.writestr("Data/modvdf/G1_Worlds.mod", b"w" * 32)
                f.writestr("System/Port.ini",
                           "[FILES]\nVDF=G1_Anims.MOD  G1_Worlds.MOD\n"
                           "[SETTINGS]\nWorld=World.zen\n")
            g = tmp / "game"
            (g / "System").mkdir(parents=True)
            rep = install(z, g, log=lambda *_: None)
            ini = (g / "System" / "Port.ini").read_text(encoding="utf-8")
            self.assertIn("VDF=G1_Anims.mod  G1_Worlds.mod", ini)
            self.assertEqual(len(rep["vdf_fixed"]), 2)

    def test_fix_only_leaves_unknown_names(self):
        from tools.install_port import fix_vdf_names
        with tempfile.TemporaryDirectory() as d:
            tmp = pathlib.Path(d)
            g = tmp / "game"
            (g / "Data/modvdf").mkdir(parents=True)
            (g / "System").mkdir()
            (g / "Data/modvdf/G1_Anims.mod").write_bytes(b"a")
            ini = g / "System/Port.ini"
            ini.write_text("[FILES]\nVDF=G1_Anims.MOD G1_Отсутствует.MOD\n")
            fix_vdf_names(ini, g, log=lambda *_: None)
            text = ini.read_text(encoding="utf-8")
            self.assertIn("G1_Anims.mod", text)
            # имя без файла не выкидываем: пусть движок скажет сам
            self.assertIn("G1_Отсутствует.MOD", text)


if __name__ == "__main__":
    unittest.main()
