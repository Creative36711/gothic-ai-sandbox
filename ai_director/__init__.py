"""Gothic AI Sandbox — ИИ-режиссёр.

Пакет намеренно без внешних зависимостей: лаунчер ставит его на машину
игрока, где pip-сборка C-расширений — лишний источник боли. Всё, что нужно
для сети (LLM, TTS, S3), сделано на `urllib`.
"""
from __future__ import annotations

from .console import make_output_safe

make_output_safe()

__version__ = "0.1.0"

__all__ = [
    "Director",
    "WorldStateStore",
    "Validator",
    "Memory",
    "TtsEngine",
    "load_routing",
]


def __getattr__(name: str):
    # ленивый импорт: `python -m ai_director.simulator` не должен тянуть всё сразу
    if name == "Director":
        from .director import Director
        return Director
    if name == "WorldStateStore":
        from .worldstate import WorldStateStore
        return WorldStateStore
    if name == "Validator":
        from .validator import Validator
        return Validator
    if name == "Memory":
        from .memory import Memory
        return Memory
    if name == "TtsEngine":
        from .tts import TtsEngine
        return TtsEngine
    if name == "load_routing":
        from .presets import load_routing
        return load_routing
    raise AttributeError(name)
