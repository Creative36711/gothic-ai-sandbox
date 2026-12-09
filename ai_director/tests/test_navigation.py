"""Тесты навигации: граф проходимости без игровых файлов (кроме упакованного waynet)."""
from __future__ import annotations

import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from ai_director.navigation import Navigation, WayNet  # noqa: E402

TEXT = """# waynet v1
OC_GATE|0|0|0|0
OC_MARKET|100|0|0|0
OC_SMITH|200|0|0|0
OW_FAR|9000|0|9000|1
--
0 1
1 2
"""


def tiny() -> WayNet:
    return WayNet.from_text(TEXT, "WORLD.ZEN")


class TestWayNet(unittest.TestCase):
    def test_parse(self):
        net = tiny()
        self.assertEqual(len(net), 4)
        self.assertEqual(len(net.edges), 2)
        self.assertTrue(net.points[3].freepoint)
        self.assertEqual(net.points[0].pos, (0.0, 0.0, 0.0))

    def test_world_is_upper(self):
        self.assertEqual(WayNet.from_text(TEXT, "world.zen").world, "WORLD.ZEN")

    def test_lookup_is_case_insensitive(self):
        net = tiny()
        self.assertTrue(net.has(" oc_gate "))
        self.assertEqual(net.point("oc_market").name, "OC_MARKET")
        self.assertIsNone(net.point("НЕТ"))

    def test_neighbours(self):
        net = tiny()
        self.assertEqual([p.name for p in net.neighbours("OC_MARKET")], ["OC_GATE", "OC_SMITH"])
        self.assertEqual([p.name for p in net.neighbours("OC_SMITH")], ["OC_MARKET"])
        self.assertEqual(net.neighbours("OW_FAR"), [])

    def test_route(self):
        net = tiny()
        self.assertEqual(net.route("OC_GATE", "OC_SMITH"), ["OC_GATE", "OC_MARKET", "OC_SMITH"])
        self.assertEqual(net.route("oc_smith", "oc_gate"), ["OC_SMITH", "OC_MARKET", "OC_GATE"])
        self.assertEqual(net.route("OC_GATE", "OC_GATE"), ["OC_GATE"])

    def test_no_route(self):
        net = tiny()
        self.assertIsNone(net.route("OC_GATE", "OW_FAR"))
        self.assertIsNone(net.route("OC_GATE", "НЕТ"))

    def test_reachable_is_a_component(self):
        net = tiny()
        self.assertEqual(net.reachable("OC_GATE"), {"OC_GATE", "OC_MARKET", "OC_SMITH"})
        self.assertEqual(net.reachable("OW_FAR"), {"OW_FAR"})
        self.assertEqual(net.reachable("НЕТ"), set())

    def test_broken_line_is_loud(self):
        with self.assertRaises(ValueError):
            WayNet.from_text("OC_GATE|1|2\n", "WORLD.ZEN")


class TestNavigation(unittest.TestCase):
    def test_multi_world(self):
        nav = Navigation()
        nav.add(WayNet.from_text(TEXT, "WORLD.ZEN"))
        nav.add(WayNet.from_text("NW_CITY|0|0|0|0\n", "NEWWORLD.ZEN"))
        self.assertEqual(len(nav.worlds), 2)
        self.assertEqual(nav.summary()["NEWWORLD.ZEN"]["points"], 1)
        self.assertIsNone(nav.route("NEWWORLD.ZEN", "NW_CITY", "OC_GATE"))
        self.assertIsNone(nav.route("НЕТ_МИРА", "NW_CITY", "NW_CITY"))

    def test_get_is_case_insensitive(self):
        nav = Navigation()
        nav.add(WayNet.from_text(TEXT, "WORLD.ZEN"))
        self.assertIsNotNone(nav.get("world.zen"))
        self.assertIsNone(nav.get("ADDONWORLD.ZEN"))


class TestRealWorld(unittest.TestCase):
    """Настоящий waynet Долины, упакованный в репозиторий."""

    PACK = ROOT / "worlds" / "valley_of_mines" / "waynet.txt.gz"

    @classmethod
    def setUpClass(cls):
        if not cls.PACK.exists():
            raise unittest.SkipTest(f"нет пакета {cls.PACK}")
        cls.nav = Navigation()
        cls.net = cls.nav.load_file(cls.PACK, "WORLD.ZEN")

    def test_size(self):
        self.assertEqual(len(self.net), 2784)
        self.assertEqual(len(self.net.edges), 3486)

    def test_landmarks_exist(self):
        for name in ("GAME_START", "CASTLE", "NC_ENTRANCE_WP", "PSI_START"):
            self.assertTrue(self.net.has(name), name)

    def test_route_start_to_castle_goes_through_colony(self):
        route = self.nav.route("WORLD.ZEN", "GAME_START", "CASTLE")
        self.assertIsNotNone(route)
        self.assertEqual(route[0], "GAME_START")
        self.assertEqual(route[-1], "CASTLE")
        self.assertGreater(len(route), 50)
        # маршрут обязан пройти через Старый лагерь, а не по прямой
        self.assertTrue(any(step.startswith("OC_ROUND") for step in route))

    def test_every_hop_is_a_real_edge(self):
        route = self.nav.route("WORLD.ZEN", "GAME_START", "PSI_TEMPLE_ENTRANCE_LEFT")
        self.assertIsNotNone(route)
        graph = {}
        for a, b in self.net.edges:
            graph.setdefault(a, set()).add(b)
            graph.setdefault(b, set()).add(a)
        index = {p.name: i for i, p in enumerate(self.net.points)}
        for left, right in zip(route, route[1:]):
            self.assertIn(index[right], graph[index[left]], (left, right))

    def test_route_is_reversible_in_length(self):
        # waynet — не дерево: рёбер (3486) больше, чем точек минус один, значит
        # есть циклы и несколько равных по длине маршрутов. Поэтому сравниваем
        # длину и концы, а не порядок обхода: он зависит от порядка рёбер.
        forward = self.nav.route("WORLD.ZEN", "NC_ENTRANCE_WP", "PSI_START")
        backward = self.nav.route("WORLD.ZEN", "PSI_START", "NC_ENTRANCE_WP")
        self.assertEqual(len(forward), len(backward))
        self.assertEqual(forward[0], backward[-1])
        self.assertEqual(forward[-1], backward[0])

    def test_unreachable_unknown_point(self):
        self.assertIsNone(self.nav.route("WORLD.ZEN", "GAME_START", "OW_SLEEPERENTRANCE_NOPE"))


class TestAllLocationsLoaded(unittest.TestCase):
    """load_dir обязан подобрать все три мира — и Долину, и Хоринис, и аддон."""

    @classmethod
    def setUpClass(cls):
        cls.nav = Navigation.load_dir(ROOT / "worlds")

    def test_three_worlds(self):
        self.assertEqual(sorted(self.nav.worlds), ["ADDONWORLD.ZEN", "NEWWORLD.ZEN", "WORLD.ZEN"])

    def test_sizes(self):
        # цифры из настоящих .ZEN: так тест заметит и порчу пака, и подмену мира
        want = {"WORLD.ZEN": (2784, 3486), "NEWWORLD.ZEN": (2792, 3202),
                "ADDONWORLD.ZEN": (1510, 1712)}
        for world, (points, edges) in want.items():
            net = self.nav.get(world)
            self.assertEqual((len(net), len(net.edges)), (points, edges), world)

    def test_missing_dir_is_empty_not_crash(self):
        self.assertEqual(len(Navigation.load_dir(ROOT / "нет-такого").worlds), 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
