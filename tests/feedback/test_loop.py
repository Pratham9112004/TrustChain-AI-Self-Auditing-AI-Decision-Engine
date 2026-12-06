"""The learning loop end to end on real, stored audits (in-memory SQLite)."""

from __future__ import annotations

import pytest
from sqlalchemy import delete, text, update
from sqlalchemy.exc import DatabaseError

from core.contracts import Decision, LedgerKind, OutcomeReport
from core.contracts.calibration import CalibrationSettings
from core.evidence.reliability import SourceRegistry
from core.feedback import (
    DuplicateOutcomeError,
    LearningLoop,
    LearningSettings,
    OutcomeAdapterError,
    learned_registry,
)
from core.ledger import EntryKind, read_entries, verify_log
from core.storage import Database
from core.storage import schema as t
from demos.phase7_learning import case_file
from plugins.outcomes import default_outcome_adapters
from tests.feedback.builders import WORLD, T, base_registry, loan_report, make_env, packs

#: Tiny guards so a dozen outcomes go none -> Platt -> isotonic.
SETTINGS = LearningSettings(
    discount=0.9,
    refit_every=3,
    calibration=CalibrationSettings(window=12, min_samples=4, min_per_class=1, isotonic_min=9),
)


@pytest.fixture
def db():
    with Database() as d:
        yield d


@pytest.fixture
def env(db):
    return make_env(db, SETTINGS)


def learn(env, n: int, start: int = 0):
    out = []
    for i in range(start, start + n):
        case = WORLD.case(i)
        result = env.audit(case)
        out.append((result, env.loop.record(loan_report(result.trace_id, case))))
    return out


def test_an_outcome_is_linked_to_its_audit_and_recorded(env):
    [(result, fb)] = learn(env, 1)
    rec = fb.record
    assert rec.trace_id == result.trace_id == fb.outcome.trace_id
    assert rec.raw_confidence == result.trace.verdict.confidence.overall
    assert rec.proposed_decision is result.proposed_decision
    assert rec.verdict is result.verdict
    assert rec.proposal_correct is not None
    assert rec.calibrated_confidence is None  # no model yet
    assert env.repo.load_outcomes(result.trace_id) == (fb.outcome,)
    assert env.loop.records() == (rec,)
    kinds = [e.kind for e in read_entries(env.db)]
    assert kinds == ["trace", "outcome", "feedback"] + ["learning"] * len(fb.ledger)
    assert verify_log(env.db).ok


def test_every_checked_source_type_gets_one_ledger_entry(env):
    [(_, fb)] = learn(env, 1)
    types = sorted({c.source_type for c in fb.record.source_checks})
    assert types == ["api.credit_bureau", "db.loan_applications", "paystub"]
    assert [e.subject for e in fb.ledger] == types
    for e in fb.ledger:
        assert e.kind is LedgerKind.SOURCE_RELIABILITY and e.triggered_by == (fb.outcome.id,)
        assert e.reliability is not None and e.reliability.before.checks == 0
        assert e.reliability.registry_after == fb.source_priors
    assert env.loop.registry().version == fb.source_priors != base_registry().version


def test_reliability_state_is_read_back_from_the_ledger(env, db):
    learn(env, 3)
    states = env.loop.states()
    fresh = LearningLoop(env.repo, base_registry(), default_outcome_adapters(), settings=SETTINGS)
    assert fresh.states() == states
    assert fresh.registry() == learned_registry(base_registry(), states)
    for st in states.values():
        assert st.checks >= 3
    assert env.loop.registry().version in SourceRegistry.stored_versions(db)


def test_before_anything_is_learned_the_registry_is_the_base(env):
    assert env.loop.registry() == base_registry()
    assert env.loop.calibration() is None and env.loop.ledger() == ()


def test_calibration_refits_on_schedule_and_goes_none_platt_isotonic(env):
    results = learn(env, 12)
    cal = env.loop.ledger(kind=LedgerKind.CALIBRATION)
    assert len(cal) == 4  # after judged outcomes 3, 6, 9, 12
    methods = [e.calibration.after.method.value for e in cal]
    assert methods[0] == "none" and "isotonic" in methods
    for e in cal:
        assert len(e.triggered_by) == SETTINGS.refit_every
        assert e.calibration.after.n == len(e.calibration.training)
    # prequential: a record is calibrated only by a model fitted before it arrived
    for i, (_, fb) in enumerate(results):
        prior_fits = [e for e in cal if e.seq < min(x.seq for x in fb.ledger)]
        active = [e for e in prior_fits if e.calibration.after.active]
        assert (fb.record.calibrated_confidence is not None) == bool(
            prior_fits and prior_fits[-1].calibration.after.active
        ), i
        if fb.record.calibrated_confidence is not None:
            assert fb.record.calibration_model == active[-1].calibration.after.version


def test_the_window_keeps_only_the_most_recent_judged_outcomes(env):
    learn(env, 15)
    last = env.loop.ledger(kind=LedgerKind.CALIBRATION)[-1].calibration
    recent = [r.outcome_id for r in env.loop.records()][-12:]
    assert [p.outcome_id for p in last.training] == recent


def test_calibrate_attaches_a_probability_only_when_a_model_is_active(env):
    learn(env, 2)
    probe = env.audit(WORLD.case(50))
    assert env.loop.calibrate(probe).calibrated_confidence is None
    learn(env, 10, start=2)
    model = env.loop.calibration()
    assert model is not None and model.active
    got = env.loop.calibrate(probe).calibrated_confidence
    assert got is not None and got.raw == probe.trace.verdict.confidence.overall
    assert got.probability == model.predict(got.raw) and got.model == model.version


def test_an_unjudged_outcome_updates_sources_but_not_calibration(env):
    learn(env, 2)  # one more judged outcome would trigger a refit (refit_every=3)
    case = WORLD.case(7)
    proposal = case_file(case, env.store).model_copy(
        update={"proposed_decision": Decision.ESCALATE_TO_HUMAN}
    )
    result = env.pipeline.audit(proposal)
    env.repo.save(result.trace)
    fb = env.loop.record(loan_report(result.trace_id, case))
    assert fb.record.proposal_correct is None  # an escalation is not judged
    assert {e.kind for e in fb.ledger} == {LedgerKind.SOURCE_RELIABILITY}
    assert env.loop.ledger(kind=LedgerKind.CALIBRATION) == ()
    [(_, judged)] = learn(env, 1, start=8)  # the third *judged* outcome refits
    assert LedgerKind.CALIBRATION in {e.kind for e in judged.ledger}
    window = env.loop.ledger(kind=LedgerKind.CALIBRATION)[0].calibration.training
    assert fb.outcome.id not in {p.outcome_id for p in window}


def test_refusals(env):
    [(result, _)] = learn(env, 1)
    case = WORLD.case(0)
    with pytest.raises(DuplicateOutcomeError):
        env.loop.record(loan_report(result.trace_id, case))
    with pytest.raises(KeyError):
        env.loop.record(loan_report("trc_unknown", case))
    other = env.audit(WORLD.case(1))
    with pytest.raises(OutcomeAdapterError):
        env.loop.record(loan_report(other.trace_id, case, defaulted="yes"))
    with pytest.raises(OutcomeAdapterError):
        env.loop.record(
            OutcomeReport(trace_id=other.trace_id, adapter="nope", payload={}, observed_at=T,
                          reported_by="t")
        )  # fmt: skip
    assert len(env.loop.records()) == 1 and verify_log(env.db).ok


def test_a_crash_between_outcome_and_learning_can_be_retried(env):
    case = WORLD.case(0)
    result = env.audit(case)
    report = loan_report(result.trace_id, case)
    adapter = default_outcome_adapters().get("loan_repayment")
    env.repo.add_outcome(adapter.outcome(report, result.trace))  # stored, not learned from
    fb = env.loop.record(report)  # the same outcome again: learned now
    assert fb.record.outcome_id == fb.outcome.id
    assert verify_log(env.db).ok


@pytest.mark.parametrize("table", [t.feedback, t.learning_ledger], ids=lambda x: x.name)
def test_feedback_and_ledger_are_append_only(env, table):
    learn(env, 1)
    with pytest.raises(DatabaseError, match="append-only"), env.db.engine.begin() as conn:
        conn.execute(update(table).values(json="{}"))
    with pytest.raises(DatabaseError, match="append-only"), env.db.engine.begin() as conn:
        conn.execute(delete(table))


def _bypass(db, sql: str, **params: object) -> None:
    """Edit as an attacker with file access would: drop the guard, then change the row."""
    with db.engine.begin() as conn:
        for name in ("feedback", "learning_ledger"):
            conn.execute(text(f"DROP TRIGGER IF EXISTS {name}_no_update"))
        conn.execute(text(sql), params)


def test_tampering_with_a_ledger_entry_is_detected(env):
    learn(env, 1)
    row = env.db.engine.connect().execute(t.learning_ledger.select().limit(1)).first()
    forged = row.json.replace('"discount":0.9,', '"discount":0.5,', 1)
    assert forged != row.json
    _bypass(env.db, "UPDATE learning_ledger SET json = :j WHERE id = :i", j=forged, i=row.id)
    report = verify_log(env.db)
    assert not report.ok and any("changed after it was logged" in e for e in report.errors)


def test_skewing_a_calibration_window_through_the_lookup_columns_is_detected(env):
    learn(env, 1)
    _bypass(env.db, "UPDATE feedback SET proposal_correct = NULL")
    report = verify_log(env.db)
    assert not report.ok and any("lookup columns disagree" in e for e in report.errors)


def test_another_writer_invalidates_the_cached_state(env, db):
    learn(env, 1)
    before = env.loop.states()
    other = LearningLoop(env.repo, base_registry(), default_outcome_adapters(), packs=packs(),
                         settings=SETTINGS, clock=lambda: T)  # fmt: skip
    case = WORLD.case(5)
    result = env.audit(case)
    other.record(loan_report(result.trace_id, case))
    assert env.loop.states() != before


def test_learning_entries_are_logged_under_their_own_kind(env):
    [(_, fb)] = learn(env, 1)
    logged = {e.ref_id: e.kind for e in read_entries(env.db)}
    assert logged[fb.record.id] == EntryKind.FEEDBACK.value
    assert all(logged[e.id] == EntryKind.LEARNING.value for e in fb.ledger)


def test_settings_are_checked():
    with pytest.raises(ValueError):
        LearningSettings(discount=0)
    with pytest.raises(ValueError):
        LearningSettings(discount=1.5)
    with pytest.raises(ValueError):
        LearningSettings(refit_every=0)
