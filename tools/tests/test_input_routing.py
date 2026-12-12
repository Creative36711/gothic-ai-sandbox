"""Клавиши при открытом поле не должны доходить до игры.

Почему это отдельный тест, а не живой прогон: диспетчер Tempest при фокусе
на поле отдаёт событие сразу `InputLine` (цепочка фокуса в `implDispatch`),
а базовый `LineEdit`/`AbstractTextInput` никогда не зовёт `e.accept()` —
без accept() событие проваливается в окно игры. Раньше перехват стоял только
в `PlayerInputOverlay::keyDownEvent`, который при фокусе на поле не
выполняется: буква открывала инвентарь, Esc — главное меню вместо выхода
из диалога. Здесь ловим регрессию этой маршрутизации в коде.
"""

import pathlib
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
SRC = (ROOT / "engine" / "integration" / "player_input.cpp").read_text(encoding="utf-8")


def body(marker: str, end: str = "\n  }") -> str:
    """Тело функции/блока, начинающегося с marker, до end-маркера."""
    i = SRC.index(marker)
    j = SRC.index(end, i)
    return SRC[i:j]


class InputRoutingTest(unittest.TestCase):
    def test_line_overrides_key_events(self):
        # Перехват обязан жить в самом поле: оверлей при фокусе не вызывается.
        self.assertIn("void keyDownEvent(Tempest::KeyEvent& e) override", SRC)
        self.assertIn("void keyRepeatEvent(Tempest::KeyEvent& e) override", SRC)

    def test_route_accepts_every_key_while_open(self):
        route = body("void route(Tempest::KeyEvent& e, bool repeat)", end="\n      }")
        # Страховка: поле закрыто — ничего не перехватываем.
        self.assertIn("if(!owner.isOpen())", route)
        self.assertIn("e.ignore();", route)
        # Открыто — событие всегда принимается, иначе игра увидит клавишу.
        self.assertIn("e.accept();", route)

    def test_route_cancels_on_escape(self):
        route = body("void route(Tempest::KeyEvent& e, bool repeat)", end="\n      }")
        self.assertIn("K_ESCAPE", route)
        self.assertIn("owner.cancel();", route)

    def test_route_processes_text_through_base(self):
        route = body("void route(Tempest::KeyEvent& e, bool repeat)", end="\n      }")
        self.assertIn("Tempest::LineEdit::keyDownEvent(e)", route)
        self.assertIn("Tempest::LineEdit::keyRepeatEvent(e)", route)

    def test_submit_clears_line_immediately(self):
        submit = body("void PlayerInput::submit(")
        self.assertIn("lastText.assign(text)", submit)
        self.assertIn("line->setText(std::string_view())", submit)

    def test_close_clears_line(self):
        close = body("void PlayerInput::close()")
        self.assertIn("line->setText(std::string_view())", close)

    def test_open_consumes_prefill(self):
        open_ = body("bool PlayerInput::open(")
        self.assertIn("prefill.clear()", open_)
        # Копия, а не ссылка: после clear() ссылка на prefill была бы пустой.
        self.assertIn("const std::string seed", open_)


if __name__ == "__main__":
    unittest.main()


class DialogPauseEscTest(unittest.TestCase):
    """Esc в паузе между репликами (поле закрыто) закрывает разговор.

    Живой прогон показал: между репликами поле закрыто, Esc уходил в игру и
    открывал главное меню. Ловим регрессию: хук окна должен разбирать Esc,
    когда разговор жив, а тело закрытия — быть общей функцией.
    """

    HOOK = ROOT / "tools" / "dev" / "update-upstream.ps1"
    DEV_H = ROOT / "engine" / "integration" / "gothic_ai_dev.h"
    BRIDGE = ROOT / "engine" / "integration" / "bridge_game.cpp"

    def test_hook_calls_on_window_key(self):
        src = self.HOOK.read_text(encoding="utf-8")
        self.assertIn("GothicAi::onWindowKey(event)", src)
        # Старый хук (inputCaptured) не должен остаться в скрипте.
        self.assertNotIn("GothicAi::inputCaptured()) { event.accept()", src)

    def test_force_flag_exists(self):
        src = self.HOOK.read_text(encoding="utf-8")
        self.assertIn("[switch]$Force", src)

    def test_header_declares_on_window_key_at_global_scope(self):
        h = self.DEV_H.read_text(encoding="utf-8")
        self.assertIn("bool onWindowKey(Tempest::KeyEvent& event);", h)
        # Forward-decl Tempest::KeyEvent обязан быть ДО namespace GothicAi,
        # иначе объявится GothicAi::Tempest::KeyEvent.
        self.assertLess(h.index("namespace Tempest"), h.index("namespace GothicAi"))

    def test_bridge_defines_on_window_key(self):
        src = self.BRIDGE.read_text(encoding="utf-8")
        self.assertIn("bool onWindowKey(Tempest::KeyEvent& e)", src)
        self.assertIn("bool dialogueActive()", src)

    def test_cancelled_branch_shares_end_dialogue(self):
        src = self.BRIDGE.read_text(encoding="utf-8")
        branch = src.split("if(cancelled) {", 1)[1].split("return;", 1)[0]
        self.assertIn("endDialogueByPlayer(", branch)
        # Тело закрытия вынесено: вторая копия дрейфовала бы.
        self.assertNotIn("talkDueMs  = 0", branch)
        self.assertIn("static void endDialogueByPlayer", src)
