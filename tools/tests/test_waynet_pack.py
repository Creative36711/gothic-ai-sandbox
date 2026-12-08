"""Тесты упаковки waynet: без ZenKit, без игровых файлов, но с реальным пакетом."""
from __future__ import annotations

import gzip
import pathlib
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tools.waynet_pack import (  # noqa: E402
    FORMAT_VERSION,
    find_point,
    load,
    pack,
    parse,
    route,
    save,
)

POINTS = [
    {"name": "OC_GATE", "pos": [0.0, 0.0, 0.0], "fp": False},
    {"name": "OC_MARKET", "pos": [100.0, 0.0, 0.0], "fp": False},
    {"name": "OC_SMITH", "pos": [200.0, 0.0, 0.0], "fp": False},
    {"name": "OW_FAR", "pos": [9000.0, 0.0, 9000.0], "fp": True},
]
EDGES = [[0, 1], [1, 2]]  # OW_FAR намеренно отрезан


class TestFormat(unittest.TestCase):
    def test_round_trip(self):
        text = pack(POINTS, EDGES)
        back = parse(text)
        self.assertEqual(back["version"], FORMAT_VERSION)
        self.assertEqual(back["edges"], EDGES)
        self.assertEqual([p["name"] for p in back["points"]], [p["name"] for p in POINTS])
        self.assertEqual(back["points"][3]["pos"], [9000.0, 0.0, 9000.0])
        self.assertTrue(back["points"][3]["fp"])
        self.assertFalse(back["points"][0]["fp"])

    def test_pack_is_text_with_separator(self):
        text = pack(POINTS, EDGES)
        self.assertIn("--", text.splitlines())
        self.assertTrue(text.endswith("\n"))

    def test_save_is_byte_reproducible(self):
        with tempfile.TemporaryDirectory() as tmp:
            a = pathlib.Path(tmp) / "a.txt.gz"
            b = pathlib.Path(tmp) / "b.txt.gz"
            save(POINTS, EDGES, a)
            save(POINTS, EDGES, b)
            self.assertEqual(a.read_bytes(), b.read_bytes())
            # mtime=0 во внутреннем заголовке gzip — дата не влияет на байты
            raw = gzip.decompress(a.read_bytes())
            self.assertIn(b"OC_GATE", raw)

    def test_self_loops_and_duplicates_are_dropped(self):
        text = pack(POINTS, [[0, 1], [1, 0], [2, 2], [1, 2]])
        back = parse(text)
        self.assertEqual(back["edges"], [[0, 1], [1, 2]])

    def test_edges_are_ordered(self):
        back = parse(pack(POINTS, [[2, 0]]))
        self.assertEqual(back["edges"], [[0, 2]])

    def test_broken_line_is_loud(self):
        with self.assertRaises(SystemExit):
            parse("OC_GATE|1|2\n")


class TestRoute(unittest.TestCase):
    def setUp(self):
        self.net = parse(pack(POINTS, EDGES))

    def test_direct_path(self):
        self.assertEqual(route(self.net, "OC_GATE", "OC_SMITH"), ["OC_GATE", "OC_MARKET", "OC_SMITH"])

    def test_reverse_path_is_symmetric(self):
        self.assertEqual(route(self.net, "OC_SMITH", "OC_GATE"), ["OC_SMITH", "OC_MARKET", "OC_GATE"])

    def test_same_point(self):
        self.assertEqual(route(self.net, "OC_GATE", "OC_GATE"), ["OC_GATE"])

    def test_case_insensitive(self):
        self.assertEqual(route(self.net, "oc_gate", "oc_market"), ["OC_GATE", "OC_MARKET"])

    def test_disconnected_returns_none(self):
        self.assertIsNone(route(self.net, "OC_GATE", "OW_FAR"))

    def test_unknown_point_returns_none(self):
        self.assertIsNone(route(self.net, "OC_GATE", "NOT_THERE"))


class TestFindPoint(unittest.TestCase):
    def setUp(self):
        self.net = parse(pack(POINTS, EDGES))

    def test_exact(self):
        self.assertEqual(find_point(self.net, "oc_gate")["name"], "OC_GATE")

    def test_unique_prefix(self):
        self.assertEqual(find_point(self.net, "OW_F")["name"], "OW_FAR")

    def test_ambiguous_prefix_lists_matches(self):
        found = find_point(self.net, "OC_")
        self.assertTrue(found.get("ambiguous"))
        self.assertEqual(found["matches"], ["OC_GATE", "OC_MARKET", "OC_SMITH"])

    def test_unknown(self):
        self.assertIsNone(find_point(self.net, "NOT_THERE"))


class TestRealPack(unittest.TestCase):
    """Настоящая топология Долины: 2784 точки, 3500 рёбер."""

    PACK = ROOT.parent / "worlds" / "valley_of_mines" / "waynet.txt.gz"

    def setUp(self):
        if not self.PACK.exists():
            self.skipTest(f"нет пакета {self.PACK}")
        self.net = load(self.PACK)

    def test_shape(self):
        self.assertEqual(len(self.net["points"]), 2784)
        # в исходном waynet 3500 рёбер, после чистки (самопетли + дубли) — 3486
        self.assertEqual(len(self.net["edges"]), 3486)

    def test_size_is_sane(self):
        # полный waynet должен оставаться меньше сотни килобайт: иначе его
        # незачем паковывать
        self.assertLess(self.PACK.stat().st_size, 100_000)

    def test_edges_are_clean(self):
        seen = set()
        for a, b in self.net["edges"]:
            self.assertNotEqual(a, b)
            key = (a, b) if a < b else (b, a)
            self.assertNotIn(key, seen)
            seen.add(key)

    def test_edges_point_inside_range(self):
        n = len(self.net["points"])
        for a, b in self.net["edges"]:
            self.assertTrue(0 <= a < n and 0 <= b < n, (a, b))
            self.assertNotEqual(a, b)

    def test_real_route_start_to_castle(self):
        path = route(self.net, "GAME_START", "CASTLE")
        self.assertIsNotNone(path)
        self.assertEqual(path[0], "GAME_START")
        self.assertEqual(path[-1], "CASTLE")
        self.assertGreater(len(path), 50)
        # старт на побережье, замок — в глубине: маршрут обязан пройти ворота
        self.assertTrue(any("OC" in step for step in path))

    def test_no_route_to_nonexistent(self):
        self.assertIsNone(route(self.net, "GAME_START", "OW_SLEEPERENTRANCE_NOPE"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
