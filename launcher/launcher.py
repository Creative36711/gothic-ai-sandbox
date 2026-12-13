"""Лаунчер: ключи, пресет, проверки окружения.

Пока это CLI-каркас, а не окно: задача — зафиксировать *контракт* хранения
ключей и проверок. GUI (tkinter/PySide) садится сверху без изменения логики.

Ключи никогда не попадают в репозиторий:
  * Windows — DPAPI (`CryptProtectData`), файл в `%LOCALAPPDATA%\\GothicAI\\secrets.bin`;
  * Linux/macOS — файл 0600 в `~/.config/gothic-ai/secrets.json`.

    python launcher/launcher.py doctor         # проверить ПК и пути
    python launcher/launcher.py key set --provider proxyapi
    python launcher/launcher.py preset mag_kruga
    python launcher/launcher.py probe          # дешёвый запрос к LLM: жив ли ключ
    python launcher/launcher.py play           # поднять мост + запустить игру
"""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import subprocess
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from ai_director.presets import DEFAULT_PRESETS, DEFAULT_PROVIDERS  # noqa: E402

CONFIG = pathlib.Path(__file__).with_name("config.json")

# Провайдеры без ключа берём из ai_director.presets — один источник правды,
# иначе launcher пускает, а ChatClient отказывается, и это выглядит как
# «шлюз не работает».
from ai_director.presets import KEYLESS_PROVIDERS  # noqa: E402,F811


def _secrets_path() -> pathlib.Path:
    if os.name == "nt":
        base = pathlib.Path(os.environ.get("LOCALAPPDATA", pathlib.Path.home()))
        return base / "GothicAI" / "secrets.bin"
    return pathlib.Path.home() / ".config" / "gothic-ai" / "secrets.json"


def _protect(data: bytes) -> bytes:
    """DPAPI на Windows; на остальных платформах — как есть (файл 0600)."""
    if os.name != "nt":
        return data
    import ctypes
    import ctypes.wintypes as wt

    class Blob(ctypes.Structure):
        _fields_ = [("cbData", wt.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    buf = ctypes.create_string_buffer(data, len(data))
    blob_in = Blob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
    blob_out = Blob()
    if not ctypes.windll.crypt32.CryptProtectData(
            ctypes.byref(blob_in), None, None, None, None, 0, ctypes.byref(blob_out)):
        raise OSError("CryptProtectData failed")
    try:
        return ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(blob_out.pbData)


def _unprotect(data: bytes) -> bytes:
    if os.name != "nt":
        return data
    import ctypes
    import ctypes.wintypes as wt

    class Blob(ctypes.Structure):
        _fields_ = [("cbData", wt.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    buf = ctypes.create_string_buffer(data, len(data))
    blob_in = Blob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
    blob_out = Blob()
    if not ctypes.windll.crypt32.CryptUnprotectData(
            ctypes.byref(blob_in), None, None, None, None, 0, ctypes.byref(blob_out)):
        raise OSError("CryptUnprotectData failed")
    try:
        return ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(blob_out.pbData)


def save_key(kind: str, provider_id: str, key: str) -> pathlib.Path:
    path = _secrets_path()
    data: dict = {}
    if path.exists():
        try:
            data = json.loads(_unprotect(path.read_bytes()).decode())
        except (OSError, json.JSONDecodeError):
            data = {}
    data.setdefault(kind, {})[provider_id] = key
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(_protect(json.dumps(data).encode()))
    if os.name != "nt":
        path.chmod(0o600)
    return path


def load_keys() -> dict:
    path = _secrets_path()
    if not path.exists():
        return {}
    try:
        return json.loads(_unprotect(path.read_bytes()).decode())
    except (OSError, json.JSONDecodeError):
        return {}


def _example_config() -> dict:
    return json.loads((pathlib.Path(__file__).with_name("config.example.json")).read_text(encoding="utf-8-sig"))


def load_config() -> dict:
    # utf-8-sig, а не utf-8: конфиг правит человек в блокноте или PowerShell
    # 5.1, и они пишут BOM. Строгий utf-8 падает на первом же байте с
    # «Unexpected UTF-8 BOM» — при том что файл синтаксически верный.
    if not CONFIG.exists():
        return _example_config()
    try:
        return json.loads(CONFIG.read_text(encoding="utf-8-sig"))
    except (json.JSONDecodeError, UnicodeDecodeError) as e:
        # Живой случай 2026-12-10: после BSOD на ПК `launcher/config.json`
        # оказался 601 байтом нулей — файл «есть», но не читается. Падать
        # трейсбеком из `load_config` нельзя: это единственный файл настроек,
        # и человек видит «лаунчер сломан» вместо «конфиг побился».
        # Побитый файл откладываем (он может пригодиться) и работаем на
        # образце: пути к игре спросим позже, но подсказать сможем.
        broken = CONFIG.with_suffix(".broken.json")
        try:
            broken.write_bytes(CONFIG.read_bytes())
            CONFIG.unlink()
        except OSError:
            broken = CONFIG
        print(f"! конфиг {CONFIG} побит ({e}); копия в {broken.name}, "
              f"беру launcher/config.example.json")
        print("  поправь пути и сохрани заново: `launcher.py doctor` покажет, чего не хватает")
        return _example_config()


def save_config(cfg: dict) -> None:
    # Атомарно: запись во временный файл и замена. При обрыве питания (а он на
    # этой машине уже дважды ронял ПК) `write_text` оставляет файл нулевой
    # длины — и следующий запуск падает на «Expecting value: line 1 column 1».
    tmp = CONFIG.with_suffix(".tmp")
    tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(CONFIG)


# --- команды ---------------------------------------------------------------

def focus_game_window(gproc, *, timeout: float = 25.0) -> bool:
    """Вывести окно игры вперёд, как только оно появится. True — вышло.

    Ждём в отдельном потоке: окно Vulkan создаётся через несколько секунд
    после `Popen`, а `play` в это время уже должен ждать маркер мира. Если
    вынести ожидание в основной поток, игра запустится, а лаунчер будет
    «висеть» на фокусе и не покажет ни загрузку, ни предупреждения.
    """
    import threading

    from tools.game_window import activate_game_window

    def worker() -> None:
        try:
            if activate_game_window(gproc.pid, timeout=timeout):
                return
        except Exception as exc:                  # ok: фокус — не повод падать
            print(f"! окно игры не вывел наверх: {exc}")

    t = threading.Thread(target=worker, name="game-focus", daemon=True)
    t.start()
    print("окно игры вывожу наверх (консоль можно свернуть)")
    return True


def describe_engine(exe: pathlib.Path) -> str:
    """Одна строка про сборку движка: компилятор, размер, первые символы sha256.

    2026-12-13: на двух ПК совпали все данные игры (музыка, скрипты, `_work` —
    до sha256), но `Gothic2Notr.exe` были **разные**: MinGW `-O3` 25,2 МБ на
    рабочем против MSVC 20,0 МБ на личном. Разницу «звучит по-другому» иначе
    не увидеть: оба отчёта выглядят одинаково. Печатаем в `doctor` и в `play`,
    чтобы при сравнении двух машин было что сравнивать.
    """
    sys.path.insert(0, str(ROOT))
    from tools import port_lang
    fp = port_lang.engine_fingerprint(exe)
    if fp.get("error"):
        return f"движок: {exe} — {fp['error']}"
    cc = fp.get("compiler") or "компилятор неизвестен"
    bt = f" {fp['build_type']}" if fp.get("build_type") else ""
    mb = fp["size"] / (1024 * 1024)
    return (f"движок: {cc}{bt}, {mb:.1f} МБ, sha256 {fp['sha256'][:12]}")


def cmd_doctor(args: argparse.Namespace) -> int:
    cfg = load_config()
    game = cfg.get("game", {})
    ok = True
    print("== пути ==")
    for key in ("gothic2_path", "opengothic_path", "gothic1_path"):
        p = pathlib.Path(game.get(key, ""))
        mark = "ok  " if p.is_dir() else "НЕТ "
        ok &= p.is_dir()
        print(f"  {mark}{key}: {p}")
    if pathlib.Path(game.get("gothic2_path", "")).is_dir():
        vdf = pathlib.Path(game["gothic2_path"]) / "Data" / "Worlds.vdf"
        print(f"  {'ok  ' if vdf.exists() else 'НЕТ '}Worlds.vdf: {vdf}")
    exe = pathlib.Path(game.get("opengothic_exe", ""))
    if exe.is_file():
        print("  " + describe_engine(exe))
    if game.get("gothic2_path"):
        try:
            sys.path.insert(0, str(ROOT))
            from tools import port_lang
            res = port_lang.report(game["gothic2_path"])
            print(f"  язык порта: {port_lang.human(res)}")
            for src in res.get("sources", []):
                print(f"    {src['where']}: {src['lang']}")
        except Exception as err:                      # noqa: BLE001
            print(f"  язык порта: не проверить ({err})")
    print("== инструменты ==")
    for exe in ("python", "git", "cmake", "ninja"):
        found = subprocess.run(["where" if os.name == "nt" else "which", exe],
                               capture_output=True, text=True, check=False)
        path = found.stdout.strip().splitlines()[0] if found.stdout.strip() else "нет"
        print(f"  {exe}: {path}")
    print("== ключи ==")
    keys = load_keys()
    for kind, items in keys.items():
        for pid, val in items.items():
            print(f"  {kind}/{pid}: {'задан' if val else 'пустой'} ({len(val)} симв.)")
    if not keys:
        print("  ключей нет — `key set --provider proxyapi`")
    print("== пресет ==")
    preset = cfg.get("preset", "naemnik")
    p = DEFAULT_PRESETS.get(preset)
    print(f"  {preset}: {p.name if p else '?'} (~{p.price_10h if p else '?'} ₽ / 10 ч)")
    return 0 if ok else 1


def _read_key_file(path: pathlib.Path) -> str:
    """Ключ из файла: первая непустая строка, которая не похожа на заметку.

    Файлы вида «OpenRouter.txt» люди создают руками и кладут туда то ключ, то
    ``sk-or-...``, то строку «ключ: sk-or-...». Гадать не нужно: берём первую
    строку с префиксом ключа, иначе первую непустую.
    """
    text = path.read_text(encoding="utf-8-sig", errors="replace")
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    for ln in lines:
        if ln.startswith(("sk-", "sk_", "sk-or-", "gsk_", "xai-")):
            return ln
    return lines[0] if lines else ""


def cmd_key_set(args: argparse.Namespace) -> int:
    if args.provider not in DEFAULT_PROVIDERS and args.base_url is None:
        print(f"неизвестный провайдер {args.provider}; известны: {', '.join(DEFAULT_PROVIDERS)}")
        return 1
    key = args.key
    if args.from_file:
        src = pathlib.Path(args.from_file).expanduser()
        if not src.is_file():
            print(f"нет файла {src}")
            return 1
        key = _read_key_file(src)
        if not key:
            print(f"файл {src} пуст — ключа в нём нет")
            return 1
    if not key:
        if not sys.stdin.isatty():
            print("ключ не задан: `key set --key ...`, `--from-file <файл>` "
                  "или обычный запуск в терминале")
            return 1
        key = input("ключ: ").strip()
    path = save_key(args.kind, args.provider, key)
    # Ключ кладём под провайдера, но пока не переключим конфиг, `probe`/`play`
    # читают provider.id оттуда и ищут ключ не у того провайдера — получается
    # «нет ключа LLM» сразу после «сохранено». Ставим ключ = переключаем.
    if args.kind == "llm":
        cfg = load_config()
        cfg.setdefault("provider", {})["id"] = args.provider
        if args.base_url:
            cfg["provider"]["base_url"] = args.base_url
        save_config(cfg)
    # В выводе — только отпечаток: ключ не должен попадать в логи и скриншоты.
    print(f"сохранено в {path} (ключ …{key[-4:]}, {len(key)} симв.)")
    if args.kind == "llm":
        print(f"провайдер LLM переключён на {args.provider}")
    return 0


def cmd_preset(args: argparse.Namespace) -> int:
    if args.name not in DEFAULT_PRESETS:
        print(f"нет пресета {args.name}; есть: {', '.join(DEFAULT_PRESETS)}")
        return 1
    cfg = load_config()
    cfg["preset"] = args.name
    save_config(cfg)
    p = DEFAULT_PRESETS[args.name]
    if p.provider:
        cfg.setdefault("provider", {})["id"] = p.provider
        save_config(cfg)
    print(f"пресет: {p.name} (~{p.price_10h} ₽ / 10 ч), озвучка: {p.tts_policy}")
    if p.provider:
        print(f"  провайдер    {p.provider}")
    for slot, model in p.models.items():
        print(f"  {slot:<9} {model}")
    return 0


PROBE_TOOLS = [{"type": "function", "function": {
    "name": "npc_say", "description": "Сказать реплику от лица NPC",
    "parameters": {"type": "object",
                   "properties": {"npc_id": {"type": "string"}, "text": {"type": "string"}},
                   "required": ["npc_id", "text"]}}}]


def probe_gateway(provider, model: str) -> tuple[bool, str]:
    """Одна проверка шлюза: возвращает (умеет ли tool calling, чем закончилось).

    Вынесено из `cmd_probe`, чтобы `probe --free` мерил все бесплатные шлюзы
    одной меркой. Мерить ключом «ответил ли текстом» нельзя: модель без
    инструментов в игре молчит, хотя формально жива.
    """
    from ai_director.llm import ChatClient

    client = ChatClient(provider, model, timeout=60, max_retries=0)
    reply = client.complete(
        [{"role": "system", "content": "Ты режиссёр в Gothic. Собеседник: Стражник, id NPC:3."},
         {"role": "user", "content": "Стражник смотрит на тебя. Ответь репликой через npc_say."}],
        tools=PROBE_TOOLS, max_tokens=200)
    if reply.ok and reply.tool_calls:
        name = reply.tool_calls[0].get("function", {}).get("name")
        return True, f"tool_calls: {name}"
    if reply.ok:
        if not reply.text:
            return False, "пустой ответ (шлюз перегружен)"
        return False, f"без tool_calls: {reply.text[:60]!r}"
    return False, f"ошибка: {reply.error}"


def cmd_probe_free(args: argparse.Namespace) -> int:
    """Проверить все шлюзы без ключа и сказать, каким играть.

    Смысл: «бесплатный шлюз» — это не свойство репозитория, а состояние
    чужого сервиса. Проверять надо с той машины, где играют, и в тот день,
    когда играют: лимиты по IP, региональные блоки и снятые модели меняются.
    """
    from ai_director.presets import DEFAULT_PRESETS, DEFAULT_PROVIDERS, KEYLESS_PROVIDERS

    only = [p.strip() for p in args.providers.split(",") if p.strip()] if args.providers else []
    ids = only or [p for p in DEFAULT_PROVIDERS if p in KEYLESS_PROVIDERS and p != "local"]
    ok_ids: list[str] = []
    for pid in ids:
        base = DEFAULT_PROVIDERS.get(pid)
        if base is None:
            print(f"{pid:<12} нет такого шлюза")
            continue
        # Модель берём из первого пресета на этом шлюзе: пресет — это то,
        # что человек реально включит, и проверять надо именно его.
        model = ""
        for preset in DEFAULT_PRESETS.values():
            if preset.provider == pid:
                model = preset.model_for("dialog")
                break
        model = model or "default"
        ok, note = probe_gateway(base, model)
        if ok:
            ok_ids.append(pid)
        print(f"{'OK ' if ok else 'НЕТ'} {pid:<12} {model:<12} {note}")
    if not ok_ids:
        print("\nни один шлюз без ключа не ответил инструментами — проверь сеть/VPN "
              "или возьми ключ (`key set --provider proxyapi`)")
        return 1
    best = ok_ids[0]
    preset_for = next((p.id for p in DEFAULT_PRESETS.values() if p.provider == best), "")
    print(f"\nиграть: python launcher/launcher.py preset {preset_for or best}")
    if len(ok_ids) > 1:
        print(f"запасные: {', '.join(ok_ids[1:])} — переключаются тем же `preset`")
    return 0


def cmd_probe(args: argparse.Namespace) -> int:
    if getattr(args, "free", False):
        return cmd_probe_free(args)
    from ai_director.llm import ChatClient
    from ai_director.presets import load_routing

    cfg = load_config()
    keys = load_keys()
    provider_id = cfg.get("provider", {}).get("id", "proxyapi")
    cfg.setdefault("provider", {})["api_key"] = keys.get("llm", {}).get(provider_id, "")
    routing = load_routing(cfg)
    # Шлюзы без ключа существуют, и их нельзя отсекать этой проверкой: иначе
    # «нет ключа» — правда про конфиг и ложь про возможность позвать модель.
    # именно `in`, а не `.get()`: у шлюзов без ключа значение — пустая
    # строка, и она ложна. На этом легко молча вернуть запрет на ровно то,
    # что хотел разрешить.
    if not routing.provider.api_key and routing.provider.id not in KEYLESS_PROVIDERS:
        print(f"нет ключа LLM для {routing.provider.id} — `key set --provider <id>` "
              f"или пресет без ключа: {', '.join(KEYLESS_PROVIDERS)}")
        return 1
    # Живой список моделей лучше любого хардкода: бесплатные id на OpenRouter
    # меняются каждые несколько недель, и «модель не найдена» — самая частая
    # причина ложного «ключ не работает».
    candidates = free_models(routing.provider)
    model = args.model or (candidates[0] if candidates else routing.model_for("crowd"))
    if not args.model and candidates:
        print(f"свободные модели у провайдера: {', '.join(candidates[:5])}")
    print(f"проверяю модель {model} у {routing.provider.id}")
    client = ChatClient(routing.provider, model, timeout=90, max_retries=1)
    # Проверяем не «жив ли ключ», а то, что нужно игре: вернёт ли модель вызов
    # инструмента. Модель без tool calling отвечает связно и бесполезна — она
    # не может сказать реплику, и это выяснится только в игре, если не здесь.
    probe_tools = [{"type": "function", "function": {
        "name": "npc_say", "description": "Сказать реплику от лица NPC",
        "parameters": {"type": "object",
                       "properties": {"npc_id": {"type": "string"}, "text": {"type": "string"}},
                       "required": ["npc_id", "text"]}}}]
    reply = client.complete(
        [{"role": "system", "content": "Ты режиссёр в Gothic. Собеседник: Стражник, id NPC:3."},
         {"role": "user", "content": "Стражник смотрит на тебя. Ответь репликой через npc_say."}],
        tools=probe_tools, max_tokens=200)
    if reply.ok and reply.tool_calls:
        call = reply.tool_calls[0]
        print(f"OK: {routing.provider.id} / {model} вызывает инструменты "
              f"({call.get('function', {}).get('name')}); usage={reply.usage.as_dict()}")
        return 0
    if reply.ok:
        if not reply.text:
            print("модель вернула ПУСТОЙ ответ (ни текста, ни вызова) — шлюз перегружен.")
            print("  это не наша ошибка и не ошибка ключа: попробуй другой пресет "
                  "(launcher.py preset anonym_slow) или повтори позже")
        else:
            print("модель отвечает, но БЕЗ tool_calls — в игре будет молчать")
            print(f"  ответ: {reply.text[:120]!r}")
        return 1
    print(f"ошибка: {reply.error}")
    return 1


def free_models(provider) -> list[str]:
    """Бесплатные модели с поддержкой инструментов, по убыванию контекста.

    Именно с tool calling: режиссёр работает только через вызовы инструментов,
    и модель без `tools` формально «жива», но в игре не скажет ничего.
    """
    import urllib.request
    url = provider.base_url.rstrip("/") + "/models"
    try:
        with urllib.request.urlopen(url, timeout=15) as r:
            data = json.loads(r.read())
    except Exception:
        return []
    out = []
    for m in data.get("data", []):
        mid = str(m.get("id", ""))
        if not mid.endswith(":free"):
            continue
        if "tools" not in (m.get("supported_parameters") or []):
            continue
        out.append((int(m.get("context_length") or 0), mid))
    return [mid for _, mid in sorted(out, reverse=True)]


# --- play: одна кнопка ------------------------------------------------------
#
# Человеку, которому игра даётся «на пробу», нельзя показывать три терминала.
# Здесь всё, что нужно для первого результата: поднять мост, дождаться, что он
# реально слушает, запустить игру с `-bridge` и дождаться маркера готовности
# мира (`-devready`), а не «подождать двадцать секунд».

def _bridge_port(cfg: dict) -> int:
    return int(cfg.get("bridge", {}).get("port", 8770))


def bridge_alive(port: int) -> bool:
    """Мост уже поднят (второй экземпляр не нужен и вреден: порт занят)."""
    import socket
    with socket.socket() as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", port)) == 0


def wait_bridge(port: int, timeout: float = 20.0) -> bool:
    import time
    deadline = time.time() + timeout
    while time.time() < deadline:
        if bridge_alive(port):
            return True
        time.sleep(0.2)
    return False


def bridge_metrics(port: int, timeout: float = 3.0) -> dict:
    """`GET /metrics` моста. Пустой словарь — «спросить не удалось».

    Нужен, чтобы отличить «мост жив и уже играл» от «порт занят кем-то ещё»:
    `bridge_alive` проверяет только TCP-соединение и на этот вопрос не отвечает.
    """
    import urllib.request
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/metrics", timeout=timeout) as r:
            return json.loads(r.read())
    except Exception:
        return {}


def port_owner(port: int) -> int | None:
    """Кто слушает порт. Windows: netstat, потому что psutil на ПК нет.

    Нужно, чтобы `play` не подключался молча к мосту, оставшемуся от прошлого
    запуска: такой мост держит старую базу и старые счётчики, и картина в
    `.cache/world.sqlite3` перестаёт соответствовать тому, что происходит
    сейчас. Проверено живьём 2026-12-09: 19 `session_started` и 16 команд
    «до игры» — это накопленные запуски, а не поведение движка.
    """
    if os.name != "nt":
        return None
    try:
        out = subprocess.run(["netstat", "-ano", "-p", "TCP"], capture_output=True,
                             text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    for line in out.splitlines():
        parts = line.split()
        if len(parts) >= 5 and parts[0].upper() == "TCP" and "LISTENING" in line:
            if parts[1].endswith(f":{port}"):
                try:
                    return int(parts[-1])
                except ValueError:
                    return None
    return None


def fresh_state(cache_dir: pathlib.Path) -> str:
    """Отложить базу прошлых запусков, не удаляя: она нужна для разбора.

    Возвращает человекочитаемое описание — что именно отложили.
    """
    db = cache_dir / "world.sqlite3"
    if not db.exists():
        return "база ещё не создана"
    dst = cache_dir / "world.sqlite3.bak"
    if dst.exists():
        dst.unlink()
    try:
        db.rename(dst)
    except PermissionError:
        # Файл держит мост прошлой сессии (Windows не даёт переименовать
        # открытый файл). Врать «отложено» нельзя: тогда следующий прогон
        # снова покажет накопленные события, и это опять будет выглядеть
        # как баг движка. Честно говорим, что нужно сделать.
        return ("прошлую базу держит живой мост — сначала останови его: "
                "`play --fresh` гасит мост сам, если это его порт; "
                "иначе закрой окно моста")
    return f"прошлая база отложена в {dst.name}"


def bridge_code_stamp() -> str:
    """Отпечаток кода моста: размеры и mtime всех `ai_director/*.py`.

    Нужен, чтобы не играть со старым мостом после правки кода. Живой процесс
    переживает перезапуск игры, и получается худший вид бага: исправление в
    репозитории есть, тесты зелёные, а в игре работает прошлая версия. Именно
    так «отложенные события» не попали в прогон и выглядели как неработающий
    фикс.
    """
    import hashlib
    h = hashlib.sha256()
    for f in sorted((ROOT / "ai_director").rglob("*.py")):
        st = f.stat()
        h.update(f"{f.relative_to(ROOT)}:{st.st_size}:{int(st.st_mtime)}".encode())
    return h.hexdigest()[:16]


def free_port() -> int:
    """Свободный порт у ОС: для случая, когда настроенный занят чужим."""
    import socket
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def wait_bridge_free(port: int, timeout: float = 10.0) -> bool:
    """Дождаться, пока порт освободится после убийства старого моста."""
    import time
    deadline = time.time() + timeout
    while time.time() < deadline:
        if not bridge_alive(port):
            return True
        time.sleep(0.2)
    return False


def quick_save_candidates(exe: pathlib.Path, gothic2_path: str = "") -> list[pathlib.Path]:
    """Где `-save q` реально ищет `save_slot_0.sav`.

    В upstream `MainWindow::loadGame` делает `Tempest::RFile file(slot)` — то
    есть имя резолвится как ресурс, а не как файл в каталоге exe. На этой
    машине он лежит в `Saves/current/` рядом с ресурсами игры, а не рядом с
    `Gothic2Notr.exe` (там 7.9 МБ копия, которую я сначала принял за рабочий
    сейв — и это стоило прогона). Проверяем все известные места.
    """
    cands = game_save_candidates(gothic2_path, exe)
    cands.append(exe.parent / "save_slot_0.sav")
    return cands


def game_save_candidates(gothic2_path: str, exe: pathlib.Path | None = None) -> list[pathlib.Path]:
    """Места, где `-save q` действительно находит `save_slot_0.sav`.

    Проверено на живом ПК 2026-12-11: рядом с `Gothic2Notr.exe` лежит копия
    `save_slot_0.sav` (7.9 МБ), но `-save q` её НЕ грузит — движок открывает
    главное меню. Значит, копия рядом с exe не считается сейвом: иначе `play`
    подаёт `-save q`, игра показывает меню, и человек спрашивает «что нажимать».
    """
    if not gothic2_path:
        return []
    base = pathlib.Path(gothic2_path)
    cands = [base / "Saves" / "current" / "save_slot_0.sav",
             base / "Saves" / "save_slot_0.sav",
             base / "save_slot_0.sav"]
    # Если exe лежит прямо в папке игры, «файл в корне игры» и «копия рядом с
    # exe» — один и тот же файл. Такой случай считаем «сейва нет»: открыть
    # меню — безопасный провал (человек нажмёт «Продолжить» и загрузит), а
    # лишний `-save q` — это гарантированное меню без объяснения.
    if exe is not None:
        cands = [c for c in cands if c.parent != exe.parent]
    return cands


def quick_save_exists(exe: pathlib.Path, gothic2_path: str = "") -> bool:
    """Есть ли сейв, который `-save q` реально загрузит.

    Копию рядом с exe не считаем: движок её не находит (см. выше). Если сейва
    нет, честнее открыть меню и сказать, что нажать, — движок всё равно
    окажется в меню, только без объяснения.
    """
    return any(p.is_file() for p in game_save_candidates(gothic2_path, exe))


def play_warnings(cfg: dict, fake: bool = False) -> list[str]:
    """Что человеку мешает играть — до запуска, а не после.

    Правило: здесь только то, что лаунчер знает наверняка. Молчать о проблеме
    и потом показывать пустой мир хуже, чем сказать «будет молчание, но
    поле ввода и реплики работают».
    """
    from ai_director.presets import DEFAULT_PRESETS

    out: list[str] = []
    preset_id = cfg.get("preset", "naemnik")
    preset = DEFAULT_PRESETS.get(preset_id)
    provider_id = cfg.get("provider", {}).get("id", "proxyapi")
    key = ""
    try:
        key = load_keys().get("llm", {}).get(provider_id, "")
    except OSError:
        key = ""

    if fake:
        out.append("режим --fake: режиссёр — заглушка, одна фраза на всё. "
                   "Круг «фокус → реплика → поле ввода» работает, смысла в репликах нет.")
    elif not key and provider_id not in KEYLESS_PROVIDERS:
        out.append(f"нет ключа LLM для {provider_id}: NPC промолчат. "
                   f"Либо `key set --provider {provider_id}`, "
                   f"либо бесплатный шлюз: `preset anonym` (без ключа и регистрации).")
    elif preset is not None and preset.price_10h > 0 and provider_id in KEYLESS_PROVIDERS:
        out.append(f"пресет «{preset.name}» ждёт платную модель, а провайдер {provider_id} "
                   f"бесплатный: будет работать, но модели из пресета там нет. "
                   f"Для бесплатного прогона: `preset anonym`.")

    tts_key = ""
    try:
        tts_key = load_keys().get("tts", {}).get(cfg.get("tts", {}).get("id", "fishaudio"), "")
    except OSError:
        tts_key = ""
    if not tts_key:
        out.append("нет ключа озвучки: субтитры будут, голоса не будет. "
                   "(Для прототипа это нормально.)")

    # Порт проверяем по факту, а не по надежде: 2026-12-13 человек запустил
    # play.bat и получил Хоринис (newworld.zen) с диалогом Ксардаса — порт не
    # стоял, `-game:` подавать было нечего. Молчать об этом нельзя.
    mod_ini, why = port_status(cfg)
    if not mod_ini:
        out.append("порт G1 не подключён: " + why + ". Вместо Колонии "
                   "загрузится ванильный Хоринис. Поставить порт: "
                   "`install-port --zip \"D:/Gothic/G1 in G2.zip\"` "
                   "(см. docs/STAGE2_PORT.md).")
        return out

    # Язык порта — не настройка, а файлы перевода, поэтому проверяем данные.
    # Живой случай: на рабочем ПК тексты польские, на личном русские, и оба
    # «один и тот же порт». Догадка по имени архива тут не работает.
    game_dir = pathlib.Path(cfg.get("game", {}).get("gothic2_path", ""))
    try:
        from tools import port_lang
        res = port_lang.report(game_dir)
        if res.get("port") and res.get("lang") not in ("ru", "?"):
            out.append("порт не на русском (" + port_lang.LANG_NAMES.get(res["lang"], "?")
                       + "): тексты игры будут чужими. Русский ставится одной "
                       "командой: `launcher.py lang --ru \"D:/Gothic/G1-G2-rus.zip\"`")
        dup = [p.name for p in (game_dir / "Data").rglob("*")
               if p.is_file() and p.suffix.lower() in (".mod", ".vdf")
               and p.name.lower().startswith("g1_scripts")]
        if len(dup) > 1:
            out.append("в Data лежит несколько G1_Scripts (" + ", ".join(dup) + "): "
                       "движок смонтирует их все, и строки/музыка будут "
                       "вперемешку. Оставь один — остальные убери из Data "
                       "(`install-port` делает это сам).")
    except Exception as exc:                     # проверка данных не должна ломать запуск
        out.append(f"не проверил язык порта: {exc}")
    return out


def port_status(cfg: dict) -> tuple[str, str]:
    """Есть ли чем включить порт: (`имя ini` или "", причина).

    Причина нужна человеческая, потому что от неё зависит следующий шаг:
    «нет Port.ini в копии» лечится установкой, «путь к игре не найден» —
    `setup`. Возвращаем первое, что нашлось, — так же, как это сделает play.
    """
    game = cfg.get("game", {}) or {}
    mod_ini = str(game.get("mod_ini") or "")
    if mod_ini:
        return mod_ini, ""
    game_dir = str(game.get("gothic2_path") or "")
    if not game_dir:
        return "", "в конфиге нет game.gothic2_path — сначала `setup`"
    root = pathlib.Path(game_dir)
    if not root.is_dir():
        return "", f"папки игры нет по пути {game_dir}"
    for cand in root.glob("System/*.ini"):
        if cand.name.lower() == "port.ini":
            return cand.name, ""
    return "", f"в {game_dir}" + r"\System нет Port.ini"


def wait_first_hello(port: int, timeout: float = 30.0) -> bool:
    """Дождаться, что мост получил `hello` от движка.

    `-devready` говорит «мир загружен», но не «сборка игры содержит наш слой»:
    игра без `-bridge` тоже загрузится и тоже напишет маркер. Единственное
    доказательство, что мост слышит мир — выросший `frames_in` в `/metrics`.
    """
    import time
    deadline = time.time() + timeout
    while time.time() < deadline:
        stats = bridge_metrics(port).get("stats", {})
        if int(stats.get("frames_in", 0) or 0) > 0:
            return True
        time.sleep(0.5)
    return False


def memory_note() -> str:
    """Предупреждение про железо — один раз на машину, ненавязчиво.

    На рабочей машине 2026-12-10 поставлена планка ОЗУ 8 ГБ, и начались BSOD
    («экран смерти») и падения вкладки браузера. Если игра виснет на загрузке
    при растущем CPU или файл настроек оказался нулями — это первое, о чём
    стоит подумать, иначе полчаса уходит на поиск бага в коде.
    """
    return ("  (если странности повторяются: на этой машине есть подозрительная "
            "планка ОЗУ — см. docs/PLAY.md, раздел «Если что-то не так»)")


# Строка, которая есть только в сборке с нашим слоем: она печатается в лог
# (`engine/integration/bridge_game.cpp`) и попадает в бинарник как литерал.
# Это единственная дешёвая проверка «эта сборка умеет говорить с мостом» до
# запуска игры. Пути из образца (`C:/Games/...`) ничего не доказывают: игра
# там может быть обычной, и человек полчаса ищет, почему NPC молчат.
BRIDGE_MARKER = b"bridge-autosay"


def has_bridge_layer(exe: pathlib.Path) -> bool:
    """Собран ли этот exe с нашим слоем. Проверка по литералу в бинарнике."""
    try:
        with exe.open("rb") as f:
            tail = b""
            while True:
                chunk = f.read(1 << 20)
                if not chunk:
                    return False
                if BRIDGE_MARKER in tail + chunk:
                    return True
                tail = chunk[-32:]
    except OSError:
        return False


def focus_game_window(pid: int, timeout: float = 0.0) -> bool:
    """Вывести окно процесса игры на передний план, если оно уже создано.

    Вызывается из обычного foreground-процесса лаунчера после `Popen`. На
    Windows приложение, запущенное foreground-приложением, может получить
    фокус; короткое Alt-событие дополнительно снимает запрет Windows на
    переключение. Ничего не делает на других ОС и не пытается искать игру по
    имени: активируется только PID, который только что запустил этот `play`.
    """
    if os.name != "nt" or pid <= 0:
        return False

    import ctypes
    from ctypes import wintypes

    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
    except OSError:
        return False

    enum_proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user32.EnumWindows.argtypes = (enum_proc, wintypes.LPARAM)
    user32.EnumWindows.restype = wintypes.BOOL
    user32.GetWindowThreadProcessId.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    user32.IsWindowVisible.argtypes = (wintypes.HWND,)
    user32.IsWindowVisible.restype = wintypes.BOOL
    user32.GetWindow.argtypes = (wintypes.HWND, wintypes.UINT)
    user32.GetWindow.restype = wintypes.HWND
    user32.IsIconic.argtypes = (wintypes.HWND,)
    user32.IsIconic.restype = wintypes.BOOL
    user32.ShowWindow.argtypes = (wintypes.HWND, ctypes.c_int)
    user32.ShowWindow.restype = wintypes.BOOL
    user32.BringWindowToTop.argtypes = (wintypes.HWND,)
    user32.BringWindowToTop.restype = wintypes.BOOL
    user32.SetForegroundWindow.argtypes = (wintypes.HWND,)
    user32.SetForegroundWindow.restype = wintypes.BOOL
    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.keybd_event.argtypes = (wintypes.BYTE, wintypes.BYTE, wintypes.DWORD, ctypes.c_size_t)

    def handle_value(handle: object) -> int:
        value = getattr(handle, "value", handle)
        return int(value or 0)

    end = time.monotonic() + max(0.0, float(timeout))
    while True:
        matches: list[tuple[bool, int]] = []

        @enum_proc
        def collect(hwnd: int, _param: int) -> bool:
            owner_pid = wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner_pid))
            if owner_pid.value == pid and user32.IsWindowVisible(hwnd):
                # Prefer the main top-level window over owned popups.
                owner = user32.GetWindow(hwnd, 4)  # GW_OWNER
                matches.append((bool(handle_value(owner)), handle_value(hwnd)))
            return True

        user32.EnumWindows(collect, 0)
        hwnd_value = next((h for owned, h in matches if not owned),
                          matches[0][1] if matches else 0)
        if hwnd_value:
            hwnd = wintypes.HWND(hwnd_value)
            user32.ShowWindow(hwnd, 9 if user32.IsIconic(hwnd) else 5)  # SW_RESTORE / SW_SHOW
            # Same foreground-lock workaround already used by the Windows dev
            # tools; the Alt tap is released immediately and does not type text.
            user32.keybd_event(0x12, 0, 0, 0)  # VK_MENU down
            user32.keybd_event(0x12, 0, 0x0002, 0)  # KEYEVENTF_KEYUP
            user32.BringWindowToTop(hwnd)
            user32.SetForegroundWindow(hwnd)
            # Do not keep injecting Alt if Windows/user focus rules refused the
            # first attempt. Poll only until the target window exists.
            return handle_value(user32.GetForegroundWindow()) == hwnd_value

        remaining = end - time.monotonic()
        if remaining <= 0:
            return False
        time.sleep(min(0.1, remaining))


GAME_DIR_NAMES = ("g2-g1mod-ru", "g2-g1mod", "Gothic II", "Gothic2")
EXE_DIR_NAMES = ("OpenGothic-build2/opengothic", "OpenGothic/opengothic", "OpenGothic")


def _search_roots() -> list[pathlib.Path]:
    """Где искать игру: рядом с репозиторием, домашняя папка, рабочий стол.

    Список короткий нарочно. Обход всего диска «на всякий случай» — это минуты
    ожидания при первом запуске и ложные находки (сохранения от другой копии).
    """
    home = pathlib.Path.home()
    roots = [ROOT, ROOT.parent, home, home / "Desktop", home / "Documents"]
    # Каталог, где на этой машине лежат копии игры и сборки (`gothic-ai-dev`).
    # Именно там настоящая сборка с нашим слоем, а не в `C:/Games`.
    for base in (home, pathlib.Path("C:/Users/Creative")):
        for name in ("gothic-ai-dev", "gothic-ai"):
            cand = base / name
            if cand.is_dir():
                roots.append(cand)
    return roots


def guess_paths(cfg: dict, roots: list[pathlib.Path] | None = None) -> dict:
    """Найти игру и сборку сами, если в конфиге пусто.

    Человек не должен знать, что «ресурсы» и «движок» — разные папки. Ищем
    рядом с собой и в типичных местах; ничего не находим — говорим об этом
    прямо в `setup`, а не при первом запуске игры.
    """
    game = cfg.setdefault("game", {})
    if not game.get("gothic2_path"):
        for r in (roots if roots is not None else _search_roots()):
            for name in GAME_DIR_NAMES:
                cand = r / name
                if (cand / "Data" / "Worlds.vdf").is_file():
                    game["gothic2_path"] = str(cand)
                    break
            if game.get("gothic2_path"):
                break
    if not game.get("opengothic_exe"):
        for r in (roots if roots is not None else _search_roots()):
            for name in EXE_DIR_NAMES:
                cand = r / name
                if (cand / "Gothic2Notr.exe").is_file():
                    game["opengothic_exe"] = str(cand / "Gothic2Notr.exe")
                    game["opengothic_path"] = str(cand)
                    break
            if game.get("opengothic_exe"):
                break
    return cfg


def pick_with_layer(exe: pathlib.Path) -> pathlib.Path:
    """Из двух сборок взять ту, где есть наш слой.

    На этой машине их две: `C:/Games/OpenGothic` (обычная, от 12-08) и
    `gothic-ai-dev/OpenGothic-build2/opengothic` (наша). Поиск «первый
    найденный» выбрал бы обычную, и человек играл бы с молчащими NPC.
    """
    if exe.is_file() and has_bridge_layer(exe):
        return exe
    for root in _search_roots():
        for name in EXE_DIR_NAMES:
            cand = root / name / "Gothic2Notr.exe"
            if cand.is_file() and has_bridge_layer(cand):
                return cand
    return exe


def cmd_setup(args: argparse.Namespace) -> int:
    """Один раз: найти игру, записать конфиг, проверить бесплатный шлюз.

    Смысл — убрать из первого запуска всё, что можно сделать заранее и один
    раз. После `setup` человеку нужна одна команда (`play`) или один `.bat`.
    """
    cfg = load_config()
    # Пути из образца — не находка: в них игра бывает обычной, без нашего слоя.
    # Начинаем с чистого листа и заполняем тем, что реально нашли.
    example = _example_config().get("game", {})
    game_cfg = cfg.setdefault("game", {})
    for key in ("gothic2_path", "opengothic_exe", "opengothic_path"):
        if game_cfg.get(key) and game_cfg.get(key) == example.get(key):
            game_cfg.pop(key, None)
    cfg = guess_paths(cfg)
    if args.preset:
        cfg["preset"] = args.preset
        from ai_director.presets import DEFAULT_PRESETS
        if DEFAULT_PRESETS.get(args.preset) and DEFAULT_PRESETS[args.preset].provider:
            cfg.setdefault("provider", {})["id"] = DEFAULT_PRESETS[args.preset].provider
    if args.game:
        cfg.setdefault("game", {})["gothic2_path"] = args.game
    if args.exe:
        cfg.setdefault("game", {})["opengothic_exe"] = args.exe
    if not cfg.get("preset"):
        cfg["preset"] = "anonym"
    chosen = pick_with_layer(pathlib.Path(cfg.get("game", {}).get("opengothic_exe", "")))
    if chosen.is_file():
        cfg.setdefault("game", {})["opengothic_exe"] = str(chosen)
        cfg["game"]["opengothic_path"] = str(chosen.parent)
    save_config(cfg)

    game = cfg.get("game", {})
    print("== конфиг ==")
    print(f"  {CONFIG}")
    print(f"  preset        {cfg.get('preset')}")
    print(f"  провайдер     {cfg.get('provider', {}).get('id', '?')}")
    ok = True
    for key in ("gothic2_path", "opengothic_exe"):
        val = game.get(key, "")
        good = pathlib.Path(val).exists() if val else False
        ok &= good
        print(f"  {'ok  ' if good else 'НЕТ '}{key}: {val or '(не найден)'}")
    exe = pathlib.Path(game.get("opengothic_exe", ""))
    if exe.is_file():
        print("  " + describe_engine(exe))
        if has_bridge_layer(exe):
            print("  ok  наш слой в сборке есть — NPC смогут говорить")
        else:
            print("  !   в этой сборке НЕТ нашего слоя: игра запустится, но NPC промолчат.")
            print("      нужен Gothic2Notr.exe из build-ai (docs/BUILD.md)")
            ok = False
    if not ok:
        print("\nчего-то не хватает — укажи руками:")
        print("  python launcher/launcher.py setup --game \"C:/.../g2-g1mod-ru\" "
              "--exe \"C:/.../Gothic2Notr.exe\"")
    print("\n== шлюз без ключа ==")
    from ai_director.presets import DEFAULT_PRESETS
    tried = [cfg.get("preset", "anonym")]
    # Запасные — только бесплатные и без ключа, в порядке «сначала тот, что
    # сейчас живой». Проверено с машины в РФ 2026-12-09 (TUN вкл.): OVH отдаёт
    # 429, GrexLabs и Pollinations отвечают tool_calls. Молча оставить
    # нерабочий шлюз нельзя: человек запустит игру и решит, что «ИИ умер».
    for spare in ("anonym_alt", "anonym_slow", "anonym"):
        if spare not in tried:
            tried.append(spare)
    chosen = None
    for preset_id in tried:
        if preset_id not in DEFAULT_PRESETS:
            continue
        if preset_id != cfg.get("preset"):
            print(f"  пробую запасной шлюз: {preset_id}")
            cfg["preset"] = preset_id
            if DEFAULT_PRESETS[preset_id].provider:
                cfg.setdefault("provider", {})["id"] = DEFAULT_PRESETS[preset_id].provider
            save_config(cfg)
        if cmd_probe(argparse.Namespace(model="")) == 0:
            chosen = preset_id
            break
    if chosen is None:
        print("  ни один бесплатный шлюз не ответил — это не смертельно:")
        print("  игра запустится, NPC промолчат. Позже: `launcher.py probe`")
    else:
        print(f"  рабочий пресет: {chosen}")
    print("\nдальше: `python launcher/launcher.py play` или двойной клик по play.bat")
    return 0 if ok else 1


def cmd_install_port(args: argparse.Namespace) -> int:
    """Порт G1 в копию G2 — одной командой.

    Без порта `play` грузит ванильный Хоринис (`newworld.zen`) вместо Колонии:
    в копии нет `System/Port.ini`, в конфиге пусто `mod_ini`, лаунчеру нечего
    подавать как `-game:`. Подробности — `docs/STAGE2_PORT.md`.
    """
    cfg = load_config()
    game_dir = args.game or str(cfg.get("game", {}).get("gothic2_path", ""))
    if not game_dir:
        print("не нашёл game.gothic2_path — укажи --game", file=sys.stderr)
        return 2
    sys.path.insert(0, str(ROOT))
    from tools.install_port import PortError, install, write_config
    try:
        rep = install(pathlib.Path(args.zip), pathlib.Path(game_dir),
                      replace=not getattr(args, "merge", False))
    except PortError as e:
        print(f"ошибка: {e}", file=sys.stderr)
        return 1
    print(f"порт разложен: модов {rep['mods']}, файлов _work {rep['work']}")
    for name in rep.get("retired", []):
        print(f"  убран лишний мод: {name} → Data/modvdf/_old")
    cfg_path = pathlib.Path(ROOT) / "launcher" / "config.json"
    if cfg_path.exists():
        write_config(cfg_path, pathlib.Path(game_dir))
    else:
        print("config.json нет — создай через `setup` либо пропиши "
              "game.mod_ini=Port.ini сам", file=sys.stderr)
    print_lang_report(pathlib.Path(game_dir))
    print("дальше: python launcher\\launcher.py play")
    print("признак: .cache/dev/ready.json → \"world\":\"World.zen\" (Колония)")
    return 0


def print_lang_report(game_dir: pathlib.Path) -> None:
    """Сказать, какой язык у порта, без догадок по названию архива."""
    from tools import port_lang
    res = port_lang.report(game_dir)
    print(f"язык порта: {port_lang.human(res)}")
    for src in res.get("sources", []):
        if src.get("lang") != "?":
            print(f"  {src['where']}: {port_lang.LANG_NAMES.get(src['lang'], src['lang'])}")


def cmd_window(args: argparse.Namespace) -> int:
    """Запущенную игру — наверх, звук — в одно значение.

    Отдельная команда нужна, когда `play.bat` уже запущен и окно «потерялось»
    за консолью: перезапускать игру не нужно, достаточно вернуть фокус. Второй
    сценарий — починить звук на уже стоящей копии, не начиная новую игру.
    """
    cfg = load_config()
    if not args.focus_only:
        from tools.game_window import repair_music
        rep = repair_music(cfg.get("game", {}).get("gothic2_path", ""),
                           cfg.get("game", {}).get("opengothic_exe", ""))
        print(f"Gothic.INI: правок {len(rep['changed'])}")
        for w in rep["warnings"]:
            print("! " + w)
        if not rep["changed"] and not rep["warnings"]:
            print("  звук уже в одном значении (провайдер музыки GothicKit)")
    from tools.game_window import activate_game_window, game_pid_by_exe
    pid = game_pid_by_exe("Gothic2Notr.exe")
    if not pid:
        print("игра не запущена: нет процесса Gothic2Notr.exe")
        return 1
    ok = activate_game_window(pid, timeout=args.timeout)
    print(f"pid {pid}: " + ("окно игры наверху" if ok else
                            "не вышло вывести окно — Windows не отдала фокус"))
    return 0 if ok else 1


def cmd_sync(args: argparse.Namespace) -> int:
    """Что за машина, что в установке, что с веткой — и можно ли тянуть.

    Зачем команда при схеме «разработка на рабочем ПК, игра на личном»:
    `pull` в GitHub Desktop двигает файлы репозитория, а расходится у двух
    машин не он, а установка игры (`Gothic.INI`, моды, сборка exe). Один
    `sync` печатает и то, и другое, поэтому перед тестом видно, «та ли это
    машина», без чтения логов и без `git` руками.
    """
    sys.path.insert(0, str(ROOT))
    from tools import machine_sync

    cfg = load_config()
    game = args.game or cfg.get("game", {}).get("gothic2_path", "")
    exe = args.exe or cfg.get("game", {}).get("opengothic_exe", "")
    inst = machine_sync.fingerprint(game, exe) if game else {
        "game_dir": "(не задан)", "mods": {}, "missing": [], "ini": {}, "files": {}}
    state = machine_sync.git_state(ROOT)
    machine_sync.print_report(inst, state)
    warns = machine_sync.pull_plan(state, inst if game else None)
    if warns:
        print("== перед pull ==")
        for w in warns:
            print(f"  ! {w}")
    else:
        print("можно тянуть: ветка чистая, установка на месте")
    if args.json:
        import json as _json
        pathlib.Path(args.json).write_text(
            _json.dumps({"install": inst, "git": state}, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8")
        print(f"отпечаток для сравнения с другим ПК: {args.json}")
    return 0


def cmd_lang(args: argparse.Namespace) -> int:
    """Язык порта: показать (без --ru) или поставить русский (--ru).

    Зачем команда: язык порта — это не настройка, а файлы другого перевода в
    `Data/modvdf` (`G1_Scripts` с `GOTHIC.DAT`, `G1_Textures` со шрифтами и
    репликами). Поэтому «поставить русский» = доложить моды перевода поверх
    установленного порта и проверить по содержимому `GOTHIC.DAT`, что язык
    действительно русский. Догадка по имени архива не годится: под одним и тем
    же `G1 in G2.zip` встречаются разные переводы.
    """
    cfg = load_config()
    game_dir = pathlib.Path(args.game or cfg.get("game", {}).get("gothic2_path", ""))
    if not str(game_dir) or not game_dir.is_dir():
        print(f"нет папки игры: {game_dir or '(не задана)'}", file=sys.stderr)
        return 2
    sys.path.insert(0, str(ROOT))
    from tools import port_lang

    before = port_lang.report(game_dir)
    if args.ru is None:
        print_lang_report(game_dir)
        for src in before.get("sources", []):
            if src.get("lang") == "?" and "modvdf" not in src.get("where", ""):
                print(f"  {src['where']}: язык не определён")
        if before.get("lang") != "ru":
            found = port_lang.ru_archives()
            if found:
                print("кандидаты на русский перевод: "
                      + ", ".join(str(p) for p in found))
                print(f"поставить: launcher.py lang --ru \"{found[0]}\"")
        return 0

    from tools.install_port import PortError, install
    if args.ru:
        archive = pathlib.Path(args.ru)
    else:
        found = port_lang.ru_archives()
        if not found:
            print("не нашёл русский архив порта (искал *.zip с 'rus' в "
                  "D:/Gothic, C:/Games, C:/Temp)", file=sys.stderr)
            print("укажи вручную: launcher.py lang --ru \"D:/Gothic/G1-G2-rus.zip\"",
                  file=sys.stderr)
            return 2
        archive = found[0]
        print(f"нашёл архив: {archive}")
    try:
        # replace=False: в русском архиве нет Port.ini и части модов (миры,
        # анимации) — их нельзя затирать, иначе мир перестанет грузиться.
        rep = install(archive, game_dir, replace=False, dry_run=args.dry_run)
    except PortError as e:
        print(f"ошибка: {e}", file=sys.stderr)
        return 1
    print(f"перевод разложен: файлов {rep['copied']}, _work {rep['work']}")
    if args.dry_run:
        return 0
    from tools.install_port import fix_vdf_names
    ini = game_dir / "System" / "Port.ini"
    if ini.is_file():
        fix_vdf_names(ini, game_dir)
    after = port_lang.report(game_dir)
    print(f"язык до: {port_lang.LANG_NAMES.get(before.get('lang'), '?')}, "
          f"после: {port_lang.LANG_NAMES.get(after.get('lang'), '?')}")
    if after.get("lang") == "ru":
        print("готово: порт русский")
        return 0
    print("! после установки язык не определился как русский — проверь, что "
          "архив содержит G1_Scripts с русским GOTHIC.DAT", file=sys.stderr)
    return 1


def cmd_play(args: argparse.Namespace) -> int:
    cfg = load_config()
    port = args.port or _bridge_port(cfg)
    game = cfg.get("game", {})

    # 0. Окружение проверяем ДО запуска моста и игры. Человеку, которому игру
    #    дали «на пробу», бесполезно поднимать половину системы и падать на
    #    третьем шаге: он не поймёт, что именно не настроено. Здесь только
    #    предупреждения — играть можно и без звука, и с заглушкой.
    for line in play_warnings(cfg, fake=args.fake):
        print(line)

    # Кто именно будет отвечать за NPC — до запуска игры. Человеку важно
    # видеть разницу между «шлюз без ключа» и «мой платный», иначе 429 от
    # бесплатного шлюза выглядит как «режиссёр сломался».
    try:
        from ai_director.presets import KEYLESS_PROVIDERS, load_routing
        routing = load_routing(cfg)
        print(f"модели: {routing.preset.name} @ {routing.provider.label or routing.provider.id}")
        if routing.provider.id in KEYLESS_PROVIDERS:
            print("  шлюз без ключа: при лимите (429) режиссёр сам переключится "
                  "на запасной бесплатный")
    except Exception as exc:                     # конфиг битый — скажем об этом
        print(f"! не разобрал пресет/провайдера: {exc}")

    # Настройки звука — до запуска. Жалоба 2026-12-13 (рабочий ПК): «загрузка
    # как будто музыка Г1 и Г2 смешались», на личном ПК то же самое не звучало.
    # Код движка у обоих ПК один и тот же (сборка без изменений), значит
    # причина — `Gothic.INI`: выбор синтезатора и громкость. Приводим к одному
    # значению сами и говорим, что поправили, — иначе человек правит меню игры
    # и не понимает, почему «настройка не держится» (два Gothic.INI: в System и
    # рядом с exe).
    if not args.fake:
        try:
            from tools.game_window import repair_music
            rep = repair_music(game.get("gothic2_path", ""),
                               game.get("opengothic_exe", ""))
            if rep["changed"]:
                print(f"звук: поправил {len(rep['changed'])} настроек в Gothic.INI "
                      f"(один провайдер музыки, громкость)")
            for w in rep["warnings"]:
                print("! " + w)
        except Exception as exc:                 # настройки не должны мешать играть
            print(f"! звук: не смог проверить Gothic.INI: {exc}")

    # Порт мог остаться за процессом, который мы не сможем опознать (у него
    # пустая командная строка). Решаем это ДО подъёма своего моста: иначе
    # «порт занят» срабатывает уже на своём же мосте, и игра уходит на
    # свободный порт, где никто не слушает. Живой случай 2026-12-10.
    if not args.no_bridge and bridge_alive(port) and port_owner(port) is None:
        port = free_port()
        print(f"порт занят процессом, который не наш — беру свободный {port}")

    # 1. Мост. Ключ живёт в хранилище лаунчера и передаётся дочернему процессу
    #    через конфиг, а не через командную строку: аргументы видны всем.
    proc = None
    if args.no_bridge:
        print("мост не поднимаю: игра пойдёт к тому, что уже работает")
    elif bridge_alive(port):
        owner = port_owner(port)
        # Живой мост от прошлого запуска — не «готовый к работе», а чужая
        # сессия: он держит старую базу. Гасим и поднимаем свой, если не
        # попросили явно обратного.
        stamp_file = ROOT / ".cache" / "bridge.code"
        old_stamp = stamp_file.read_text().strip() if stamp_file.exists() else ""
        stale = bool(owner) and old_stamp != bridge_code_stamp()
        if stale and not args.fresh:
            print(f"мост на 127.0.0.1:{port} поднят прошлой версией кода — перезапускаю")
        if (args.fresh or stale) and owner:
            print(f"порт {port} занят pid {owner} — гашу: сессия от прошлого запуска")
            try:
                subprocess.run(["taskkill", "/PID", str(owner), "/F"], capture_output=True,
                               timeout=10)
            except (OSError, subprocess.SubprocessError):
                pass
            wait_bridge_free(port)
        else:
            print(f"мост уже слушает 127.0.0.1:{port} — использую его")
            if not args.no_bridge:
                print("  (чтобы поднять заново и с чистой базой: --fresh)")
    if not args.no_bridge and (proc is None and not bridge_alive(port)):
        cmd = [sys.executable, "-m", "ai_director", "serve", "--port", str(port),
               "--config", str(CONFIG if CONFIG.exists() else pathlib.Path(__file__).with_name("config.example.json"))]
        if args.fake:
            cmd.append("--fake")
        print("поднимаю мост:", " ".join(cmd))
        # Мост пишет в файл, а не в PIPE. PIPE пришлось бы читать постоянно:
        # иначе буфер заполняется и мост встаёт. А DEVNULL — это тишина: ровно
        # так потерялся `429` от бесплатного шлюза (в логе была строка
        # «модель отвечает, но БЕЗ tool_calls», а причина была в лимите).
        # Файл рядом с базой: его видно весь запуск и можно прислать.
        log_path = ROOT / ".cache" / "bridge.log"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_file = log_path.open("w", encoding="utf-8", errors="replace")
        print(f"лог моста: {log_path}")
        proc = subprocess.Popen(cmd, cwd=str(ROOT),
                                stdout=log_file, stderr=subprocess.STDOUT, text=True)
        if not wait_bridge(port):
            print("мост не поднялся за 20 с; вывод:")
            if proc.stdout:
                print(proc.stdout.read()[-2000:])
            proc.terminate()
            return 1
        (ROOT / ".cache").mkdir(parents=True, exist_ok=True)
        (ROOT / ".cache" / "bridge.code").write_text(bridge_code_stamp())
        print(f"мост слушает 127.0.0.1:{port}")

    # Порт может держать процесс, которого мы не хозяева. Но проверять это
    # надо ДО того, как мы сами подняли мост. Живой случай 2026-12-10: `play`
    # поднял свой мост на 8770, потом увидел «порт занят», взял свободный
    # 50968 и запустил игру туда — игра говорила в пустоту, а мост на 8770
    # ждал движок, которого никто не привёл. Признак своего моста — pid в
    # `proc`; если он есть, порт наш, и трогать его нельзя.

    if args.fresh:
        # Только теперь: мост погашен, файл отпущен. Раньше падало на
        # PermissionError — Windows не переименовывает открытый файл.
        print("свежая сессия:", fresh_state(ROOT / ".cache"))

    def stop_bridge() -> None:
        """Мост — наш ребёнок: закрывать его обязан тот, кто поднял.

        Иначе игра остаётся без режиссёра до перезагрузки ПК, а порт занят
        так, что `play` во второй раз молча подключится к «мёртвому» мосту.
        """
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()

    # 2. Игра.
    exe = pathlib.Path(args.exe or cfg.get("game", {}).get("opengothic_exe", ""))
    if not exe.is_file():
        print(f"нет исполняемого файла игры: {exe or '(не задан game.opengothic_exe)'}")
        print("укажи его в launcher/config.json → game.opengothic_exe")
        stop_bridge()
        return 1

    if not getattr(args, "quiet", False):
        print(describe_engine(exe))

    ready = pathlib.Path(args.ready or (ROOT / ".cache" / "dev" / "ready.json"))
    ready.parent.mkdir(parents=True, exist_ok=True)
    ready.unlink(missing_ok=True)

    used_save = False
    # ВАЖНО: мод задаётся одним токеном `-game:<имя.ini>`, а не парой
    # `-game <путь>`. В upstream (`CommandLine`, `arg.find("-game:")==0`)
    # второй формы нет вовсе: она молча игнорируется, и игра грузит ванильный
    # мир. Именно на этом мы потеряли дни: `-game C:/.../Port.ini` запускал
    # G2 (newworld.zen, интро с Ксардасом), а не порт G1, хотя Port.ini с
    # `VDF=G1_*.MOD` и `World=World.zen` лежал рядом. Имя резолвится как
    # `<gpath>/system/<имя>`, поэтому передаём именно имя файла.
    mod_ini, _ = port_status(cfg)
    argv = [str(exe), "-g", str(game.get("gothic2_path", ""))]
    if mod_ini:
        argv.append("-game:" + mod_ini)
        print(f"мод: -game:{mod_ini} (иначе игра грузит ванильный мир)")
    # Полный экран — не косметика, а лечение двух жалоб человека сразу.
    # В оконном режиме движок сам показывает курсор (`setCursorShape(Arrow)`
    # в `MainWindow::setFullscreen`) и отключает поворот камеры мышью
    # (`processMouse(event, isFullscreen)`): получается «в игре виден курсор»
    # и «управление неудобное». Окно оставлено для наших снимков и отладки.
    if args.window:
        argv += ["-window"]
    # Снимок кадра для проверки вида (диалоговое окно, подписи, панель). Пишем
    # в файл, потому что смотреть на него будем не в игре.
    if args.shot:
        argv += ["-bridge-shot", args.shot]
    argv += ["-bridge", f"127.0.0.1:{port}", "-devready", str(ready)]
    # «Рельсы вырезаны» включены по умолчанию: скриптовые диалоги с готовыми
    # вариантами в проекте не нужны — они отвечают за игрока и мешают
    # тестировать (жалоба 2026-12-09). `play --scripted` возвращает ванильное
    # поведение, `--ai-dialog` оставлен для совместимости и ничего не меняет.
    if args.scripted:
        argv.append("-bridge-scripted")
    else:
        argv.append("-bridge-ai-dialog")
    # Строка-образец для снимка вида: не зависит от языковой модели и сети.
    if args.test_line:
        argv.append("-bridge-testline")
    # Поле ввода открывается и остаётся: проверка «пишем, а игра не реагирует».
    if args.hold_input:
        argv.append("-bridge-holdinput")
    # По умолчанию быстрый сейв, а не спавн мира: `-w WORLD.ZEN` на этой
    # сборке падает с 0xC0000005 (access violation) ещё до загрузки мира, а
    # `-save q` стартует за 9-11 секунд. Проверено на живых прогонах.
    #
    # Но сейв может отсутствовать — и это не редкость: после BSOD 2026-12-10
    # каталог `Saves/current` остался пустым, а `play` всё равно подавал
    # `-save q`. Игра висела на загрузке (CPU рос, маркер не появлялся), и
    # со стороны это выглядело как «мост сломался». Проверяем до запуска.
    # `-nomenu` сам по себе — это «начать новую игру»: при отсутствии сейва
    # движок делает `startGame(defaultWorld())` и грузит стартовый мир.
    # Проверено на живой игре 2026-12-11: маркер готовности за 65 с, Ксардас
    # заговорил сам, меню не показывалось. `-w WORLD.ZEN` при этом падает
    # (`0xC0000005`), а `-nomenu` — нет. Поэтому меню человеку не показываем:
    # он его не просил и не знал, что нажимать.
    if args.world:
        argv += ["-w", args.world]
    elif args.new:
        argv += ["-nomenu"]
        print("новая игра без меню (-nomenu)")
    elif quick_save_exists(exe, str(game.get("gothic2_path", ""))):
        argv += ["-save", "q"]
        used_save = True
    else:
        argv += ["-nomenu"]
        print("быстрого сейва нет — начинаю новую игру (без меню)")
    if args.tp:
        argv += ["-devtp", args.tp]
    if args.save_after > 0:
        # `-devsave` живёт в нашем слое и зовёт `Gothic::quickSave` из тика.
        # Проверено 2026-12-09: сейв действительно пишется, но ложится рядом
        # с exe (`opengothic/save_slot_0.sav`), а `-save q` ищет его в
        # `Saves/current/` и копию оттуда не грузит (мир не появляется за
        # 120 с). Поэтому флаг честно называется экспериментальным.
        argv += ["-devsave", str(int(args.save_after))]
        print(f"быстрый сейв: через {int(args.save_after)} с после загрузки мира "
              f"(экспериментально: play его пока не грузит)")
    if args.dry_run:
        # Проверка на живом ПК без второго окна игры: что именно мы запустим
        # и где искали сейв. Нужно, когда человек спрашивает «а что нажать» —
        # гадать по его описанию дороже, чем показать решения лаунчера.
        print("--dry-run: игру не запускаю. Что было бы запущено:")
        print("  " + " ".join(argv))
        print("  режим: " + ("сейв" if used_save else ("-w " + args.world if args.world else "новая игра (-nomenu)")))
        for cand in quick_save_candidates(exe, str(game.get("gothic2_path", ""))):
            note = ""
            if cand.parent == exe.parent:
                note = "  (копия рядом с exe — движок её не грузит)"
            print(f"  сейв {'ЕСТЬ' if cand.is_file() else 'нет '} {cand}{note}")
        stop_bridge()
        return 0
    print("запускаю игру:", " ".join(argv))
    # Консоль уходит с дороги до старта игры, а не после: окно OpenGothic
    # появляется через несколько секунд, и если ждать его, перед глазами
    # человека остаётся чёрное окно `cmd`. `play.bat` сворачивает своё окно
    # сам, но лаунчер запускают и прямо (`python launcher/launcher.py play`).
    if not getattr(args, "no_focus", False) and not args.window:
        sys.path.insert(0, str(ROOT))
        try:
            from tools.game_window import hide_own_console
            if hide_own_console():
                print("консоль свёрнута — развернуть: кнопка на панели задач")
        except Exception:                          # ok: это удобство, не логика
            pass
    # Вывод игры не наследуем. Живой случай 2026-12-10: `play` был запущен
    # через relay, и мост ждал закрытия pipe — а pipe держала живая игра.
    # Задача висела в `claimed` два шага подряд, хотя игра работала.
    # Лог движка всё равно пишется в `log.txt` рядом с exe — читать надо его.
    gproc = subprocess.Popen(argv, cwd=str(exe.parent),
                             stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL)
    # `play.bat` остаётся живым и ждёт маркер мира; без явного переключения
    # Windows оставляет поверх полноэкранной игры консоль лаунчера. Перебирать
    # чужие окна нельзя: фокусируем только окно PID, созданного этим запуском.
    if focus_game_window(gproc.pid, timeout=10.0):
        print("окно игры на переднем плане")
    else:
        print("не удалось вывести окно игры на передний план")

    # 2.5. Окно игры — наверх, консоль — с дороги.
    #
    # Жалоба 2026-12-13 (рабочий ПК): «play.bat не переключает на игру, консоль
    # мешает». На личном ПК эффекта не было, потому что там игру запускали
    # вручную из Explorer: у нового окна фокус появляется сам. Здесь игру
    # стартует `launcher.py`, а он живёт в окне `cmd`, которое остаётся
    # активным; полноэкранное окно OpenGothic при этом не забирает фокус.
    # Windows не разрешает фоновому процессу менять активное окно — нужен
    # Alt-хак, он же в `tools/game_shot.ps1` для снимков.
    if not args.window and not args.no_focus:
        focus_game_window(gproc)
    elif args.no_focus:
        print("(--no-focus: окно игры не вывожу наверх)")

    # 3. Ждём именно мир, а не таймаут: маркер пишет сам движок после загрузки.
    print(f"жду загрузку мира (маркер {ready})…")
    deadline = time.time() + args.timeout
    loaded = False
    while time.time() < deadline:
        if ready.exists():
            print("мир загружен")
            loaded = True
            break
        if gproc.poll() is not None:
            print(f"игра закрылась с кодом {gproc.returncode}")
            break
        time.sleep(0.3)
    else:
        print(f"маркер не появился за {args.timeout} с — смотри log.txt рядом с игрой")
        if used_save:
            # `-save q` — это загрузка «как есть»: если сейв битый или от другой
            # сборки, игра молча остаётся ни с чем, и это выглядит как поломка.
            print("  был передан `-save q`: сейв есть, но мир не загрузился.")
            print("  запусти с --new — откроется меню, там «Новая игра».")
        print("  первая загрузка новой игры идёт дольше сейва: до 90 с.")
        if gproc.poll() is None:
            print("  игра жива, но мир не загрузился. Первое подозрение — железо:")
            print(memory_note())

    # 4. Маркер — это про мир, а не про нас. Сборка без нашего слоя тоже
    #    загрузится и тоже напишет `-devready`; тогда человек играет в обычную
    #    «Готику» и не понимает, почему NPC молчат. Спрашиваем мост.
    if loaded and not args.no_bridge:
        if wait_first_hello(port, timeout=args.hello_timeout):
            print("мост слышит мир — режиссёр на связи")
        else:
            print(f"! мост за {args.hello_timeout:g} с не получил hello: эта сборка игры "
                  f"собрана БЕЗ нашего слоя.")
            print("  игра работает, но NPC молчат. Нужен Gothic2Notr.exe из build-ai "
                  "(см. docs/BUILD.md → build-ai.bat)")
            print(memory_note())

    print("дальше: заговори с NPC (действие use) — реплики пойдут субтитром в игру")
    # Короткая шпаргалка в консоль: человек читает её до того, как окно игры
    # перекроет всё. Без неё «как заговорить» приходилось объяснять словами.
    print("  шпаргалка: подойди к NPC вплотную и нажми Ctrl — он заговорит;")
    print("             панель «Сказать:» вверху экрана: набери фразу, Enter — отправить, Esc — отмена.")
    print("             ходить — стрелки или WASD, мышь — камера, Tab — инвентарь, Esc — меню.")
    if args.window:
        print("  ! окно: движок показывает курсор и не крутит камеру мышью — это режим отладки.")
    if args.detach:
        # Поднять и вернуть управление. Нужно агенту: иначе `play` висит на
        # ожидании моста, и задача в канале остаётся в `claimed` навсегда —
        # проверить, что происходит в игре, уже нельзя, канал занят.
        print(f"--detach: мост и игра работают без этого окна (мост pid "
              f"{proc.pid if proc else 'внешний'})")
        return 0
    if proc:
        print("мост работает в этом окне; Ctrl+C — остановить и его")
        try:
            proc.wait()
        except KeyboardInterrupt:
            pass
    stop_bridge()
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="launcher")
    sub = ap.add_subparsers(dest="cmd", required=True)

    d = sub.add_parser("doctor"); d.set_defaults(func=cmd_doctor)

    st = sub.add_parser("setup", help="найти игру, записать конфиг, проверить шлюз")
    st.add_argument("--game", default="", help="папка ресурсов (где Data/Worlds.vdf)")
    st.add_argument("--exe", default="", help="путь к Gothic2Notr.exe с нашим слоем")
    st.add_argument("--preset", default="anonym", help="пресет моделей (по умолчанию бесплатный)")
    st.set_defaults(func=cmd_setup)

    ip = sub.add_parser(
        "install-port",
        help="поставить порт G1-in-G2 (Port.ini + G1_*.MOD), чтобы грузилась колония")
    ip.add_argument("--zip", required=True,
                    help="архив порта, напр. 'D:/Gothic/G1 in G2.zip'")
    ip.add_argument("--game", default="", help="копия игры G2 (по умолчанию из конфига)")
    ip.add_argument("--merge", action="store_true",
                    help="дополнить установку (архив без Port.ini: перевод, "
                         "часть модов) — нужно для русской версии поверх польской")
    ip.set_defaults(func=cmd_install_port)

    gw = sub.add_parser("window", help="вывести запущенную игру наверх и починить звук")
    gw.add_argument("--focus-only", action="store_true",
                    help="только окно: не трогать Gothic.INI")
    gw.add_argument("--exe", default="", help="путь к Gothic2Notr.exe (по умолчанию из конфига)")
    gw.add_argument("--timeout", type=float, default=10.0)
    gw.set_defaults(func=cmd_window)

    sy = sub.add_parser("sync", help="что за машина: установка и состояние ветки")
    sy.add_argument("--game", default="", help="папка игры (по умолчанию из конфига)")
    sy.add_argument("--exe", default="", help="путь к Gothic2Notr.exe (по умолчанию из конфига)")
    sy.add_argument("--json", default="", help="записать отпечаток для сравнения с другим ПК")
    sy.set_defaults(func=cmd_sync)

    lg = sub.add_parser("lang", help="какой язык у порта и как поставить русский")
    lg.add_argument("--ru", nargs="?", const="", default=None, metavar="АРХИВ",
                    help="поставить русский перевод: архив RU-порта (без значения — найти сам)")
    lg.add_argument("--game", default="", help="папка игры (по умолчанию из конфига)")
    lg.add_argument("--dry-run", action="store_true")
    lg.set_defaults(func=cmd_lang)

    k = sub.add_parser("key")
    ksub = k.add_subparsers(dest="sub", required=True)
    ks = ksub.add_parser("set")
    ks.add_argument("--provider", default="proxyapi")
    ks.add_argument("--kind", default="llm", choices=["llm", "tts", "s3"])
    ks.add_argument("--key", default="")
    ks.add_argument("--from-file", default="",
                    help="взять ключ из файла (например ~/Desktop/OpenRouter.txt)")
    ks.add_argument("--base-url", default=None)
    ks.set_defaults(func=cmd_key_set)

    p = sub.add_parser("preset")
    p.add_argument("name")
    p.set_defaults(func=cmd_preset)

    pr = sub.add_parser("probe")
    pr.add_argument("--model", default="", help="проверить конкретную модель")
    pr.add_argument("--free", action="store_true",
                    help="проверить все шлюзы без ключа и сказать, каким играть")
    pr.add_argument("--providers", default="",
                    help="через запятую: какие шлюзы проверять в --free")
    pr.set_defaults(func=cmd_probe)

    pl = sub.add_parser("play", help="поднять мост и запустить игру")
    pl.add_argument("--port", type=int, default=0)
    pl.add_argument("--exe", default="", help="путь к Gothic2Notr.exe (по умолчанию из конфига)")
    pl.add_argument("--dry-run", action="store_true",
                    help="показать команду запуска и не открывать игру")
    pl.add_argument("--new", action="store_true",
                    help="новая игра: открыть меню (даже если есть сейв)")
    pl.add_argument("--world", default="",
                    help="конкретный мир через -w (на этой сборке -w падает; только для опытов)")
    pl.add_argument("--tp", default="", help="телепорт на вейпоинт при старте")
    pl.add_argument("--ready", default="", help="файл-маркер готовности мира")
    pl.add_argument("--timeout", type=float, default=180.0)
    pl.add_argument("--hello-timeout", type=float, default=30.0,
                    help="сколько ждать hello от движка (доказательство, что сборка с нашим слоем)")
    pl.add_argument("--fake", action="store_true", help="LLM-заглушка, без ключа")
    pl.add_argument("--no-bridge", action="store_true", help="игра к уже работающему мосту")
    pl.add_argument("--fresh", action="store_true",
                    help="погасить мост прошлого запуска и отложить его базу")
    pl.add_argument("--detach", action="store_true",
                    help="поднять и выйти, оставив мост и игру работать")
    pl.add_argument("--save-after", type=float, default=0.0,
                    help="через N секунд после загрузки мира сделать быстрый сейв "
                         "(пока экспериментально: см. docs/PLAY.md)")
    pl.add_argument("--shot", metavar="ПУТЬ",
                    help="снять кадр, когда на экране появится строка разговора "
                         "(или через 25 с после загрузки мира, если разговора не было)")
    pl.add_argument("--test-line", action="store_true",
                    help="показать строку-образец через 6 с после загрузки мира (для снимка вида)")
    pl.add_argument("--hold-input", action="store_true",
                    help="открыть поле ввода и не подтверждать его (проверка захвата клавиатуры)")
    pl.add_argument("--ai-dialog", action="store_true",
                    help="скриптовые диалоги выключены (теперь так по умолчанию; ключ оставлен для совместимости)")
    pl.add_argument("--scripted", action="store_true",
                    help="вернуть скриптовые диалоги Готики (меню с готовыми вариантами)")
    pl.add_argument("--window", action="store_true",
                    help="окно вместо полного экрана (для снимков; в окне курсор и камера мышью не работают)")
    pl.add_argument("--no-focus", action="store_true",
                    help="не выводить окно игры наверх (по умолчанию выводим: "
                         "иначе консоль остаётся перед игрой)")
    pl.set_defaults(func=cmd_play)

    args = ap.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
