"""The auditor's own observations: field-map readings and recomputed derivations."""

from __future__ import annotations

from copy import deepcopy

from core.contracts import Claim, StepKind
from core.verification.observe import (
    MAX_COMBINATIONS,
    FieldMapReader,
    derive_observations,
    observation_id,
    observations_by_evidence,
    read_observations,
)
from core.verification.pack import VerificationPack
from tests.verification.builders import EXPENSE, RECORDS, audit, case, clm, total, with_receipt


def _reader(c):
    evidence = c.store.list_evidence(c.case_id)
    sources = {c.store.get_source(e.provenance.source_id, c.case_id) for e in evidence}
    return FieldMapReader(EXPENSE, sources, evidence), evidence


def _observed(c):
    reader, evidence = _reader(c)
    return {(o.field, o.value, o.unit) for o in read_observations(reader, evidence)}


def test_the_field_map_reads_every_mapped_value_with_its_unit():
    found = _observed(case())
    assert {
        ("expense.amount", 412.5, "EUR"),  # receipt text line
        ("expense.city_tax", 32.5, "EUR"),
        ("expense.date", "2026-11-28", None),
        ("expense.merchant", "Example Hotel Berlin", None),
        ("expense.category", "lodging", None),  # db row
        ("expense.employee_id", "E-1042", None),
        ("expense.currency", "EUR", None),
        ("expense.manager_approved", True, None),  # api response
        ("expense.fx_rate_eur_usd", 1.08, None),  # tool output
        ("expense.amount_usd", 445.5, "USD"),  # unit from the sibling /to leaf
    } <= found
    assert sum(f == "expense.amount" for f, _, _ in found) == 1  # 412.5 EUR, from both


def test_unmapped_and_unreadable_excerpts_give_no_observation():
    c = case(records=with_receipt("Total: 1.234,50 EUR\nThank you!\n"))
    reader, evidence = _reader(c)
    by_content = {e.content: e for e in evidence}
    assert reader.read(by_content["Thank you!"]) is None  # no rule covers it
    (reading,) = reader.read(by_content["Total: 1.234,50 EUR"])
    assert (reading.raw, reading.value, reading.unit) == ("1.234,50", None, "EUR")
    assert not any(f == "expense.amount" and u == "EUR" and v != 412.5 for f, v, u in _observed(c))


def test_a_source_type_with_no_map_is_not_read():
    c = case(
        records=[
            {"key": "memo", "adapter": "text", "source_type": "memo", "text": "Total: 5 EUR\n"}
        ]
    )
    reader, evidence = _reader(c)
    assert [reader.read(e) for e in evidence] == [None]


def test_observation_ids_are_deterministic():
    assert observation_id("ev_1", "a.b") == observation_id("ev_1", "a.b")
    assert observation_id("ev_1", "a.b") != observation_id("ev_2", "a.b")


MINI = VerificationPack.from_mapping(
    {
        "pack": "mini",
        "task_kinds": ["t"],
        "fields": {
            "a.debt": {"type": "number"},
            "a.income": {"type": "number"},
            "a.dti": {"type": "number"},
            "a.double": {"type": "number"},
        },
        "derivations": {
            "dti_v1": {
                "op": "quotient",
                "inputs": ["a.debt", "a.income"],
                "output": "a.dti",
                "round": 2,
            },
            "double_v1": {"op": "product", "inputs": ["a.dti", "a.income"], "output": "a.double"},
        },
    }
)


def obs(oid: str, field: str, value, unit=None) -> Claim:
    return Claim(id=oid, field=field, value=value, unit=unit, evidence_ids=("ev_x",))


def test_derivations_chain_in_dependency_order():
    derived, notes = derive_observations(
        MINI, [obs("obs_d", "a.debt", 1500), obs("obs_i", "a.income", 5000)]
    )
    assert notes == []
    dti, double = derived
    assert (dti.field, dti.value, dti.derivation) == ("a.dti", 0.3, "dti_v1")
    assert dti.derived_from == ("obs_d", "obs_i") and dti.id.startswith("obs_")
    assert (double.field, double.value, double.derived_from) == (
        "a.double",
        1500.0,
        (dti.id, "obs_i"),
    )


def test_derivation_skips_are_explained():
    _, missing = derive_observations(MINI, [obs("obs_d", "a.debt", 1)])
    assert "dti_v1: a.income is not observed" in missing
    _, zero = derive_observations(MINI, [obs("obs_d", "a.debt", 1), obs("obs_i", "a.income", 0)])
    assert "dti_v1: undefined (division by zero)" in zero


def test_disagreeing_readings_derive_once_per_reading():
    """The disagreement reaches the derived field, where conflict detection weighs it."""
    derived, notes = derive_observations(
        MINI,
        [obs("obs_d", "a.debt", 1), obs("obs_i1", "a.income", 10), obs("obs_i2", "a.income", 20)],
    )
    assert notes == []
    dtis = [o for o in derived if o.field == "a.dti"]
    assert [(o.value, o.derived_from) for o in dtis] == [
        (0.1, ("obs_d", "obs_i1")),
        (0.05, ("obs_d", "obs_i2")),
    ]
    # a chained derivation never mixes two readings of one field: 2 combinations, not 4
    doubles = [o for o in derived if o.field == "a.double"]
    assert {(o.value, o.derived_from) for o in doubles} == {
        (1.0, (dtis[0].id, "obs_i1")),
        (1.0, (dtis[1].id, "obs_i2")),
    }


def test_too_many_combinations_are_not_derived():
    many = [obs("obs_d", "a.debt", 1)]
    many += [obs(f"obs_i{n:02}", "a.income", n + 1) for n in range(MAX_COMBINATIONS + 1)]
    derived, notes = derive_observations(MINI, many)
    assert derived == []
    assert f"dti_v1: more than {MAX_COMBINATIONS} combinations of readings" in notes


def test_agreeing_duplicate_observations_still_derive():
    derived, _ = derive_observations(
        MINI,
        [obs("obs_d", "a.debt", 1), obs("obs_i1", "a.income", 4), obs("obs_i2", "a.income", 4.0)],
    )
    assert derived[0].derived_from == ("obs_d", "obs_i1")


def test_observations_by_evidence():
    a, b = obs("obs_a", "a.debt", 1), obs("obs_b", "a.income", 2)
    assert observations_by_evidence([a, b]) == {"ev_x": [a, b]}


def test_the_observe_stage_reads_the_whole_case_file_and_records_the_pack():
    t = audit(case(clm("clm_amount", "expense.amount", 412.5, total()))).trace
    step = next(s for s in t.steps if s.kind is StepKind.OBSERVE)
    assert step.summary.startswith("Read ")
    assert f"with pack {EXPENSE.version}; derived 1." in step.summary  # fx_convert_v1
    # the agent cited one excerpt, but the auditor observed the whole case file
    assert {o.field for o in t.observations} >= {"expense.manager_approved", "expense.amount_usd"}
    cited = {e for c in t.proposal.claims for e in c.evidence_ids}
    assert len(cited) == 1 and len(t.evidence) > 1


def test_the_observe_stage_notes_what_it_could_not_derive():
    no_fx = [r for r in RECORDS if r["key"] != "fx"]
    t = audit(case(clm("clm_amount", "expense.amount", 412.5, total()), records=no_fx)).trace
    step = next(s for s in t.steps if s.kind is StepKind.OBSERVE)
    assert "Not derived: fx_convert_v1: expense.fx_rate_eur_usd is not observed." in step.summary


def test_without_a_pack_the_observer_reads_nothing():
    t = audit(case(clm("clm_amount", "expense.amount", 412.5, total())), packs=None).trace
    step = next(s for s in t.steps if s.kind is StepKind.OBSERVE)
    assert t.observations == ()
    assert "No verification pack" in step.summary


def test_a_missing_unit_leaf_leaves_the_unit_unknown():
    records = deepcopy(RECORDS)
    del records[1]["row"]["currency"]
    found = _observed(case(records=records))
    assert ("expense.amount", 412.5, None) in found  # the row no longer says EUR
