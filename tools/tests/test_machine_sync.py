"""Схема «разработка на рабочем ПК, игра на личном» — логика, без Windows."""
from __future__ import annotations

import json
import pathlib
import tempfile
import unittest

from tools import machine_sync


def make_install(tmp: pathlib.Path, *, scale: str = "1", mods=("G1_Scripts.mod",),
                 pc: str = "DESKTOP-A") -> pathlib.Path:
    game = tmp / "game"
    (game / "System").mkdir(parents=True, exist_ok=True)
    (game / "Data" / "modvdf").mkdir(parents=True, exist_ok=True)
    (game / "System" / "Gothic.INI").write_bytes(
        ("[GAME]\r\nscaleVideos=" + scale + "\r\n[INTERNAL]\r\n"
         f"idComputerName={pc}\r\nvidResIndex=1\r\n").encode("cp1251"))
    (game / "System" / "Port.ini").write_text("SETTINGS\nVersion=0.8\n", encoding="utf-8")
    for m in mods:
        (game / "Data" / "modvdf" / m).write_bytes(b"x" * 10)
    return game


class Fingerprint(unittest.TestCase):
    def test_reads_mods_and_ini(self):
        with tempfile.TemporaryDirectory() as d:
            game = make_install(pathlib.Path(d))
            fp = machine_sync.fingerprint(game)
            self.assertEqual(list(fp["mods"]), ["G1_Scripts.mod"])
            self.assertEqual(fp["ini"]["GAME/scaleVideos"], "1")
            self.assertEqual(fp["missing"], [])

    def test_missing_game_is_not_a_crash(self):
        with tempfile.TemporaryDirectory() as d:
            fp = machine_sync.fingerprint(pathlib.Path(d) / "nope")
            self.assertIn("System/Gothic.INI", fp["missing"])

    def test_ini_reader_is_section_aware_and_skips_comments(self):
        with tempfile.TemporaryDirectory() as d:
            p = pathlib.Path(d) / "a.ini"
            p.write_bytes(b"; scaleVideos=9\r\n[A]\r\nk=1\r\n[B]\r\nk=2\r\n")
            vals = machine_sync.read_ini_keys(p)
            self.assertEqual(vals, {"A/k": "1", "B/k": "2"})


class Compare(unittest.TestCase):
    """Главное: отличия делятся на «личное» и «влияет на игру»."""

    def _two(self, a_scale="1", b_scale="1", b_mods=("G1_Scripts.mod",)):
        tmp_a = tempfile.TemporaryDirectory()
        tmp_b = tempfile.TemporaryDirectory()
        self.addCleanup(tmp_a.cleanup)
        self.addCleanup(tmp_b.cleanup)
        a = machine_sync.fingerprint(make_install(pathlib.Path(tmp_a.name),
                                                  scale=a_scale, pc="PC-A"))
        b = machine_sync.fingerprint(make_install(pathlib.Path(tmp_b.name),
                                                  scale=b_scale, mods=b_mods, pc="PC-B"))
        return machine_sync.compare(a, b)

    def test_scale_videos_is_behaviour_not_personal(self):
        diff = self._two(a_scale="-1")
        self.assertTrue(any("scaleVideos" in x for x in diff["behaviour"]))
        self.assertFalse(any("scaleVideos" in x for x in diff["personal"]))

    def test_computer_name_is_personal_and_not_alarming(self):
        diff = self._two()
        self.assertTrue(any("idComputerName" in x for x in diff["personal"]))
        self.assertEqual(diff["behaviour"], [])

    def test_extra_mod_is_reported(self):
        diff = self._two(b_mods=("G1_Scripts.mod", "G1_Worlds.mod"))
        self.assertTrue(any("G1_Worlds.mod" in x for x in diff["mods"]))

    def test_identical_installs_have_no_behaviour_diff(self):
        diff = self._two()
        self.assertEqual(diff["behaviour"], [])
        self.assertEqual(diff["exe"], [])


class PullPlan(unittest.TestCase):
    def test_clean_and_up_to_date_is_silent(self):
        state = {"behind": 3, "ahead": 0, "dirty": False, "error": ""}
        self.assertEqual(machine_sync.pull_plan(state), [])

    def test_dirty_tree_is_warned(self):
        warns = machine_sync.pull_plan({"dirty": True, "ahead": 0, "error": ""})
        self.assertTrue(any("незакоммиченные" in w for w in warns))

    def test_diverged_branch_is_warned(self):
        warns = machine_sync.pull_plan({"dirty": False, "ahead": 2, "error": ""})
        self.assertTrue(any("ушла вперёд" in w for w in warns))

    def test_no_upstream_is_warned(self):
        warns = machine_sync.pull_plan({"error": "у ветки нет upstream"})
        self.assertTrue(any("upstream" in w for w in warns))

    def test_install_without_mods_is_warned(self):
        warns = machine_sync.pull_plan({"dirty": False, "ahead": 0, "error": ""},
                                       {"mods": {}, "missing": []})
        self.assertTrue(any("ванильной" in w for w in warns))


class Cli(unittest.TestCase):
    def test_state_json_roundtrip_and_compare(self):
        with tempfile.TemporaryDirectory() as d:
            game = make_install(pathlib.Path(d))
            out = pathlib.Path(d) / "fp.json"
            self.assertEqual(machine_sync.main(["state", "--game", str(game),
                                                "--json", str(out)]), 0)
            payload = json.loads(out.read_text(encoding="utf-8"))
            self.assertIn("install", payload)
            self.assertIn("git", payload)
            # сравнение файла с самим собой: ни одного отличия в поведении
            self.assertEqual(machine_sync.main(["compare", str(out), str(out)]), 0)
