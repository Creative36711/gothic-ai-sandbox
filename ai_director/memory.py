"""RAG-память: 3-5 релевантных воспоминаний на NPC, не больше.

Векторной БД в зависимостях нет: размер корпуса на одного NPC — сотни строк,
и честный перебор косинуса на хешированных эмбеддингах быстрее, чем поднимать
Chromadb у игрока. При росте (сотни тысяч фраз) — тот же интерфейс, но
провайдер `sqlite-vec` / `pgvector` подключается одной реализацией.

Эмбеддинги двух видов:
  * `HashingEmbedder` — офлайн, детерминированный, без сети и ключей (по умолчанию);
  * `HttpEmbedder` — OpenAI-совместимый `/embeddings` (лучше качество, платно).
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import urllib.request
from typing import Protocol

from .worldstate import WorldStateStore

_WORD = re.compile(r"[\w\-]+", re.UNICODE)
_STOP = {
    "и", "в", "во", "не", "что", "он", "на", "я", "с", "со", "как", "а", "то", "все",
    "она", "так", "его", "но", "да", "ты", "к", "у", "же", "вы", "за", "бы", "по",
    "только", "ее", "мне", "было", "вот", "от", "меня", "еще", "нет", "о", "из",
    "ему", "теперь", "когда", "даже", "ну", "ли", "если", "уже", "или", "ни",
    "быть", "был", "него", "до", "вас", "нибудь", "опять", "уж", "вам", "ведь",
    "там", "потом", "себя", "ничего", "ей", "может", "они", "тут", "где", "есть",
    "надо", "ней", "для", "мы", "тебя", "их", "чем", "была", "сам", "чтоб", "без",
    "будто", "чего", "раз", "тоже", "себе", "под", "будет", "ж", "тогда", "кто",
}


def _tokens(text: str) -> list[str]:
    return [w for w in (m.group(0).lower() for m in _WORD.finditer(text)) if w not in _STOP]


class Embedder(Protocol):
    dim: int

    def embed(self, text: str) -> list[float]: ...


class HashingEmbedder:
    """Признаки: слово + символьные 4-граммы + биграммы слов, signed hashing.

    Почему символьные n-граммы, а не слова: русская морфология. «яблоко» и
    «яблоком», «Фиска» и «Фиском» — для модели одно, для словаря — разное.
    Без внешних зависимостей (pymorphy/стеммер) дешевле всего ловить это
    4-граммами: у них общий префикс всегда совпадает.

    Коллизии на 256 измерениях для сотен фраз на NPC — норма. Проблема другая:
    служебная лексика («игрок», «сказал», «спросил») есть в каждой записи и
    забивает сигнал. Поэтому такие слова попадают в корпус с весом 0.2.
    """

    BOILERPLATE = {"игрок", "игрока", "игроку", "сказал", "сказала", "спросил",
                   "спросила", "ответил", "был", "была", "ему", "его"}

    def __init__(self, dim: int = 256, ngram: int = 4):
        self.dim = dim
        self.ngram = ngram

    def _add(self, vec: list[float], feat: str, weight: float) -> None:
        h = hashlib.blake2b(feat.encode("utf-8"), digest_size=8).digest()
        idx = int.from_bytes(h[:4], "little") % self.dim
        vec[idx] += weight if h[4] & 1 else -weight

    def embed(self, text: str) -> list[float]:
        vec = [0.0] * self.dim
        toks = _tokens(text)
        for tok in toks:
            w = 0.2 if tok in self.BOILERPLATE else 1.0
            self._add(vec, "w:" + tok, w)
            padded = "^" + tok + "$"
            n = self.ngram
            if len(padded) <= n:
                self._add(vec, "c:" + padded, 0.6 * w)
            else:
                for i in range(len(padded) - n + 1):
                    self._add(vec, "c:" + padded[i:i + n], 0.6 * w)
        for a, b in zip(toks, toks[1:]):
            self._add(vec, "b:" + a + "_" + b, 0.9)
        norm = math.sqrt(sum(v * v for v in vec)) or 1.0
        return [v / norm for v in vec]


class HttpEmbedder:
    """OpenAI-совместимый /embeddings (ProxyAPI, VseGPT, OpenRouter)."""

    def __init__(self, base_url: str, api_key: str, model: str = "text-embedding-3-small", dim: int = 1536):
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model = model
        self.dim = dim

    def embed(self, text: str) -> list[float]:
        url = self.base_url + ("" if self.base_url.endswith("/embeddings") else "/embeddings")
        body = json.dumps({"model": self.model, "input": text}).encode()
        req = urllib.request.Request(url, data=body, method="POST", headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self.api_key}"})
        with urllib.request.urlopen(req, timeout=20) as resp:
            data = json.loads(resp.read())
        return list(data["data"][0]["embedding"])


def _cosine(a: list[float], b: list[float]) -> float:
    if not a or not b:
        return 0.0
    n = min(len(a), len(b))
    dot = sum(a[i] * b[i] for i in range(n))
    na = math.sqrt(sum(x * x for x in a[:n])) or 1.0
    nb = math.sqrt(sum(x * x for x in b[:n])) or 1.0
    return dot / (na * nb)


class Memory:
    def __init__(self, store: WorldStateStore, embedder: Embedder | None = None, *, top_k: int = 5):
        self.store = store
        self.embedder: Embedder = embedder or HashingEmbedder()
        self.top_k = top_k

    def remember(self, npc_id: str, text: str, *, world_name: str = "", kind: str = "fact",
                 importance: float = 0.5) -> int:
        vec = self.embedder.embed(text)
        return self.store.remember(npc_id, text, world_name=world_name, kind=kind,
                                   importance=importance, vec=vec)

    def recall(self, npc_id: str, query: str, *, limit: int | None = None) -> list[dict]:
        limit = limit or self.top_k
        qvec = self.embedder.embed(query)
        rows = self.store.db.execute(
            "SELECT id, text, kind, vec, ts, importance FROM memories WHERE npc_id=? "
            "ORDER BY ts DESC LIMIT 400", (npc_id,)).fetchall()
        scored = []
        for r in rows:
            try:
                vec = json.loads(r["vec"])
            except json.JSONDecodeError:
                continue
            score = _cosine(qvec, vec) + 0.15 * float(r["importance"])
            scored.append((score, r))
        scored.sort(key=lambda x: x[0], reverse=True)
        out = []
        for score, r in scored[:limit]:
            if score <= 0.02 and len(out) >= 1:
                break
            out.append({"text": r["text"], "kind": r["kind"], "score": round(score, 3)})
        return out

    def context_block(self, npc_id: str, query: str, name: str = "") -> str:
        """Готовый блок для промпта. Пусто, если вспоминать нечего."""
        mems = self.recall(npc_id, query)
        if not mems:
            return ""
        head = f"Что {name or npc_id} помнит по этому поводу:"
        return head + "\n" + "\n".join(f"- {m['text']}" for m in mems)
