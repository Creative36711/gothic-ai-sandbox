"""Тесты индекса NPC: что берём из GOTHIC.DAT и чего в нём нет."""
from __future__ import annotations

import json
import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from tools.npc_index import (  # noqa: E402
    build,
    is_instance_name,
    resolve_candidates,
    to_instance,
)


class TestNames(unittest.TestCase):
    def test_role_names_are_not_npcs(self):
        for name in ("SELF", "OTHER", "VICTIM", "HERO", "NPC", "PLAYER"):
            self.assertFalse(is_instance_name(name), name)

    def test_suffixed_copies_are_not_npcs(self):
        # движок делает копию инстанса под конкретную сцену; это не персонаж
        self.assertFalse(is_instance_name("PC_PSIONIC.SELF"))
        self.assertFalse(is_instance_name("B_AWAKE_STONEGUARDIAN.SLF"))

    def test_real_names(self):
        for name in ("DIEGO", "LEHMAR", "WACHE_01", "AMBUSHER_1013"):
            self.assertTrue(is_instance_name(name), name)

    def test_lowercase_and_cyrillic_rejected(self):
        self.assertFalse(is_instance_name("diego"))
        self.assertFalse(is_instance_name("ДИЕГО"))
        self.assertFalse(is_instance_name(""))

    def test_to_instance_strips_engine_prefix(self):
        self.assertEqual(to_instance("OC_1201_THORUS"), "THORUS")
        self.assertEqual(to_instance("SLD_101_DIEGO"), "DIEGO")
        self.assertEqual(to_instance("PC_PSIONIC.SELF"), "PC_PSIONIC")
        self.assertEqual(to_instance("diego"), "DIEGO")
        self.assertEqual(to_instance(""), "")

    def test_to_instance_keeps_unprefixed(self):
        self.assertEqual(to_instance("DMT_1201"), "DMT_1201")


class TestResolve(unittest.TestCase):
    KNOWN = {"THORUS", "DIEGOOW", "DIEGONW", "DIEGO_DI", "FISK", "DMT_1201"}

    def test_unique_match(self):
        self.assertEqual(resolve_candidates("OC_1201_THORUS", self.KNOWN), ["THORUS"])

    def test_several_world_variants_are_listed_not_guessed(self):
        # один персонаж, три мира: выбор за режиссёром, а не «первым попавшимся»
        found = resolve_candidates("SLD_101_DIEGO", self.KNOWN)
        self.assertEqual(found, ["DIEGONW", "DIEGOOW", "DIEGO_DI"])

    def test_unknown_is_empty(self):
        self.assertEqual(resolve_candidates("OC_9999_NOBODY", self.KNOWN), [])


class TestBuild(unittest.TestCase):
    def test_filters_and_counts(self):
        raw = {"source": "GOTHIC.DAT", "npcs": [
            {"instance": "SELF"},
            {"instance": "PC_PSIONIC.SELF"},
            {"instance": "DIEGO"},
            {"instance": "DIEGO"},          # дубль не должен удвоить счёт
            {"instance": "wache"},
            {"instance": "TOMc"},
        ]}
        index = build(raw)
        self.assertEqual(index["instances"], ["DIEGO"])
        self.assertEqual(index["count"], 1)
        self.assertEqual(index["dropped"], {"role": 1, "suffixed": 1, "malformed": 2})

    def test_says_what_is_missing(self):
        # честность важнее полноты: индекс не притворяется, что знает имена
        index = build({"npcs": []})
        self.assertIn("name", index["fields_unavailable"])
        self.assertIn("guild", index["fields_unavailable"])
        self.assertIn("Daedalus", index["note"])

    def test_empty_raw(self):
        self.assertEqual(build({})["count"], 0)


class TestCommittedIndex(unittest.TestCase):
    """Настоящий индекс из GOTHIC.DAT, лежащий в репозитории."""

    PATH = ROOT / "worlds" / "npc_instances.json"

    @classmethod
    def setUpClass(cls):
        if not cls.PATH.exists():
            raise unittest.SkipTest(f"нет {cls.PATH}")
        cls.index = json.loads(cls.PATH.read_text(encoding="utf-8"))

    def test_shape(self):
        self.assertEqual(self.index["schema_version"], 1)
        self.assertEqual(self.index["kind"], "npc_instances")
        self.assertEqual(self.index["count"], len(self.index["instances"]))

    def test_expected_count(self):
        # 730 инстансов C_NPC в GOTHIC.DAT, из них 416 — сценовые копии,
        # 310 остаются настоящими идентификаторами персонажей
        self.assertEqual(self.index["count"], 310)
        self.assertEqual(self.index["dropped"]["suffixed"], 416)

    def test_sorted_and_unique(self):
        names = self.index["instances"]
        self.assertEqual(names, sorted(names))
        self.assertEqual(len(names), len(set(names)))

    def test_known_people_present(self):
        names = set(self.index["instances"])
        for who in ("DIEGOOW", "LEHMAR", "THORUS", "FISK", "ONAR", "XARDAS"):
            self.assertIn(who, names)

    def test_every_name_is_valid(self):
        for name in self.index["instances"]:
            self.assertTrue(is_instance_name(name), name)


if __name__ == "__main__":
    unittest.main(verbosity=2)
