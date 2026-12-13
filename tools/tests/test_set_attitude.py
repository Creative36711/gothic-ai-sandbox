"""Этап ④: `set_attitude` — второй инструмент, который исполняет движок.

Проверка статическая, как и `test_dialog_cancel.py`: читаем наш слой и
убеждаемся, что инструмент объявлен в трёх местах сразу, а отказы объясняются
причиной. Живую игру тест не поднимает — это делает прогон на ПК.

Почему именно эти три места: `hello` объявляет `capabilities`, `parseCommands`
решает, что вообще доедет до исполнения, `executeCommand` — что случится.
Инструмент в одном из них и не в другом означает ровно то, что уже было 2026-12-12:
режиссёр его зовёт, а движок отвечает `unknown_tool`.

Второй блок — про `FEAR`. Он был в схеме инструмента, но такого состояния в
порте G1 нет (Attitude: HOSTILE/ANGRY/NEUTRAL/FRIENDLY). Модель, которой
предлагают невыполнимое, тратит ход на отказ.
"""

import json
import pathlib
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
ENGINE = ROOT / "engine" / "integration"
TOOLS_JSON = ROOT / "scripts_tools" / "tools.json"


def read(name: str) -> str:
    return (ENGINE / name).read_text(encoding="utf-8")


class SetAttitudeRegisteredTest(unittest.TestCase):
    def test_executed_by_engine(self):
        src = read("bridge_game.cpp")
        self.assertIn('cmd.tool == "set_attitude"', src)
        self.assertIn("void executeSetAttitude(const Command& cmd)", src)

    def test_declared_in_hello(self):
        src = read("bridge_game.cpp")
        hello = src.split("void sendHello()", 1)[1].split("s.helloDone = true", 1)[0]
        self.assertIn('"set_attitude"', hello,
                      "инструмент не попал в capabilities: режиссёр не станет его звать")

    def test_accepted_by_parse_commands(self):
        src = read("bridge_game.cpp")
        self.assertIn('parseCommands(frame, {"npc_say", "ask_player", "set_attitude"})', src)

    def test_rejects_are_explained(self):
        """Отказ обязан нести причину: иначе режиссёр считает команду выполненной."""
        src = read("bridge_game.cpp")
        body = src.split("void executeSetAttitude(const Command& cmd) {", 1)[1]
        body = body.split("void executeCommand(const Command& cmd) {", 1)[0]
        for reason in ("unknown_attitude", "unsupported_target", "unknown_npc", "npc_dead"):
            self.assertIn(reason, body, f"нет объяснения отказа {reason}")
        self.assertIn('sendText(commandResult(cmd.cmdId, "ok"))', body)

    def test_snapshot_reports_real_attitude(self):
        """Отношение в снимке — из движка, а не константа NEUTRAL."""
        src = read("bridge_game.cpp")
        row = src.split("auto npcRow(World& w, const Npc& n) -> NpcRow {", 1)[1].split("return row;", 1)[0]
        self.assertIn("attitudeName(n.attitude())", row)
        self.assertIn("n.isAttack()", row, "бой в снимке должен быть состоянием NPC")


class SetAttitudeSchemaTest(unittest.TestCase):
    def tool(self) -> dict:
        data = json.loads(TOOLS_JSON.read_text(encoding="utf-8"))
        for t in data["tools"]:
            if t["function"]["name"] == "set_attitude":
                return t["function"]
        self.fail("set_attitude нет в tools.json")

    def test_values_exist_in_engine(self):
        """Схема не предлагает модели состояние, которого движок не умеет."""
        enum = self.tool()["parameters"]["properties"]["value"]["enum"]
        self.assertEqual(sorted(enum), ["ANGRY", "FRIEND", "HOSTILE", "NEUTRAL"])
        self.assertNotIn("FEAR", enum)

    def test_target_documented_as_player(self):
        desc = self.tool()["parameters"]["properties"]["target_id"]["description"]
        self.assertIn("PLAYER", desc)

    def test_ask_player_survives_regeneration(self):
        """`ask_player` добавлен в tools.json руками — генератор обязан его знать.

        Пока его не было в `gen_tools.py`, любой прогон стирал инструмент из
        файла, и CI-проверка «tools.json соответствует генератору» расходилась
        с деревом. Регрессия: инструмент есть в файле и в генераторе.
        """
        data = json.loads(TOOLS_JSON.read_text(encoding="utf-8"))
        names = [t["function"]["name"] for t in data["tools"]]
        self.assertIn("ask_player", names)
        gen = (ROOT / "scripts_tools" / "gen_tools.py").read_text(encoding="utf-8")
        self.assertIn('tool("ask_player"', gen)


if __name__ == "__main__":
    unittest.main()
