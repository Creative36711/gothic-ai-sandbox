"""TTS: Fish Audio через OpenAI-совместимые шлюзы + двухуровневый кэш.

Правила из архитектуры проекта:
  * ключ кэша = SHA256(voice_id + emotion_tag + normalized_text);
  * длинные реплики бьются на предложения — так больше попаданий в кэш
    (другой игрок сказал ту же фразу с другой интонацией — уже не важно);
  * формат сжатия — OGG/Opus, ~15-25 КБ на фразу;
  * базовая проверка результата (размер, длительность) перед загрузкой в пул.

Слои кэша (снизу вверх по стоимости):
  1. локальный диск игрока  (~/.gothic-ai/tts/<sha>.ogg)
  2. горячий пул S3         (опционально; интерфейс `BlobStore`)
  3. генерация по ключу игрока → запись в 1 и фоном в 2
"""
from __future__ import annotations

import hashlib
import json
import pathlib
import re
import shutil
import subprocess
import unicodedata
import urllib.request
from dataclasses import dataclass, field
from typing import Protocol

# --- нормализация текста ---------------------------------------------------

_WS = re.compile(r"\s+")
_DASHES = dict.fromkeys(map(ord, "—–―"), "-")
_QUOTES = dict.fromkeys(map(ord, "«»„‟“”\""), "")
_SENT_SPLIT = re.compile(r"(?<=[.!?…])\s+")

# Как читать вслух то, что модель написала цифрами и знаками.
_SPOKEN = [
    (re.compile(r"\bт\.е\.\s*", re.IGNORECASE), "то есть "),
    (re.compile(r"\bт\.д\.\s*", re.IGNORECASE), "так далее "),
    (re.compile(r"\bт\.п\.\s*", re.IGNORECASE), "тому подобное "),
    (re.compile(r"\bдр\.\s*", re.IGNORECASE), "другие "),
    (re.compile(r"\s*-\s*"), ", "),          # тире — пауза
    (re.compile(r"\b(\d+)\s*%"), r"\1 процентов"),
    (re.compile(r"\b(\d+)\s*м\b"), r"\1 метров"),
    (re.compile(r"\b(\d+)\s*кг\b"), r"\1 килограммов"),
]


def normalize(text: str) -> str:
    t = unicodedata.normalize("NFKC", text)
    t = t.translate(_DASHES).translate(_QUOTES)
    for rx, rep in _SPOKEN:
        t = rx.sub(rep, t)
    t = _WS.sub(" ", t).strip()
    return t


def split_sentences(text: str, max_len: int = 220) -> list[str]:
    """Бьём на предложения; слишком длинные — на куски по запятым."""
    parts = [p.strip() for p in _SENT_SPLIT.split(text) if p.strip()]
    out: list[str] = []
    for p in parts:
        if len(p) <= max_len:
            out.append(p)
            continue
        chunk = ""
        for piece in re.split(r"(?<=[,;:])\s+", p):
            if len(chunk) + len(piece) + 1 > max_len and chunk:
                out.append(chunk.strip())
                chunk = piece
            else:
                chunk = (chunk + " " + piece).strip()
        if chunk:
            out.append(chunk.strip())
    return out or [text.strip()]


@dataclass(slots=True)
class Utterance:
    key: str
    text: str
    sentence: str
    voice_id: str
    emotion: str

    def as_dict(self) -> dict:
        return {"key": self.key, "text": self.text, "sentence": self.sentence,
                "voice_id": self.voice_id, "emotion": self.emotion}


def cache_key(voice_id: str, emotion: str, text: str) -> str:
    norm = normalize(text).lower()
    h = hashlib.sha256(f"{voice_id}|{emotion.upper()}|{norm}".encode("utf-8"))
    return h.hexdigest()


class BlobStore(Protocol):
    """Горячий пул (S3 / R2 / Selectel). Реализация — в лаунчере."""
    def get(self, key: str) -> bytes | None: ...
    def put(self, key: str, data: bytes) -> bool: ...


@dataclass
class TtsStats:
    requests: int = 0
    local_hits: int = 0
    pool_hits: int = 0
    failures: int = 0
    bytes_generated: int = 0

    def as_dict(self) -> dict:
        total = max(1, self.requests)
        return {
            "requests": self.requests,
            "local_hits": self.local_hits,
            "pool_hits": self.pool_hits,
            "failures": self.failures,
            "cache_hit_rate": round((self.local_hits + self.pool_hits) / total, 3),
            "kb_generated": round(self.bytes_generated / 1024, 1),
        }


# Минимальные границы валидного файла (защита пула от мусора).
MIN_BYTES, MAX_BYTES = 3_000, 400_000
MIN_MS = 400


class TtsEngine:
    def __init__(self, *, cache_dir: pathlib.Path, voice_dir: pathlib.Path | None = None,
                 opencv_index: dict[str, bytes] | None = None):
        self.cache_dir = pathlib.Path(cache_dir)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.voice_dir = voice_dir
        self.stats = TtsStats()
        self._voices: dict[str, str] = {}
        self._glossary: dict[str, str] = {}   # «Спящий» → «Спящего» и прочие чтения

    # --- голоса ---------------------------------------------------------
    def register_voice(self, voice_id: str, fish_audio_model: str) -> None:
        """voice_id — наш ключ (diego_v1), model — id модели на Fish Audio."""
        self._voices[voice_id] = fish_audio_model

    def has_voice(self, voice_id: str) -> bool:
        return voice_id in self._voices

    # --- подготовка -----------------------------------------------------
    def split(self, npc_id: str, text: str, voice_id: str, emotion: str) -> list[Utterance]:
        norm = normalize(text)
        out = []
        for sent in split_sentences(norm):
            out.append(Utterance(
                key=cache_key(voice_id, emotion, sent),
                text=norm, sentence=sent, voice_id=voice_id,
                emotion=emotion.upper()))
        return out

    # --- получение озвучки ---------------------------------------------
    def fetch(self, utt: Utterance, *, pool: BlobStore | None = None,
              synth: callable | None = None) -> pathlib.Path | None:
        """Три слоя: локальный диск → пул → синтез. Возвращает .ogg или None."""
        self.stats.requests += 1
        local = self.cache_dir / f"{utt.key}.ogg"
        if local.exists() and _valid_size(local.stat().st_size):
            self.stats.local_hits += 1
            return local

        if pool is not None:
            try:
                blob = pool.get(utt.key)
            except Exception:
                blob = None
            if blob and _valid_size(len(blob)):
                local.write_bytes(blob)
                self.stats.pool_hits += 1
                return local

        if synth is None:
            self.stats.failures += 1
            return None
        try:
            data = synth(utt)
        except Exception:
            self.stats.failures += 1
            return None
        if not data or not _valid_size(len(data)):
            self.stats.failures += 1
            return None
        local.write_bytes(data)
        self.stats.bytes_generated += len(data)
        if pool is not None:
            try:
                pool.put(utt.key, data)     # фоном; неудача не мешает игре
            except Exception:
                pass
        return local

    # --- учёт -----------------------------------------------------------
    def cache_size(self) -> tuple[int, int]:
        files = list(self.cache_dir.glob("*.ogg"))
        return len(files), sum(f.stat().st_size for f in files)


def _valid_size(n: int) -> bool:
    return MIN_BYTES <= n <= MAX_BYTES


# --- синтез через Fish Audio ----------------------------------------------

class FishAudioSynth:
    """POST /v1/tts. Ключ — игрока (BYOK), шлюз — config.tts.base_url."""

    def __init__(self, base_url: str, api_key: str, *, timeout: float = 30.0,
                 format: str = "opus", sample_rate: int = 24000, bitrate: int = 24000):
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.timeout = timeout
        self.format = format
        self.sample_rate = sample_rate
        self.bitrate = bitrate

    def __call__(self, utt: Utterance, model_id: str = "") -> bytes:
        url = self.base_url + "/v1/tts"
        body = json.dumps({
            "text": utt.sentence,
            "format": self.format,
            "mp3_bitrate": 64,
            "opus_bitrate": self.bitrate,
            "sample_rate": self.sample_rate,
            "reference_id": model_id or utt.voice_id,
            "emotion": utt.emotion.lower(),
            "latency": "normal",
        }).encode()
        req = urllib.request.Request(url, data=body, method="POST", headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self.api_key}",
            "model": "speech-1.6",
        })
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            return resp.read()


def probe_duration_ms(path: pathlib.Path) -> int:
    """Длительность через `ffprobe`, если он есть; иначе 0 (проверка пропускается)."""
    exe = shutil.which("ffprobe")
    if not exe:
        return 0
    try:
        out = subprocess.run(
            [exe, "-v", "quiet", "-show_entries", "format=duration",
             "-of", "default=nw=1:nk=1", str(path)],
            capture_output=True, text=True, timeout=15, check=False)
        return int(float(out.stdout.strip() or 0) * 1000)
    except (subprocess.SubprocessError, ValueError):
        return 0


def validate_pool_upload(path: pathlib.Path) -> tuple[bool, str]:
    """Проверка файла перед загрузкой в общий пул (защита от мусора и абьюза)."""
    if not path.exists():
        return False, "нет файла"
    size = path.stat().st_size
    if not _valid_size(size):
        return False, f"размер {size} вне {MIN_BYTES}..{MAX_BYTES}"
    dur = probe_duration_ms(path)
    if dur and dur < MIN_MS:
        return False, f"длительность {dur} мс < {MIN_MS}"
    return True, "ok"
