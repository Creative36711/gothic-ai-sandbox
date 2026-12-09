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
"""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from ai_director.presets import DEFAULT_PRESETS, DEFAULT_PROVIDERS  # noqa: E402

CONFIG = pathlib.Path(__file__).with_name("config.json")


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


def load_config() -> dict:
    if CONFIG.exists():
        return json.loads(CONFIG.read_text(encoding="utf-8"))
    return json.loads((pathlib.Path(__file__).with_name("config.example.json")).read_text(encoding="utf-8"))


def save_config(cfg: dict) -> None:
    CONFIG.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


# --- команды ---------------------------------------------------------------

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


def cmd_key_set(args: argparse.Namespace) -> int:
    if args.provider not in DEFAULT_PROVIDERS and args.base_url is None:
        print(f"неизвестный провайдер {args.provider}; известны: {', '.join(DEFAULT_PROVIDERS)}")
        return 1
    key = args.key or input("ключ: ").strip()
    path = save_key(args.kind, args.provider, key)
    print(f"сохранено в {path}")
    return 0


def cmd_preset(args: argparse.Namespace) -> int:
    if args.name not in DEFAULT_PRESETS:
        print(f"нет пресета {args.name}; есть: {', '.join(DEFAULT_PRESETS)}")
        return 1
    cfg = load_config()
    cfg["preset"] = args.name
    save_config(cfg)
    p = DEFAULT_PRESETS[args.name]
    print(f"пресет: {p.name} (~{p.price_10h} ₽ / 10 ч), озвучка: {p.tts_policy}")
    for slot, model in p.models.items():
        print(f"  {slot:<9} {model}")
    return 0


def cmd_probe(args: argparse.Namespace) -> int:
    from ai_director.llm import ChatClient
    from ai_director.presets import load_routing

    cfg = load_config()
    keys = load_keys()
    provider_id = cfg.get("provider", {}).get("id", "proxyapi")
    cfg.setdefault("provider", {})["api_key"] = keys.get("llm", {}).get(provider_id, "")
    routing = load_routing(cfg)
    if not routing.provider.api_key:
        print("нет ключа LLM — сначала `key set --provider <id>`")
        return 1
    client = ChatClient(routing.provider, routing.model_for("crowd"), timeout=20, max_retries=0)
    reply = client.complete([{"role": "user", "content": "ответь одним словом: жив"}], max_tokens=8)
    if reply.ok:
        print(f"ключ работает ({routing.provider.id}); usage={reply.usage.as_dict()}")
        return 0
    print(f"ошибка: {reply.error}")
    return 1


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="launcher")
    sub = ap.add_subparsers(dest="cmd", required=True)

    d = sub.add_parser("doctor"); d.set_defaults(func=cmd_doctor)

    k = sub.add_parser("key")
    ksub = k.add_subparsers(dest="sub", required=True)
    ks = ksub.add_parser("set")
    ks.add_argument("--provider", default="proxyapi")
    ks.add_argument("--kind", default="llm", choices=["llm", "tts", "s3"])
    ks.add_argument("--key", default="")
    ks.add_argument("--base-url", default=None)
    ks.set_defaults(func=cmd_key_set)

    p = sub.add_parser("preset")
    p.add_argument("name")
    p.set_defaults(func=cmd_preset)

    pr = sub.add_parser("probe"); pr.set_defaults(func=cmd_probe)

    args = ap.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
