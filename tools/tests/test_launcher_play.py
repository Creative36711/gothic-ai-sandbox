"""Лаунчер: команда `play` — единственная кнопка для человека.

Тест держит главное свойство, которое легко потерять: мост, поднятый
лаунчером, лаунчер же и гасит. Иначе после «нет игры» в порту остаётся
висеть сирота, и следующий `play` молча подключится к нему вместо того,
чтобы сказать правду.
"""
from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import pathlib
import socket
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

_spec = importlib.util.spec_from_file_location("launcher_mod", ROOT / "launcher" / "launcher.py")
launcher = importlib.util.module_from_spec(_spec)
assert _spec.loader
_spec.loader.exec_module(launcher)


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class TestPlay(unittest.TestCase):
    def test_bridge_alive_is_false_on_free_port(self):
        self.assertFalse(launcher.bridge_alive(free_port()))

    def test_play_stops_its_own_bridge_when_game_is_missing(self):
        port = free_port()
        rc = launcher.main(["play", "--port", str(port), "--fake",
                            "--exe", str(ROOT / "no-such-game.exe")])
        self.assertEqual(rc, 1)
        self.assertFalse(launcher.bridge_alive(port), "мост остался висеть сиротой")

    def test_play_returns_error_when_exe_is_not_configured(self):
        rc = launcher.main(["play", "--port", str(free_port()), "--exe", str(ROOT / "nope.exe")])
        self.assertEqual(rc, 1)


class TestKeyFile(unittest.TestCase):
    """Ключ из файла: пользователь кладёт его как удобно, читаем однозначно."""

    def test_key_file_with_note_line(self):
        with tempfile.TemporaryDirectory() as d:
            f = pathlib.Path(d) / "OpenRouter.txt"
            f.write_text("ключ для OpenRouter\n\nsk-or-v1-abcdef123456\n", encoding="utf-8")
            self.assertEqual(launcher._read_key_file(f), "sk-or-v1-abcdef123456")

    def test_key_file_without_prefix(self):
        with tempfile.TemporaryDirectory() as d:
            f = pathlib.Path(d) / "k.txt"
            f.write_text("\n\nAQVN-secret\n", encoding="utf-8")
            self.assertEqual(launcher._read_key_file(f), "AQVN-secret")

    def test_empty_file_is_reported_not_saved(self):
        with tempfile.TemporaryDirectory() as d:
            f = pathlib.Path(d) / "empty.txt"
            f.write_text("   \n\n", encoding="utf-8")
            self.assertEqual(launcher._read_key_file(f), "")
            rc = launcher.main(["key", "set", "--provider", "openrouter", "--from-file", str(f)])
            self.assertEqual(rc, 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)


class KeySetSwitchesProvider(unittest.TestCase):
    """`key set` должен переключать провайдера, а не только класть ключ.

    Реальный баг: ключ сохранялся под `openrouter`, а `provider.id` в конфиге
    оставался `proxyapi`. Дальше `probe` читал конфиг, искал ключ у proxyapi и
    отвечал «нет ключа LLM» — сразу после «сохранено». Сообщение было правдой
    про конфиг и ложью про происходящее, и потратить на это можно сколько
    угодно времени.
    """

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = pathlib.Path(self.tmp.name)
        self._old_cfg = launcher.CONFIG
        self._old_secrets = launcher._secrets_path
        launcher.CONFIG = base / "config.json"
        launcher._secrets_path = lambda: base / "secrets.json"
        self.addCleanup(self._restore)

    def _restore(self) -> None:
        launcher.CONFIG = self._old_cfg
        launcher._secrets_path = self._old_secrets

    def test_llm_key_switches_provider_id(self) -> None:
        with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False,
                                         encoding="utf-8") as f:
            f.write("sk-or-v1-testtesttest\n")
            path = f.name
        self.addCleanup(lambda: pathlib.Path(path).unlink(missing_ok=True))

        rc = launcher.main(["key", "set", "--provider", "openrouter",
                            "--from-file", path])
        self.assertEqual(rc, 0)

        cfg = launcher.load_config()
        self.assertEqual(cfg["provider"]["id"], "openrouter",
                         "ключ лёг под openrouter, а конфиг остался на proxyapi")
        self.assertEqual(launcher.load_keys()["llm"]["openrouter"],
                         "sk-or-v1-testtesttest")


class KeylessProviders(unittest.TestCase):
    """Шлюзы без ключа: probe не должен отсекать их проверкой «нет ключа».

    Ключевая мысль: «нет ключа» — правда про конфиг и ложь про возможность
    позвать модель. Если такая проверка стоит на входе, бесплатный провайдер
    недостижим, сколько бы он ни работал.
    """

    def test_keyless_registry_matches_providers(self) -> None:
        from ai_director.presets import DEFAULT_PROVIDERS
        for pid in launcher.KEYLESS_PROVIDERS:
            self.assertIn(pid, DEFAULT_PROVIDERS,
                          f"{pid} нет в DEFAULT_PROVIDERS — probe упадёт на base_url")

    def test_keyless_have_base_url(self) -> None:
        """У каждого провайдера без ключа должен быть адрес.

        `local` тоже без ключа и живёт по http://127.0.0.1 — он не публичный
        шлюз, и требовать от него https бессмысленно. Важен не протокол, а
        что base_url задан: с пустым адресом probe уйдёт в никуда.
        """
        from ai_director.presets import DEFAULT_PROVIDERS
        for pid in launcher.KEYLESS_PROVIDERS:
            self.assertTrue(DEFAULT_PROVIDERS[pid].base_url,
                            f"у {pid} нет base_url")

    def test_preset_anonym_models_exist(self) -> None:
        from ai_director.presets import DEFAULT_PRESETS
        for name in ("anonym", "anonym_slow"):
            self.assertIn(name, DEFAULT_PRESETS)
            self.assertEqual(DEFAULT_PRESETS[name].price_10h, 0)


class PresetSwitchesProvider(unittest.TestCase):
    """Пресет должен переключать и провайдера, иначе он врёт про себя.

    `preset anonym` задаёт модели OVH, но пока provider.id оставался proxyapi,
    запрос уходил не туда, и «бесплатный шлюз не работает» было неверным
    выводом из верного наблюдения.
    """

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = pathlib.Path(self.tmp.name)
        self._old_cfg = launcher.CONFIG
        launcher.CONFIG = base / "config.json"
        self.addCleanup(lambda: setattr(launcher, "CONFIG", self._old_cfg))

    def test_anonym_presets_select_their_provider(self) -> None:
        from ai_director.presets import DEFAULT_PRESETS
        for name, want in (("anonym", "ovh"), ("anonym_slow", "pollinations")):
            with self.subTest(preset=name):
                launcher.main(["preset", name])
                self.assertEqual(launcher.load_config()["provider"]["id"], want)
                self.assertEqual(DEFAULT_PRESETS[name].provider, want)


class FreshSession(unittest.TestCase):
    """`play --fresh` гасит мост прошлого запуска и откладывает его базу.

    Живой урок 2026-12-09: в `.cache/world.sqlite3` было 19 событий
    `session_started` и 16 команд ещё до старта игры. Я искал баг в движке,
    который исправно писал по одному событию за сессию — просто сессий было
    девятнадцать, и держал их мост, оставшийся от прошлого запуска.
    """

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cache = pathlib.Path(self.tmp.name)

    def test_fresh_state_rotates_db(self) -> None:
        db = self.cache / "world.sqlite3"
        db.write_bytes(b"SQLite format 3\x00old session")
        msg = launcher.fresh_state(self.cache)
        self.assertFalse(db.exists(), "база должна уйти с рабочего имени")
        self.assertTrue((self.cache / "world.sqlite3.bak").exists(),
                        "старую базу надо сохранить для разбора, а не удалять")
        self.assertIn("world.sqlite3.bak", msg)

    def test_fresh_state_without_db(self) -> None:
        self.assertEqual(launcher.fresh_state(self.cache), "база ещё не создана")

    def test_fresh_state_overwrites_previous_backup(self) -> None:
        (self.cache / "world.sqlite3").write_bytes(b"new")
        (self.cache / "world.sqlite3.bak").write_bytes(b"older")
        launcher.fresh_state(self.cache)
        self.assertEqual((self.cache / "world.sqlite3.bak").read_bytes(), b"new")


class ConfigWithBom(unittest.TestCase):
    """Конфиг с BOM должен читаться: его правит PowerShell 5.1 и блокнот.

    Set-Content -Encoding UTF8 в PowerShell 5.1 пишет BOM. Строгий utf-8
    падает на нём с «Unexpected UTF-8 BOM» — файл при этом синтаксически
    верный, и сообщение уводит от настоящей причины.
    """

    def test_loads_bom_config(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = pathlib.Path(tmp) / "config.json"
            cfg.write_bytes("\ufeff".encode() + b'{"preset": "anonym", "provider": {"id": "ovh"}}')
            old = launcher.CONFIG
            launcher.CONFIG = cfg
            try:
                got = launcher.load_config()
            finally:
                launcher.CONFIG = old
            self.assertEqual(got["provider"]["id"], "ovh")


class FreshStateBusyFile(unittest.TestCase):
    """Занятая база: fresh_state обязан сказать правду, а не «отложено».

    Windows не переименовывает открытый файл. Если проглотить PermissionError
    и напечатать «отложено», следующий прогон покажет накопленные события — и
    это снова будет выглядеть как баг движка, который пишет по событию за
    сессию. Проверено живьём 2026-12-09.
    """

    def test_busy_db_reports_truth(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = pathlib.Path(tmp) / "world.sqlite3"
            db.write_bytes(b"open")
            old = pathlib.Path.rename
            def boom(self, target):
                raise PermissionError(32, "sharing violation")
            pathlib.Path.rename = boom
            try:
                msg = launcher.fresh_state(pathlib.Path(tmp))
            finally:
                pathlib.Path.rename = old
            self.assertIn("держит живой мост", msg)
            self.assertTrue(db.exists(), "файл нельзя терять при отказе")


class PlayDefaults(unittest.TestCase):
    """По умолчанию — быстрый сейв, а не спавн мира.

    Живой прогон: `-w WORLD.ZEN` на этой сборке падает с 0xC0000005 (access
    violation) до загрузки мира, а `-save q` стартует за 9–11 секунд. Если
    лаунчер молча выбирает падающий путь, человек видит «игра не работает».
    """

    def test_free_port_is_free(self) -> None:
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            busy = int(s.getsockname()[1])
        got = launcher.free_port()
        self.assertNotEqual(got, busy)
        self.assertFalse(launcher.bridge_alive(got))


class Detach(unittest.TestCase):
    """`--detach` должен возвращать управление агенту.

    Без него `play` ждёт мост, пока не закроют окно. В канале задача за это
    время остаётся `claimed`: нельзя ни посмотреть, что в игре, ни поставить
    следующую — канал занят одной командой.
    """

    def test_detach_returns_after_game_start(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = pathlib.Path(tmp) / "config.json"
            exe = pathlib.Path(tmp) / "fake.exe"
            exe.write_bytes(b"MZ")
            cfg.write_text(json.dumps({
                "provider": {"id": "ovh"}, "preset": "anonym",
                "game": {"opengothic_exe": str(exe)},
                "bridge": {"host": "127.0.0.1", "port": free_port()},
            }), encoding="utf-8")
            old = launcher.CONFIG
            launcher.CONFIG = cfg
            old_popen = launcher.subprocess.Popen
            started = []

            class FakeProc:
                pid = 4242
                returncode = None
                stdout = None
                def poll(self): return None
                def wait(self, timeout=None): return 0
                def terminate(self): pass
                def kill(self): pass

            kwargs = []

            def fake_popen(*a, **k):
                started.append(a)
                kwargs.append(k)
                return FakeProc()

            launcher.subprocess.Popen = fake_popen
            try:
                rc = launcher.main(["play", "--no-bridge", "--detach", "--timeout", "1"])
            finally:
                launcher.subprocess.Popen = old_popen
                launcher.CONFIG = old
            self.assertEqual(rc, 0)
            self.assertTrue(started, "игра должна быть запущена")
            self.assertTrue(kwargs and kwargs[0].get("stdout") is launcher.subprocess.DEVNULL,
                            "игра не должна наследовать pipe: relay-задача висела "
                            "в claimed, пока игра держала вывод")


class PlayWarnings(unittest.TestCase):
    """`play` говорит человеку правду ДО запуска, а не молчит.

    Живой урок: сборка без нашего слоя писала `-devready` и выглядела
    здоровой — человек играл в обычную «Готику» и не понимал, почему NPC
    молчат. Такие вещи нужно называть до того, как он полчаса искал причину.
    """

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = pathlib.Path(self.tmp.name)
        self._old_secrets = launcher._secrets_path
        launcher._secrets_path = lambda: base / "secrets.json"
        self.addCleanup(lambda: setattr(launcher, "_secrets_path", self._old_secrets))

    def _cfg(self, preset: str, provider: str) -> dict:
        return {"preset": preset, "provider": {"id": provider},
                "tts": {"id": "fishaudio"}}

    def test_fake_says_its_a_stub(self) -> None:
        lines = launcher.play_warnings(self._cfg("anonym", "ovh"), fake=True)
        self.assertTrue(any("--fake" in ln for ln in lines))

    def test_no_key_on_paid_provider_is_named(self) -> None:
        lines = launcher.play_warnings(self._cfg("naemnik", "proxyapi"))
        self.assertTrue(any("нет ключа LLM" in ln for ln in lines),
                        "человек должен узнать о молчании до запуска игры")

    def test_no_key_suggests_keyless_gateway(self) -> None:
        lines = " ".join(launcher.play_warnings(self._cfg("naemnik", "proxyapi")))
        self.assertIn("anonym", lines, "должен быть назван бесплатный путь")

    def test_keyless_provider_is_not_a_problem(self) -> None:
        lines = " ".join(launcher.play_warnings(self._cfg("anonym", "ovh")))
        self.assertNotIn("нет ключа LLM", lines,
                         "бесплатный шлюз не требует ключа — это не ошибка")

    def test_missing_tts_key_is_warning_not_error(self) -> None:
        lines = " ".join(launcher.play_warnings(self._cfg("anonym", "ovh")))
        self.assertIn("озвучк", lines)
        self.assertIn("нормально", lines)


class FirstHello(unittest.TestCase):
    """Доказательство «мост слышит мир» — кадры в `/metrics`, не маркер мира."""

    def test_no_hello_when_bridge_is_silent(self) -> None:
        self.assertFalse(launcher.wait_first_hello(free_port(), timeout=0.5))

    def test_hello_detected_from_bridge_metrics(self) -> None:
        import threading
        from http.server import BaseHTTPRequestHandler, HTTPServer

        class H(BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802
                body = json.dumps({"stats": {"frames_in": 3}}).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):  # тишина в выводе тестов
                pass

        srv = HTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.shutdown)
        self.assertTrue(launcher.wait_first_hello(srv.server_address[1], timeout=5))


class BrokenConfig(unittest.TestCase):
    """Побитый конфиг — не «лаунчер сломан», а «файл побился».

    Живой случай 2026-12-10: после BSOD на ПК `launcher/config.json` был
    601 байтом нулей. `load_config` падал трейсбеком из `json.loads`, и
    человек видел стек вместо подсказки. Файл настроек не должен быть
    точкой отказа.
    """

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = pathlib.Path(self.tmp.name)
        self._old_cfg = launcher.CONFIG
        launcher.CONFIG = base / "config.json"
        self.addCleanup(lambda: setattr(launcher, "CONFIG", self._old_cfg))

    def test_zeroed_config_falls_back_to_example(self) -> None:
        launcher.CONFIG.write_bytes(b"\0" * 601)
        cfg = launcher.load_config()
        self.assertIn("game", cfg, "должен вернуться образец, а не трейсбек")
        self.assertFalse(launcher.CONFIG.exists(), "побитый файл отложен в сторону")
        self.assertTrue(launcher.CONFIG.with_suffix(".broken.json").exists(),
                        "копия побитого файла должна остаться для разбора")

    def test_truncated_json_falls_back(self) -> None:
        launcher.CONFIG.write_text('{"preset": "anonym"', encoding="utf-8")
        self.assertIn("game", launcher.load_config())

    def test_save_is_atomic_no_tmp_left(self) -> None:
        launcher.save_config({"preset": "anonym"})
        self.assertEqual(launcher.load_config()["preset"], "anonym")
        self.assertFalse(launcher.CONFIG.with_suffix(".tmp").exists())

    def test_missing_config_still_works(self) -> None:
        self.assertIn("game", launcher.load_config())


class OwnBridgePort(unittest.TestCase):
    """Свой мост не должен считаться «чужим процессом на порту».

    Живой случай 2026-12-10: `play` поднял мост на 8770, затем увидел, что
    порт занят, взял свободный 50968 и запустил игру туда. Игра говорила в
    пустоту, мост на 8770 ждал движок, которого никто не привёл. Признак
    своего моста — pid в `proc`, а не ответ TCP.
    """

    def test_game_gets_the_port_our_bridge_listens_on(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = pathlib.Path(tmp) / "config.json"
            exe = pathlib.Path(tmp) / "fake.exe"
            exe.write_bytes(b"MZ")
            port = free_port()
            cfg.write_text(json.dumps({
                "provider": {"id": "ovh"}, "preset": "anonym",
                "game": {"opengothic_exe": str(exe)},
                "bridge": {"host": "127.0.0.1", "port": port},
            }), encoding="utf-8")
            old_cfg = launcher.CONFIG
            launcher.CONFIG = cfg
            argv_seen = []

            class FakeProc:
                pid = 5150
                returncode = None
                stdout = None
                def poll(self): return None
                def wait(self, timeout=None): return 0
                def terminate(self): pass
                def kill(self): pass

            orig_popen = launcher.subprocess.Popen
            orig_alive = launcher.bridge_alive
            orig_owner = launcher.port_owner
            orig_detach = launcher.wait_first_hello
            launcher.subprocess.Popen = lambda a, **k: (argv_seen.append(a), FakeProc())[1]
            launcher.bridge_alive = lambda p: True      # мост уже «слушает»
            launcher.port_owner = lambda p: 4242        # и он опознан как наш
            launcher.wait_first_hello = lambda p, timeout=30.0: True
            try:
                rc = launcher.main(["play", "--detach", "--timeout", "0.1",
                                    "--hello-timeout", "0.1"])
            finally:
                launcher.subprocess.Popen = orig_popen
                launcher.bridge_alive = orig_alive
                launcher.port_owner = orig_owner
                launcher.wait_first_hello = orig_detach
                launcher.CONFIG = old_cfg
            self.assertEqual(rc, 0)
            game_argv = [a for a in argv_seen if a and a[0] == str(exe)]
            self.assertTrue(game_argv, "игра должна быть запущена")
            self.assertIn(f"127.0.0.1:{port}", game_argv[0],
                          "игра ушла не на тот порт, где слушает наш мост")


class QuickSaveFallback(unittest.TestCase):
    """Нет сейва — не грузим несуществующий `q`, а начинаем новую игру.

    Живой случай 2026-12-10: после BSOD каталог `Saves/current` был пуст,
    `play` подал `-save q`, и игра висела на загрузке (CPU рос, маркер
    `-devready` не появлялся). Со стороны это выглядело как «мост сломался»,
    и я потратил на это полчаса. Проверка до запуска стоит трёх строк.
    """

    def test_quick_save_missing(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            exe = pathlib.Path(d) / "Gothic2Notr.exe"
            exe.write_bytes(b"MZ")
            self.assertFalse(launcher.quick_save_exists(exe))

    def test_quick_save_next_to_exe_is_not_a_save(self) -> None:
        # Живой прогон 2026-12-11: рядом с Gothic2Notr.exe лежала копия
        # save_slot_0.sav (7.9 МБ), движок её не загрузил и открыл меню.
        # Значит, копия рядом с exe — не сейв, и `-save q` подавать нельзя.
        with tempfile.TemporaryDirectory() as d:
            exe = pathlib.Path(d) / "Gothic2Notr.exe"
            exe.write_bytes(b"MZ")
            (pathlib.Path(d) / "save_slot_0.sav").write_bytes(b"SAV")
            self.assertFalse(launcher.quick_save_exists(exe, d),
                             "копию рядом с exe движок не грузит")

    def test_quick_save_in_saves_dir_is_a_save(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            exe = pathlib.Path(d) / "opengothic" / "Gothic2Notr.exe"
            exe.parent.mkdir(parents=True)
            exe.write_bytes(b"MZ")
            game = pathlib.Path(d) / "g2"
            (game / "Saves" / "current").mkdir(parents=True)
            (game / "Saves" / "current" / "save_slot_0.sav").write_bytes(b"PK")
            self.assertTrue(launcher.quick_save_exists(exe, str(game)))

    def test_play_without_save_starts_new_game(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = pathlib.Path(tmp) / "config.json"
            exe = pathlib.Path(tmp) / "Gothic2Notr.exe"
            exe.write_bytes(b"MZ")
            cfg.write_text(json.dumps({
                "provider": {"id": "ovh"}, "preset": "anonym",
                "game": {"opengothic_exe": str(exe), "gothic2_path": ""},
                "bridge": {"host": "127.0.0.1", "port": free_port()},
            }), encoding="utf-8")
            old_cfg = launcher.CONFIG
            launcher.CONFIG = cfg
            seen = []

            class FakeProc:
                pid = 700
                returncode = None
                stdout = None
                def poll(self): return None
                def wait(self, timeout=None): return 0
                def terminate(self): pass
                def kill(self): pass

            orig = launcher.subprocess.Popen
            launcher.subprocess.Popen = lambda a, **k: (seen.append(a), FakeProc())[1]
            try:
                launcher.main(["play", "--no-bridge", "--detach", "--timeout", "0.1"])
            finally:
                launcher.subprocess.Popen = orig
                launcher.CONFIG = old_cfg
            argv = seen[-1]
            # Без сейва и без `--new` не угадываем: открываем меню. Тихое `-w`
            # (как было раньше) — это решение за человека, и на этой сборке
            # `-w WORLD.ZEN` падал с 0xC0000005.
            self.assertNotIn("-save", argv, "нельзя просить несуществующий сейв")
            self.assertNotIn("-w", argv, "без --new мир не выбираем за человека")

    def test_no_save_starts_new_game_without_menu(self) -> None:
        """Сейва нет — новая игра через `-nomenu`, а не меню «Ворона».

        Проверено на живой игре 2026-12-11: `-nomenu` сам начинает новую игру
        (`startGame(defaultWorld())`), маркер готовности появляется за 65 с.
        Человек при этом не должен разбираться, что нажимать в меню, — его
        просто не показывают.
        """
        with tempfile.TemporaryDirectory() as tmp:
            cfg = pathlib.Path(tmp) / "config.json"
            exe = pathlib.Path(tmp) / "Gothic2Notr.exe"
            exe.write_bytes(b"MZ")
            cfg.write_text(json.dumps({
                "provider": {"id": "ovh"}, "preset": "anonym",
                "game": {"opengothic_exe": str(exe), "gothic2_path": ""},
                "bridge": {"host": "127.0.0.1", "port": free_port()},
            }), encoding="utf-8")
            old_cfg = launcher.CONFIG
            launcher.CONFIG = cfg
            seen = []

            class FakeProc:
                pid = 702
                returncode = None
                stdout = None
                def poll(self): return None
                def wait(self, timeout=None): return 0
                def terminate(self): pass
                def kill(self): pass

            orig = launcher.subprocess.Popen
            launcher.subprocess.Popen = lambda a, **k: (seen.append(a), FakeProc())[1]
            try:
                launcher.main(["play", "--no-bridge", "--detach", "--timeout", "0.1"])
            finally:
                launcher.subprocess.Popen = orig
                launcher.CONFIG = old_cfg
            self.assertIn("-nomenu", seen[-1], "без сейва нужна новая игра, а не меню")
            self.assertNotIn("-w", seen[-1], "-w на этой сборке падает")

    def test_play_new_flag_does_not_pass_world(self) -> None:
        # `--new` тоже ведёт в меню, а не в `-w`. Живой прогон 2026-12-11:
        # play.bat без сейва открыл главное меню «Ворона» — человек увидел его
        # и не понял, что нажимать. Соблазн был подставить `-w`, но
        # `-w WORLD.ZEN` на этой сборке падает (0xC0000005), а пункт
        # «Новая игра» грузит мир через onStartGame(defaultWorld()) — тем
        # самым кодом, который в игре работает.
        with tempfile.TemporaryDirectory() as tmp:
            cfg = pathlib.Path(tmp) / "config.json"
            exe = pathlib.Path(tmp) / "Gothic2Notr.exe"
            exe.write_bytes(b"MZ")
            cfg.write_text(json.dumps({
                "provider": {"id": "ovh"}, "preset": "anonym",
                "game": {"opengothic_exe": str(exe), "gothic2_path": ""},
                "bridge": {"host": "127.0.0.1", "port": free_port()},
            }), encoding="utf-8")
            old_cfg = launcher.CONFIG
            launcher.CONFIG = cfg
            seen = []

            class FakeProc:
                pid = 701
                returncode = None
                stdout = None
                def poll(self): return None
                def wait(self, timeout=None): return 0
                def terminate(self): pass
                def kill(self): pass

            orig = launcher.subprocess.Popen
            launcher.subprocess.Popen = lambda a, **k: (seen.append(a), FakeProc())[1]
            try:
                launcher.main(["play", "--no-bridge", "--detach", "--timeout", "0.1",
                               "--new"])
            finally:
                launcher.subprocess.Popen = orig
                launcher.CONFIG = old_cfg
            self.assertNotIn("-w", seen[-1],
                             "--new открывает меню: -w на этой сборке падает")


class BridgeCodeStamp(unittest.TestCase):
    """Живой мост после правки кода = старая версия в игре.

    Мост переживает перезапуск игры, поэтому «фикс есть в репозитории, тесты
    зелёные, а в игре не работает» — типичный сбой. Отпечаток кода ловит его.
    """

    def test_stamp_changes_with_code(self) -> None:
        stamp = launcher.bridge_code_stamp()
        self.assertRegex(stamp, r"^[0-9a-f]{16}$")
        target = launcher.ROOT / "ai_director" / "bridge.py"
        old = target.stat().st_mtime
        try:
            target.touch()
            self.assertNotEqual(stamp, launcher.bridge_code_stamp())
        finally:
            os.utime(target, (old, old))

    def test_stale_bridge_is_restarted(self) -> None:
        """play не должен молча использовать мост прошлой версии."""
        seen: list[list[str]] = []
        old = (launcher.bridge_alive, launcher.port_owner, launcher.subprocess.Popen,
               launcher.wait_bridge, launcher.CONFIG)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = pathlib.Path(tmp.name)
        cache = launcher.ROOT / ".cache"
        cache.mkdir(exist_ok=True)
        stamp_file = cache / "bridge.code"
        backup = stamp_file.read_text() if stamp_file.exists() else None
        stamp_file.write_text("deadbeefdeadbeef")

        class P:
            pid = 1
            returncode = None
            def poll(self): return None
            def wait(self, timeout=None): return 0
            def terminate(self): pass
            def kill(self): pass

        killed: list[list[str]] = []
        launcher.bridge_alive = lambda port: True
        launcher.port_owner = lambda port: 4242 if port == 8770 else None
        launcher.subprocess.run = lambda argv, **kw: killed.append(argv) or None
        launcher.subprocess.Popen = lambda argv, **kw: (seen.append(argv), P())[1]
        launcher.wait_bridge = lambda port, timeout=20: True
        (base / "config.json").write_text(json.dumps({"game": {"gothic2_path": str(base),
                                                              "opengothic_exe": str(base / "no.exe")}}))
        launcher.CONFIG = base / "config.json"
        try:
            with contextlib.redirect_stdout(io.StringIO()) as out:
                launcher.main(["play", "--dry-run"])
        finally:
            (launcher.bridge_alive, launcher.port_owner, launcher.subprocess.Popen,
             launcher.wait_bridge, launcher.CONFIG) = old
            if backup is None:
                stamp_file.unlink(missing_ok=True)
            else:
                stamp_file.write_text(backup)
        self.assertTrue(any("taskkill" in " ".join(k) for k in killed),
                        "старый мост обязан быть погашен")
        self.assertIn("прошлой версией кода", out.getvalue())


def _play_argv(extra_args: list[str]) -> list[str]:
    """Собрать argv игры так, как его строит `play` (без запуска движка)."""
    seen: list[list[str]] = []
    tmp = tempfile.TemporaryDirectory()
    base = pathlib.Path(tmp.name)
    game = base / "g2-g1mod-ru"
    (game / "System").mkdir(parents=True)
    (game / "System" / "Port.ini").write_text("[SETTINGS]\nWorld=World.zen\n")
    exe = base / "Gothic2Notr.exe"
    exe.write_bytes(b"MZ")
    cfg = base / "config.json"
    cfg.write_text(json.dumps({"game": {"gothic2_path": str(game), "opengothic_exe": str(exe)}}))

    class P:
        pid = 1
        returncode = None
        def poll(self): return None
        def wait(self, timeout=None): return 0
        def terminate(self): pass
        def kill(self): pass

    old = (launcher.CONFIG, launcher.subprocess.Popen, launcher.bridge_alive,
           launcher.wait_first_hello)
    launcher.CONFIG = cfg
    launcher.subprocess.Popen = lambda argv, **kw: (seen.append(argv), P())[1]
    launcher.bridge_alive = lambda port: False
    launcher.wait_first_hello = lambda port, timeout=0: True
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            launcher.main(["play", "--no-bridge", "--timeout", "0.1",
                           "--ready", str(base / "ready.json"), *extra_args])
    finally:
        (launcher.CONFIG, launcher.subprocess.Popen, launcher.bridge_alive,
         launcher.wait_first_hello) = old
        tmp.cleanup()
    return seen[-1]


class GameWindowFocus(unittest.TestCase):
    """Игру запускает `launcher.py` из окна `cmd`, и это окно остаётся сверху.

    Жалоба 2026-12-13: «play.bat не переключает на игру, консоль мешает».
    Фокус ждёт окно игры в отдельном потоке (окно Vulkan появляется через
    несколько секунд), поэтому проверяем две вещи: что приказ отдан ровно
    один раз и что ему передали именно процесс этой игры, а не поиск по имени.
    """

    def test_play_asks_for_focus_once_for_the_started_process(self) -> None:
        calls: list[object] = []
        old_focus = launcher.focus_game_window
        launcher.focus_game_window = lambda gproc, **kw: calls.append(gproc) or True
        try:
            _play_argv([])
        finally:
            launcher.focus_game_window = old_focus
        # Второй вызов раньше давал две попытки с разной сигнатурой: старая
        # перекрывала новую, и одна из них вообще не работала.
        self.assertEqual(len(calls), 1)
        self.assertEqual(getattr(calls[0], "pid", None), 1,
                         "фокус должен получить процесс, созданный этим запуском")

    def test_no_focus_and_window_mode_do_not_steal_focus(self) -> None:
        for extra in (["--no-focus"], ["--window"]):
            calls: list[object] = []
            old_focus = launcher.focus_game_window
            launcher.focus_game_window = lambda gproc, **kw: calls.append(gproc) or True
            try:
                _play_argv(extra)
            finally:
                launcher.focus_game_window = old_focus
            self.assertEqual(calls, [], f"{extra}: фокус не должен переключаться")


class RailsOff(unittest.TestCase):
    """Скриптовые диалоги выключены по умолчанию, `--scripted` их возвращает.

    Причина: ванильные меню с готовыми вариантами отвечают за игрока и мешают
    проверять свои реплики — жалоба по игре 2026-12-09. Пока рельсы резались
    перехватом трубы, режим нельзя было включать по умолчанию (порт
    перезапускал вступление, тик падал до 2 кадров в секунду). Теперь режем на
    входе — в `AI_ProcessInfos`, — и режим стал обычным.
    """

    def test_rails_off_is_default(self) -> None:
        self.assertIn("-bridge-ai-dialog", _play_argv([]))

    def test_scripted_flag_returns_vanilla_dialogs(self) -> None:
        argv = _play_argv(["--scripted"])
        self.assertIn("-bridge-scripted", argv)
        self.assertNotIn("-bridge-ai-dialog", argv)

    def test_ai_dialog_flag_kept_for_compatibility(self) -> None:
        self.assertIn("-bridge-ai-dialog", _play_argv(["--ai-dialog"]))


class ModFlag(unittest.TestCase):
    """Мод задаётся токеном `-game:<ini>`, иначе игра грузит ванильный мир.

    Проверено на живой игре 2026-12-09: `-game <путь к Port.ini>` (пара
    аргументов) upstream не разбирает вовсе — он ищет `-game:`. Игра при этом
    молча грузила G2 (newworld.zen) вместо порта G1 (World.zen).
    """

    def _run(self, game_extra: dict) -> list[str]:
        seen: list[list[str]] = []
        old_popen, old_bridge, old_hello = (launcher.subprocess.Popen, launcher.bridge_alive,
                                            launcher.wait_first_hello)
        old_cfg = launcher.CONFIG
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = pathlib.Path(tmp.name)
        game = base / "g2-g1mod-ru"
        (game / "System").mkdir(parents=True)
        (game / "System" / "Port.ini").write_text("[SETTINGS]\nWorld=World.zen\n")
        exe = base / "Gothic2Notr.exe"
        exe.write_bytes(b"MZ")
        cfg = {"game": {"gothic2_path": str(game), "opengothic_exe": str(exe), **game_extra}}
        (base / "config.json").write_text(json.dumps(cfg))
        launcher.CONFIG = base / "config.json"

        class P:
            pid = 1
            returncode = None
            def poll(self): return None
            def wait(self, timeout=None): return 0
            def terminate(self): pass
            def kill(self): pass

        launcher.subprocess.Popen = lambda argv, **kw: (seen.append(argv), P())[1]
        launcher.bridge_alive = lambda port: False
        launcher.wait_first_hello = lambda port, timeout=0: True
        try:
            launcher.main(["play", "--no-bridge", "--timeout", "0.1", "--ready",
                           str(base / "ready.json")])
        finally:
            launcher.subprocess.Popen, launcher.bridge_alive, launcher.wait_first_hello = (
                old_popen, old_bridge, old_hello)
            launcher.CONFIG = old_cfg
        return seen[-1]

    def test_mod_passed_as_single_token(self) -> None:
        argv = self._run({})
        self.assertIn("-game:Port.ini", argv, "мод обязан идти токеном -game:<ini>")
        self.assertNotIn("-game", argv, "пары `-game <путь>` upstream не понимает")

    def test_explicit_mod_ini_wins(self) -> None:
        argv = self._run({"mod_ini": "Custom.ini"})
        self.assertIn("-game:Custom.ini", argv,
                      "если мод задан в конфиге — берём его, а не Port.ini")


class Setup(unittest.TestCase):
    """`setup` — один раз, чтобы потом человеку хватало одной кнопки.

    Он должен уметь сам найти игру рядом с собой и сказать правду, если не
    нашёл. Молчаливое «ok» после которого `play` падает — худший вариант.
    """

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = pathlib.Path(self.tmp.name)
        self._old_cfg = launcher.CONFIG
        launcher.CONFIG = base / "config.json"
        self.addCleanup(lambda: setattr(launcher, "CONFIG", self._old_cfg))

    def test_setup_writes_config_with_free_preset(self) -> None:
        # Шлюз проверяется по сети: без ответа setup уходит на запасной и это
        # правильно. Тест про конфиг, поэтому сеть подменяем «не ответил».
        old_probe = launcher.cmd_probe
        launcher.cmd_probe = lambda a: 1
        try:
            rc = launcher.main(["setup", "--preset", "anonym"])
        finally:
            launcher.cmd_probe = old_probe
        cfg = launcher.load_config()
        self.assertIn(cfg["preset"], ("anonym", "anonym_alt", "anonym_slow"),
                      "пресет должен остаться бесплатным")
        self.assertIn(cfg["provider"]["id"], ("ovh", "pollinations", "grexlabs"))
        self.assertEqual(rc, 1, "без игры setup обязан сказать, что путей нет")

    def test_setup_falls_back_when_first_gateway_fails(self) -> None:
        """OVH отдаёт 429 — setup обязан попробовать запасной, а не молчать."""
        calls = []

        def probe(args):
            calls.append(launcher.load_config().get("preset"))
            return 0 if len(calls) == 2 else 1

        old_probe = launcher.cmd_probe
        launcher.cmd_probe = probe
        try:
            launcher.main(["setup", "--preset", "anonym"])
        finally:
            launcher.cmd_probe = old_probe
        # Порядок запасных — тот, что сейчас живой (2026-12-09: OVH 429,
        # GrexLabs и Pollinations отвечают). Проверяем правило, а не имя:
        # остался второй попробованный бесплатный пресет.
        self.assertEqual(calls[0], "anonym")
        self.assertEqual(launcher.load_config()["preset"], calls[1],
                         "не сработал первый — должен остаться второй")
        self.assertIn(calls[1], ("anonym_alt", "anonym_slow"))

    def test_setup_accepts_explicit_paths(self) -> None:
        base = pathlib.Path(self.tmp.name)
        game = base / "g2-g1mod-ru"
        (game / "Data").mkdir(parents=True)
        (game / "Data" / "Worlds.vdf").write_bytes(b"VDF")
        exe = base / "Gothic2Notr.exe"
        exe.write_bytes(b"MZ")
        rc = launcher.main(["setup", "--game", str(game), "--exe", str(exe)])
        cfg = launcher.load_config()
        self.assertEqual(cfg["game"]["gothic2_path"], str(game))
        self.assertEqual(cfg["game"]["opengothic_exe"], str(exe))

    def test_guess_paths_finds_game_by_worlds_vdf(self) -> None:
        base = pathlib.Path(self.tmp.name)
        game = base / "g2-g1mod-ru"
        (game / "Data").mkdir(parents=True)
        (game / "Data" / "Worlds.vdf").write_bytes(b"VDF")
        cfg = launcher.guess_paths({}, roots=[base])
        self.assertIn("gothic2_path", cfg["game"])


class BridgeLayerCheck(unittest.TestCase):
    """«Эта сборка умеет говорить с мостом» — проверка до запуска игры.

    Живой случай 2026-12-10: `setup` нашёл exe в `C:/Games/OpenGothic` и
    отчитался `ok`. Это была сборка от 12-08, то есть БЕЗ нашего слоя:
    человек запустил бы игру, полчаса ходил по Колонии и не понял, почему
    NPC молчат. Наличие exe — не доказательство.
    """

    def test_binary_with_marker_is_recognised(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            exe = pathlib.Path(d) / "x.exe"
            exe.write_bytes(b"MZ" + b"\0" * 5000 + b"-bridge-autosay" + b"\0" * 100)
            self.assertTrue(launcher.has_bridge_layer(exe))

    def test_plain_binary_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            exe = pathlib.Path(d) / "x.exe"
            exe.write_bytes(b"MZ" + b"\0" * 10000)
            self.assertFalse(launcher.has_bridge_layer(exe))

    def test_missing_file_is_not_an_error(self) -> None:
        self.assertFalse(launcher.has_bridge_layer(pathlib.Path("/nonexistent/x.exe")))

    def test_setup_ignores_example_paths(self) -> None:
        """Пути из config.example.json — не находка, их нельзя выдавать за ok."""
        with tempfile.TemporaryDirectory() as d:
            base = pathlib.Path(d)
            cfg_path = base / "config.json"
            old = launcher.CONFIG
            launcher.CONFIG = cfg_path
            try:
                example = launcher._example_config()
                cfg_path.write_text(json.dumps(example), encoding="utf-8")
                launcher.main(["setup", "--preset", "anonym"])
                cfg = launcher.load_config()
                self.assertNotEqual(cfg.get("game", {}).get("gothic2_path"),
                                    example["game"]["gothic2_path"],
                                    "путь из образца остался как будто найденный")
            finally:
                launcher.CONFIG = old


class QuickSaveLocation(unittest.TestCase):
    """`-save q` ищет сейв как ресурс, а не как файл рядом с exe.

    Живой случай 2026-12-11: `play` проверил `exe_parent/save_slot_0.sav`,
    нашёл там 7.9 МБ копию и решил, что сейв есть. Движок искал в
    `Saves/current`, не нашёл и открыл главное меню. Со стороны — «игра не
    запустилась».
    """

    def test_save_next_to_resources_is_found(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            base = pathlib.Path(d)
            exe = base / "opengothic" / "Gothic2Notr.exe"
            exe.parent.mkdir(parents=True)
            exe.write_bytes(b"MZ")
            game = base / "g2"
            (game / "Saves" / "current").mkdir(parents=True)
            (game / "Saves" / "current" / "save_slot_0.sav").write_bytes(b"PK")
            self.assertTrue(launcher.quick_save_exists(exe, str(game)))

    def test_no_save_anywhere(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            exe = pathlib.Path(d) / "Gothic2Notr.exe"
            exe.write_bytes(b"MZ")
            self.assertFalse(launcher.quick_save_exists(exe, d))


class DryRun(unittest.TestCase):
    """`--dry-run` показывает решение лаунчера, но не открывает игру.

    Живой вопрос 2026-12-11: «открылось меню „Ворона“, что нажимать?»
    Ответить по описанию можно, но дешевле показать, что именно лаунчер
    собирался запустить и где он искал сейв — без второго окна игры.
    """

    def test_dry_run_does_not_launch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = pathlib.Path(tmp) / "config.json"
            exe = pathlib.Path(tmp) / "Gothic2Notr.exe"
            exe.write_bytes(b"MZ")
            cfg.write_text(json.dumps({
                "provider": {"id": "ovh"}, "preset": "anonym",
                "game": {"opengothic_exe": str(exe), "gothic2_path": ""},
                "bridge": {"host": "127.0.0.1", "port": free_port()},
            }), encoding="utf-8")
            old_cfg = launcher.CONFIG
            launcher.CONFIG = cfg
            launched = []
            orig = launcher.subprocess.Popen
            launcher.subprocess.Popen = lambda a, **k: launched.append(a)
            try:
                rc = launcher.main(["play", "--no-bridge", "--dry-run"])
            finally:
                launcher.subprocess.Popen = orig
                launcher.CONFIG = old_cfg
            self.assertEqual(rc, 0)
            self.assertEqual(launched, [], "dry-run не должен ничего запускать")
