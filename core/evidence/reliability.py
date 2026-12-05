"""SourceRegistry: one Beta reliability prior per source type (ADR-016).

Priors are data, declared per domain in YAML (``plugins/source_priors/*.yaml``)::

    default: {alpha: 1, beta: 1}        # optional; Beta(1, 1) = "no idea"
    priors:
      receipt: {alpha: 8, beta: 2, note: "Why we believe this."}

A source type with no entry falls back to the default, and the lookup says so, so a
missing prior is never mistaken for a considered one. The registry is versioned by
content hash, and snapshots are stored append-only, so every past audit can name the
priors it used.

This phase has priors only. Updating them from outcomes (posteriors) is the feedback
phase's job, and will publish a *new* version rather than edit this one.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any, NamedTuple

import yaml
from sqlalchemy import func, insert, select

from core.contracts import BetaPrior, SourceTypePrior, canonical_json
from core.contracts.hashing import sha256_hex
from core.storage import Database
from core.storage import schema as t

DEFAULT_PRIOR = BetaPrior(alpha=1.0, beta=1.0)


class RegistryError(ValueError):
    """Malformed priors."""


class ResolvedPrior(NamedTuple):
    source_type: str
    prior: BetaPrior
    is_default: bool  # True: no prior was declared for this type


class _UniqueKeyLoader(yaml.SafeLoader):
    """SafeLoader that rejects duplicate mapping keys instead of keeping the last one."""


def _construct_mapping(loader: _UniqueKeyLoader, node: yaml.MappingNode) -> dict[Any, Any]:
    keys: set[Any] = set()
    for key_node, _ in node.value:
        key = loader.construct_object(key_node)
        if key in keys:
            raise RegistryError(f"duplicate key {key!r} (line {key_node.start_mark.line + 1})")
        keys.add(key)
    return loader.construct_mapping(node)


_UniqueKeyLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _construct_mapping)


def _prior(data: Any, where: str) -> tuple[BetaPrior, str | None]:
    if not isinstance(data, Mapping):
        raise RegistryError(f"{where}: expected a mapping with alpha and beta")
    unknown = set(data) - {"alpha", "beta", "note"}
    if unknown:
        raise RegistryError(f"{where}: unknown keys {sorted(unknown)}")
    try:
        return BetaPrior(alpha=data.get("alpha"), beta=data.get("beta")), data.get("note")
    except ValueError as exc:
        raise RegistryError(f"{where}: {exc}") from exc


class SourceRegistry:
    def __init__(
        self, priors: Iterable[SourceTypePrior] = (), *, default: BetaPrior = DEFAULT_PRIOR
    ) -> None:
        by_type: dict[str, SourceTypePrior] = {}
        for p in priors:
            if p.source_type in by_type:
                raise RegistryError(f"source type {p.source_type!r} declared twice")
            by_type[p.source_type] = p
        self._priors = dict(sorted(by_type.items()))
        self.default = default

    # ------------------------------------------------------------------ construction

    @classmethod
    def from_mapping(cls, data: Any) -> SourceRegistry:
        if not isinstance(data, Mapping):
            raise RegistryError("priors file must be a mapping with a 'priors' key")
        unknown = set(data) - {"default", "priors"}
        if unknown:
            raise RegistryError(f"unknown top-level keys {sorted(unknown)}")
        default = DEFAULT_PRIOR
        if "default" in data:
            default, _ = _prior(data["default"], "default")
        entries = data.get("priors") or {}
        if not isinstance(entries, Mapping):
            raise RegistryError("'priors' must map source types to priors")
        priors = []
        for source_type, spec in entries.items():
            prior, note = _prior(spec, f"priors.{source_type}")
            try:
                priors.append(SourceTypePrior(source_type=source_type, prior=prior, note=note))
            except ValueError as exc:
                raise RegistryError(f"priors.{source_type}: {exc}") from exc
        return cls(priors, default=default)

    @classmethod
    def from_yaml(cls, path: str | Path) -> SourceRegistry:
        text = Path(path).read_text(encoding="utf-8")
        try:
            data = yaml.load(text, Loader=_UniqueKeyLoader)  # a SafeLoader subclass
        except yaml.YAMLError as exc:
            raise RegistryError(f"{path}: not valid YAML: {exc}") from exc
        return cls.from_mapping(data)

    # ------------------------------------------------------------------ lookup

    @property
    def priors(self) -> tuple[SourceTypePrior, ...]:
        return tuple(self._priors.values())

    def prior(self, source_type: str) -> ResolvedPrior:
        declared = self._priors.get(source_type)
        if declared is None:
            return ResolvedPrior(source_type, self.default, True)
        return ResolvedPrior(source_type, declared.prior, False)

    @property
    def version(self) -> str:
        """``priors@<12 hex>``: changes whenever any prior (or the default) changes."""
        payload = {
            "default": self.default.model_dump(mode="json"),
            "priors": [p.model_dump(mode="json") for p in self.priors],
        }
        return f"priors@{sha256_hex(canonical_json(payload))[:12]}"

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, SourceRegistry):
            return NotImplemented
        return self.default == other.default and self.priors == other.priors

    __hash__ = None  # type: ignore[assignment]  # mutable-looking container: unhashable

    # ------------------------------------------------------------------ persistence

    def save(self, db: Database) -> str:
        """Append this snapshot (no-op if this version is already stored). Returns the version."""
        version = self.version
        with db.engine.begin() as conn:
            exists = conn.execute(
                select(t.prior_snapshots.c.version).where(t.prior_snapshots.c.version == version)
            ).first()
            if exists is not None:
                return version
            seq = conn.execute(select(func.coalesce(func.max(t.prior_snapshots.c.seq), 0))).scalar()
            conn.execute(
                insert(t.prior_snapshots).values(
                    version=version,
                    seq=seq + 1,
                    default_alpha=self.default.alpha,
                    default_beta=self.default.beta,
                )
            )
            for p in self.priors:
                conn.execute(
                    insert(t.source_priors).values(
                        version=version,
                        source_type=p.source_type,
                        alpha=p.prior.alpha,
                        beta=p.prior.beta,
                        note=p.note,
                    )
                )
        return version

    @classmethod
    def load(cls, db: Database, version: str | None = None) -> SourceRegistry:
        """A stored snapshot: ``version``, or the most recently saved one."""
        with db.engine.connect() as conn:
            query = select(t.prior_snapshots)
            if version is None:
                query = query.order_by(t.prior_snapshots.c.seq.desc()).limit(1)
            else:
                query = query.where(t.prior_snapshots.c.version == version)
            snap = conn.execute(query).first()
            if snap is None:
                raise LookupError(f"no stored prior snapshot {version or '(any)'}")
            rows = conn.execute(
                select(t.source_priors).where(t.source_priors.c.version == snap.version)
            ).all()
        registry = cls(
            (
                SourceTypePrior(
                    source_type=r.source_type,
                    prior=BetaPrior(alpha=r.alpha, beta=r.beta),
                    note=r.note,
                )
                for r in rows
            ),
            default=BetaPrior(alpha=snap.default_alpha, beta=snap.default_beta),
        )
        if registry.version != snap.version:
            raise RegistryError(f"stored snapshot {snap.version} does not hash to its version")
        return registry

    @staticmethod
    def stored_versions(db: Database) -> tuple[str, ...]:
        """Every saved snapshot version, oldest first."""
        with db.engine.connect() as conn:
            rows = conn.execute(
                select(t.prior_snapshots.c.version).order_by(t.prior_snapshots.c.seq)
            ).all()
        return tuple(r.version for r in rows)
