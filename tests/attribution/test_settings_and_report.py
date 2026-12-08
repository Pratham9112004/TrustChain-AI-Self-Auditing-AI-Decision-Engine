"""Attribution settings files, and reports aggregated by cause and source."""

from __future__ import annotations

import pytest

from core.attribution import AttributionRegistry, build_report
from core.attribution.settings import (
    AttributionSettings,
    AttributionSettingsError,
    RecommendationSettings,
)
from core.contracts import Concern, ErrorCategory, ReferenceMode
from tests.kit import PLUGINS
from tests.kit import planted as demo

DIR = PLUGINS / "attribution"


def test_kit_settings_load_and_are_versioned():
    reg = AttributionRegistry.from_dir(DIR)
    service, component = reg.for_task("select_service"), reg.for_task("adopt_component")
    assert service.attribution == "service" and component.attribution == "component"
    assert service.regret.needless_block == 0.5 and component.regret.needless_block == 0.3
    assert service.version.startswith("service@") and service.version != component.version
    assert service.version == AttributionSettings.from_yaml(DIR / "service.yaml").version
    assert reg.for_task("unknown_kind") is reg.default


def test_bad_settings_are_refused(tmp_path):
    (tmp_path / "a.yaml").write_text("attribution: a\ntask_kinds: [x]\nregret: {wrong_action: 0}\n")
    with pytest.raises(AttributionSettingsError, match="invalid attribution settings"):
        AttributionSettings.from_yaml(tmp_path / "a.yaml")
    (tmp_path / "b.yaml").write_text("- not a mapping\n")
    with pytest.raises(AttributionSettingsError, match="must be a mapping"):
        AttributionSettings.from_yaml(tmp_path / "b.yaml")
    (tmp_path / "c.yaml").write_text("attribution: c\nattribution: c\n")
    with pytest.raises(AttributionSettingsError):
        AttributionSettings.from_yaml(tmp_path / "c.yaml")  # strict YAML: duplicate key
    (tmp_path / "d.yaml").write_text("attribution: d\nunknown_key: 1\n")
    with pytest.raises(AttributionSettingsError):
        AttributionSettings.from_yaml(tmp_path / "d.yaml")


def test_one_task_kind_one_settings_file():
    a = AttributionSettings(attribution="a", task_kinds=("k",))
    b = AttributionSettings(attribution="b", task_kinds=("k",))
    with pytest.raises(AttributionSettingsError, match="twice"):
        AttributionRegistry([a, b])


# ---------------------------------------------------------------------- reports


@pytest.fixture(scope="module")
def production(small):
    return demo.engine_for(small.world, "production", small.settings).run(save=False)


def _agents(small, attributions):
    out = {}
    for a in attributions:
        p = small.world.repo.load_trace(a.trace_id).proposal
        out[a.trace_id] = f"{p.agent_id}@{p.agent_version}"
    return out


def test_report_totals_add_up(small, production):
    atts = production.attributions
    report = build_report(atts, agents=_agents(small, atts))
    assert report.mode is ReferenceMode.PRODUCTION and report.attributions == len(atts)
    assert report.total_regret == pytest.approx(sum(a.regret for a in atts))
    assert sum(c.regret for c in report.by_cause) == pytest.approx(report.total_regret, abs=1e-4)
    assert sum(c.share for c in report.by_cause) == pytest.approx(1.0, abs=1e-4)
    assert sum(c.primary for c in report.by_cause) == sum(1 for a in atts if a.regret > 0)
    wrong = sum(1 for a in atts if a.proposal_wrong)
    assert sum(a.wrong_proposals for a in report.agents) == wrong
    assert {a.agent for a in report.agents} >= {"mock-selector@0.8.1-score-bug"}
    for s in report.by_source:
        assert s.category in (
            ErrorCategory.BAD_EVIDENCE, ErrorCategory.MISSING_EVIDENCE,
            ErrorCategory.UNRESOLVED_CONFLICT,
        )  # fmt: skip


def test_recommendations_are_ranked_thresholded_and_never_actions(small, production):
    atts = production.attributions
    loose = RecommendationSettings(min_cases=1, min_share=0.0)
    report = build_report(atts, agents=_agents(small, atts), settings=loose)
    recs = report.recommendations
    assert [r.rank for r in recs] == list(range(1, len(recs) + 1))
    assert [r.regret for r in recs] == sorted((r.regret for r in recs), reverse=True)
    cats = {r.category for r in recs}
    assert ErrorCategory.POLICY_GAP in cats and ErrorCategory.AGENT_REASONING_ERROR in cats
    gap = next(r for r in recs if r.category is ErrorCategory.POLICY_GAP)
    assert "Nothing is changed automatically" in gap.action
    assert all(r.examples and len(r.examples) <= 5 for r in recs)
    strict = build_report(atts, settings=RecommendationSettings(min_cases=10_000))
    assert strict.recommendations == ()


def test_report_is_deterministic_and_handles_nothing(small, production):
    atts = production.attributions
    assert build_report(atts) == build_report(list(atts))
    empty = build_report([])
    assert empty.attributions == 0 and empty.total_regret == 0 and empty.mode is None


def test_proposal_causes_count_caught_errors(small, production):
    atts = production.attributions
    report = build_report(atts, agents=_agents(small, atts))
    caught = [a for a in atts if a.proposal_wrong and a.regret == 0]
    assert sum(a.caught for a in report.agents) == len(caught)
    total = sum(c.weight for a in atts for c in a.of(Concern.PROPOSAL))
    assert sum(c.regret for c in report.proposal_causes) == pytest.approx(total, abs=1e-4)
