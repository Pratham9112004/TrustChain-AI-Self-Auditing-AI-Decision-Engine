"""Cache every LLM answer, so an audit can be replayed exactly (principle 6, ADR-022)."""

from __future__ import annotations

from enum import StrEnum
from typing import Protocol

from sqlalchemy import insert, select

from core.contracts import canonical_json, content_hash
from core.storage import Database
from core.storage import schema as t
from core.verification.llm.provider import LLMProvider, LLMRequest, LLMResponse


def cache_key(provider: str, model: str, request: LLMRequest) -> str:
    """sha256 over provider, model and the full request (incl. prompt version)."""
    payload = {"provider": provider, "model": model, "request": request.model_dump(mode="json")}
    return content_hash(canonical_json(payload))


class LLMCache(Protocol):
    def get(self, key: str) -> LLMResponse | None: ...

    def put(self, key: str, request: LLMRequest, response: LLMResponse) -> None: ...


class InMemoryLLMCache:
    def __init__(self) -> None:
        self._rows: dict[str, LLMResponse] = {}

    def get(self, key: str) -> LLMResponse | None:
        return self._rows.get(key)

    def put(self, key: str, request: LLMRequest, response: LLMResponse) -> None:
        self._rows.setdefault(key, response)

    def __len__(self) -> int:
        return len(self._rows)


class SqlLLMCache:
    """The cache in the audit database. The first answer for a key is kept forever."""

    def __init__(self, db: Database) -> None:
        self._db = db

    def get(self, key: str) -> LLMResponse | None:
        with self._db.engine.connect() as conn:
            query = select(t.llm_cache.c.response).where(t.llm_cache.c.key == key)
            row = conn.execute(query).first()
        return LLMResponse.model_validate_json(row.response) if row is not None else None

    def put(self, key: str, request: LLMRequest, response: LLMResponse) -> None:
        with self._db.engine.begin() as conn:
            exists = conn.execute(select(t.llm_cache.c.key).where(t.llm_cache.c.key == key)).first()
            if exists is not None:
                return
            conn.execute(
                insert(t.llm_cache).values(
                    key=key,
                    provider=response.provider,
                    model=response.model,
                    prompt_version=request.prompt_version,
                    request=request.model_dump_json(),
                    response=response.model_dump_json(),
                )
            )


class CacheMode(StrEnum):
    READ_WRITE = "read_write"  # answer from the cache, call the provider on a miss
    REPLAY_ONLY = "replay_only"  # never call the provider; a miss is an error


class LLMCacheMiss(RuntimeError):
    """A replay asked for an answer the cache does not hold."""


class CachedLLM:
    """An ``LLMProvider`` that answers from the cache first."""

    def __init__(
        self,
        provider: LLMProvider,
        cache: LLMCache | None = None,
        mode: CacheMode = CacheMode.READ_WRITE,
    ) -> None:
        self._inner = provider
        self.cache: LLMCache = cache if cache is not None else InMemoryLLMCache()
        self.mode = mode
        self.provider = provider.provider
        self.model = provider.model
        self.hits = 0
        self.misses = 0

    def complete(self, request: LLMRequest) -> LLMResponse:
        key = cache_key(self.provider, self.model, request)
        cached = self.cache.get(key)
        if cached is not None:
            self.hits += 1
            return cached
        self.misses += 1
        if self.mode is CacheMode.REPLAY_ONLY:
            raise LLMCacheMiss(
                f"replay-only: no cached {self.provider}:{self.model} answer for {key} "
                f"({request.purpose}@{request.prompt_version})"
            )
        response = self._inner.complete(request)
        self.cache.put(key, request, response)
        return response
