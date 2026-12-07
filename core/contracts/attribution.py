"""Error attribution: why an audit went wrong, from counterfactual replays (ADR-041 to ADR-044).

An ``ErrorAttribution`` explains one judged audit that cost something: an executed wrong
decision, a needless block or escalation (the **verdict** concern), and, separately, a
wrong proposal from the agent, even one the auditor caught (the **proposal** concern).

The explanation is a cooperative game, recorded in full:

- each **player** is one intervention on the audit's inputs ("correct what source *s*
  said about the debt", "supply the missing field", "tighten rule *r*", "gate on the
  calibrated probability", "replace the agent's decision by the reference decision");
- each **coalition** is one counterfactual replay with a set of those interventions
  applied, and its **value** is the regret (verdict concern) or the wrongness (proposal
  concern) that replay ends with, computed from the verdict and the outcome;
- each player's share is its **Shapley value**: the regret it removes, averaged over
  every order in which the interventions could be applied. Whatever regret remains with
  every intervention applied is **irreducible noise**.

The causes are a pure function of the recorded game, so the attribution rejects causes
its own coalition table does not produce (the same rule as the trace and the learning
ledger: a record cannot claim what its inputs do not give). Whether the coalition values
themselves are right is checked by re-running the replays (``cli attribute --verify``).
"""

from __future__ import annotations

import math
from collections.abc import Iterable
from enum import StrEnum
from itertools import combinations
from typing import Annotated

from pydantic import AwareDatetime, Field, StringConstraints, model_validator

from core.contracts.common import (
    Contract,
    Decision,
    FieldPath,
    NonEmptyText,
    Probability,
    Slug,
    Version,
)
from core.contracts.feedback import WRONG, DecisionCorrectness
from core.contracts.ids import AttributionId, GraphNodeId, IdPrefix, OutcomeId, TraceId, kind_of
from core.contracts.verdict import VerdictCode

#: Most players one game may have: 2**6 = 64 replays per game.
MAX_PLAYERS = 6

#: Shares are rounded to this many decimals, so a recomputation matches on any platform.
PRECISION = 6

#: How far a stored number may differ from its recomputation.
TOLERANCE = 1e-6

Subject = Annotated[str, StringConstraints(min_length=1, max_length=128)]


def _r(x: float) -> float:
    return round(x, PRECISION) + 0.0


# ---------------------------------------------------------------------- vocabulary


class ErrorCategory(StrEnum):
    """The seven causes an error is attributed to."""

    BAD_EVIDENCE = "bad_evidence"  # a source stated a wrong value
    MISSING_EVIDENCE = "missing_evidence"  # a fact that mattered was not in the case file
    UNRESOLVED_CONFLICT = "unresolved_conflict"  # the truth was in the graph; not settled right
    POLICY_GAP = "policy_gap"  # a better (backtested) rule would have prevented it
    AGENT_REASONING_ERROR = "agent_reasoning_error"  # right facts, wrong decision
    MISCALIBRATION = "miscalibration"  # the confidence gate trusted an overstated score
    IRREDUCIBLE_NOISE = "irreducible_noise"  # nothing the audit could have known


#: Report order (also the tie-break when two causes have the same share).
CATEGORY_ORDER = tuple(ErrorCategory)


class CauseDetail(StrEnum):
    """The finer distinction inside a category."""

    SOURCE_VALUE_WRONG = "source_value_wrong"
    FIELD_ABSENT = "field_absent"  # nothing in the case file stated the field
    CONFLICT_MISRESOLVED = "conflict_misresolved"  # settled toward the wrong side
    CONFLICT_UNRESOLVED = "conflict_unresolved"  # left open (escalated a right proposal)
    THRESHOLD_TOO_LOOSE = "threshold_too_loose"
    THRESHOLD_TOO_STRICT = "threshold_too_strict"
    MATERIAL_FIELD_UNGUARDED = "material_field_unguarded"  # no rule reads a material fact
    MISSING_EFFECT_TOO_WEAK = "missing_effect_too_weak"  # not evaluable only flagged
    SOFT_RULE_TOO_WEAK = "soft_rule_too_weak"  # a failed soft rule only flagged
    DECISION_AGAINST_POLICY = "decision_against_policy"  # violated a hard rule on true facts
    MISREPORTED_EVIDENCE = "misreported_evidence"  # claimed what its evidence did not say
    REFERENCE_DISAGREES = "reference_disagrees"  # a reference agent decided otherwise
    SCORE_OVERSTATED = "score_overstated"
    SCORE_UNDERSTATED = "score_understated"
    RESIDUAL = "residual"


class Party(StrEnum):
    """Who an error is attributed to."""

    AGENT = "agent"
    SOURCE = "source"
    AUDITOR = "auditor"
    POLICY = "policy"
    CHANCE = "chance"


class Concern(StrEnum):
    """Which judgement a cause explains."""

    VERDICT = "verdict"  # why the audit's gate cost regret
    PROPOSAL = "proposal"  # why the agent proposed a wrong decision


class ReferenceMode(StrEnum):
    """What the attribution could see (ADR-043)."""

    #: A simulator world: every true fact, the true risk of each case (backtests use
    #: expected regret) and a reference agent.
    SIMULATOR_TRUTH = "simulator_truth"
    #: What a deployment has: the facts outcomes reveal, realized regret, and an agent
    #: replay hook only if the deployer registered one.
    PRODUCTION = "production"


#: For each category: the party it blames, the node kinds it may point at, and whether
#: it must point at one.
CATEGORY_RULES: dict[ErrorCategory, tuple[Party, frozenset[IdPrefix], bool]] = {
    ErrorCategory.BAD_EVIDENCE: (
        Party.SOURCE,
        frozenset({IdPrefix.SOURCE, IdPrefix.EVIDENCE, IdPrefix.OBSERVATION}),
        True,
    ),
    ErrorCategory.MISSING_EVIDENCE: (
        Party.SOURCE,
        frozenset({IdPrefix.MISSING_INFO, IdPrefix.SOURCE}),
        False,  # a fact with no source in the case at all has no node to point at
    ),
    ErrorCategory.UNRESOLVED_CONFLICT: (Party.AUDITOR, frozenset({IdPrefix.CONFLICT}), True),
    ErrorCategory.POLICY_GAP: (
        Party.POLICY,
        frozenset({IdPrefix.RULE, IdPrefix.POLICY_RESULT}),
        False,  # a rule the pack lacks has no node
    ),
    ErrorCategory.AGENT_REASONING_ERROR: (
        Party.AGENT,
        frozenset({IdPrefix.PROPOSAL, IdPrefix.AGENT_CLAIM, IdPrefix.TOOL_CALL}),
        True,
    ),
    ErrorCategory.MISCALIBRATION: (Party.AUDITOR, frozenset({IdPrefix.VERDICT}), True),
    ErrorCategory.IRREDUCIBLE_NOISE: (Party.CHANCE, frozenset(), False),
}

D = CauseDetail
#: The details each category may carry.
CATEGORY_DETAILS: dict[ErrorCategory, frozenset[CauseDetail]] = {
    ErrorCategory.BAD_EVIDENCE: frozenset({D.SOURCE_VALUE_WRONG}),
    ErrorCategory.MISSING_EVIDENCE: frozenset({D.FIELD_ABSENT}),
    ErrorCategory.UNRESOLVED_CONFLICT: frozenset({D.CONFLICT_MISRESOLVED, D.CONFLICT_UNRESOLVED}),
    ErrorCategory.POLICY_GAP: frozenset(
        {
            D.THRESHOLD_TOO_LOOSE,
            D.THRESHOLD_TOO_STRICT,
            D.MATERIAL_FIELD_UNGUARDED,
            D.MISSING_EFFECT_TOO_WEAK,
            D.SOFT_RULE_TOO_WEAK,
        }
    ),
    ErrorCategory.AGENT_REASONING_ERROR: frozenset(
        {D.DECISION_AGAINST_POLICY, D.MISREPORTED_EVIDENCE, D.REFERENCE_DISAGREES}
    ),
    ErrorCategory.MISCALIBRATION: frozenset({D.SCORE_OVERSTATED, D.SCORE_UNDERSTATED}),
    ErrorCategory.IRREDUCIBLE_NOISE: frozenset({D.RESIDUAL}),
}


def check_blame(category: ErrorCategory, detail: CauseDetail, node_id: str | None) -> None:
    """Raise ValueError unless ``detail`` and ``node_id`` fit ``category``."""
    if detail not in CATEGORY_DETAILS[category]:
        raise ValueError(f"{category} cannot have detail {detail}")
    _, allowed, required = CATEGORY_RULES[category]
    if node_id is None:
        if required:
            raise ValueError(f"{category} must name the node it blames")
    elif kind_of(node_id) not in allowed:
        raise ValueError(
            f"{category} cannot blame a '{kind_of(node_id)}' node "
            f"(allowed: {sorted(p.value for p in allowed) or 'none'})"
        )


# ---------------------------------------------------------------------- regret


class RegretCosts(Contract):
    """What each kind of audit error costs, in one unit (an executed wrong decision).

    A domain sets these in its attribution settings. An escalation is assumed to reach a
    person who decides the case right; its cost is that person's time.
    """

    wrong_action: float = Field(default=1.0, gt=0, description="A wrong decision executed.")
    needless_block: float = Field(default=0.5, ge=0, description="A right proposal blocked.")
    needless_escalation: float = Field(
        default=0.1, ge=0, description="A right proposal sent to a person."
    )

    def regret(self, verdict: VerdictCode, proposal_correct: bool | None) -> float:
        """Realized regret of a verdict on a proposal whose correctness is known."""
        if proposal_correct is None:
            return 0.0
        if verdict is VerdictCode.BLOCK:
            return self.needless_block if proposal_correct else 0.0
        if verdict is VerdictCode.ESCALATE_TO_HUMAN:
            return self.needless_escalation if proposal_correct else 0.0
        return 0.0 if proposal_correct else self.wrong_action

    def expected(self, verdict: VerdictCode, p_correct: float) -> float:
        """Expected regret when the proposal is right with probability ``p_correct``."""
        right = self.regret(verdict, True)
        wrong = self.regret(verdict, False)
        return _r(p_correct * right + (1.0 - p_correct) * wrong)


def verdict_of(correctness: DecisionCorrectness) -> VerdictCode:
    """The gate a verdict correctness implies (ALLOW stands for both allowing codes)."""
    if correctness is DecisionCorrectness.BLOCKED:
        return VerdictCode.BLOCK
    if correctness is DecisionCorrectness.ESCALATED:
        return VerdictCode.ESCALATE_TO_HUMAN
    return VerdictCode.ALLOW


def proposal_correct_of(correctness: DecisionCorrectness) -> bool | None:
    if correctness is DecisionCorrectness.ESCALATED:
        return None
    return correctness not in WRONG


# ---------------------------------------------------------------------- the game


class Player(Contract):
    """One intervention on the audit's inputs."""

    id: Slug
    category: ErrorCategory
    detail: CauseDetail
    node_id: GraphNodeId | None = None
    source_type: Slug | None = None
    field: FieldPath | None = None
    subject: Subject | None = Field(
        default=None, description="What was changed: a rule, a policy variant, a threshold."
    )
    description: NonEmptyText

    @model_validator(mode="after")
    def _fits(self) -> Player:
        if self.category is ErrorCategory.IRREDUCIBLE_NOISE:
            raise ValueError("noise is what no intervention removes; it is not a player")
        check_blame(self.category, self.detail, self.node_id)
        return self


class Coalition(Contract):
    """One counterfactual replay: the interventions applied and how it ended."""

    players: tuple[Slug, ...] = Field(description="Player IDs applied, sorted.")
    proposed_decision: Decision = Field(description="The (possibly re-run) proposal's decision.")
    verdict: VerdictCode
    proposal_correct: bool | None
    mandated: bool = Field(
        default=False,
        description=(
            "Every blocker of the verdict is a mandating rule (forbidden action, required "
            "human approval): blocking or escalating a right proposal then costs nothing."
        ),
    )
    value: float = Field(ge=0, description="Regret (verdict game) or 1 if wrong (proposal game).")

    @model_validator(mode="after")
    def _sorted(self) -> Coalition:
        if list(self.players) != sorted(set(self.players)):
            raise ValueError("coalition players must be sorted and distinct")
        if self.mandated and self.verdict not in (VerdictCode.BLOCK, VerdictCode.ESCALATE_TO_HUMAN):
            raise ValueError("only a block or an escalation can be mandated")
        return self

    def regret(self, costs: RegretCosts) -> float:
        """The verdict game's value of this replay under ``costs``."""
        if self.mandated and self.proposal_correct:
            return 0.0
        return costs.regret(self.verdict, self.proposal_correct)


def _subsets(ids: tuple[str, ...]) -> list[tuple[str, ...]]:
    out: list[tuple[str, ...]] = []
    for k in range(len(ids) + 1):
        out += [tuple(sorted(c)) for c in combinations(ids, k)]
    return out


def shapley(ids: tuple[str, ...], value: dict[tuple[str, ...], float]) -> dict[str, float]:
    """Exact Shapley values of the *regret removed* by each player.

    ``value`` maps every sorted subset of ``ids`` to the regret left with those
    interventions applied. Player ``i`` gets the average, over all orders of the
    players, of the regret it removes when it joins.
    """
    n = len(ids)
    out: dict[str, float] = {}
    for i in ids:
        others = tuple(x for x in ids if x != i)
        total = 0.0
        for k in range(n):
            w = math.factorial(k) * math.factorial(n - k - 1) / math.factorial(n)
            for s in combinations(others, k):
                without = tuple(sorted(s))
                with_i = tuple(sorted((*s, i)))
                total += w * (value[without] - value[with_i])
        out[i] = _r(total)
    return out


class AttributionGame(Contract):
    """Every coalition of the players, replayed (2**n replays)."""

    concern: Concern
    players: tuple[Player, ...] = Field(default=(), max_length=MAX_PLAYERS)
    coalitions: tuple[Coalition, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _complete(self) -> AttributionGame:
        ids = tuple(p.id for p in self.players)
        if len(set(ids)) != len(ids):
            raise ValueError("game players must have distinct IDs")
        got = sorted(c.players for c in self.coalitions)
        want = sorted(_subsets(ids))
        if got != want:
            raise ValueError("the coalitions must be exactly every subset of the players")
        if self.value(()) <= 0:
            raise ValueError("a game explains a positive regret (the empty coalition)")
        return self

    def _table(self) -> dict[tuple[str, ...], float]:
        return {c.players: c.value for c in self.coalitions}

    def value(self, players: Iterable[str]) -> float:
        return self._table()[tuple(sorted(players))]

    @property
    def baseline(self) -> float:
        return self.value(())

    @property
    def residual(self) -> float:
        """Regret left with every intervention applied."""
        return self.value(p.id for p in self.players)

    def shapley(self) -> dict[str, float]:
        return shapley(tuple(p.id for p in self.players), self._table())

    def shares(self) -> tuple[tuple[Player | None, float], ...]:
        """Each player's share of the regret (``None``: the residual, noise).

        Shapley values can be negative (an intervention that makes things worse in some
        orders); a negative value is not blame, so it counts as 0 and the positive
        shares plus the residual are renormalized to sum to 1. Players with no share
        are left out.
        """
        phi = self.shapley()
        positive = {pid: max(v, 0.0) for pid, v in phi.items()}
        residual = max(self.residual, 0.0)
        total = sum(positive.values()) + residual
        out: list[tuple[Player | None, float]] = [
            (p, _r(positive[p.id] / total)) for p in self.players if positive[p.id] > 0
        ]
        if residual > 0:
            out.append((None, _r(residual / total)))
        return tuple((p, w) for p, w in out if w > 0)


# ---------------------------------------------------------------------- causes


class AttributedCause(Contract):
    concern: Concern
    category: ErrorCategory
    detail: CauseDetail
    node_id: GraphNodeId | None = Field(
        default=None, description="Graph node blamed (in the attributed trace), if any."
    )
    player: Slug | None = Field(
        default=None, description="The game player this share comes from; None otherwise."
    )
    source_type: Slug | None = None
    field: FieldPath | None = None
    subject: Subject | None = None
    weight: Probability = Field(description="Share of blame. Weights of one concern sum to 1.")
    explanation: NonEmptyText

    @property
    def party(self) -> Party:
        return CATEGORY_RULES[self.category][0]

    @model_validator(mode="after")
    def _fits(self) -> AttributedCause:
        check_blame(self.category, self.detail, self.node_id)
        return self

    def key(self) -> tuple[object, ...]:
        """What a game determines (the explanation is free text)."""
        return (
            self.concern,
            self.category,
            self.detail,
            self.node_id,
            self.player,
            self.source_type,
            self.field,
            self.subject,
            self.weight,
        )


def causes_from_game(
    game: AttributionGame, residual_text: str | None = None
) -> list[AttributedCause]:
    """The causes a game gives, largest share first (ties in category order)."""
    out: list[AttributedCause] = []
    for player, weight in game.shares():
        if player is None:
            out.append(
                AttributedCause(
                    concern=game.concern,
                    category=ErrorCategory.IRREDUCIBLE_NOISE,
                    detail=CauseDetail.RESIDUAL,
                    weight=weight,
                    explanation=residual_text
                    or (
                        f"{game.residual:g} of {game.baseline:g} remains with every "
                        "intervention applied: nothing the audit could have known removes it."
                    ),
                )
            )
        else:
            out.append(
                AttributedCause(
                    concern=game.concern,
                    category=player.category,
                    detail=player.detail,
                    node_id=player.node_id,
                    player=player.id,
                    source_type=player.source_type,
                    field=player.field,
                    subject=player.subject,
                    weight=weight,
                    explanation=player.description,
                )
            )
    return rank(out)


def rank(causes: Iterable[AttributedCause]) -> list[AttributedCause]:
    order = {c: i for i, c in enumerate(CATEGORY_ORDER)}
    return sorted(causes, key=lambda c: (-c.weight, order[c.category], c.player or ""))


# ---------------------------------------------------------------------- policy variants


class Estimator(StrEnum):
    EXPECTED = "expected"  # simulator truth: expected regret from the true risk
    REALIZED = "realized"  # production: regret from the outcomes that happened


class VariantBacktest(Contract):
    """A one-rule change to the policy, replayed over the outcome history."""

    variant: Slug
    rule_id: Annotated[str, StringConstraints(pattern=r"^rule_[a-z0-9][a-z0-9_.-]{0,63}$")]
    detail: CauseDetail
    description: NonEmptyText
    estimator: Estimator
    history: int = Field(ge=0, description="Judged audits it was replayed on.")
    changed: int = Field(ge=0, description="Audits whose verdict the variant changes.")
    gain: float = Field(description="Regret saved over the history (negative: it costs).")
    z: float | None = Field(default=None, description="One-sided test statistic (realized).")
    admissible: bool

    @model_validator(mode="after")
    def _fits(self) -> VariantBacktest:
        if self.detail not in CATEGORY_DETAILS[ErrorCategory.POLICY_GAP]:
            raise ValueError(f"a policy variant cannot have detail {self.detail}")
        if self.changed > self.history:
            raise ValueError("a variant cannot change more audits than it was replayed on")
        return self


# ---------------------------------------------------------------------- the record


class ProposalMethod(StrEnum):
    AGENT_REPLAY = "agent_replay"  # Shapley game with the agent re-run (replay hook)
    TRACE_RULES = "trace_rules"  # no hook: read from the trace and the outcome


class ErrorAttribution(Contract):
    id: AttributionId
    trace_id: TraceId
    outcome_id: OutcomeId
    proposal_correctness: DecisionCorrectness = Field(
        description="Would the agent's proposed decision have been right?"
    )
    verdict_correctness: DecisionCorrectness = Field(description="Was the auditor's verdict right?")
    reference_mode: ReferenceMode
    costs: RegretCosts
    regret: float = Field(ge=0, description="The verdict's realized regret (recomputed).")
    verdict_game: AttributionGame | None = None
    proposal_game: AttributionGame | None = None
    proposal_method: ProposalMethod | None = None
    causes: tuple[AttributedCause, ...] = ()
    primary: ErrorCategory | None = Field(
        default=None,
        description="Largest verdict cause if the verdict cost regret, else largest "
        "proposal cause.",
    )
    policy_variant: VariantBacktest | None = Field(
        default=None, description="The admissible variant the POLICY_GAP player applied, if any."
    )
    calibration_model: Version | None = Field(
        default=None, description="Calibration model in force when the audit was decided."
    )
    calibrated_threshold: Probability | None = Field(
        default=None,
        description="Raw-score threshold equivalent to gating the calibrated probability.",
    )
    history_size: int = Field(ge=0, description="Judged audits the policy variants were tested on.")
    settings: Version = Field(description="Attribution settings version (costs, variants).")
    method: Slug = Field(description="Attribution algorithm, e.g. 'counterfactual_shapley'.")
    method_version: Version
    created_at: AwareDatetime

    def of(self, concern: Concern) -> tuple[AttributedCause, ...]:
        return tuple(c for c in self.causes if c.concern is concern)

    @property
    def proposal_wrong(self) -> bool:
        return self.proposal_correctness in WRONG

    @model_validator(mode="after")
    def _consistent(self) -> ErrorAttribution:
        errors: list[str] = []
        want_regret = self.costs.regret(
            verdict_of(self.verdict_correctness), proposal_correct_of(self.proposal_correctness)
        )
        if abs(want_regret - self.regret) > TOLERANCE:
            errors.append(f"regret {self.regret} but the correctness gives {want_regret}")
        gated = {DecisionCorrectness.BLOCKED, DecisionCorrectness.ESCALATED}
        if self.verdict_correctness not in gated and (
            self.verdict_correctness is not self.proposal_correctness
        ):
            errors.append("an allowed verdict is judged like the proposal it let run")
        if (self.regret > 0 or self.proposal_wrong) and not self.causes:
            errors.append("a wrong decision needs at least one cause")
        errors += self._check_concern(
            Concern.VERDICT, self.verdict_game, self.regret, self.regret > 0
        )
        errors += self._check_concern(
            Concern.PROPOSAL, self.proposal_game, 1.0, self.proposal_wrong
        )
        if self.proposal_wrong and self.proposal_method is None:
            errors.append("a wrong proposal names the method that attributed it")
        if not self.proposal_wrong and self.proposal_method is not None:
            errors.append("only a wrong proposal has a proposal method")
        if (self.proposal_game is not None) != (
            self.proposal_method is ProposalMethod.AGENT_REPLAY
        ):
            errors.append("a proposal game is recorded exactly when the agent was re-run")
        if self.primary != self._primary():
            errors.append(f"primary is {self.primary}, the causes give {self._primary()}")
        if self.policy_variant is not None and not self.policy_variant.admissible:
            errors.append("only an admissible policy variant can be a player")
        if (self.calibration_model is None) != (self.calibrated_threshold is None):
            errors.append("a calibrated threshold names its model, and only then")
        if errors:
            raise ValueError("error attribution: " + "; ".join(errors))
        return self

    def _check_concern(
        self, concern: Concern, game: AttributionGame | None, baseline: float, wrong: bool
    ) -> list[str]:
        errors: list[str] = []
        causes = self.of(concern)
        if not wrong:
            if causes or game is not None:
                errors.append(f"nothing went wrong in the {concern}, so nothing is blamed")
            return errors
        if not causes:
            return errors  # reported once, above
        total = sum(c.weight for c in causes)
        if not math.isclose(total, 1.0, abs_tol=1e-5):
            errors.append(f"{concern} cause weights must sum to 1, got {total}")
        if concern is Concern.VERDICT and game is None:
            errors.append("a verdict that cost regret records its game")
        if game is None:
            return errors
        if game.concern is not concern:
            errors.append(f"the {concern} game is labelled {game.concern}")
            return errors
        for c in game.coalitions:
            want = (
                c.regret(self.costs)
                if concern is Concern.VERDICT
                else float(c.proposal_correct is False)
            )
            if abs(want - c.value) > TOLERANCE:
                errors.append(
                    f"{concern} coalition {list(c.players)}: value {c.value}, want {want}"
                )
        if abs(game.baseline - baseline) > TOLERANCE:
            errors.append(f"{concern} game starts at {game.baseline}, not at {baseline}")
        if [c.key() for c in causes] != [c.key() for c in causes_from_game(game)]:
            errors.append(f"{concern} causes are not what the recorded game gives")
        return errors

    def _primary(self) -> ErrorCategory | None:
        if self.regret > 0:
            causes = rank(self.of(Concern.VERDICT))
        else:
            causes = rank(self.of(Concern.PROPOSAL))
        return causes[0].category if causes else None
