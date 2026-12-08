"""A small synthetic *decision* test kit. A test fixture: nothing in it ships.

The auditor core is domain-agnostic; to test it end to end the tests need some domain.
The kit is that domain, in two task kinds about engineering decisions:

- ``adopt_component`` (``tests/kit/component.py``): adopt a component on a vendor's quote,
  with a request row, a design-review API and an FX tool. Used for claim verification,
  the LLM layer, the eval harness and the cross-process replay.
- ``select_service`` (``tests/kit/service.py``): select a hosted service within a project
  budget, from a requirements doc, a decision register and a vendor registry API. Used
  for policy, conflicts, confidence and verdicts, and (with the seeded worlds in
  ``tests/kit/world.py``) for learning from outcomes and error attribution.

``tests/kit/plugins/`` holds the kit's packs in the same layout as the shipped
``plugins/`` directory, so the CLI can be pointed at it (``--plugins``).
"""

from __future__ import annotations

from pathlib import Path

from core.attribution import AttributionRegistry
from core.evidence.reliability import SourceRegistry
from core.policy.pack import PolicyRegistry
from core.verification.pack import PackRegistry

KIT = Path(__file__).resolve().parent
PLUGINS = KIT / "plugins"


def policies() -> PolicyRegistry:
    return PolicyRegistry.from_dir(PLUGINS / "policy_packs")


def packs() -> PackRegistry:
    return PackRegistry.from_dir(PLUGINS / "verification_packs")


def priors(name: str) -> SourceRegistry:
    """The kit's hand-set source priors for ``component`` or ``service``."""
    return SourceRegistry.from_yaml(PLUGINS / "source_priors" / f"{name}.yaml")


def attribution_settings() -> AttributionRegistry:
    return AttributionRegistry.from_dir(PLUGINS / "attribution")
