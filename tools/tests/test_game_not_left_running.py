"""Игра на компьютере человека: правило закрывается тестом, а не памятью.

Почему это вообще тест. 2026-12-13 пользователь сформулировал правило: «не
держи игру открытой, закрывай, если она пока не нужна, либо скрывай окно,
если закрывать нельзя». Правило было размазано по трём документам — и всё
равно нарушалось: после живого прогона Esc оставались открытыми игра и мост на
порту 8770, у человека был закрыт чат и играла музыка. Документ, который надо
помнить, не работает; работает документ, отсутствие которого ломает CI.

Тест статический: он не запускает игру. Он проверяет ровно две вещи, которые
человек видит на своём экране:

  * у правил есть **одно место**, где оно сказано прямо (`AGENTS.md` в корне —
    файл, который агенты читают автоматически, иначе они читают `README.md`);
  * ни один скрипт, который запускает игру, не заканчивается без уборки:
    закрыть свой процесс или свернуть окно, и никогда — «убить всё по имени».
"""

from __future__ import annotations

import pathlib
import re
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]

# Скрипты, которые запускают игру или мост. Каждый обязан убирать за собой.
LAUNCHERS = [
    "tools/dev/input_check.ps1",
    "tools/dev/live_check.ps1",
    "tools/dev/run-devgame.ps1",
]


class RuleHasOneHome(unittest.TestCase):
    """Правило должно быть там, где агент его прочитает сам."""

    def test_agents_md_exists_and_states_the_rule(self) -> None:
        path = ROOT / "AGENTS.md"
        self.assertTrue(path.is_file(), "нет AGENTS.md в корне: агент его не прочитает")
        text = path.read_text(encoding="utf-8")
        # Три части правила: не держать открытой, свернуть если нельзя закрыть,
        # гасить только свой экземпляр.
        self.assertIn("Не держи игру открытой", text)
        self.assertIn("сверни окно", text)
        self.assertIn("Гаси только свой экземпляр", text)

    def test_readme_points_to_the_rule(self) -> None:
        text = (ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("AGENTS.md", text)
        self.assertIn("игру не держим открытой", text)

    def test_agent_brief_merged_into_agents_md(self) -> None:
        # Правило должно иметь одно место. Бриф был объединён в AGENTS.md и
        # удалён, чтобы не размазывать правила по двум файлам.
        self.assertFalse(
            (ROOT / "docs" / "AGENT_BRIEF.md").exists(),
            "docs/AGENT_BRIEF.md должен быть объединён в AGENTS.md, а не дублировать его",
        )


class LaunchersCleanUp(unittest.TestCase):
    """Скрипт, который запустил игру, обязан её и закрыть."""

    def test_every_launcher_has_cleanup(self) -> None:
        for rel in LAUNCHERS:
            with self.subTest(script=rel):
                text = (ROOT / rel).read_text(encoding="utf-8-sig")
                # Уборка либо в finally, либо через trap — главное, что она
                # вызывается, а не описана в комментарии.
                self.assertTrue(
                    re.search(r"^finally\s*\{", text, re.MULTILINE)
                    or re.search(r"^trap\s*\{", text, re.MULTILINE),
                    f"{rel}: нет finally/trap — при ошибке игра останется жить",
                )

    def test_cleanup_kills_and_reports(self) -> None:
        for rel in LAUNCHERS:
            with self.subTest(script=rel):
                text = (ROOT / rel).read_text(encoding="utf-8-sig")
                self.assertIn("Stop-Own", text, f"{rel}: уборка должна быть функцией")
                self.assertIn("игра закрыта", text, f"{rel}: результат уборки надо печатать")

    def test_no_kill_everything_by_name(self) -> None:
        """`Stop-Process -Name Gothic2Notr` без PID убивает чужую копию игры.

        Исключение — вход в прогон: там гасится остаток прошлого прогона,
        потому что второй экземпляр всё равно не запустится. Но в уборке
        (после прогона) такого быть не должно.
        """
        for rel in LAUNCHERS:
            with self.subTest(script=rel):
                text = (ROOT / rel).read_text(encoding="utf-8-sig")
                cleanup = text.split("function Stop-Own", 1)[-1]
                self.assertNotIn(
                    "Stop-Process -Name", cleanup,
                    f"{rel}: уборка не должна гасить процессы по имени",
                )

    def test_keep_flag_is_explicit(self) -> None:
        """Оставить игру можно только осознанно: флагом, а не по умолчанию."""
        for rel in LAUNCHERS:
            with self.subTest(script=rel):
                text = (ROOT / rel).read_text(encoding="utf-8-sig")
                self.assertRegex(text, r"\[switch\]\$Keep",
                                 f"{rel}: нужен -Keep, иначе нечем сказать «оставь»")


class WindowCanBeHidden(unittest.TestCase):
    """Если закрывать нельзя — окно сворачивается."""

    def test_minimize_helper_exists(self) -> None:
        text = (ROOT / "tools" / "game_window.py").read_text(encoding="utf-8")
        self.assertIn("SW_MINIMIZE", text)
        self.assertIn("def hide_own_console", text)


if __name__ == "__main__":
    unittest.main()
