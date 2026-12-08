"""Тесты разбора `log.txt`: что игра сообщает о себе и как это проверять.

Лог — не наш формат, а вывод движка. Тест держит две вещи: строки
распознаются (`addNpc ... has invalid spawnpoint`), и проверка имени скрипта
против картотеки не путает `SLD_725_SOELDNER` с `SOELDNER`.
"""
from __future__ import annotations

import pathlib
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from tools.world_log import (  # noqa: E402
    check,
    load_instances,
    parse,
    script_to_instance,
)

LOG = """OpenGothic v1.0.3756
addNpc: 7390 (SLD_725_SOELDNER) has invalid spawnpoint (NC_DAM)
addNpc: 7390 (SLD_725_SOELDNER) has invalid spawnpoint (NC_DAM)
addNpc: 6160 (SNAPPER) has invalid spawnpoint (OW_MONSTER_NAVIGATE02)
[zenkit] Accessing member "C_NPC.NAME" without an instance set
unable to load sound fx: WOOD_NIGHT2
[zenkit] detected invalid use of KEYWORD "ani" in "Model" block
not implemented call [WLD_SETOBJECTROUTINE]
"""


class TestParse(unittest.TestCase):
    def test_spawn_errors_are_grouped_with_counts(self):
        facts = parse(LOG)
        pairs = {(e["script_name"], e["waypoint"]): e["occurrences"]
                 for e in facts["spawn_errors"]}
        self.assertEqual(pairs[("SLD_725_SOELDNER", "NC_DAM")], 2)
        self.assertEqual(pairs[("SNAPPER", "OW_MONSTER_NAVIGATE02")], 1)

    def test_instance_id_is_kept(self):
        facts = parse(LOG)
        by_name = {e["script_name"]: e for e in facts["spawn_errors"]}
        self.assertEqual(by_name["SLD_725_SOELDNER"]["instance_id"], 7390)

    def test_other_facts_are_collected(self):
        facts = parse(LOG)
        self.assertEqual(facts["members_without_instance"], ["C_NPC.NAME"])
        self.assertEqual(facts["missing_sounds"], ["WOOD_NIGHT2"])
        self.assertEqual(facts["script_warnings"], [{"keyword": "ani", "block": "Model"}])

    def test_empty_log_is_not_a_crash(self):
        self.assertEqual(parse("")["counts"]["spawn_errors"], 0)


class TestScriptName(unittest.TestCase):
    def test_strips_engine_prefix(self):
        self.assertEqual(script_to_instance("SLD_725_SOELDNER"), "SOELDNER")
        self.assertEqual(script_to_instance("OC_1201_THORUS"), "THORUS")

    def test_keeps_plain_names(self):
        self.assertEqual(script_to_instance("SNAPPER"), "SNAPPER")

    def test_suffix_after_dot_is_dropped(self):
        # без цифрового префикса имя остаётся собой: режем только роль после точки
        self.assertEqual(script_to_instance("PC_PSIONIC.SELF"), "PC_PSIONIC")


class TestCheck(unittest.TestCase):
    def test_variant_form_counts_as_found(self):
        """`SLD_725_SOELDNER` в сейве и `SOELDNER` в индексе — одно лицо."""
        facts = parse("addNpc: 7390 (SLD_725_SOELDNER) has invalid spawnpoint (NC_DAM)\n")
        result = check(facts, {"SLD_725_SOELDNER"}, {"NC_DAM"})
        self.assertEqual(result["unknown_instance"], [])
        self.assertEqual(result["spawn_errors"][0]["instance"], "SOELDNER")

    def test_missing_waypoint_is_reported(self):
        facts = parse("addNpc: 1 (SNAPPER) has invalid spawnpoint (NOPE)\n")
        result = check(facts, {"SNAPPER"}, {"NC_DAM"})
        self.assertEqual(len(result["unknown_waypoint"]), 1)

    def test_missing_instance_is_reported(self):
        facts = parse("addNpc: 1 (TPL_1400_GORNABAR) has invalid spawnpoint (PSI_START)\n")
        result = check(facts, {"DIEGO"}, {"PSI_START"})
        self.assertEqual(len(result["unknown_instance"]), 1)


class TestLoadInstances(unittest.TestCase):
    def test_static_index_format(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = pathlib.Path(tmp) / "idx.json"
            path.write_text('{"instances": ["DIEGO", "LEHMAR"]}', encoding="utf-8")
            self.assertEqual(load_instances(path), {"DIEGO", "LEHMAR"})

    def test_save_catalogue_format(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = pathlib.Path(tmp) / "save.json"
            path.write_text('{"npcs": [{"instances": ["HERO"]}, {"instances": []}]}',
                            encoding="utf-8")
            self.assertEqual(load_instances(path), {"HERO"})


if __name__ == "__main__":
    unittest.main()
