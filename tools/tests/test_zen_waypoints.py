"""Тесты импорта waypoint'ов: чистые функции, без zenkit и без игровых файлов."""
from __future__ import annotations

import json
import pathlib
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tools.zen_waypoints import (  # noqa: E402
    SCHEMA_VERSION,
    build_index,
    build_lookup,
    kind_of,
    nearest,
    normalize,
    world_name_of,
)

# Обрезок настоящего дампа: имена и координаты в сантиметрах, `fp` — freepoint.
RAW = {
    "world": "WORLD.ZEN",
    "waypoints": [
        {"name": "OC_GATE_GUARD", "pos": [100.0, 250.5, -300.0], "fp": False},
        {"name": "OC_MARKET_01", "pos": [140.0, 251.0, -260.0], "fp": False},
        {"name": "OCC_BARONS_GREATHALL", "pos": [900.0, 1200.0, 40.0], "fp": False},
        {"name": "PSI_STEGESIDE_01", "pos": [2000.0, 10.0, 1500.0], "fp": False},
        {"name": "FP_FREEPOINT_01", "pos": [120.0, 250.0, -290.0], "fp": True},
    ],
    "edges": [[0, 1], [1, 4], [2, 3], [99, 0]],
}


class TestNames(unittest.TestCase):
    def test_world_name_from_any_path(self):
        self.assertEqual(world_name_of("C:/Games/Gothic/Data/WORLD.ZEN"), "WORLD.ZEN")
        self.assertEqual(world_name_of(r"C:\Games\Gothic II\Data\NewWorld.zen"), "NEWWORLD.ZEN")
        self.assertEqual(world_name_of("addonworld.zen"), "ADDONWORLD.ZEN")

    def test_normalize(self):
        self.assertEqual(normalize("  oc_gate  "), "OC_GATE")

    def test_kind_heuristics(self):
        self.assertEqual(kind_of("OC_GATE_GUARD"), "old_camp")
        self.assertEqual(kind_of("OCC_BARONS_GREATHALL"), "castle")
        self.assertEqual(kind_of("PSI_STEGESIDE_01"), "swamp_camp")
        self.assertEqual(kind_of("FP_FREEPOINT_01"), "freepoint")
        self.assertEqual(kind_of("WHATEVER_01"), "unknown")


class TestBuildIndex(unittest.TestCase):
    def setUp(self):
        self.index = build_index("WORLD.ZEN", RAW["waypoints"], RAW["edges"])

    def test_schema_and_count(self):
        self.assertEqual(self.index["schema_version"], SCHEMA_VERSION)
        self.assertEqual(self.index["world_name"], "WORLD.ZEN")
        self.assertEqual(self.index["waypoint_count"], 5)
        self.assertEqual(len(self.index["waypoints"]), 5)

    def test_names_upper_and_positions_rounded(self):
        first = self.index["waypoints"][0]
        self.assertEqual(first["name"], "OC_GATE_GUARD")
        self.assertEqual(first["pos"], [100.0, 250.5, -300.0])
        self.assertFalse(first["freepoint"])

    def test_freepoint_flag(self):
        fp = next(w for w in self.index["waypoints"] if w["name"] == "FP_FREEPOINT_01")
        self.assertTrue(fp["freepoint"])

    def test_edges_keep_only_valid_links(self):
        # ребро 99 → 0 указывает в пустоту и должно быть отброшено
        self.assertEqual(self.index["link_count"], 3)
        self.assertEqual(self.index["links"], [[0, 1], [1, 4], [2, 3]])

    def test_duplicate_names_collapse_and_are_reported(self):
        index = build_index(
            "WORLD.ZEN",
            [
                {"name": "OC_A", "pos": [0, 0, 0]},
                {"name": "oc_a", "pos": [1, 1, 1]},
            ],
        )
        self.assertEqual(index["waypoint_count"], 1)
        self.assertEqual(index["collisions"], ["OC_A"])
        self.assertEqual(index["waypoints"][0]["pos"], [0.0, 0.0, 0.0])

    def test_world_name_must_be_zen(self):
        with self.assertRaises(ValueError):
            build_index("worlds.vdf", [])
        with self.assertRaises(ValueError):
            build_index("", [])

    def test_positions_accept_dicts_and_reject_bad_length(self):
        index = build_index("WORLD.ZEN", [{"name": "X_1", "pos": {"x": 1, "y": 2, "z": 3}}])
        self.assertEqual(index["waypoints"][0]["pos"], [1.0, 2.0, 3.0])
        with self.assertRaises(ValueError):
            build_index("WORLD.ZEN", [{"name": "X_2", "pos": [1, 2]}])

    def test_no_edges_means_no_links(self):
        index = build_index("NEWWORLD.ZEN", RAW["waypoints"])
        self.assertEqual(index["link_count"], 0)
        self.assertEqual(index["links"], [])


class TestLookup(unittest.TestCase):
    def setUp(self):
        self.index = build_index("WORLD.ZEN", RAW["waypoints"], RAW["edges"])
        self.lookup = build_lookup(self.index)

    def test_keyed_by_world_and_waypoint(self):
        self.assertIn(("WORLD.ZEN", "OC_GATE_GUARD"), self.lookup)
        self.assertNotIn(("NEWWORLD.ZEN", "OC_GATE_GUARD"), self.lookup)

    def test_same_name_in_two_worlds_does_not_clash(self):
        other = build_index("NEWWORLD.ZEN", [{"name": "OC_GATE_GUARD", "pos": [5, 5, 5]}])
        both = {**self.lookup, **build_lookup(other)}
        self.assertEqual(both[("WORLD.ZEN", "OC_GATE_GUARD")]["pos"], [100.0, 250.5, -300.0])
        self.assertEqual(both[("NEWWORLD.ZEN", "OC_GATE_GUARD")]["pos"], [5.0, 5.0, 5.0])
        self.assertEqual(len(both), 6)

    def test_nearest_from_player_position(self):
        hits = nearest(self.index, [125.0, 250.0, -295.0], limit=2)
        self.assertEqual(hits[0]["name"], "FP_FREEPOINT_01")
        self.assertEqual(hits[1]["name"], "OC_GATE_GUARD")
        self.assertLess(hits[0]["distance"], hits[1]["distance"])
        # sqrt(5² + 0² + 5²) = 7.07 см
        self.assertAlmostEqual(hits[0]["distance"], 7.07, places=1)

    def test_nearest_limit_is_never_zero(self):
        self.assertEqual(len(nearest(self.index, [0, 0, 0], limit=0)), 1)


class TestWrittenFile(unittest.TestCase):
    def test_write_and_read_back(self):
        from tools.zen_waypoints import write_index

        index = build_index("WORLD.ZEN", RAW["waypoints"], RAW["edges"])
        with tempfile.TemporaryDirectory() as tmp:
            out = write_index(index, str(pathlib.Path(tmp) / "valley" / "waypoints.json"))
            self.assertTrue(out.exists())
            text = out.read_text(encoding="utf-8")
            self.assertNotIn("\r\n", text)  # диффы не должны зависеть от ОС
            back = json.loads(text)
            self.assertEqual(back, index)


class TestRealCard(unittest.TestCase):
    """Картотека, импортированная из настоящего WORLD.ZEN, должна оставаться валидной."""

    CARD = ROOT.parent / "worlds" / "valley_of_mines" / "waypoints.json"

    def setUp(self):
        if not self.CARD.exists():
            self.skipTest(f"нет картотеки {self.CARD}")
        self.card = json.loads(self.CARD.read_text(encoding="utf-8"))

    def test_world_key(self):
        self.assertEqual(self.card["world_name"], "WORLD.ZEN")
        self.assertEqual(self.card["schema_version"], SCHEMA_VERSION)

    def test_counts_match(self):
        self.assertEqual(self.card["waypoint_count"], len(self.card["waypoints"]))
        self.assertGreater(self.card["waypoint_count"], 300)

    def test_positions_are_world_scale(self):
        # координаты в сантиметрах: долина ≈ километр в поперечнике
        for wp in self.card["waypoints"]:
            for value in wp["pos"]:
                self.assertLess(abs(value), 100_000, wp["name"])

    def test_names_unique_and_upper(self):
        names = [wp["name"] for wp in self.card["waypoints"]]
        self.assertEqual(len(names), len(set(names)))
        self.assertTrue(all(n == n.upper() for n in names))

    def test_landmarks_present(self):
        names = {wp["name"] for wp in self.card["waypoints"]}
        for expected in ("GAME_START", "CASTLE", "OW_SLEEPERENTRANCE", "PSI_TEMPLE_ENTRANCE_LEFT"):
            self.assertIn(expected, names)

    def test_no_path_noise(self):
        for wp in self.card["waypoints"]:
            self.assertNotIn("PATH", wp["name"])
            self.assertNotIn("SPAWN", wp["name"])

    def test_lookup_is_keyed_by_world_and_name(self):
        lookup = build_lookup(self.card)
        hit = lookup[("WORLD.ZEN", "GAME_START")]
        self.assertEqual(len(hit["pos"]), 3)
        self.assertNotIn(("NEWWORLD.ZEN", "GAME_START"), lookup)

    def test_nearest_from_castle(self):
        castle = next(wp for wp in self.card["waypoints"] if wp["name"] == "CASTLE")
        hits = nearest(self.card, castle["pos"], limit=1)
        self.assertEqual(hits[0]["name"], "CASTLE")
        self.assertEqual(hits[0]["distance"], 0)


class TestTerseDump(unittest.TestCase):
    """terse-дамп (`ИМЯ|x|y|z`) — способ перегнать waynet через узкий канал."""

    def test_parse_terse(self):
        from tools.zen_waypoints import load_raw

        with tempfile.TemporaryDirectory() as tmp:
            path = pathlib.Path(tmp) / "dump.txt"
            path.write_text("OC_GATE|1|2|3\nPSI_SMIT|4.5|-6|7|1\n", encoding="utf-8")
            raw = load_raw(str(path))
        self.assertEqual([p["name"] for p in raw["waypoints"]], ["OC_GATE", "PSI_SMIT"])
        self.assertEqual(raw["waypoints"][0]["pos"], [1.0, 2.0, 3.0])
        self.assertFalse(raw["waypoints"][0]["fp"])
        self.assertTrue(raw["waypoints"][1]["fp"])

    def test_broken_line_is_loud(self):
        from tools.zen_waypoints import load_raw

        with tempfile.TemporaryDirectory() as tmp:
            path = pathlib.Path(tmp) / "dump.txt"
            path.write_text("OC_GATE|1|2\n", encoding="utf-8")
            with self.assertRaises(SystemExit):
                load_raw(str(path))


if __name__ == "__main__":
    unittest.main(verbosity=2)
