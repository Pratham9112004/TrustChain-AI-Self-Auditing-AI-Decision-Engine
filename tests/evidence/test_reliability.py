"""SourceRegistry: Beta priors per source type, YAML loading, versioned snapshots."""

from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy import update

from core.contracts import BetaPrior, SourceTypePrior
from core.evidence import DEFAULT_PRIOR, RegistryError, SourceRegistry
from core.storage import Database
from core.storage import schema as t
from tests.kit import PLUGINS

COMPONENT = PLUGINS / "source_priors" / "component.yaml"


def registry(**priors: tuple[float, float]) -> SourceRegistry:
    return SourceRegistry(
        SourceTypePrior(source_type=k, prior=BetaPrior(alpha=a, beta=b))
        for k, (a, b) in priors.items()
    )


def write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "priors.yaml"
    path.write_text(text, encoding="utf-8")
    return path


def test_declared_and_default_priors():
    reg = registry(receipt=(8, 2))
    declared = reg.prior("receipt")
    assert declared.prior == BetaPrior(alpha=8, beta=2)
    assert not declared.is_default
    fallback = reg.prior("fax")
    assert fallback.prior == DEFAULT_PRIOR
    assert fallback.is_default


def test_kit_component_priors_load():
    reg = SourceRegistry.from_yaml(COMPONENT)
    assert {p.source_type for p in reg.priors} == {
        "vendor_quote",
        "db.component_requests",
        "api.design_reviews",
        "tool.currency.convert",
    }
    assert reg.prior("vendor_quote").prior.mean == pytest.approx(0.8)
    assert all(p.note for p in reg.priors)


def test_yaml_default_and_notes(tmp_path):
    reg = SourceRegistry.from_yaml(
        write(
            tmp_path,
            "default: {alpha: 2, beta: 2}\npriors:\n  receipt: {alpha: 3, beta: 1, note: why}\n",
        )
    )
    assert reg.default == BetaPrior(alpha=2, beta=2)
    assert reg.priors[0].note == "why"


def test_empty_priors_section_is_allowed(tmp_path):
    assert SourceRegistry.from_yaml(write(tmp_path, "priors:\n")).priors == ()


@pytest.mark.parametrize(
    ("text", "match"),
    [
        ("- a\n- b\n", "must be a mapping"),
        ("extra: 1\npriors: {}\n", "unknown top-level keys"),
        ("priors: [1, 2]\n", "must map source types"),
        ("priors:\n  receipt: 5\n", "expected a mapping"),
        ("priors:\n  receipt: {alpha: 1, beta: 1, mean: 0.5}\n", "unknown keys"),
        ("priors:\n  receipt: {alpha: 0, beta: 1}\n", "greater than 0"),
        ("priors:\n  receipt: {alpha: 1}\n", "beta"),
        ("default: {alpha: -1, beta: 1}\n", "default"),
        ("priors:\n  Not A Slug: {alpha: 1, beta: 1}\n", "Not A Slug"),
        ("priors:\n  receipt: {alpha: 1, beta: 1}\n  receipt: {alpha: 2, beta: 1}\n", "duplicate"),
        ("priors: {a: [\n", "not valid YAML"),
    ],
)
def test_malformed_priors_are_rejected(tmp_path, text, match):
    with pytest.raises(RegistryError, match=match):
        SourceRegistry.from_yaml(write(tmp_path, text))


def test_a_type_declared_twice_is_rejected():
    p = SourceTypePrior(source_type="receipt", prior=DEFAULT_PRIOR)
    with pytest.raises(RegistryError, match="declared twice"):
        SourceRegistry([p, p])


def test_version_is_stable_and_tracks_every_prior():
    a = registry(receipt=(8, 2), bank=(19, 1))
    b = registry(bank=(19, 1), receipt=(8, 2))  # order does not matter
    assert a.version == b.version
    assert a == b
    assert a.version.startswith("priors@")
    assert registry(receipt=(8, 3), bank=(19, 1)).version != a.version
    assert SourceRegistry(a.priors, default=BetaPrior(alpha=2, beta=2)).version != a.version
    assert a != "not a registry"


def test_save_and_load_snapshots_append_only():
    first = registry(receipt=(8, 2))
    second = registry(receipt=(8, 3))
    with Database() as db:
        assert first.save(db) == first.version
        second.save(db)
        first.save(db)  # already stored: not re-appended
        assert SourceRegistry.stored_versions(db) == (first.version, second.version)
        assert SourceRegistry.load(db) == second  # latest
        assert SourceRegistry.load(db, first.version) == first
        with pytest.raises(LookupError, match="no stored prior snapshot priors@nope"):
            SourceRegistry.load(db, "priors@nope")


def test_loading_from_an_empty_database_fails():
    with Database() as db, pytest.raises(LookupError, match=r"\(any\)"):
        SourceRegistry.load(db)


def test_an_edited_snapshot_is_detected():
    reg = registry(receipt=(8, 2))
    with Database() as db:
        reg.save(db)
        with db.engine.begin() as conn:
            conn.execute(update(t.source_priors).values(alpha=80))
        with pytest.raises(RegistryError, match="does not hash to its version"):
            SourceRegistry.load(db)
