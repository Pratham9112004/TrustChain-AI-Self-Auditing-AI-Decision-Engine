"""The per-stage artifact store (ADR-033): the trace is assembled only from what was stored,
and anything altered, added or lost after it was written fails the audit."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace

import pytest

from core.contracts import canonical_json, content_hash
from core.engine import (
    ArtifactError,
    ArtifactRecord,
    InMemoryArtifactStore,
    SqlArtifactStore,
    default_pipeline,
    load_artifacts,
)
from core.engine.artifacts import INPUTS_STAGE, SLOT_TYPES, step_slot
from core.engine.stage import StageContractError
from core.storage import Database
from tests.engine.builders import claim, fixed_clock, proposal, rule, standard_store

INPUT_SLOTS = {"proposal", "policy_rules", "component_versions", "self_consistency"}


def audit_into(artifacts, p=None):
    pipe = default_pipeline(
        standard_store(), policy_rules=(rule(),), clock=fixed_clock, artifacts=artifacts
    )
    return pipe.audit(p or proposal([claim("clm_x", "ev_1")], cites=("ev_1",)))


@pytest.fixture(params=["memory", "sql"])
def artifacts(request):
    if request.param == "memory":
        yield InMemoryArtifactStore()
    else:
        with Database() as db:
            yield SqlArtifactStore(db)


# ---------------------------------------------------------------- what gets stored


def test_every_input_stage_output_and_step_is_stored(artifacts):
    trace = audit_into(artifacts).trace
    records = artifacts.records(trace.run.run_id)
    slots = {r.slot for r in records}
    assert slots >= INPUT_SLOTS
    assert {step_slot(s.order) for s in trace.steps} <= slots
    assert "verdict" in slots and "confidence" in slots
    assert "trace" not in slots  # the trace is built from the others, never stored as one
    assert slots - INPUT_SLOTS - {step_slot(s.order) for s in trace.steps} <= set(SLOT_TYPES)
    assert {r.stage for r in records if r.slot in INPUT_SLOTS} == {INPUTS_STAGE}
    assert [r.seq for r in records] == sorted(r.seq for r in records)
    for r in records:
        assert r.content_hash == content_hash(r.json)


def test_the_trace_equals_what_the_store_holds(artifacts):
    trace = audit_into(artifacts).trace
    records = artifacts.records(trace.run.run_id)
    receipts = {r.slot: r.content_hash for r in records}
    stored = load_artifacts(artifacts, trace.run.run_id, receipts)
    for slot, value in stored.items():
        if slot.startswith("step."):
            assert value in trace.steps
        elif slot == "confidence":
            assert trace.verdict.confidence == value
        else:
            assert getattr(trace, slot) == value, slot


def test_runs_are_kept_apart_in_one_store(artifacts):
    a = audit_into(artifacts).trace
    b = audit_into(artifacts, proposal(decision="deny")).trace
    assert a.run.run_id != b.run.run_id
    assert {r.run_id for r in artifacts.records(a.run.run_id)} == {a.run.run_id}
    assert artifacts.records("run_unknown") == ()


def test_a_slot_is_written_once_per_run(artifacts):
    record = ArtifactRecord.of("run_1", 0, INPUTS_STAGE, "proposal", proposal())
    artifacts.put(record)
    with pytest.raises(ArtifactError, match="already stored slot 'proposal'"):
        artifacts.put(record)


def test_only_known_slots_are_storable():
    with pytest.raises(ArtifactError, match="not a storable artifact"):
        ArtifactRecord.of("run_1", 1, "x", "trace", {})


def test_sql_and_memory_stores_hold_the_same_records():
    """Conformance: the same audit stored both ways gives identical records."""
    mem = InMemoryArtifactStore()
    with Database() as db:
        sql = SqlArtifactStore(db)
        p = proposal([claim("clm_x", "ev_1")], cites=("ev_1",))
        a, b = audit_into(mem, p).trace, audit_into(sql, p).trace
        strip = lambda rs: [(r.seq, r.stage, r.slot, r.content_hash, r.json) for r in rs]  # noqa: E731
        assert strip(mem.records(a.run.run_id)) == strip(sql.records(b.run.run_id))
        assert a.replay_view() == b.replay_view()


# ---------------------------------------------------------------- tampering


class TamperingStore(InMemoryArtifactStore):
    """Stores every record as given, then lets ``tamper`` change one slot right after it
    is written: corruption between the write and the trace assembly."""

    def __init__(self, slot: str, tamper: Callable[[InMemoryArtifactStore, ArtifactRecord], None]):
        super().__init__()
        self.slot, self.tamper = slot, tamper

    def put(self, record: ArtifactRecord) -> None:
        super().put(record)
        if record.slot == self.slot:
            self.tamper(self, record)


def _edit_json(store, record):
    store.replace(replace(record, json=record.json.replace('"approve"', '"deny"')))


def _edit_and_rehash(store, record):
    """Change the content and its stored hash: the receipt the pipeline kept still differs."""
    text = canonical_json({"tampered": True})
    store.replace(replace(record, json=text, content_hash=content_hash(text)))


def _inject(store, record):
    """A record nobody wrote, under a slot no stage owns."""
    store.put(replace(record, seq=99, stage="evil", slot=step_slot(99)))


@pytest.mark.parametrize(
    ("slot", "tamper", "match"),
    [
        ("proposal", _edit_json, "artifact 'proposal' changed after it was written"),
        ("verdict", _edit_and_rehash, "artifact 'verdict' changed after it was written"),
        ("confidence", _inject, "stored slots .* != written slots"),
    ],
)
def test_an_artifact_changed_mid_run_fails_the_audit(slot, tamper, match):
    with pytest.raises(StageContractError, match=match):
        audit_into(TamperingStore(slot, tamper))


def test_a_lost_artifact_fails_the_audit():
    class Forgetful(InMemoryArtifactStore):
        def put(self, record):
            if record.slot != "policy_rules":
                super().put(record)

    with pytest.raises(StageContractError, match=r"stored slots .* != written slots"):
        audit_into(Forgetful())


def test_a_hash_consistent_record_that_is_not_its_type_is_refused():
    store = InMemoryArtifactStore()
    text = canonical_json({"not": "a proposal"})
    store.put(ArtifactRecord("run_1", 0, INPUTS_STAGE, "proposal", content_hash(text), text))
    with pytest.raises(ValueError, match="validation error"):
        load_artifacts(store, "run_1", {"proposal": content_hash(text)})
