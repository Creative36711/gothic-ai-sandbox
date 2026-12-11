"""Пресеты качества и роутинг моделей под сложность задачи.

Логика: у каждой задачи (сюжет, диалог, массовка) свой «слот», у слота —
модель, зависящая от пресета. Так дешёвая массовка не тянет дорогую модель,
а режиссёр наоборот получает сильную.

Провайдеры — любые OpenAI-совместимые (`/v1/chat/completions`):
ProxyAPI, VseGPT, AITunnel, OpenRouter, локальный llama.cpp.
Пользователь приносит свой ключ (BYOK), ключи живут только в launcher-хранилище.
"""
from __future__ import annotations

import json
import pathlib
from dataclasses import dataclass, field
from typing import Any

CONTEXT_FILE = pathlib.Path(__file__).with_name("presets.json")

# Слоты задач. Порядок = приоритет при подсчёте стоимости.
SLOTS = ("director", "dialog", "crowd", "chapter", "summary")

# Что зачем: director — планирует сцены, dialog — реплики NPC,
# crowd — фоновые слухи и болтовня, chapter — смена глав/локаций, summary — память.


@dataclass(slots=True)
class Provider:
    """OpenAI-совместимый шлюз."""
    id: str
    base_url: str
    label: str = ""
    api_key_env: str = ""
    api_key: str = ""          # заполняется лаунчером, в репозиторий не попадает
    extra_headers: dict[str, str] = field(default_factory=dict)

    def chat_url(self) -> str:
        base = self.base_url.rstrip("/")
        if base.endswith("/chat/completions"):
            return base
        if base.endswith("/v1"):
            return base + "/chat/completions"
        return base + "/v1/chat/completions"


DEFAULT_PROVIDERS: dict[str, Provider] = {
    "proxyapi": Provider("proxyapi", "https://api.proxyapi.ru/openai/v1", "ProxyAPI (СБП, рубли)"),
    "vsegpt": Provider("vsegpt", "https://api.vsegpt.ru/v1", "VseGPT"),
    "aitunnel": Provider("aitunnel", "https://api.aitunnel.ru/v1", "AITunnel"),
    "openrouter": Provider("openrouter", "https://openrouter.ai/api/v1", "OpenRouter"),
    "local": Provider("local", "http://127.0.0.1:8080/v1", "локальный llama.cpp"),
    # Шлюзы без ключа и без регистрации. Нет ни SLA, ни обещаний: лимит по IP,
    # модель может исчезнуть в любой день. Смысл — начать играть, не заводя
    # аккаунт, и проверить связку целиком до того, как платить кому-то.
    # Проверено 2026-12-09 с ПК: оба отдают tool_calls на русском.
    "ovh": Provider("ovh", "https://oai.endpoints.kepler.ai.cloud.ovh.net/v1",
                    "OVHcloud (без ключа, ~2 зап./мин)"),
    "pollinations": Provider("pollinations", "https://text.pollinations.ai/openai",
                             "Pollinations (без ключа)"),
    # Третий шлюз без ключа и без регистрации: модели с суффиксом `:free`
    # (и `auto:free`) принимаются без заголовка Authorization. Заявлен tool
    # calling, поэтому проверять надо именно вызовом инструмента (`probe`).
    "grexlabs": Provider("grexlabs", "https://www.grexlabs.in/api/v1",
                         "GrexLabs (без ключа, :free)"),
}


@dataclass(slots=True)
class Preset:
    id: str
    name: str
    price_10h: int                # ₽ за 10 часов игры, оценка
    tts_policy: str               # key_only | all_but_crowd | full_emotional
    models: dict[str, str]        # slot -> model
    note: str = ""
    # Какой провайдер подразумевает пресет. Пусто — «как настроено», чтобы
    # старые пресеты не переключали провайдера под пользователем. Заполнено —
    # `preset` переключает и его: иначе `preset anonym` задаёт модели OVH, а
    # запрос уходит на proxyapi, и это выглядит как «бесплатный шлюз не работает».
    provider: str = ""

    def model_for(self, slot: str) -> str:
        return self.models.get(slot) or self.models.get("dialog") or ""


DEFAULT_PRESETS: dict[str, Preset] = {
    "putnik": Preset(
        id="putnik", name="Путник", price_10h=40, tts_policy="key_only",
        models={"director": "deepseek-v3.2-flash", "dialog": "deepseek-v3.2-flash",
                "crowd": "gpt-oss-20b", "chapter": "deepseek-v3.2-flash", "summary": "gpt-oss-20b"},
        note="Массовка на дешёвой модели, озвучка только именных NPC."),
    "naemnik": Preset(
        id="naemnik", name="Наёмник", price_10h=81, tts_policy="all_but_crowd",
        models={"director": "qwen2.5-72b-instruct", "dialog": "deepseek-v3.2-flash",
                "crowd": "gpt-oss-20b", "chapter": "qwen2.5-72b-instruct", "summary": "gpt-oss-20b"},
        note="Режиссёр сильнее, озвучка всех диалогов кроме массовки."),
    "mag_kruga": Preset(
        id="mag_kruga", name="Маг Круга", price_10h=130, tts_policy="full_emotional",
        models={"director": "deepseek-v3.2-pro", "dialog": "deepseek-v3.2-flash",
                "crowd": "deepseek-v3.2-flash", "chapter": "deepseek-v3.2-pro", "summary": "deepseek-v3.2-flash"},
        note="Полная эмоциональная озвучка, массовка тоже нормальной моделью."),
    "izbrannyy": Preset(
        id="izbrannyy", name="Избранный", price_10h=185, tts_policy="full_emotional",
        models={"director": "deepseek-v3.2-pro", "dialog": "deepseek-v3.2-flash",
                "crowd": "deepseek-v3.2-flash", "chapter": "claude-opus-latest", "summary": "deepseek-v3.2-pro"},
        note="Дорогая модель только на старте, смене глав и локаций."),
}

# Бесплатные модели OpenRouter: id с суффиксом `:free`, платить нечем и не за
# что. Годятся, чтобы прогнать весь круг «событие → режиссёр → команда → игра»
# и увидеть, где именно ломается поведение модели, а не наш код.
#
# Сознательно НЕ переиспользуют платные id из presets выше: `deepseek-v3.2-flash`
# на OpenRouter платный, и прогон «на халяву» молча упирался бы в 402.
DEFAULT_PRESETS["openrouter_free"] = Preset(
    id="openrouter_free", name="Даром (OpenRouter :free)", price_10h=0,
    tts_policy="key_only", provider="openrouter",
    models={"director": "deepseek/deepseek-chat-v3-0324:free",
            "dialog": "deepseek/deepseek-chat-v3-0324:free",
            "crowd": "meta-llama/llama-3.3-70b-instruct:free",
            "chapter": "deepseek/deepseek-chat-v3-0324:free",
            "summary": "meta-llama/llama-3.3-70b-instruct:free"},
    note="0 ₽: бесплатные модели OpenRouter. Для проверки прототипа, не для игры.")

# Без ключа и без регистрации вообще. Модель одна на все слоты: у шлюзов
# лимит по IP, дробить по слотам бессмысленно — всё равно один запрос за раз.
DEFAULT_PRESETS["anonym"] = Preset(
    id="anonym", name="Аноним (OVHcloud, без ключа)", price_10h=0,
    tts_policy="key_only",
    models={slot: "gpt-oss-20b" for slot in SLOTS}, provider="ovh",
    note="0 ₽ и без аккаунта: OVHcloud отдаёт gpt-oss-20b с tool calling, "
         "лимит ~2 запроса в минуту на IP. Для разведки и первых прогонов.")

DEFAULT_PRESETS["anonym_slow"] = Preset(
    id="anonym_slow", name="Аноним медленный (Pollinations)", price_10h=0,
    tts_policy="key_only",
    models={slot: "openai" for slot in SLOTS}, provider="pollinations",
    note="0 ₽ тоже, но ~7 с на ответ. Зато без лимита 2/мин — годится, "
         "когда OVH упёрся в 429.")

DEFAULT_PRESETS["anonym_alt"] = Preset(
    id="anonym_alt", name="Аноним 3 (GrexLabs, без ключа)", price_10h=0,
    tts_policy="key_only",
    models={slot: "auto:free" for slot in SLOTS}, provider="grexlabs",
    note="0 ₽ и без аккаунта: GrexLabs отдаёт модели с суффиксом :free без "
         "Authorization. Запасной шлюз, когда OVH ответил 429, а Pollinations "
         "слишком медленный. Жив ли — показывает `launcher.py probe --free`.")

# Провайдеры, работающие без ключа: публичные шлюзы с лимитом по IP.
# Один источник правды для проверок «нужен ли ключ» — иначе launcher пускает,
# а клиент отказывается, и это выглядит как «шлюз не работает».
KEYLESS_PROVIDERS = frozenset({"local", "ovh", "pollinations", "grexlabs"})

# Модель, которую надо просить у шлюза без ключа, если пресет писался под
# другого провайдера. Имена моделей у шлюзов разные, и «gpt-oss-20b» у
# GrexLabs — это 404, а не «шлюз умер».
KEYLESS_MODELS: dict[str, str] = {
    "ovh": "gpt-oss-20b",
    "pollinations": "openai",
    "grexlabs": "auto:free",
}

# Запасные шлюзы в порядке предпочтения. Порядок — по опыту живых прогонов
# 2026-12-09 с машины в РФ: OVH отдаёт 429, Pollinations отвечает за ~7 с,
# GrexLabs ответил tool_calls с первого раза. Основной шлюз всегда первый,
# этот список — только «кто следующий».
KEYLESS_FALLBACK_ORDER = ("grexlabs", "pollinations", "ovh")

DEFAULT_PRESET = "naemnik"


@dataclass(slots=True)
class Routing:
    """Разобранная конфигурация: пресет + провайдер + ключ."""
    preset: Preset
    provider: Provider
    tts_provider: Provider | None = None
    tts_voice_policy: str = "key_only"

    def model_for(self, slot: str) -> str:
        return self.preset.model_for(slot)

    def describe(self) -> str:
        models = ", ".join(f"{k}={v}" for k, v in self.preset.models.items())
        return f"{self.preset.name} @ {self.provider.label or self.provider.id}: {models}"


def fallback_providers(routing: "Routing") -> list[Provider]:
    """Шлюзы, которыми можно подменить основной, если тот упёрся в лимит.

    Только без ключа: подставлять шлюз, который потребует ключ, — значит
    менять «молчит из-за лимита» на «молчит из-за 401». Основной шлюз в
    список не попадает: его пробует клиент, который стоит первым в цепочке.
    """
    out: list[Provider] = []
    for pid in KEYLESS_FALLBACK_ORDER:
        if pid == routing.provider.id or pid not in DEFAULT_PROVIDERS:
            continue
        base = DEFAULT_PROVIDERS[pid]
        out.append(Provider(id=base.id, base_url=base.base_url, label=base.label))
    return out


def load_routing(cfg: dict[str, Any] | None = None) -> Routing:
    """Собирает Routing из конфига лаунчера.

    Ожидаемый вид cfg (все поля опциональны):
      {"preset": "naemnik",
       "provider": {"id": "proxyapi", "api_key": "..."},
       "tts": {"id": "fishaudio", "api_key": "..."}}
    """
    cfg = cfg or {}
    pid = str(cfg.get("preset", DEFAULT_PRESET))
    preset = DEFAULT_PRESETS.get(pid, DEFAULT_PRESETS[DEFAULT_PRESET])

    prov_cfg = cfg.get("provider") or {}
    Pid = str(prov_cfg.get("id", "proxyapi"))
    base = DEFAULT_PROVIDERS.get(Pid, DEFAULT_PROVIDERS["proxyapi"])
    provider = Provider(
        id=base.id,
        base_url=str(prov_cfg.get("base_url") or base.base_url),
        label=base.label,
        api_key=str(prov_cfg.get("api_key") or ""),
        extra_headers=dict(prov_cfg.get("extra_headers") or {}),
    )

    tts_cfg = cfg.get("tts") or {}
    tts: Provider | None = None
    if tts_cfg.get("id"):
        base_tts = DEFAULT_PROVIDERS.get(str(tts_cfg["id"]))
        tts = Provider(
            id=str(tts_cfg["id"]),
            base_url=str(tts_cfg.get("base_url") or (base_tts.base_url if base_tts else "")),
            label=str(tts_cfg.get("label") or (base_tts.label if base_tts else tts_cfg["id"])),
            api_key=str(tts_cfg.get("api_key") or ""),
        )
    return Routing(preset=preset, provider=provider, tts_provider=tts,
                   tts_voice_policy=preset.tts_policy)


def write_default_config(path: pathlib.Path) -> None:
    """Кладёт заготовку конфига, если его ещё нет. Ключи — пустые."""
    if path.exists():
        return
    payload = {
        "preset": DEFAULT_PRESET,
        "provider": {"id": "proxyapi", "api_key": "", "base_url": ""},
        "tts": {"id": "fishaudio", "api_key": "", "base_url": "https://api.fish.audio"},
        "storage": {"cache_dir": ".cache/tts", "s3_bucket": "", "s3_endpoint": ""},
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
