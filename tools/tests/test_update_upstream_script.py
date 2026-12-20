"""Скрипт переклейки хуков: ошибки, которые видно только на ПК.

2026-12-13 `update-upstream.ps1` не доработал ни разу, и каждый отказ был не
про движок, а про сам скрипт. Все четыре — здесь, потому что PowerShell на
Linux не запустить, а текст проверить можно:

  1. `2>&1` + `$ErrorActionPreference='Stop'` — любая строка stderr (git пишет
     туда «Reset branch ...» при успехе) становится исключением, скрипт
     выходит с кодом 1 до переклейки;
  2. база бралась из `origin/master`, хотя есть зафиксированный пин;
  3. маркер искался вместе с остатком комментария — вызов вставлялся дважды в
     одну строку, сборка падала на `-Werror=misleading-indentation`;
  4. `#include` вставлялся в средину строки — `#include "ai/x.h"#include
     "gamescript.h"`, ошибка «extra tokens at end of '#include' directive».

Тест статический: он держит форму кода, а не поведение PowerShell.
"""

from __future__ import annotations

import pathlib
import re
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "tools" / "dev" / "update-upstream.ps1"
SMOKE_SCRIPT = ROOT / "tools" / "dev" / "update-upstream-smoke.ps1"


class ScriptShape(unittest.TestCase):
    def setUp(self) -> None:
        self.src = SCRIPT.read_text(encoding="utf-8-sig")

    def test_strict_mode_is_suspended_around_git(self) -> None:
        """stderr от git — не ошибка: строгий режим снимается на время вызова.

        2>&1 сам по себе не виноват: при `$ErrorActionPreference='Stop'` даже
        без него первая строка stderr («Reset branch ...») становится
        исключением. Поэтому проверяем не отсутствие перенаправления, а то,
        что строгий режим снят и возвращён обратно через finally.
        """
        fn = self.src.split("function Invoke-Git", 1)[1].split("return $out", 1)[0]
        suspend = fn.index("$ErrorActionPreference = 'Continue'")
        call = fn.index("& git")
        self.assertLess(suspend, call, "сначала снять строгий режим, потом звать git")
        self.assertIn("finally", fn)
        self.assertIn("$prevEap", fn)

    def test_strict_mode_off_around_cmake(self) -> None:
        build = self.src.split("# --- 4. сборка", 1)[1]
        self.assertIn("$ErrorActionPreference = 'Continue'", build)
        # возвращается обратно, иначе строгий режим терялся до конца скрипта
        self.assertGreaterEqual(build.count("$prevEap"), 4)

    def test_base_is_the_pin_not_master(self) -> None:
        self.assertIn("upstream_pin.json", self.src)
        self.assertIn("$pin.commit", self.src)

    def test_marker_and_call_are_separate_lines(self) -> None:
        self.assertIn("$nextStart", self.src)
        self.assertIn("$next.Trim() -eq $h.Code.Trim()", self.src)
        # старая ошибка: искать строку после маркера без учёта перевода строки
        self.assertNotIn("$cur.Contains($h.Code.Trim())", self.src)

    def test_include_is_inserted_as_its_own_line(self) -> None:
        self.assertIn("$lineStartInc", self.src)
        self.assertNotIn('$text.Insert($firstInc, $inc.TrimStart', self.src)

    def test_dirty_clone_is_not_destroyed(self) -> None:
        self.assertIn("'status','--porcelain','--untracked-files=normal'", self.src)
        self.assertNotIn("'reset','--hard'", self.src)
        self.assertNotIn("'checkout','-f'", self.src)

    def test_patched_files_are_checked(self) -> None:
        """Склеенная директива ловится до компилятора, а не на 60-й секунде сборки."""
        self.assertIn("gothic_ai_dev\\.h.*#include", self.src)
        self.assertIn("переклейка не сработала", self.src)

    def test_key_capture_header_is_copied(self) -> None:
        copy_block = self.src.split("# --- 3. наш слой", 1)[1].split("# --- 4. сборка", 1)[0]
        self.assertIn("'key_capture.h'", copy_block)

    def test_engine_json_implementation_is_copied(self) -> None:
        copy_block = self.src.split("# --- 3. наш слой", 1)[1].split("# --- 4. сборка", 1)[0]
        self.assertIn('#include "engine_json.cpp"', (ROOT / "engine/integration/bridge_game.cpp").read_text(encoding="utf-8"))
        self.assertIn("'engine_json.cpp'", copy_block)

    def test_smoke_selects_port_ini_by_name(self) -> None:
        smoke = SMOKE_SCRIPT.read_text(encoding="utf-8-sig")
        self.assertIn("$argv += '-game:Port.ini'", smoke)
        self.assertNotIn('"-game:$gameIni"', smoke)

    def test_smoke_allows_first_world_load_before_killing_game(self) -> None:
        smoke = SMOKE_SCRIPT.read_text(encoding="utf-8-sig")
        self.assertIn("WaitForExit(($Sec + 150) * 1000)", smoke)

    def test_smoke_checks_markers_across_the_entire_game_log(self) -> None:
        smoke = SMOKE_SCRIPT.read_text(encoding="utf-8-sig")
        self.assertIn("Select-String -Path $log -SimpleMatch -Pattern $checks[$k] -Quiet", smoke)
        self.assertNotIn("$tail | Select-String", smoke)

    def test_ws2_32_linked_for_mingw(self) -> None:
        """MinGW не понимает `#pragma comment(lib)` — ws2_32 нужен в CMake.

        Без этого сборка доходит до линковки и падает на
        `undefined reference to __imp_send` — ровно это и было 2026-12-13.
        """
        self.assertIn("target_link_libraries(${PROJECT_NAME} shlwapi DbgHelp ws2_32)", self.src)

    def test_key_up_hook_present(self) -> None:
        self.assertIn("hook keys_up", self.src)
        self.assertIn("MainWindow::keyUpEvent", self.src)


if __name__ == "__main__":
    unittest.main()
