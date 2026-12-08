"""Тесты разбора сейва: NPC и имена инстансов из живого мира.

Зачем такие тесты. Формат `data`/`daedalus` — не наш, он принадлежит движку
(OpenGothic), и меняется вместе с ним. Тест фиксирует ровно то, на что
опирается картотека: порядок полей, кодировку строк и то, что монстры
действительно остаются без имени инстанса. Если апстрим поменяет раскладку,
тест упадёт здесь, а не в режиссёре посреди игры.
"""
from __future__ import annotations

import pathlib
import struct
import sys
import unittest
import zipfile

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from tools.save_npc import parse_npc, instance_map  # noqa: E402

SAVE = ROOT / "google_drive" / "save_slot_0.sav"


def pstr(text: str) -> bytes:
    raw = text.encode("cp1251")
    return struct.pack("<I", len(raw)) + raw


def build_npc_data(*, symbol=700, npc_id=5, name="Диего", guild=8, level=4,
                   wp="NC_DAM", pos=(1.5, 2.5, 3.5)) -> bytes:
    """Собрать `npc/<id>/data` в том же порядке, что `Npc::save`."""
    out = bytearray()
    out += struct.pack("<I", symbol)
    out += struct.pack("<i", npc_id)
    out += pstr(name) + pstr("") + pstr("") + pstr("") + pstr("")
    out += pstr("") + pstr("")                       # slot, effect
    out += struct.pack("<I", 1) + struct.pack("<I", 0)  # type, flags
    out += struct.pack("<8i", *range(8))             # attribute
    out += struct.pack("<5i", *range(5))             # hitchance
    out += struct.pack("<8i", *range(8))             # protection
    out += struct.pack("<8i", *range(8))             # damage
    out += struct.pack("<3i", 2, guild, level)       # damage_type, guild, level
    out += struct.pack("<5I", 0, 0, 0, 0, 0)         # mission
    out += struct.pack("<5i", 3, 0, 6, 0, 0)         # tactic, weapon, voice, pitch, mass
    out += struct.pack("<2I", 7152, 0)               # daily_routine, start_aistate
    out += pstr("")                                  # spawnpoint
    out += struct.pack("<3i", 0, 3, 2000)            # spawn_delay, senses, range
    out += struct.pack("<100i", *([0] * 100))        # aivar
    out += pstr(wp)
    out += struct.pack("<5i", 0, 0, 0, 0, 0)         # exp, exp_next, lp, bsio, no_focus
    out += pstr("hum_body_Naked0") + pstr("Hum_Head_FatBald")
    out += struct.pack("<5i", 13, 1, 0, 0, 0)        # vHead..bdFatness
    out += struct.pack("<5f", *pos, -86.0, 1.1)      # x,y,z,angle,scale
    return bytes(out)


def build_daedalus(symbols: list[tuple[str, int]]) -> bytes:
    """Минимальная таблица символов: INT-шум + инстансы NPC."""
    out = bytearray()
    out += struct.pack("<I", len(symbols) + 2)
    # INT-символ (должен быть пропущен по размеру, а не по значению)
    out += struct.pack("<I", 2) + pstr("SOME_INT") + struct.pack("<I", 2)
    out += struct.pack("<2i", 7, 9)
    # VOID-символ
    out += struct.pack("<I", 0)
    for name, npc_id in symbols:
        out += struct.pack("<I", 7)                  # INSTANCE
        out += struct.pack("<B", 1)                  # вид 1 = NPC
        out += pstr(name) + struct.pack("<I", npc_id)
    return bytes(out)


class TestParseNpc(unittest.TestCase):
    def test_fields_round_trip(self):
        npc = parse_npc(build_npc_data())
        self.assertEqual(npc["symbol_index"], 700)
        self.assertEqual(npc["id"], 5)
        self.assertEqual(npc["name"], "Диего")
        self.assertEqual(npc["guild"], 8)
        self.assertEqual(npc["level"], 4)
        self.assertEqual(npc["wp"], "NC_DAM")
        self.assertEqual(npc["pos"], [1.5, 2.5, 3.5])
        self.assertEqual(npc["body"], "hum_body_Naked0")
        self.assertEqual(npc["head"], "Hum_Head_FatBald")
        self.assertEqual(npc["daily_routine"], 7152)

    def test_all_bytes_consumed(self):
        """Если раскладка разъедется, останутся неиспользованные байты."""
        self.assertEqual(parse_npc(build_npc_data())["trailing_bytes"], 0)

    def test_cyrillic_is_cp1251(self):
        npc = parse_npc(build_npc_data(name="Стражник у ворот"))
        self.assertEqual(npc["name"], "Стражник у ворот")

    def test_truncated_record_is_an_error_not_garbage(self):
        """Обрезанный файл должен падать, а не выдавать мусорные поля."""
        with self.assertRaises((ValueError, struct.error)):
            parse_npc(build_npc_data()[:30])


class TestInstanceMap(unittest.TestCase):
    def test_int_symbols_are_skipped_by_size(self):
        """Регрессия: `pos += 4*u32()` читал позицию до вызова и уводил разбор."""
        m = instance_map(build_daedalus([("DIEGO", 7)]))
        self.assertEqual(m, {"DIEGO": 7})

    def test_several_instances(self):
        m = instance_map(build_daedalus([("HERO", 0), ("THORUS", 12)]))
        self.assertEqual(m, {"HERO": 0, "THORUS": 12})


@unittest.skipUnless(SAVE.exists(), "нет сейва в google_drive/")
class TestRealSave(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.zf = zipfile.ZipFile(SAVE)

    def test_players_and_named_npcs_are_linked(self):
        m = instance_map(self.zf.read("game/daedalus"))
        self.assertEqual(m["HERO"], 0)
        self.assertGreater(len(m), 300)

    def test_monsters_have_names_but_no_instance(self):
        """Монстры спавнятся из мира: имя есть, инстанса в таблице нет."""
        m = instance_map(self.zf.read("game/daedalus"))
        linked = set(m.values())
        ids = [int(n.split("/")[3]) for n in self.zf.namelist()
               if n.startswith("worlds/world.zen/npc/") and n.endswith("/data")]
        without = [i for i in ids if i not in linked]
        self.assertGreater(len(without), 0)
        bodies = [parse_npc(self.zf.read(f"worlds/world.zen/npc/{i}/data"))["body"]
                  for i in without]
        self.assertTrue(any(b.startswith(("Sca_", "Blo_", "Gob_", "Wol_")) for b in bodies))


if __name__ == "__main__":
    unittest.main()
