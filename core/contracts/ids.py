"""Typed, prefixed identifiers (ADR-003).

Every ID is ``<prefix>_<body>``. The prefix names the entity type *and* who is allowed to
mint it, so any ID found anywhere (a graph edge, a rationale citation, an error
attribution) can be type-checked and traced back to its author without extra metadata.

Who assigns which IDs:

- **Evidence store** -- ``src``, ``ev``. Global; content-derived at ingestion.
- **Agent** -- ``prop`` (global), ``clm``, ``tc`` (unique within the proposal). The
  agent picks them; they are untrusted input.
- **Policy pack** -- ``rule``. Global, and paired with a rule version.
- **Auditor** -- ``obs``, ``cv``, ``om``, ``pr``, ``cf``, ``mi``, ``rv``, ``pred``, ``step``,
  ``vd``.
  Unique within the trace; content-derived with ``make_id`` so replays match.
- **Records outside the graph** -- ``trc``, ``out``, ``ea``, ``fb`` (feedback records),
  ``lu`` (learning-ledger updates), ``cor`` (corrections), ``evt`` (audit events)
  (content-derived) and ``run`` (random: it identifies one execution and is excluded
  from replay comparison).

Inside one trace every node ID is unique, so the globally unique reference to a node is
``(trace_id, node_id)``. The contracts only check the *shape* of an ID; hand-written
fixtures may use readable bodies such as ``ev_requirements_budget``.
"""

from __future__ import annotations

import re
from enum import StrEnum
from typing import Annotated

from pydantic import StringConstraints

from core.contracts.hashing import canonical_json, sha256_hex

#: Lowercase slug body. Generated IDs use 16 hex chars, which also match this.
ID_BODY = r"[a-z0-9][a-z0-9_.-]{0,63}"


class IdPrefix(StrEnum):
    # Evidence store (global)
    SOURCE = "src"
    EVIDENCE = "ev"
    # Agent (untrusted input)
    PROPOSAL = "prop"
    AGENT_CLAIM = "clm"
    TOOL_CALL = "tc"
    # Policy pack
    RULE = "rule"
    # Auditor (trace-scoped)
    OBSERVATION = "obs"
    VERIFICATION = "cv"
    OMISSION = "om"
    POLICY_RESULT = "pr"
    CONFLICT = "cf"
    MISSING_INFO = "mi"
    REVIEW_FINDING = "rv"
    PREDICTION = "pred"
    STEP = "step"
    VERDICT = "vd"
    # Records that live outside the evidence graph
    TRACE = "trc"
    RUN = "run"
    OUTCOME = "out"
    ATTRIBUTION = "ea"
    FEEDBACK = "fb"
    LEARNING_UPDATE = "lu"
    CORRECTION = "cor"
    EVENT = "evt"
    CAPTURE = "cap"


STORE_PREFIXES = frozenset({IdPrefix.SOURCE, IdPrefix.EVIDENCE})
AGENT_PREFIXES = frozenset({IdPrefix.PROPOSAL, IdPrefix.AGENT_CLAIM, IdPrefix.TOOL_CALL})
AUDITOR_PREFIXES = frozenset(
    {
        IdPrefix.OBSERVATION,
        IdPrefix.VERIFICATION,
        IdPrefix.OMISSION,
        IdPrefix.POLICY_RESULT,
        IdPrefix.CONFLICT,
        IdPrefix.MISSING_INFO,
        IdPrefix.REVIEW_FINDING,
        IdPrefix.PREDICTION,
        IdPrefix.STEP,
        IdPrefix.VERDICT,
    }
)
#: Every prefix that names a node of the evidence graph.
GRAPH_NODE_PREFIXES: tuple[IdPrefix, ...] = tuple(
    p for p in IdPrefix if p in STORE_PREFIXES | AGENT_PREFIXES | AUDITOR_PREFIXES | {IdPrefix.RULE}
)


def _pattern(*prefixes: IdPrefix) -> str:
    alt = "|".join(p.value for p in prefixes)
    group = f"(?:{alt})" if len(prefixes) > 1 else alt
    return rf"^{group}_{ID_BODY}$"


def _id(*prefixes: IdPrefix) -> StringConstraints:
    return StringConstraints(pattern=_pattern(*prefixes))


SourceId = Annotated[str, _id(IdPrefix.SOURCE)]
EvidenceId = Annotated[str, _id(IdPrefix.EVIDENCE)]
ProposalId = Annotated[str, _id(IdPrefix.PROPOSAL)]
AgentClaimId = Annotated[str, _id(IdPrefix.AGENT_CLAIM)]
ToolCallId = Annotated[str, _id(IdPrefix.TOOL_CALL)]
RuleId = Annotated[str, _id(IdPrefix.RULE)]
ObservationId = Annotated[str, _id(IdPrefix.OBSERVATION)]
VerificationId = Annotated[str, _id(IdPrefix.VERIFICATION)]
OmissionId = Annotated[str, _id(IdPrefix.OMISSION)]
PolicyResultId = Annotated[str, _id(IdPrefix.POLICY_RESULT)]
ConflictId = Annotated[str, _id(IdPrefix.CONFLICT)]
MissingInfoId = Annotated[str, _id(IdPrefix.MISSING_INFO)]
ReviewFindingId = Annotated[str, _id(IdPrefix.REVIEW_FINDING)]
PredictionId = Annotated[str, _id(IdPrefix.PREDICTION)]
StepId = Annotated[str, _id(IdPrefix.STEP)]
VerdictId = Annotated[str, _id(IdPrefix.VERDICT)]
TraceId = Annotated[str, _id(IdPrefix.TRACE)]
RunId = Annotated[str, _id(IdPrefix.RUN)]
OutcomeId = Annotated[str, _id(IdPrefix.OUTCOME)]
AttributionId = Annotated[str, _id(IdPrefix.ATTRIBUTION)]
FeedbackId = Annotated[str, _id(IdPrefix.FEEDBACK)]
LearningUpdateId = Annotated[str, _id(IdPrefix.LEARNING_UPDATE)]
CorrectionId = Annotated[str, _id(IdPrefix.CORRECTION)]
EventId = Annotated[str, _id(IdPrefix.EVENT)]
CaptureId = Annotated[str, _id(IdPrefix.CAPTURE)]

#: A claim asserted by the agent (``clm_``) or observed by the auditor (``obs_``).
ClaimId = Annotated[str, _id(IdPrefix.AGENT_CLAIM, IdPrefix.OBSERVATION)]

#: Any node of the evidence graph. The prefix tells you which kind.
GraphNodeId = Annotated[str, _id(*GRAPH_NODE_PREFIXES)]

#: Something an agent may point at outside its own proposal: store records.
ExternalRef = Annotated[str, _id(IdPrefix.SOURCE, IdPrefix.EVIDENCE)]

_PREFIX_RE = re.compile(r"^([a-z]+)_")


def kind_of(entity_id: str) -> IdPrefix:
    """Return the entity type encoded in an ID's prefix. Raises ValueError if unknown."""
    m = _PREFIX_RE.match(entity_id)
    if not m:
        raise ValueError(f"not a prefixed id: {entity_id!r}")
    return IdPrefix(m.group(1))


def make_id(prefix: IdPrefix, *parts: object) -> str:
    """Deterministic, content-derived ID: ``<prefix>_<first 16 hex of sha256(parts)>``.

    ``parts`` must be JSON-serializable. Same parts -> same ID, on any machine.
    """
    if not parts:
        raise ValueError("make_id needs at least one content part")
    return f"{prefix.value}_{sha256_hex(canonical_json(list(parts)))[:16]}"
