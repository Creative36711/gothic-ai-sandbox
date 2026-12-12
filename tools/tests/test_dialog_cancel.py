"""Esc закрывает разговор, а не переоткрывает поле.

Проверка статическая: читаем исходники слоя и убеждаемся, что в ветке
«игрок отказался» нет повторного взвода `talkDueMs`, а у поля ввода есть
отдельный признак отказа. Живую игру тест не поднимает — это делает прогон
на ПК, здесь ловим регрессию в коде, которую глазами не видно.

Почему это важно: раньше после Esc код продолжал как после обычной отправки,
`talkDueMs` взводился снова, и поле открывалось через секунду. Со стороны
игрока это выглядело как «Esc не работает».
"""

import pathlib
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
ENGINE = ROOT / "engine" / "integration"


def read(name: str) -> str:
    return (ENGINE / name).read_text(encoding="utf-8")


class DialogCancelTest(unittest.TestCase):
    def test_input_has_cancel_flag(self):
        header = read("player_input.h")
        self.assertIn("bool cancelled() const", header)
        self.assertIn("wasCancelled", header)

    def test_cancel_sets_flag_and_submit_clears_it(self):
        src = read("player_input.cpp")
        cancel = src.split("void PlayerInput::cancel()", 1)[1].split("}", 1)[0]
        self.assertIn("wasCancelled = true", cancel)
        submit = src.split("void PlayerInput::submit(", 1)[1].split("}", 1)[0]
        self.assertIn("wasCancelled = false", submit)
        open_ = src.split("bool PlayerInput::open(", 1)[1].split("return true", 1)[0]
        self.assertIn("wasCancelled = false", open_)

    def test_esc_branch_does_not_reopen_input(self):
        src = read("bridge_game.cpp")
        self.assertIn("if(cancelled) {", src)
        # Ветка теперь одна строка: общий шаг закрытия + return. Тело
        # (в том числе обнуление talkDueMs) живёт в endDialogueByPlayer.
        branch = src.split("if(cancelled) {", 1)[1].split("return;", 1)[0]
        self.assertIn("endDialogueByPlayer(", branch)
        # В самой ветке отказа не должно быть взвода очереди на поле.
        self.assertNotIn("s.talkDueMs =", branch)

    def test_ask_player_refused_after_esc(self):
        src = read("bridge_game.cpp")
        # Режиссёр не должен возвращать поле сразу после отказа.
        ask = src.split("void beginAskPlayer(const Command& cmd) {", 1)[1].split("s.playerInput.open(prompt)", 1)[0]
        self.assertIn("nowMs() < s.noTalkUntilMs", ask)
        self.assertIn("player_cancelled", ask)

    def test_closed_dialog_stays_closed_until_ctrl(self):
        src = read("bridge_game.cpp")
        self.assertIn("talkMutedNpc", src)
        # Новый Ctrl по тому же NPC снимает запрет — иначе игрок не сможет
        # заговорить с ним снова вообще.
        hook = src.split("void open(Npc&, Npc& npc, AiOuputPipe*&) {", 1)[1].split("DialogHook& dialogHook()", 1)[0]
        self.assertIn("s.talkMutedNpc.clear()", hook)
        # И по закрытому NPC режиссёр не получает dialog_open.
        self.assertIn("dialog_open не отправляю", hook)

    def test_reply_to_npc_respects_refusal_window(self):
        src = read("bridge_game.cpp")
        self.assertIn("noTalkUntilMs", src)
        # Реплика NPC не взводит поле, пока действует отказ: условие стоит
        # прямо перед взводом `talkDueMs` в `executeSay`.
        self.assertIn("nowMs() >= st().noTalkUntilMs", src)


if __name__ == "__main__":
    unittest.main()
