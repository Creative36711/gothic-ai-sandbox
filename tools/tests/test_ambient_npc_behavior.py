"""Regression checks for ambient NPC greetings and attention.

The opening greeting must remain possible without turning into a modal engine
conversation. Ordinary AI routines also must not make every nearby NPC face the
player; combat, real dialogue, and the one NPC currently greeting are exceptions.
The Windows game smoke is still required to prove the visual behavior.
"""

from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[2]
BRIDGE = (ROOT / "engine/integration/bridge_game.cpp").read_text(encoding="utf-8")
DEV_H = (ROOT / "engine/integration/gothic_ai_dev.h").read_text(encoding="utf-8")
UPSTREAM = (ROOT / "tools/dev/update-upstream.ps1").read_text(encoding="utf-8")


def function_body(source: str, signature: str, next_signature: str) -> str:
    return source.split(signature, 1)[1].split(next_signature, 1)[0]


class AmbientNpcBehaviorTest(unittest.TestCase):
    def test_automatic_greeting_is_non_modal_and_rate_limited(self):
        body = function_body(BRIDGE, "bool npcWantsTalk(Npc& npc)", "bool playerTalk(Npc& npc)")
        self.assertIn("s.ws.sendText(eventFrame(\"dialog_open\"", body)
        self.assertIn("lastAmbientGreetingMs", body)
        self.assertIn("< 15000", body)
        self.assertIn("greetedMs", body)
        self.assertNotIn("aiDialogUntilMs", body)
        self.assertNotIn("inputGuardUntilMs", body)
        self.assertNotIn("talkDueMs", body)

    def test_no_live_bridge_keeps_vanilla_script_dialogues(self):
        body = function_body(BRIDGE, "bool npcWantsTalk(Npc& npc)", "bool playerTalk(Npc& npc)")
        self.assertIn("!s.enabled || !s.ws.connected()", body)
        self.assertIn("return false", body)

    def test_greeting_never_opens_the_player_input_implicitly(self):
        say = function_body(BRIDGE, "const int64_t now = nowMs();\n  if(!st().playerInput.isOpen()", "  st().ws.sendText(commandResult(cmd.cmdId, \"ok\"));")
        self.assertIn("!isAmbientGreeting(id, now)", say)
        ask = function_body(BRIDGE, "void beginAskPlayer(const Command& cmd) {", "void executeSetAttitude(")
        self.assertIn("isAmbientGreeting(npc, nowMs())", ask)
        self.assertIn("приветствие не блокирует управление", ask)

    def test_escape_has_priority_over_the_short_input_guard(self):
        key = function_body(BRIDGE, "bool onWindowKey(Tempest::KeyEvent& e)", "// Отпускание клавиши")
        self.assertLess(key.index("dialogueActive()"), key.index("if(inputCaptured())"))
        self.assertIn("s.inputGuardUntilMs = nowMs() + 200", BRIDGE)
        self.assertIn("s.inputGuardUntilMs = nowMs() + 350", BRIDGE)

    def test_ambient_turn_filter_preserves_dialogue_and_combat(self):
        body = function_body(BRIDGE, "bool allowAmbientNpcTurn(Npc& npc, Npc& target)", "bool takeDialog(")
        self.assertIn("if(!target.isPlayer())", body)
        self.assertIn("npc.isTalk()", body)
        self.assertIn("npc.isAttack()", body)
        self.assertIn("npc.isEnemy(target)", body)
        self.assertIn("isNpcInDialog(npc)", body)
        self.assertIn("isAmbientGreeting", body)
        self.assertIn("bool allowAmbientNpcTurn(Npc& npc, Npc& target);", DEV_H)

    def test_engine_hooks_filter_both_head_and_body_turns(self):
        self.assertIn("Id='ambient_lookat'", UPSTREAM)
        self.assertIn("GameScript::ai_lookatnpc", UPSTREAM)
        self.assertIn("Id='ambient_turn'", UPSTREAM)
        self.assertIn("GameScript::ai_turntonpc", UPSTREAM)
        self.assertGreaterEqual(UPSTREAM.count("GothicAi::allowAmbientNpcTurn"), 2)


if __name__ == "__main__":
    unittest.main()
