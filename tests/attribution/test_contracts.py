"""Attribution contracts: regret, Shapley shares, the game and self-recomputing records."""

from __future__ import annotations

import itertools
import math
from typing import Any

import pytest
from pydantic import ValidationError

from core.contracts import (
    AttributedCause,
    AttributionGame,
    CauseDetail,
    Coalition,
    Concern,
    ErrorAttribution,
    ErrorCategory,
    Player,
    RegretCosts,
    VerdictCode,
)
from core.contracts.attribution import (
    CATEGORY_DETAILS,
    CATEGORY_RULES,
    MAX_PLAYERS,
    causes_from_game,
    rank,
    shapley,
)
from tests.contracts.builders import load_example

V = VerdictCode


def player(pid: str, category: str = "bad_evidence", **kw: Any) -> Player:
    defaults: dict[str, dict[str, Any]] = {
        "bad_evidence": {"detail": "source_value_wrong", "node_id": f"src_{pid}"},
        "missing_evidence": {"detail": "field_absent"},
        "policy_gap": {"detail": "threshold_too_loose"},
        "miscalibration": {"detail": "score_overstated", "node_id": "vd_1"},
        "agent_reasoning_error": {"detail": "reference_disagrees", "node_id": "prop_1"},
        "unresolved_conflict": {"detail": "conflict_unresolved", "node_id": "cf_1"},
    }
    return Player.model_validate(
        {"id": pid, "category": category, "description": "d", **defaults[category], **kw}
    )


def game(players: list[Player], values: dict[tuple[str, ...], float]) -> AttributionGame:
    ids = [p.id for p in players]
    coalitions = []
    for k in range(len(ids) + 1):
        for c in itertools.combinations(ids, k):
            key = tuple(sorted(c))
            v = values[key]
            coalitions.append(
                Coalition(
                    players=key,
                    proposed_decision="approve",
                    verdict=V.ALLOW if v else V.BLOCK,
                    proposal_correct=not v,
                    value=v,
                )
            )
    return AttributionGame(concern=Concern.VERDICT, players=tuple(players), coalitions=coalitions)


# ---------------------------------------------------------------------- regret


@pytest.mark.parametrize(
    ("verdict", "correct", "want"),
    [
        (V.ALLOW, True, 0.0),
        (V.ALLOW, False, 1.0),
        (V.ALLOW_WITH_WARNINGS, False, 1.0),
        (V.BLOCK, True, 0.5),
        (V.BLOCK, False, 0.0),
        (V.ESCALATE_TO_HUMAN, True, 0.1),
        (V.ESCALATE_TO_HUMAN, False, 0.0),
        (V.ALLOW, None, 0.0),
    ],
)
def test_regret_table(verdict, correct, want):
    assert RegretCosts().regret(verdict, correct) == want


def test_expected_regret_mixes_right_and_wrong():
    c = RegretCosts()
    assert c.expected(V.ALLOW, 0.8) == pytest.approx(0.2)
    assert c.expected(V.BLOCK, 0.8) == pytest.approx(0.4)
    assert c.expected(V.ESCALATE_TO_HUMAN, 0.8) == pytest.approx(0.08)


def test_mandated_coalitions_cost_nothing_when_the_proposal_was_right():
    c = Coalition(
        players=(), proposed_decision="deny", verdict=V.ESCALATE_TO_HUMAN,
        proposal_correct=True, mandated=True, value=0.0,
    )  # fmt: skip
    assert c.regret(RegretCosts()) == 0.0
    wrong = c.model_copy(update={"proposal_correct": False})
    assert wrong.regret(RegretCosts()) == 0.0  # escalating a wrong proposal is right anyway
    with pytest.raises(ValidationError, match="only a block or an escalation"):
        Coalition(
            players=(), proposed_decision="deny", verdict=V.ALLOW,
            proposal_correct=True, mandated=True, value=0.0,
        )  # fmt: skip


# ---------------------------------------------------------------------- Shapley


def test_shapley_splits_a_joint_cause_equally_and_is_efficient():
    # either intervention alone removes the regret: a symmetric game
    values = {(): 1.0, ("a",): 0.0, ("b",): 0.0, ("a", "b"): 0.0}
    assert shapley(("a", "b"), values) == {"a": 0.5, "b": 0.5}
    # only both together remove it: still symmetric
    values = {(): 1.0, ("a",): 1.0, ("b",): 1.0, ("a", "b"): 0.0}
    assert shapley(("a", "b"), values) == {"a": 0.5, "b": 0.5}


def test_shapley_gives_nothing_to_a_dummy_and_sums_to_the_regret_removed():
    values = {(): 1.0, ("a",): 0.0, ("d",): 1.0, ("a", "d"): 0.0}
    assert shapley(("a", "d"), values) == {"a": 1.0, "d": 0.0}
    ids = ("a", "b", "c")
    rnd = {(): 1.0}
    for k in (1, 2, 3):
        for s in itertools.combinations(ids, k):
            rnd[s] = round(0.1 * (len(s) * 7 % 5), 2)
    phi = shapley(ids, rnd)
    assert math.isclose(sum(phi.values()), rnd[()] - rnd[ids], abs_tol=1e-12)


def test_shares_clip_negative_values_and_keep_the_residual_as_noise():
    a, b = player("a"), player("b")
    # a needless escalation (0.1): a allows it (0); b blocks it whatever a does (0.5)
    g = game([a, b], {(): 0.1, ("a",): 0.0, ("b",): 0.5, ("a", "b"): 0.5})
    phi = g.shapley()
    assert phi["b"] < 0 < phi["a"]
    shares = dict((p.id if p else None, w) for p, w in g.shares())
    assert set(shares) == {"a", None}
    assert math.isclose(sum(shares.values()), 1.0, abs_tol=1e-6)
    assert shares["a"] == pytest.approx(0.05 / 0.55, abs=1e-6)
    assert g.residual == 0.5 and g.baseline == 0.1


def test_no_player_game_is_all_noise():
    g = game([], {(): 1.0})
    (only,) = causes_from_game(g)
    assert only.category is ErrorCategory.IRREDUCIBLE_NOISE and only.weight == 1.0


def test_game_must_be_complete_distinct_bounded_and_explain_regret():
    a, b = player("a"), player("b")
    with pytest.raises(ValidationError, match="exactly every subset"):
        AttributionGame(
            concern=Concern.VERDICT,
            players=(a, b),
            coalitions=game([a], {(): 1.0, ("a",): 0.0}).coalitions,
        )
    with pytest.raises(ValidationError, match="distinct IDs"):
        AttributionGame(
            concern=Concern.VERDICT,
            players=(a, a),
            coalitions=game([a], {(): 1.0, ("a",): 0.0}).coalitions,
        )
    with pytest.raises(ValidationError, match="positive regret"):
        game([a], {(): 0.0, ("a",): 0.0})
    many = [player(f"p{i}") for i in range(MAX_PLAYERS + 1)]
    with pytest.raises(ValidationError):
        AttributionGame(concern=Concern.VERDICT, players=tuple(many), coalitions=())


def test_noise_is_never_a_player():
    with pytest.raises(ValidationError, match="not a player"):
        Player(id="n", category="irreducible_noise", detail="residual", description="d")


# ---------------------------------------------------------------------- blame rules


def test_every_category_has_rules_and_details():
    assert set(CATEGORY_RULES) == set(ErrorCategory) == set(CATEGORY_DETAILS)
    assert set().union(*CATEGORY_DETAILS.values()) == set(CauseDetail)


@pytest.mark.parametrize(
    ("category", "detail", "node_id", "ok"),
    [
        ("bad_evidence", "source_value_wrong", "src_x", True),
        ("bad_evidence", "source_value_wrong", "obs_x", True),
        ("bad_evidence", "source_value_wrong", None, False),
        ("bad_evidence", "field_absent", "src_x", False),
        ("missing_evidence", "field_absent", None, True),
        ("missing_evidence", "field_absent", "mi_x", True),
        ("unresolved_conflict", "conflict_unresolved", "cf_x", True),
        ("unresolved_conflict", "conflict_misresolved", "src_x", False),
        ("policy_gap", "material_field_unguarded", None, True),
        ("policy_gap", "threshold_too_strict", "rule_x", True),
        ("agent_reasoning_error", "decision_against_policy", "prop_x", True),
        ("agent_reasoning_error", "misreported_evidence", "clm_x", True),
        ("agent_reasoning_error", "misreported_evidence", "src_x", False),
        ("miscalibration", "score_overstated", "vd_x", True),
        ("miscalibration", "score_understated", None, False),
        ("irreducible_noise", "residual", None, True),
        ("irreducible_noise", "residual", "prop_x", False),
    ],
)
def test_causes_must_blame_the_right_kind_of_node(category, detail, node_id, ok):
    data = {
        "concern": "verdict", "category": category, "detail": detail, "node_id": node_id,
        "weight": 1.0, "explanation": "e",
    }  # fmt: skip
    if ok:
        assert (
            AttributedCause.model_validate(data).party is CATEGORY_RULES[ErrorCategory(category)][0]
        )
    else:
        with pytest.raises(ValidationError):
            AttributedCause.model_validate(data)


def test_rank_orders_by_weight_then_category():
    causes = causes_from_game(
        game(
            [player("m", "miscalibration"), player("e")],
            {(): 1.0, ("m",): 0.0, ("e",): 0.0, ("e", "m"): 0.0},
        )
    )
    assert [c.category for c in rank(causes)] == [
        ErrorCategory.BAD_EVIDENCE, ErrorCategory.MISCALIBRATION,
    ]  # fmt: skip


# ---------------------------------------------------------------------- the record


@pytest.fixture
def example() -> dict[str, Any]:
    return load_example("error_attribution")


def test_example_round_trips(example):
    a = ErrorAttribution.model_validate(example)
    assert ErrorAttribution.model_validate_json(a.model_dump_json()) == a
    assert a.of(Concern.VERDICT) == ()
    assert a.proposal_wrong


@pytest.mark.parametrize(
    ("patch", "match"),
    [
        ({"regret": 0.1}, "correctness gives 0.0"),
        ({"verdict_correctness": "false_deny"}, "allowed verdict is judged like the proposal"),
        ({"primary": "policy_gap"}, "primary is"),
        ({"proposal_method": "trace_rules"}, "proposal game is recorded exactly"),
        ({"proposal_method": None}, "names the method"),
        ({"calibrated_threshold": 0.8}, "names its model"),
    ],
)
def test_the_record_recomputes_itself(example, patch, match):
    example.update(patch)
    with pytest.raises(ValidationError, match=match):
        ErrorAttribution.model_validate(example)


def test_a_coalition_value_must_be_what_its_outcome_gives(example):
    example["proposal_game"]["coalitions"][0]["value"] = 0.5
    with pytest.raises(ValidationError, match=r"value 0.5, want 1.0"):
        ErrorAttribution.model_validate(example)


def test_a_regret_free_verdict_has_no_verdict_game(example):
    g = game([player("a")], {(): 1.0, ("a",): 0.0})
    example["verdict_game"] = g.model_dump(mode="json")
    with pytest.raises(ValidationError, match="nothing went wrong in the verdict"):
        ErrorAttribution.model_validate(example)


def test_only_an_admissible_variant_is_recorded(example):
    example["policy_variant"] = {
        "variant": "tighten:rule_service.max_cost_share:0.1",
        "rule_id": "rule_service.max_cost_share",
        "detail": "threshold_too_loose", "description": "d", "estimator": "expected",
        "history": 10, "changed": 1, "gain": 0.2, "admissible": False,
    }  # fmt: skip
    with pytest.raises(ValidationError, match="only an admissible policy variant"):
        ErrorAttribution.model_validate(example)
