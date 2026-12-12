"""Тесты ядра без сети и без ключей:  python -m unittest discover ai_director/tests"""
from __future__ import annotations

import json
import pathlib
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from ai_director.bridge import Bridge, slot_for  # noqa: E402
from ai_director.director import Director, load_tools_spec  # noqa: E402
from ai_director.llm import (ChatClient, FailoverLlm, LlmReply, ScriptedLlm, Usage,  # noqa: E402
                             build_client, build_system_prompt)
from ai_director.memory import HashingEmbedder, Memory  # noqa: E402
from ai_director.models import Event, ToolCall, WorldSnapshot  # noqa: E402
from ai_director.navigation import Navigation, WayNet  # noqa: E402
from ai_director.presets import DEFAULT_PRESETS, load_routing  # noqa: E402
from ai_director.simulator import make_snapshot, seed  # noqa: E402
from ai_director.tts import TtsEngine, cache_key, normalize, split_sentences  # noqa: E402
from ai_director.validator import Validator  # noqa: E402
from ai_director.worldstate import WorldStateStore  # noqa: E402


def fresh_store() -> WorldStateStore:
    tmp = tempfile.NamedTemporaryFile(suffix=".sqlite3", delete=False)
    tmp.close()
    store = WorldStateStore(tmp.name)
    seed(store)
    return store


class TestTools(unittest.TestCase):
    def test_tools_file_is_valid(self):
        tools = load_tools_spec()
        self.assertGreaterEqual(len(tools), 30, "должно быть 30+ примитивов")
        names = [t["function"]["name"] for t in tools]
        self.assertEqual(len(names), len(set(names)))
        for t in tools:
            fn = t["function"]
            self.assertTrue(fn["description"], f"{fn['name']}: без описания")
            self.assertEqual(fn["parameters"]["type"], "object")

    def test_write_tools_declare_writes(self):
        payload = json.loads((ROOT / "scripts_tools" / "tools.json").read_text(encoding="utf-8"))
        by_name = {t["function"]["name"]: t for t in payload["tools"]}
        self.assertFalse(by_name["log_thought"]["x-writes-world"])
        self.assertTrue(by_name["npc_say"]["x-writes-world"])


class TestMultiLocation(unittest.TestCase):
    def test_worlds_are_composite_keys(self):
        store = fresh_store()
        store.add_waypoint("NEWWORLD.ZEN", "NW_CITY_ENTRANCE")
        self.assertTrue(store.has_waypoint("NEWWORLD.ZEN", "NW_CITY_ENTRANCE"))
        self.assertFalse(store.has_waypoint("WORLD.ZEN", "NW_CITY_ENTRANCE"))
        names = [w["world_name"] for w in store.worlds()]
        self.assertIn("WORLD.ZEN", names)
        self.assertIn("ADDONWORLD.ZEN", names)

    def test_snapshot_tracks_active_world(self):
        store = fresh_store()
        raw = {"type": "world_snapshot", "world_name": "NEWWORLD.ZEN", "seq": 7, "game_time": 480,
               "player": {"npc_id": "PLAYER", "name": "K", "hp": 50, "pos": [1, 2, 3]},
               "npcs_nearby": [{"npc_id": "NPC:1", "display_name": "Стражник", "pos": [2, 2, 3]}]}
        store.apply_snapshot(WorldSnapshot.from_raw(raw))
        self.assertEqual(store.active_world(), "NEWWORLD.ZEN")
        self.assertIsNotNone(store.npc("NPC:1", "NEWWORLD.ZEN"))
        # тот же npc_id в другом мире — другая запись
        self.assertIsNone(store.npc("NPC:1", "ADDONWORLD.ZEN"))


class TestValidator(unittest.TestCase):
    def setUp(self):
        self.store = fresh_store()
        self.v = Validator(self.store)

    def test_rejects_unknown_npc(self):
        r = self.v.validate(ToolCall("c1", "npc_say", {"npc_id": "NPC:9999", "text": "эй"}), world_name="WORLD.ZEN")
        self.assertFalse(r.ok)
        self.assertEqual(r.reason, "unknown_npc")

    def test_rejects_dead_npc(self):
        self.store.db.execute("UPDATE npcs SET is_dead=1 WHERE npc_id='NPC:2211'")
        self.store.db.commit()
        r = self.v.validate(ToolCall("c2", "npc_say", {"npc_id": "NPC:2211", "text": "эй"}), world_name="WORLD.ZEN")
        self.assertFalse(r.ok)
        self.assertEqual(r.reason, "npc_dead")

    def test_rejects_out_of_range(self):
        self.store.db.execute("UPDATE npcs SET x=5000, y=5000 WHERE npc_id='NPC:2211'")
        self.store.db.commit()
        snap = self.store.snapshot("WORLD.ZEN")
        snap.npcs["NPC:2211"].pos.x = 5000
        r = self.v.validate(ToolCall("c3", "npc_say", {"npc_id": "NPC:2211", "text": "эй"}), world_name="WORLD.ZEN")
        self.assertFalse(r.ok)
        self.assertEqual(r.reason, "out_of_range")

    def test_rejects_player_as_speaker(self):
        """Живой прогон 2026-12-09: модель сказала реплику от лица героя.

        Событие `session_started`, настоящая модель через шлюз без ключа,
        вызов `npc_say {"npc_id": "NPC:0"}`. Валидатор пропустил: NPC:0 есть
        в таблице, жив, рядом. Реплика ушла от игрока и растворилась —
        со стороны выглядело как «режиссёр молчит».
        """
        snap = self.store.snapshot("WORLD.ZEN")
        player_id = snap.player_id
        self.assertTrue(player_id, "в снимке должен быть id игрока")
        r = self.v.validate(ToolCall("c8", "npc_say", {"npc_id": player_id, "text": "эй"}),
                            world_name="WORLD.ZEN")
        self.assertFalse(r.ok)
        self.assertEqual(r.reason, "speaker_is_player")

    def test_player_is_not_speaker_for_emote(self):
        snap = self.store.snapshot("WORLD.ZEN")
        r = self.v.validate(ToolCall("c9", "npc_emote",
                                     {"npc_id": snap.player_id, "emotion_anim": "ANGRY"}),
                            world_name="WORLD.ZEN")
        self.assertFalse(r.ok)
        self.assertEqual(r.reason, "speaker_is_player")

    def test_real_npc_still_allowed(self):
        """Правило не должно глушить нормальные реплики — иначе оно хуже бага."""
        r = self.v.validate(ToolCall("c10", "npc_say",
                                     {"npc_id": "NPC:2211", "text": "эй"}),
                            world_name="WORLD.ZEN")
        self.assertTrue(r.ok, f"отклонено: {r.reason} {r.detail}")

    def test_rejects_bad_enum(self):
        r = self.v.validate(ToolCall("c4", "set_attitude",
                                     {"npc_id": "NPC:2211", "target_id": "PLAYER", "value": "LOVE"}),
                            world_name="WORLD.ZEN")
        self.assertFalse(r.ok)
        self.assertEqual(r.reason, "bad_enum")

    def test_rejects_missing_args(self):
        r = self.v.validate(ToolCall("c5", "npc_say", {"npc_id": "NPC:2211"}), world_name="WORLD.ZEN")
        self.assertFalse(r.ok)
        self.assertEqual(r.reason, "missing_args")

    def test_rejects_non_trader_trade(self):
        r = self.v.validate(ToolCall("c6", "open_trade_window", {"npc_id": "NPC:2211"}), world_name="WORLD.ZEN")
        self.assertFalse(r.ok)
        self.assertEqual(r.reason, "not_a_trader")

    def test_accepts_trader(self):
        r = self.v.validate(ToolCall("c7", "open_trade_window", {"npc_id": "NPC:3002", "multiplier": 1.2}),
                            world_name="WORLD.ZEN")
        self.assertTrue(r.ok, r.as_tool_error())

    def test_rejects_waypoint_of_foreign_world(self):
        # в Хоринисе есть свои вейпоинты, но нет вейпоинта Долины
        self.store.add_waypoint("NEWWORLD.ZEN", "NW_CITY_ENTRANCE")
        r = self.v.validate(ToolCall("c8", "move_to_waypoint",
                                     {"world_name": "NEWWORLD.ZEN", "waypoint_name": "OC_GATE_GUARD",
                                      "npc_id": "NPC:2211"}), world_name="WORLD.ZEN")
        self.assertFalse(r.ok)
        self.assertEqual(r.reason, "unknown_waypoint")

    def test_accepts_own_waypoint(self):
        r = self.v.validate(ToolCall("c8b", "move_to_waypoint",
                                     {"world_name": "WORLD.ZEN", "waypoint_name": "OC_MARKET",
                                      "npc_id": "NPC:2211"}), world_name="WORLD.ZEN")
        self.assertTrue(r.ok, r.as_tool_error())

    def test_unknown_world_rejected(self):
        r = self.v.validate(ToolCall("c8c", "move_to_waypoint",
                                     {"world_name": "DIKKURIK.ZEN", "waypoint_name": "X",
                                      "npc_id": "NPC:2211"}), world_name="WORLD.ZEN")
        self.assertFalse(r.ok)
        self.assertEqual(r.reason, "unknown_world")

    def test_rejects_speech_markup(self):
        r = self.v.validate(ToolCall("c9", "npc_say",
                                     {"npc_id": "NPC:2211", "text": "(смеётся) ага"}), world_name="WORLD.ZEN")
        self.assertFalse(r.ok)
        self.assertEqual(r.reason, "speech_has_markup")

    def test_rejects_stage_direction_inside_text(self):
        r = self.v.validate(ToolCall("c10", "npc_say",
                                     {"npc_id": "NPC:2211", "text": "Ага, *усмехается* и уходит"}),
                            world_name="WORLD.ZEN")
        self.assertFalse(r.ok)
        self.assertEqual(r.reason, "speech_has_markup")

    def test_malformed_tool_arguments_are_rejected_not_crashed(self):
        for args in ('[1, 2]', '{bad json', [1, 2]):
            with self.subTest(args=args):
                call = ToolCall.from_raw({"id": "bad", "function": {
                    "name": "npc_say", "arguments": args}})
                self.assertFalse(self.v.validate(call, world_name="WORLD.ZEN").ok)

    def test_bool_and_nonfinite_numbers_are_not_valid_numeric_arguments(self):
        for count in (True, False):
            r = self.v.validate(ToolCall("bad", "transfer_item", {
                "from_id": "PLAYER", "to_id": "NPC:2211", "item_code": "ITAROCK", "count": count}),
                world_name="WORLD.ZEN")
            self.assertEqual(r.reason, "type_error")
        for value in (True, float("nan"), float("inf")):
            r = self.v.validate(ToolCall("bad", "move_to_pos", {
                "npc_id": "NPC:2211", "world_name": "WORLD.ZEN", "pos": [value, 0, 0]}),
                world_name="WORLD.ZEN")
            self.assertFalse(r.ok)

    def test_partial_batch(self):
        calls = [ToolCall("a", "npc_say", {"npc_id": "NPC:2211", "text": "Привет."}),
                 ToolCall("b", "npc_say", {"npc_id": "NPC:0000", "text": "Привет."})]
        good, bad = self.v.filter_batch(calls, "WORLD.ZEN")
        self.assertEqual(len(good), 1)
        self.assertEqual(len(bad), 1)


class TestToolCallAsText(unittest.TestCase):
    """Модель отвечает текстом вызова вместо tool_call — так тоже бывает.

    Живой кадр 2026-12-11: в диалоговом окне игрок увидел
    `npc_say(npc_id="NPC:1", text="…") ask_player()`. Причина — свободный
    ответ модели принимался как реплика целиком. Теперь из него вынимается
    `text="…"`, а `ask_player()` превращается в открытие поля ввода.
    """

    def setUp(self):
        self.store = fresh_store()
        self.mem = Memory(self.store, HashingEmbedder(dim=64))
        self.llm = ScriptedLlm()
        self.d = Director(self.store, self.mem, self.llm)

    def _open(self):
        return Event(kind="dialog_open", payload={"npc_id": "NPC:2211"})

    def test_call_text_is_turned_into_a_line(self):
        self.llm.replies = [LlmReply(text='npc_say(npc_id="NPC:2211", text="Эй, кто ты такой?") '
                                          'ask_player()', tool_calls=[])]
        res = self.d.handle(slot="dialog", world_name="WORLD.ZEN", event=self._open())
        said = [c for c in res.commands if c.tool == "npc_say"]
        self.assertEqual(len(said), 1)
        self.assertEqual(said[0].args["text"], "Эй, кто ты такой?")
        self.assertEqual(said[0].args["npc_id"], "NPC:2211")

    def test_call_text_also_opens_player_input(self):
        self.llm.replies = [LlmReply(text='npc_say(npc_id="NPC:2211", text="Ну?") ask_player()',
                                     tool_calls=[])]
        res = self.d.handle(slot="dialog", world_name="WORLD.ZEN", event=self._open())
        self.assertIn("ask_player", [c.tool for c in res.commands])

    def test_call_text_without_text_argument_says_nothing(self):
        self.llm.replies = [LlmReply(text="ask_player(npc_id=\"NPC:2211\")", tool_calls=[])]
        res = self.d.handle(slot="dialog", world_name="WORLD.ZEN", event=self._open())
        self.assertNotIn("npc_say", [c.tool for c in res.commands])
        self.assertIn("ask_player", [c.tool for c in res.commands])

    def test_junk_text_is_not_shown_and_gets_one_retry(self):
        """`X...` в диалоговом окне — тоже брак: мусор не показываем, просим ещё раз."""
        self.llm.replies = [LlmReply(text="X...", tool_calls=[]),
                            LlmReply(text="Чего тебе надо?", tool_calls=[])]
        res = self.d.handle(slot="dialog", world_name="WORLD.ZEN", event=self._open())
        said = [c for c in res.commands if c.tool == "npc_say"]
        self.assertEqual(len(said), 1)
        self.assertEqual(said[0].args["text"], "Чего тебе надо?")

    def test_junk_after_retry_keeps_npc_silent(self):
        self.llm.replies = [LlmReply(text="X...", tool_calls=[]),
                            LlmReply(text="...", tool_calls=[])]
        res = self.d.handle(slot="dialog", world_name="WORLD.ZEN", event=self._open())
        self.assertEqual(res.commands, [])

    def test_plain_text_still_becomes_a_line(self):
        self.llm.replies = [LlmReply(text="Ты новенький, да?", tool_calls=[])]
        res = self.d.handle(slot="dialog", world_name="WORLD.ZEN", event=self._open())
        said = [c for c in res.commands if c.tool == "npc_say"]
        self.assertEqual(said[0].args["text"], "Ты новенький, да?")


class TestDirector(unittest.TestCase):
    def setUp(self):
        self.store = fresh_store()
        self.mem = Memory(self.store, HashingEmbedder(dim=64))
        self.llm = ScriptedLlm()
        self.d = Director(self.store, self.mem, self.llm)

    def test_turn_produces_commands(self):
        self.llm.replies = [LlmReply(tool_calls=[
            {"id": "1", "function": {"name": "npc_say", "arguments": {
                "npc_id": "NPC:2211", "text": "Держись рядом.", "emotion_anim": "FRIENDLY"}}}])]
        res = self.d.handle(slot="dialog", world_name="WORLD.ZEN",
                            event=Event(kind="npc_focus", payload={"npc_id": "NPC:2211"}))
        self.assertEqual(len(res.commands), 1)
        self.assertEqual(res.commands[0].tool, "npc_say")
        self.assertEqual(res.lines[0]["emotion"], "FRIENDLY")

    def test_plain_text_becomes_npc_line(self):
        """Бесплатная модель ответила текстом без tool_call — это её реплика.

        Живой прогон 2026-12-09: GrexLabs отдал 55 токенов обычного текста и ни
        одного tool_call, движок не получил ни одной команды, NPC молчал.
        """
        self.llm.replies = [LlmReply(text='Реплика: «Ты кто такой? Здесь чужих не любят.»')]
        res = self.d.handle(slot="dialog", world_name="WORLD.ZEN",
                            event=Event(kind="dialog_open", payload={"npc_id": "NPC:2211"}))
        self.assertEqual(len(res.commands), 1, "текст обязан дойти до движка")
        self.assertEqual(res.commands[0].tool, "npc_say")
        self.assertEqual(res.commands[0].args["npc_id"], "NPC:2211")
        self.assertEqual(res.commands[0].args["text"], "Ты кто такой? Здесь чужих не любят.")

    def test_plain_text_ignored_outside_dialog(self):
        """На взгляд камерой (`npc_focus`) молчание остаётся нормой."""
        self.llm.replies = [LlmReply(text="Молчу.")]
        res = self.d.handle(slot="dialog", world_name="WORLD.ZEN",
                            event=Event(kind="npc_focus", payload={"npc_id": "NPC:2211"}))
        self.assertEqual(res.commands, [], "фокус не должен превращаться в болтовню")

    def test_retry_after_reject(self):
        self.llm.replies = [
            LlmReply(tool_calls=[{"id": "1", "function": {"name": "npc_say", "arguments": {
                "npc_id": "NPC:7777", "text": "Я есть!"}}}]),
            LlmReply(tool_calls=[{"id": "2", "function": {"name": "npc_say", "arguments": {
                "npc_id": "NPC:2211", "text": "Я здесь."}}}]),
        ]
        res = self.d.handle(slot="dialog", world_name="WORLD.ZEN",
                            event=Event(kind="npc_focus", payload={"npc_id": "NPC:2211"}))
        self.assertEqual(len(self.llm.calls), 2, "должен быть ретрай")
        self.assertEqual(len(res.commands), 1)
        self.assertTrue(any("unknown_npc" in r for r in res.rejects))
        # второй промпт содержит блок отказов
        second = self.llm.calls[1][-1]["content"]
        self.assertIn("ОТКАЗЫ ВАЛИДАТОРА", second)

    def test_retry_with_only_invalid_commands_does_not_emit_or_apply_them(self):
        invalid = {"id": "1", "function": {"name": "npc_say", "arguments": {
            "npc_id": "NPC:7777", "text": "Я есть!"}}}
        self.llm.replies = [LlmReply(tool_calls=[invalid]), LlmReply(tool_calls=[invalid])]
        res = self.d.handle(slot="dialog", world_name="WORLD.ZEN")
        self.assertEqual(len(self.llm.calls), 2)
        self.assertEqual(res.commands, [])
        self.assertEqual(res.lines, [])
        self.assertEqual(len(res.rejects), 2)
        self.assertEqual(self.store.recent_dialogues("NPC:7777", 4), [])

    def test_retry_with_mixed_commands_only_emits_valid_ones(self):
        invalid = {"id": "1", "function": {"name": "npc_say", "arguments": {
            "npc_id": "NPC:7777", "text": "Я есть!"}}}
        valid = {"id": "2", "function": {"name": "npc_say", "arguments": {
            "npc_id": "NPC:2211", "text": "Я здесь."}}}
        self.llm.replies = [LlmReply(tool_calls=[invalid]), LlmReply(tool_calls=[invalid, valid])]
        res = self.d.handle(slot="dialog", world_name="WORLD.ZEN")
        self.assertEqual([cmd.args["npc_id"] for cmd in res.commands], ["NPC:2211"])
        self.assertEqual([line["npc_id"] for line in res.lines], ["NPC:2211"])
        self.assertEqual(len(res.rejects), 2)

    def test_prompt_caching_prefix_is_stable(self):
        msgs_a = self.d.build_messages(slot="dialog", event=None, world_name="WORLD.ZEN")
        self.store.set_attitude("NPC:2211", "HOSTILE")
        msgs_b = self.d.build_messages(slot="dialog", event=None, world_name="WORLD.ZEN")
        self.assertEqual(msgs_a[0]["content"], msgs_b[0]["content"],
                         "неизменяемый префикс не должен дрожать от состояния мира")
        self.assertNotEqual(msgs_a[-1]["content"], msgs_b[-1]["content"])

    def test_tools_are_passed_to_llm(self):
        self.llm.replies = [LlmReply(text="тишина")]
        self.d.handle(slot="dialog", world_name="WORLD.ZEN")
        self.assertTrue(self.d.tools)


class TestWorldStateMemory(unittest.TestCase):
    def test_memory_recall(self):
        store = fresh_store()
        mem = Memory(store, HashingEmbedder(dim=128), top_k=3)
        mem.remember("NPC:2211", "игрок украл яблоко у Фиска", world_name="WORLD.ZEN")
        mem.remember("NPC:2211", "игрок спас рудокопа от падальщиков", world_name="WORLD.ZEN")
        mem.remember("NPC:2211", "игрок спросил про Старый лагерь", world_name="WORLD.ZEN")
        hits = mem.recall("NPC:2211", "что было с яблоком и Фиском?")
        self.assertTrue(hits)
        self.assertIn("яблок", hits[0]["text"])
        self.assertLessEqual(len(hits), 3)

    def test_flags_roundtrip(self):
        store = fresh_store()
        store.set_flag("WORLD.ZEN", "CHAPTER", 2)
        self.assertEqual(store.get_flag("WORLD.ZEN", "CHAPTER"), 2)
        self.assertIsNone(store.get_flag("NEWWORLD.ZEN", "CHAPTER"))

    def test_dialogue_log(self):
        store = fresh_store()
        store.log_dialogue("NPC:2211", "npc", "Ты новенький?", "WORLD.ZEN")
        rows = store.recent_dialogues("NPC:2211")
        self.assertEqual(rows[0]["text"], "Ты новенький?")


class TestTts(unittest.TestCase):
    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp())
        self.engine = TtsEngine(cache_dir=self.tmp)

    def test_cache_key_stable(self):
        a = cache_key("diego_v1", "ANGRY", "Ты новенький?")
        b = cache_key("diego_v1", "ANGRY", "  ты   НОВЕНЬКИЙ? ")
        self.assertEqual(a, b, "нормализация должна схлопывать пробелы и регистр")
        c = cache_key("diego_v1", "TIRED", "Ты новенький?")
        self.assertNotEqual(a, c)

    def test_normalize(self):
        self.assertEqual(normalize("Тихо — иди сюда..."), "Тихо, иди сюда...")
        self.assertEqual(normalize("«Привет»"), "Привет")
        self.assertIn("50 процентов", normalize("урон 50%"))

    def test_split_sentences(self):
        parts = split_sentences("Ты новенький? Держись меня. Здесь не любят одиночек.")
        self.assertEqual(len(parts), 3)
        long = "а" * 100 + ", " + "б" * 100 + ", " + "в" * 100
        self.assertTrue(all(len(p) <= 220 for p in split_sentences(long)))

    def test_three_layer_cache(self):
        utt = self.engine.split("NPC:1", "Проверка кэша.", "v1", "NEUTRAL")[0]

        class Pool:
            def __init__(self):
                self.data = {}
                self.gets = 0

            def get(self, key):
                self.gets += 1
                return self.data.get(key)

            def put(self, key, data):
                self.data[key] = data
                return True

        pool = Pool()
        synth_calls = []

        def synth(u):
            synth_calls.append(u.key)
            return b"O" * 8000

        p1 = self.engine.fetch(utt, pool=pool, synth=synth)
        self.assertTrue(p1 and p1.exists())
        self.assertEqual(len(synth_calls), 1)

        p2 = self.engine.fetch(utt, pool=pool, synth=synth)
        self.assertEqual(len(synth_calls), 1, "второй раз — из локального кэша")
        self.assertEqual(p1, p2)

        self.engine.cache_dir.joinpath(f"{utt.key}.ogg").unlink()
        p3 = self.engine.fetch(utt, pool=pool, synth=synth)
        self.assertEqual(len(synth_calls), 1, "третий раз — из горячего пула")
        self.assertTrue(p3 and p3.exists())

    def test_rejects_small_blob(self):
        utt = self.engine.split("NPC:1", "Мусор.", "v1", "NEUTRAL")[0]
        self.assertIsNone(self.engine.fetch(utt, synth=lambda u: b"x"))


class TestConsoleOnWindows(unittest.TestCase):
    """Регрессия: печать кириллицы не должна ронять процесс при чужой кодировке.

    Баг уже дважды ломал CI: в симуляторе и в tools/engine_check.py.
    """

    def test_package_output_survives_narrow_encoding(self):
        import io
        import subprocess
        code = (
            "import io,sys\n"
            "buf=io.BytesIO()\n"
            "sys.stdout=io.TextIOWrapper(buf,encoding='cp1252',errors='strict')\n"
            "import ai_director.console as c\n"
            "c.make_output_safe()\n"
            "print('Долина Рудников — 40 ₽')\n"
            "sys.stdout.flush()\n"
            "print('OK', file=sys.stderr)\n"
        )
        p = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("OK", p.stderr)

    def test_scripts_do_not_depend_on_locale(self):
        """tools/engine_check.py обязан страдать не больше пакета."""
        import subprocess
        p = subprocess.run([sys.executable, "tools/engine_check.py", "check"],
                           capture_output=True, text=True, errors="replace",
                           env={**__import__("os").environ, "PYTHONIOENCODING": "cp1252"})
        out = p.stdout + p.stderr
        self.assertEqual(p.returncode, 0, out[-1500:])
        self.assertNotIn("UnicodeEncodeError", out)


class TestPresets(unittest.TestCase):
    def test_all_presets_have_slots(self):
        for pid, p in DEFAULT_PRESETS.items():
            for slot in ("director", "dialog", "crowd", "chapter"):
                self.assertTrue(p.model_for(slot), f"{pid}/{slot}")

    def test_expensive_model_only_on_chapter(self):
        iz = DEFAULT_PRESETS["izbrannyy"]
        self.assertIn("claude", iz.models["chapter"])
        self.assertNotIn("claude", iz.models["dialog"])

    def test_routing_from_config(self):
        r = load_routing({"preset": "putnik", "provider": {"id": "vsegpt", "api_key": "k"}})
        self.assertEqual(r.preset.id, "putnik")
        self.assertEqual(r.provider.id, "vsegpt")
        self.assertTrue(r.provider.chat_url().endswith("/chat/completions"))

    def test_url_shapes(self):
        for pid in ("proxyapi", "vsegpt", "openrouter", "local"):
            r = load_routing({"provider": {"id": pid}})
            self.assertTrue(r.provider.chat_url().startswith("http"))
            self.assertNotIn("//v1", r.provider.chat_url().split("://", 1)[1])


class TestLlmClient(unittest.TestCase):
    def test_parses_tool_calls_and_usage(self):
        captured = {}

        def transport(req, timeout):
            captured["body"] = json.loads(req.data)
            captured["auth"] = req.headers.get("Authorization")
            return json.dumps({
                "choices": [{"message": {"content": "ок", "tool_calls": [
                    {"id": "t1", "function": {"name": "npc_say",
                                              "arguments": "{\"npc_id\":\"NPC:1\",\"text\":\"эй\"}"}}]}}],
                "usage": {"prompt_tokens": 100, "completion_tokens": 20,
                          "prompt_tokens_details": {"cached_tokens": 80}},
            }).encode()

        r = load_routing({"provider": {"id": "proxyapi", "api_key": "sk-test"}})
        client = ChatClient(r.provider, "test-model", transport=transport)
        reply = client.complete([{"role": "user", "content": "привет"}],
                               tools=load_tools_spec())
        self.assertTrue(reply.ok)
        self.assertEqual(reply.tool_calls[0]["function"]["name"], "npc_say")
        self.assertEqual(reply.tool_calls[0]["function"]["arguments"]["npc_id"], "NPC:1")
        self.assertEqual(captured["auth"], "Bearer sk-test")
        self.assertEqual(reply.usage.cached_tokens, 80)
        self.assertAlmostEqual(reply.usage.cache_hit_rate(), 0.8)

    def test_http_error_is_returned_not_raised(self):
        import urllib.error

        def transport(req, timeout):
            raise urllib.error.HTTPError("u", 401, "unauthorized", {}, None)  # type: ignore[arg-type]

        r = load_routing({"provider": {"id": "proxyapi", "api_key": "sk-x"}})
        client = ChatClient(r.provider, "m", transport=transport)
        reply = client.complete([{"role": "user", "content": "x"}])
        self.assertFalse(reply.ok)
        self.assertIn("401", reply.error)

    def test_missing_key_is_reported_not_called(self):
        called = []

        def transport(req, timeout):
            called.append(1)
            return b"{}"

        r = load_routing({"provider": {"id": "proxyapi", "api_key": ""}})
        client = ChatClient(r.provider, "m", transport=transport)
        reply = client.complete([{"role": "user", "content": "x"}])
        self.assertFalse(reply.ok)
        self.assertIn("no_api_key", reply.error)
        self.assertEqual(called, [], "без ключа сеть дёргать нельзя")

    def test_local_provider_needs_no_key(self):
        r = load_routing({"provider": {"id": "local"}})
        client = ChatClient(r.provider, "m", transport=lambda req, t: json.dumps(
            {"choices": [{"message": {"content": "ok"}}]}).encode())
        self.assertTrue(client.complete([{"role": "user", "content": "x"}]).ok)

    def test_system_prompt_order(self):
        msgs = build_system_prompt(["ЖЁСТКО", "ИНСТРУМЕНТЫ"], ["СРЕЗ"])
        self.assertEqual(msgs[0]["role"], "system")
        self.assertTrue(msgs[0]["content"].startswith("ЖЁСТКО"))
        self.assertEqual(msgs[1]["content"], "СРЕЗ")


class TestFailover(unittest.TestCase):
    """Лимит одного бесплатного шлюза не должен замолчать разговор."""

    def _client(self, pid: str, transport) -> ChatClient:
        from ai_director.presets import DEFAULT_PROVIDERS
        prov = DEFAULT_PROVIDERS[pid]
        return ChatClient(prov, "m", max_retries=0, transport=transport)

    def test_second_gateway_answers_after_429(self):
        import urllib.error

        def limited(req, timeout):
            raise urllib.error.HTTPError("u", 429, "rate limit", {}, None)  # type: ignore[arg-type]

        good = lambda req, t: json.dumps(  # noqa: E731
            {"choices": [{"message": {"content": "ok"}}]}).encode()
        llm = FailoverLlm([self._client("ovh", limited), self._client("grexlabs", good)])
        reply = llm.complete([{"role": "user", "content": "x"}])
        self.assertTrue(reply.ok)
        self.assertEqual(reply.text, "ok")

    def test_all_gateways_down_reports_each(self):
        import urllib.error

        def limited(req, timeout):
            raise urllib.error.HTTPError("u", 429, "rate limit", {}, None)  # type: ignore[arg-type]

        llm = FailoverLlm([self._client("ovh", limited), self._client("grexlabs", limited)])
        reply = llm.complete([{"role": "user", "content": "x"}])
        self.assertFalse(reply.ok)
        self.assertIn("ovh", reply.error)
        self.assertIn("grexlabs", reply.error)

    def test_keyless_primary_gets_fallbacks(self):
        r = load_routing({"preset": "anonym", "provider": {"id": "ovh"}})
        client = build_client(r)
        self.assertIsInstance(client, FailoverLlm)
        ids = [c.provider.id for c in client.chain]
        self.assertEqual(ids[0], "ovh")
        self.assertIn("grexlabs", ids)
        self.assertEqual(len(ids), len(set(ids)), "один шлюз не должен повторяться")

    def test_paid_provider_has_no_silent_fallback(self):
        r = load_routing({"provider": {"id": "proxyapi", "api_key": "sk-x"}})
        self.assertIsInstance(build_client(r), ChatClient)


class TestBridge(unittest.TestCase):
    def setUp(self):
        self.store = fresh_store()
        self.mem = Memory(self.store, HashingEmbedder(dim=64))
        self.llm = ScriptedLlm()
        self.out: list[dict] = []
        self.tts = TtsEngine(cache_dir=pathlib.Path(tempfile.mkdtemp()))
        director = Director(self.store, self.mem, self.llm)
        self.bridge = Bridge(self.store, director, self.tts, self.mem, self.out.append)

    def test_hello_then_snapshot_then_event(self):
        self.bridge.feed({"type": "hello", "protocol": "0.1", "profile_id": "p1",
                          "worlds": [{"world_name": "WORLD.ZEN", "active": True}],
                          "capabilities": ["npc_say"]})
        self.assertTrue(any(f["type"] == "hello_ack" for f in self.out))

        self.bridge.feed({"type": "world_snapshot", "world_name": "WORLD.ZEN", "seq": 3,
                          "game_time": 600, "player": {"npc_id": "PLAYER", "pos": [0, 0, 0]},
                          "npcs_nearby": [{"npc_id": "NPC:1", "display_name": "Стражник",
                                           "pos": [1, 0, 0]}]})
        self.assertTrue(any(f["type"] == "ack" for f in self.out))

        self.llm.replies = [LlmReply(tool_calls=[{"id": "1", "function": {
            "name": "npc_say", "arguments": {"npc_id": "NPC:1", "text": "Стоять!"}}}])]
        self.bridge.feed({"type": "event", "kind": "player_line", "world_name": "WORLD.ZEN",
                          "npc_id": "NPC:1", "text": "пусти"})
        batch = next(f for f in self.out if f["type"] == "commands")
        self.assertFalse(any(f["type"] == "dialog_line" for f in self.out))
        self.bridge.feed({"type": "command_result", "cmd_id": batch["commands"][0]["cmd_id"],
                          "status": "ok"})
        self.assertTrue(any(f["type"] == "dialog_line" for f in self.out))

    def test_dialog_line_says_whether_voice_is_ready(self):
        """Движок должен знать заранее: играть файл или только печатать текст.

        Ключ голоса выводится из npc_id, поэтому один NPC звучит одинаково во
        всех сессиях, а путь всегда указывает в кэш TTS.
        """
        self.bridge.feed({"type": "hello", "profile_id": "p1", "capabilities": ["npc_say"]})
        self.bridge.feed({"type": "world_snapshot", "world_name": "WORLD.ZEN", "seq": 1,
                          "npcs_nearby": [{"npc_id": "NPC:13", "display_name": "Торус"}]})
        self.llm.replies = [LlmReply(tool_calls=[{"id": "1", "function": {
            "name": "npc_say", "arguments": {"npc_id": "NPC:13", "text": "Стой."}}}])]
        self.bridge.feed({"type": "event", "kind": "dialog_open", "world_name": "WORLD.ZEN",
                          "npc_id": "NPC:13"})
        batch = next(f for f in self.out if f["type"] == "commands")
        self.bridge.feed({"type": "command_result", "cmd_id": batch["commands"][0]["cmd_id"],
                          "status": "ok"})
        line = next(f for f in self.out if f["type"] == "dialog_line")
        self.assertEqual(line["voice_id"], "npc_NPC13")
        self.assertFalse(line["voice_ready"])          # кэш пуст — играем без звука
        self.assertEqual(line["voice_file"], "")

    def test_capabilities_filter_model_tools_and_block_unadvertised_calls(self):
        self.bridge.feed({"type": "hello", "profile_id": "p1", "capabilities": ["npc_say"]})
        self.assertEqual(self.out[-1]["tools"], ["npc_say"])
        captured_tools = []
        original_complete = self.llm.complete

        def capture(messages, **kwargs):
            captured_tools.append(kwargs["tools"])
            return original_complete(messages, **kwargs)

        self.llm.complete = capture
        unsupported = {"id": "1", "function": {"name": "set_world_flag", "arguments": {
            "world_name": "WORLD.ZEN", "flag": "CAP_TEST", "value": True}}}
        self.llm.replies = [LlmReply(tool_calls=[unsupported]), LlmReply(tool_calls=[unsupported])]
        self.out.clear()
        self.bridge.feed({"type": "event", "kind": "player_line", "world_name": "WORLD.ZEN",
                          "npc_id": "NPC:2211", "text": "привет"})
        self.assertEqual([[t["function"]["name"] for t in tools] for tools in captured_tools],
                         [["npc_say"], ["npc_say"]])
        self.assertFalse(any(f["type"] == "commands" for f in self.out))
        self.assertNotIn("CAP_TEST", self.store.flags("WORLD.ZEN"))

    def test_empty_capabilities_clear_previous_hello(self):
        self.bridge.feed({"type": "hello", "profile_id": "p1", "capabilities": ["npc_say"]})
        self.bridge.feed({"type": "hello", "profile_id": "p1", "capabilities": []})
        self.assertEqual(self.out[-1]["tools"], [])
        self.assertEqual(self.store.get_setting("engine_capabilities"), "[]")
        self.llm.replies = [LlmReply(tool_calls=[{"id": "1", "function": {
            "name": "npc_say", "arguments": {"npc_id": "NPC:2211", "text": "Привет."}}}])] * 2
        self.out.clear()
        self.bridge.feed({"type": "event", "kind": "player_line", "world_name": "WORLD.ZEN"})
        self.assertFalse(any(f["type"] in ("commands", "dialog_line") for f in self.out))

    def test_results_are_idempotent_and_do_not_apply_rejected_commands(self):
        self.bridge.feed({"type": "hello", "profile_id": "p1", "capabilities": ["set_world_flag", "npc_say"]})
        calls = [
            {"id": "1", "function": {"name": "set_world_flag", "arguments": {
                "world_name": "WORLD.ZEN", "flag": "TEST_ACK", "value": True}}},
            {"id": "2", "function": {"name": "npc_say", "arguments": {
                "npc_id": "NPC:2211", "text": "Привет."}}},
        ]
        # Второй ответ — пустой: он достанется отложенному событию.
        self.llm.replies = [LlmReply(tool_calls=calls), LlmReply(text="")]
        self.out.clear()
        self.bridge.feed({"type": "event", "kind": "player_line", "world_name": "WORLD.ZEN"})
        batch = next(f for f in self.out if f["type"] == "commands")
        flag_id, speech_id = [c["cmd_id"] for c in batch["commands"]]
        self.assertIsNone(self.store.get_flag("WORLD.ZEN", "TEST_ACK"))
        self.assertEqual(self.store.recent_dialogues("NPC:2211"), [])
        self.bridge.feed({"type": "event", "kind": "player_line", "world_name": "WORLD.ZEN"})
        # Раньше здесь был отказ `pending_commands` и событие пропадало. Теперь
        # оно откладывается и уходит, как только движок подтвердит команды:
        # движок шлёт снимок и события пачкой, и первый `dialog_open` терялся.
        self.assertEqual(self.bridge.stats["deferred"], 1)
        self.assertFalse(any(f.get("reason") == "pending_commands" for f in self.out))
        self.bridge.feed({"type": "command_result", "cmd_id": flag_id, "status": "rejected", "reason": "not_now"})
        self.assertIsNone(self.store.get_flag("WORLD.ZEN", "TEST_ACK"))
        self.bridge.feed({"type": "command_result", "cmd_id": speech_id, "status": "ok"})
        self.assertEqual(len(self.store.recent_dialogues("NPC:2211")), 1)
        self.assertEqual(len([f for f in self.out if f["type"] == "dialog_line"]), 1)
        self.assertEqual(self.bridge._deferred, [], "отложенное событие должно уйти")
        self.bridge.feed({"type": "command_result", "cmd_id": speech_id, "status": "ok"})
        self.assertEqual(len(self.store.recent_dialogues("NPC:2211")), 1)
        self.assertEqual(len([f for f in self.out if f["type"] == "dialog_line"]), 1)
        self.bridge.feed({"type": "command_result", "cmd_id": flag_id, "status": "ok"})
        self.assertEqual(self.out[-1]["reason"], "conflict_command_result")
        self.assertIsNone(self.store.get_flag("WORLD.ZEN", "TEST_ACK"))
        self.assertEqual(self.store.pending_commands("p1"), [])

    def test_pending_survives_restart_and_is_scoped_to_profile(self):
        command = {"cmd_id": "test-cmd", "tool": "set_world_flag", "args": {
            "world_name": "WORLD.ZEN", "flag": "PERSISTED", "value": True}}
        self.store.queue_commands("p1", "WORLD.ZEN", [command])
        reopened = WorldStateStore(self.store.path)
        try:
            self.assertEqual(reopened.pending_commands("p1"), [command])
            self.assertEqual(reopened.resolve_command("p2", "test-cmd", "ok")[0], "unknown")
            self.assertIsNone(reopened.get_flag("WORLD.ZEN", "PERSISTED"))
            self.assertEqual(reopened.resolve_command("p1", "test-cmd", "ok")[0], "applied")
            self.assertIs(reopened.get_flag("WORLD.ZEN", "PERSISTED"), True)
            self.assertEqual(reopened.resolve_command("p1", "test-cmd", "ok")[0], "duplicate")
        finally:
            reopened.close()

    def test_concurrent_results_apply_only_once(self):
        import threading
        command = {"cmd_id": "concurrent", "tool": "npc_say", "args": {
            "npc_id": "NPC:2211", "text": "Привет."}}
        self.store.queue_commands("p1", "WORLD.ZEN", [command])
        other = WorldStateStore(self.store.path)
        barrier = threading.Barrier(2)
        results = []
        errors = []

        def resolve(store):
            try:
                barrier.wait(timeout=5)
                results.append(store.resolve_command("p1", "concurrent", "ok")[0])
            except Exception as e:
                errors.append(e)

        threads = [threading.Thread(target=resolve, args=(s,)) for s in (self.store, other)]
        try:
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=10)
            self.assertFalse(any(t.is_alive() for t in threads))
            self.assertEqual(errors, [])
            self.assertCountEqual(results, ["applied", "duplicate"])
            self.assertEqual(len(self.store.recent_dialogues("NPC:2211")), 1)
        finally:
            other.close()

    def test_transaction_failure_leaves_command_pending(self):
        command = {"cmd_id": "bad-data", "tool": "set_world_flag", "args": {}}
        self.store.queue_commands("p1", "WORLD.ZEN", [command])
        with self.assertRaises(KeyError):
            self.store.resolve_command("p1", "bad-data", "ok")
        self.assertEqual(self.store.pending_commands("p1"), [command])
        self.assertEqual(self.store.resolve_command("p1", "bad-data", "failed")[0], "applied")

    def test_reconnect_reports_pending_without_unsafe_replay(self):
        command = {"cmd_id": "recover-me", "tool": "npc_say", "args": {
            "npc_id": "NPC:2211", "text": "Привет."}}
        self.store.queue_commands("p1", "WORLD.ZEN", [command])
        self.bridge.feed({"type": "hello", "profile_id": "p1", "capabilities": ["npc_say"]})
        self.assertEqual(self.out[-1]["pending_cmd_ids"], ["recover-me"])
        self.assertFalse(any(f["type"] == "commands" for f in self.out))
        self.bridge.feed({"type": "command_result", "cmd_id": "recover-me", "status": "failed"})
        self.assertEqual(self.store.pending_commands("p1"), [])
        self.assertEqual(self.store.recent_dialogues("NPC:2211"), [])

    def test_missing_profile_and_invalid_results_are_rejected(self):
        self.bridge.feed({"type": "hello", "capabilities": ["npc_say"]})
        self.assertEqual(self.out[-1]["reason"], "missing_profile_id")
        self.bridge.feed({"type": "event", "kind": "player_line"})
        self.assertEqual(self.out[-1]["reason"], "hello_required")
        self.bridge.feed({"type": "hello", "profile_id": "p1", "capabilities": []})
        self.bridge.feed({"type": "command_result", "cmd_id": "abc", "status": "maybe"})
        self.assertEqual(self.out[-1]["reason"], "invalid_command_result")
        self.bridge.feed({"type": "command_result", "cmd_id": "abc", "status": "ok"})
        self.assertEqual(self.out[-1]["reason"], "unknown_command_result")

    def test_unknown_frame_is_survivable(self):
        self.bridge.feed({"type": "wat"})
        self.assertEqual(self.out[-1]["type"], "error")
        self.bridge.feed({"type": "ack", "seq": 1})   # соединение живо

    def test_slot_routing(self):
        self.assertEqual(slot_for("player_line"), "dialog")
        self.assertEqual(slot_for("death"), "director")
        self.assertEqual(slot_for("world_transition"), "chapter")
        self.assertEqual(slot_for("time_of_day"), "crowd")

    def test_store_is_usable_from_other_threads(self):
        import threading
        errs = []

        def work():
            try:
                self.bridge.feed({"type": "hello", "profile_id": "t"})
            except Exception as e:  # noqa: BLE001
                errs.append(e)

        threads = [threading.Thread(target=work) for _ in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(errs, [])

    def test_metrics_shape(self):
        m = self.bridge.metrics()
        self.assertIn("llm_usage", m)
        self.assertIn("tts", m)
        self.assertIn("WORLD.ZEN", m["worlds"])
        self.assertIn("navigation", m)

    def test_route_without_navigation_is_honest(self):
        out = self.bridge.route("WORLD.ZEN", "A", "B")
        self.assertFalse(out["ok"])
        self.assertIn("навигаци", out["reason"])
        self.assertEqual(out["steps"], [])

    def test_route_over_real_waynet(self):
        nav = Navigation()
        nav.add(WayNet.from_text("OC_GATE|0|0|0\nOC_MARKET|10|0|0\nOW_FAR|99|0|0\n--\n0 1\n",
                                 "WORLD.ZEN"))
        bridge = Bridge(self.store, Director(self.store, self.mem, self.llm),
                        self.tts, self.mem, self.out.append, navigation=nav)
        ok = bridge.route("world.zen", "oc_gate", "oc_market")
        self.assertTrue(ok["ok"])
        self.assertEqual(ok["steps"], ["OC_GATE", "OC_MARKET"])
        self.assertEqual(ok["hops"], 1)

        cut = bridge.route("WORLD.ZEN", "OC_GATE", "OW_FAR")
        self.assertFalse(cut["ok"])
        self.assertIn("компонент", cut["reason"])

        missing = bridge.route("NEWWORLD.ZEN", "OC_GATE", "OC_MARKET")
        self.assertFalse(missing["ok"])
        self.assertIn("нет waynet", missing["reason"])

        unknown = bridge.route("WORLD.ZEN", "OC_GATE", "НЕТ_ТАКОГО")
        self.assertFalse(unknown["ok"])
        self.assertIn("goal", unknown["reason"])

    def test_focus_and_dialog_are_two_different_turns(self):
        """npc_focus не обязан давать реплику, dialog_open — даёт и варианты.

        Это проверка контракта с движком: оба события шлются теперь из самого
        моста, и раньше на любое из них режиссёр обязан был что-то сказать.
        """
        self.bridge.feed({"type": "hello", "profile_id": "p1", "capabilities": ["npc_say", "dialog_choice"]})
        self.bridge.feed({"type": "world_snapshot", "world_name": "WORLD.ZEN", "seq": 1,
                          "game_time": 481,
                          "npcs_nearby": [{"npc_id": "NPC:13", "display_name": "Торус"}]})

        # взгляд: модель решила промолчать — в движок не уходит ничего
        self.llm.replies = [LlmReply(text="(молчит)", tool_calls=[])]
        self.bridge.feed({"type": "event", "event_id": "e-1", "kind": "npc_focus",
                          "world_name": "WORLD.ZEN", "npc_id": "NPC:13", "distance": 1.8})
        self.assertFalse(any(f["type"] == "commands" for f in self.out))

        # разговор: одна реплика и варианты ответа игроку
        self.llm.replies = [LlmReply(tool_calls=[
            {"id": "1", "function": {"name": "npc_say",
                                     "arguments": {"npc_id": "NPC:13", "text": "Чего надо?"}}},
            {"id": "2", "function": {"name": "dialog_choice",
                                     "arguments": {"npc_id": "NPC:13",
                                                   "options": ["Я к тебе по делу", "Ничего. Проходил мимо"]}}},
        ])]
        self.bridge.feed({"type": "event", "event_id": "e-2", "kind": "dialog_open",
                          "world_name": "WORLD.ZEN", "npc_id": "NPC:13"})
        batch = next(f for f in self.out if f["type"] == "commands")
        tools = [c["tool"] for c in batch["commands"]]
        self.assertEqual(tools, ["npc_say", "dialog_choice"])

        for c in batch["commands"]:
            self.bridge.feed({"type": "command_result", "cmd_id": c["cmd_id"], "status": "ok"})
        choice = next(f for f in self.out if f["type"] == "dialog_choice")
        self.assertEqual(len(choice["options"]), 2)


class TestPlayerSaysItself(unittest.TestCase):
    def setUp(self):
        self.store = fresh_store()
        self.mem = Memory(self.store, HashingEmbedder(dim=64))
        self.llm = ScriptedLlm()
        self.out: list[dict] = []
        self.tts = TtsEngine(cache_dir=pathlib.Path(tempfile.mkdtemp()))
        self.director = Director(self.store, self.mem, self.llm)
        self.bridge = Bridge(self.store, self.director, self.tts, self.mem, self.out.append)
        self.validator = Validator(store=self.store)

    """Шаг ③: игрок говорит своими словами, а не выбирает из вариантов.

    Контракт между движком и режиссёром: `dialog_open` → NPC отвечает и зовёт
    `ask_player`; игра открывает человеку поле ввода и шлёт `player_say`; на
    `player_say` отвечает уже NPC, и снова `ask_player`. Скриптовые варианты
    (`dialog_choice`) в этом круге не нужны, но и не запрещены.
    """

    def test_dialog_open_asks_player_and_echoes_hint(self):
        self.bridge.feed({"type": "hello", "profile_id": "p3",
                          "capabilities": ["npc_say", "ask_player"]})
        self.bridge.feed({"type": "world_snapshot", "world_name": "WORLD.ZEN", "seq": 1,
                          "game_time": 500,
                          "npcs_nearby": [{"npc_id": "NPC:13", "display_name": "Торус"}]})

        self.llm.replies = [LlmReply(tool_calls=[
            {"id": "1", "function": {"name": "npc_say",
                                     "arguments": {"npc_id": "NPC:13", "text": "Говори."}}},
            {"id": "2", "function": {"name": "ask_player",
                                     "arguments": {"npc_id": "NPC:13", "hint": "ответить Торуса"}}},
        ])]
        self.bridge.feed({"type": "event", "event_id": "e-31", "kind": "dialog_open",
                          "world_name": "WORLD.ZEN", "npc_id": "NPC:13"})

        batch = next(f for f in self.out if f["type"] == "commands")
        self.assertEqual([c["tool"] for c in batch["commands"]], ["npc_say", "ask_player"])

        for c in batch["commands"]:
            self.bridge.feed({"type": "command_result", "cmd_id": c["cmd_id"], "status": "ok"})
        awaiting = next(f for f in self.out if f["type"] == "awaiting_player")
        self.assertEqual(awaiting["npc_id"], "NPC:13")
        self.assertEqual(awaiting["hint"], "ответить Торуса")

    def test_player_say_is_a_dialog_turn(self):
        """Реплика игрока ведёт к ответу NPC, а не к молчанию."""
        self.bridge.feed({"type": "hello", "profile_id": "p4",
                          "capabilities": ["npc_say", "ask_player"]})
        self.bridge.feed({"type": "world_snapshot", "world_name": "WORLD.ZEN", "seq": 1,
                          "game_time": 501,
                          "npcs_nearby": [{"npc_id": "NPC:13", "display_name": "Торус"}]})

        self.bridge.feed({"type": "event", "event_id": "e-32", "kind": "player_say",
                          "world_name": "WORLD.ZEN", "npc_id": "NPC:13",
                          "text": "Мне нужен пропуск в Старый лагерь."})
        self.assertEqual(slot_for("player_say"), "dialog")

        messages = self.llm.calls[-1]
        joined = "\n".join(str(m.get("content", "")) for m in messages)
        self.assertIn("пропуск", joined)
        self.assertIn("ask_player", joined)

    def test_ask_player_requires_a_live_npc(self):
        """Нельзя ждать реплику от мёртвого или несуществующего NPC."""
        bad = ToolCall(call_id="1", tool="ask_player", args={"npc_id": "NPC:404"})
        r = self.validator.validate(bad, world_name="WORLD.ZEN")
        self.assertFalse(r.ok)
        self.assertEqual(r.reason, "unknown_npc")


class TestSnapshotEchoLlm(unittest.TestCase):
    """Живая заглушка для проверки моста: адресат берётся из контекста."""

    def test_prefers_nearby_block_over_dossier(self):
        from ai_director.llm import first_npc_id
        messages = [
            {"role": "system", "content": 'ДОСЬЕ NPC\n[{"npc_id": "NPC:0"}]'},
            {"role": "user", "content": "Рядом:\n- NPC:212 (Стражник) GUARD"},
        ]
        self.assertEqual(first_npc_id(messages), "NPC:212")

    def test_takes_first_npc_id_from_context(self):
        from ai_director.llm import SnapshotEchoLlm, first_npc_id
        messages = [{"role": "system",
                     "content": "Рядом:\n- NPC:212 (Стражник) 2 [NEUTRAL]\n- NPC:415 (Диего) 8"}]
        self.assertEqual(first_npc_id(messages), "NPC:212")

        reply = SnapshotEchoLlm("Привет").complete(messages)
        self.assertFalse(reply.error)
        self.assertEqual(reply.tool_calls[0]["function"]["name"], "npc_say")
        args = reply.tool_calls[0]["function"]["arguments"]
        self.assertEqual(args["npc_id"], "NPC:212")
        self.assertEqual(args["text"], "Привет")

    def test_without_npc_in_context_there_is_no_tool_call(self):
        from ai_director.llm import SnapshotEchoLlm
        reply = SnapshotEchoLlm("Привет").complete([{"role": "user", "content": "пусто"}])
        self.assertEqual(reply.tool_calls, [])

    def test_player_is_never_the_addressee(self):
        """Регрессия живого бага: герой получал собственную реплику (`npc_say NPC:0`).

        В прогоне 19:50 снимок пришёл с пустым `npcs_nearby`, поиск провалился
        до досье, а там первым стоит сам игрок — и заглушка заговорила его
        голосом. Строка игрока теперь `Игрок: NPC:0 (…)`, id героя исключён.
        """
        from ai_director.llm import first_npc_id
        messages = [
            {"role": "system", "content": 'ДОСЬЕ NPC\n[{"npc_id": "NPC:0"}, {"npc_id": "NPC:13"}]'},
            {"role": "user", "content": "СРЕЗ МИРА\nИгрок: NPC:0 (Я), hp=40\n"
                                       "Рядом никого: только ты и мир."},
        ]
        self.assertNotEqual(first_npc_id(messages), "NPC:0")
        self.assertEqual(first_npc_id(messages), "NPC:13")

    def test_empty_world_gives_no_speech_at_all(self):
        """Рядом никого и в событии нет адресата — молчим, а не говорим героем."""
        from ai_director.llm import SnapshotEchoLlm, first_npc_id
        messages = [
            {"role": "system", "content": 'ДОСЬЕ NPC\n[{"npc_id": "NPC:0"}]'},
            {"role": "user", "content": "СРЕЗ МИРА\nИгрок: NPC:0 (Я), hp=40\n"
                                       "Рядом никого: только ты и мир."},
        ]
        self.assertEqual(first_npc_id(messages), "")
        self.assertEqual(SnapshotEchoLlm("Привет").complete(messages).tool_calls, [])

    def test_event_names_the_addressee(self):
        """Фокус на NPC без соседей в срезе — говорим с тем, на кого смотрит игрок."""
        from ai_director.llm import first_npc_id
        messages = [{"role": "user", "content":
                     "СРЕЗ МИРА\nИгрок: NPC:0 (Я)\nРядом никого\n\n"
                     'СОБЫТИЕ\n{"event": "npc_focus", "npc_id": "NPC:17", "distance": 1.8}'}]
        self.assertEqual(first_npc_id(messages), "NPC:17")

    def test_focus_may_stay_silent(self):
        """На взгляд можно не отвечать; в открытом диалоге молчание запрещено.

        Игрок водит камерой постоянно. Если инструкция требует реплику на
        каждый `npc_focus`, NPC говорят без остановки, и разговор перестаёт
        быть событием.
        """
        from ai_director.prompts import ask_directive
        focus = ask_directive(slot="dialog", npc_name="Торус", event_kind="npc_focus")
        talk = ask_directive(slot="dialog", npc_name="Торус", event_kind="dialog_open")
        self.assertIn("Молчание", focus)
        self.assertIn("слово игроку", talk)
        # Имён инструментов в хвосте инструкции НЕТ намеренно. Живые прогоны
        # (2026-12-11, 2026-12-12) показали: слабая бесплатная модель копирует
        # увиденное в речь, и в субтитре оказывается «Теперь нужно вызвать
        # ask_player» или строка кода. Что вызывать, сказано в неизменном
        # префиксе (TOOL_GUIDE) и в схеме инструментов — этого достаточно.
        for name in ("npc_say", "ask_player", "dialog_choice", "log_thought"):
            self.assertNotIn(name, talk)
            self.assertNotIn(name, focus)
        from ai_director.prompts import DIALOG_RULES, TOOL_GUIDE
        self.assertIn("npc_say", DIALOG_RULES)
        self.assertIn("ask_player", DIALOG_RULES)
        self.assertIn("npc_say", TOOL_GUIDE)


class TestEventPayload(unittest.TestCase):
    """Событие движка несёт только npc_id — имя и роль добирает режиссёр."""

    def test_display_name_comes_from_snapshot(self):
        from ai_director.director import Director
        with tempfile.TemporaryDirectory() as d:
            store = WorldStateStore(pathlib.Path(d) / "w.sqlite")
            store.apply_snapshot(WorldSnapshot.from_raw({
                "type": "world_snapshot", "seq": 1, "world_name": "WORLD.ZEN", "game_time": 481,
                "npcs_nearby": [{"npc_id": "NPC:13", "script_name": "NPC:13",
                                 "display_name": "Торус", "distance": 2.0, "hp": 100,
                                 "guild": "1", "dead": False}],
            }))
            llm = ScriptedLlm([LlmReply(text="", tool_calls=[])])
            mem = Memory(store=store)
            dr = Director(store=store, memory=mem, client=llm, tools=load_tools_spec())
            ev = Event(kind="npc_focus", payload={"npc_id": "NPC:13", "distance": 2.0})
            dr.handle(slot=slot_for(ev.kind), world_name="WORLD.ZEN", event=ev)
            prompt = "\n".join(m["content"] for m in llm.calls[0])
            self.assertIn("Торус", prompt)


if __name__ == "__main__":
    unittest.main(verbosity=2)


class TestReferenceSkipsMeta(unittest.TestCase):
    """Режиссёрский мусор не должен попадать в субтитр.

    Живой кадр 2026-12-11: в диалоговом окне стояло «Диего сказал: "Ты, что ли,
    хоть какой-то старый дровосек?.." Теперь нужно вызвать ask_player, чтобы
    игрок ответил». Это не реплика NPC, а рассуждение режиссёра, и игрок видел
    его вместо разговора.
    """

    def test_meta_tail_is_cut(self):
        from ai_director.director import _as_npc_line
        raw = ('Диего сказал: "Ты, что ли, хоть какой-то старый дровосек? Чего в '
               'дыре такого случилось?" Теперь нужно вызвать ask_player, чтобы игрок ответил.')
        self.assertEqual(_as_npc_line([raw]),
                         "Ты, что ли, хоть какой-то старый дровосек? Чего в дыре такого случилось?")

    def test_plain_line_is_untouched(self):
        from ai_director.director import _as_npc_line
        self.assertEqual(_as_npc_line(["Ты кто такой? Здесь чужих не любят."]),
                         "Ты кто такой? Здесь чужих не любят.")

    def test_tool_call_with_ask_player_still_yields_text(self):
        from ai_director.director import _as_npc_line
        self.assertEqual(_as_npc_line(['npc_say(npc_id="NPC:1", text="Чего тебе? Проходи.") ask_player()']),
                         "Чего тебе? Проходи.")

    def test_instruction_echo_is_not_a_line(self):
        """Модель повторяет инструкцию вместо речи — промолчать лучше.

        Слабые бесплатные шлюзы (2026-12-12) отвечали в диалоге буквально
        «Теперь нужно вызвать ask_player, чтобы игрок ответил» или «Вызываю
        npc_say с репликой». Игрок видел это вместо реплики Ксардаса.
        """
        from ai_director.director import _as_npc_line
        for bad in ["Теперь нужно вызвать ask_player, чтобы игрок ответил.",
                    "Вызываю npc_say с репликой.",
                    '{"text": "Чего тебе?"}',
                    "Использую инструмент, чтобы ответить."]:
            self.assertEqual(_as_npc_line([bad]), "", bad)

    def test_explanation_tail_is_cut(self):
        """Хвост-пересказ после реплики — не речь NPC."""
        from ai_director.director import _as_npc_line
        self.assertEqual(_as_npc_line(["Чего тебе? Проходи. — сказал он, и замолчал."]),
                         "Чего тебе? Проходи.")

    def test_emotion_parentheses_are_cut(self):
        from ai_director.director import _as_npc_line
        self.assertEqual(_as_npc_line(["Чего тебе? (усмехаясь)"]), "Чего тебе?")

    def test_speaker_prefix_is_cut(self):
        """Имя в начале реплики задваивается: журнал добавляет его сам.

        Живой прогон 2026-12-12: в журнале стояло «Ксардас: Ксардас: Дай бог,
        молчи!». Чистим, только когда слева действительно имя.
        """
        from ai_director.director import _as_npc_line
        self.assertEqual(_as_npc_line(["Ксардас: Дай бог, молчи!"], "Ксардас"),
                         "Дай бог, молчи!")
        self.assertEqual(_as_npc_line(["Диего: Чего тебе?"], "Ксардас"),
                         "Чего тебе?")
        # Без двоеточия после одного слова ничего не режем.
        self.assertEqual(_as_npc_line(["Дай бог, молчи!"], "Ксардас"),
                         "Дай бог, молчи!")

    def test_tool_result_echo_is_not_a_line(self):
        """Эхо результата инструмента — не речь NPC (живой прогон 2026-12-12)."""
        from ai_director.director import _as_npc_line
        for bad in ['Дай бог, молчи! Возвращаемое слово: "Кто"',
                    "Возвращаю реплику игроку."]:
            out = _as_npc_line([bad])
            self.assertNotIn("Возвраща", out, bad)


class TestOneSayPerTurn(unittest.TestCase):
    """В диалоге не может быть двух реплик в одном ходу.

    Живой прогон 2026-12-12: бесплатная модель прислала пять `npc_say` подряд,
    и игрок увидел монолог из пяти фраз без паузы.
    """

    def test_extra_says_are_dropped_in_dialog(self):
        from ai_director.director import _one_say_per_turn
        from ai_director.models import ToolCall
        calls = [ToolCall(call_id=str(i), tool="npc_say",
                          args={"npc_id": "NPC:2", "text": f"фраза {i}"}) for i in range(4)]
        calls.append(ToolCall(call_id="ask", tool="ask_player", args={"npc_id": "NPC:2"}))
        out = _one_say_per_turn(calls, "dialog")
        says = [c for c in out if c.tool == "npc_say"]
        self.assertEqual(len(says), 1)
        # Остаётся последняя: к ней модель шла, первые — разогрев.
        self.assertEqual(says[0].args["text"], "фраза 3")
        # Остальные инструменты не потеряны.
        self.assertTrue(any(c.tool == "ask_player" for c in out))

    def test_non_dialog_slot_is_untouched(self):
        from ai_director.director import _one_say_per_turn
        from ai_director.models import ToolCall
        calls = [ToolCall(call_id="a", tool="npc_say", args={"npc_id": "NPC:1", "text": "раз"}),
                 ToolCall(call_id="b", tool="npc_say", args={"npc_id": "NPC:2", "text": "два"})]
        self.assertEqual(len(_one_say_per_turn(calls, "crowd")), 2)


class TestDialogueHistory(unittest.TestCase):
    """История разговора уходит в промпт — иначе NPC знакомится заново."""

    def test_history_block_lists_both_voices(self):
        from ai_director.prompts import dialog_history_block
        block = dialog_history_block([
            {"speaker": "npc", "text": "Чего тебе?"},
            {"speaker": "player", "text": "Кто ты?"},
        ], npc_name="Диего")
        self.assertIn("Диего: Чего тебе?", block)
        self.assertIn("Игрок: Кто ты?", block)

    def test_player_line_is_stored_by_bridge(self):
        """Реплика игрока пишется в историю: раньше в ней был только NPC."""
        from ai_director.bridge import Bridge
        from ai_director.director import Director
        from ai_director.llm import ScriptedLlm
        from ai_director.memory import HashingEmbedder, Memory
        from ai_director.models import Event
        from ai_director.tts import TtsEngine
        from ai_director.worldstate import WorldStateStore
        with tempfile.TemporaryDirectory() as d:
            store = WorldStateStore(pathlib.Path(d) / "w.sqlite")
            mem = Memory(store, HashingEmbedder())
            client = ScriptedLlm([])
            bridge = Bridge(store, Director(store, mem, client), TtsEngine(cache_dir=pathlib.Path(d)),
                            mem, lambda _f: None)
            bridge.profile_id = "p1"
            bridge.capabilities = {"npc_say"}
            # Кадр движка плоский: `npc_id` и `text` лежат рядом с `kind`.
            bridge._on_event({"type": "event", "kind": "player_say", "seq": 1,
                              "world_name": "WORLD.ZEN",
                              "npc_id": "NPC:1", "text": "Кто ты?"})
            rows = store.recent_dialogues("NPC:1", 5)
            self.assertTrue(any(r["speaker"] == "player" and r["text"] == "Кто ты?" for r in rows))
