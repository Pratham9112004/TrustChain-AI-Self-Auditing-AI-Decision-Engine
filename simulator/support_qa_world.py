"""A synthetic product-support world for a retrieval-augmented (RAG) answering agent.

Customers ask how long the warranty on a product is. The hidden truth is a product
catalog: each product's true warranty (12, 24 or 36 months) and whether it has been
recalled. For each question the agent's retriever returns some of:

- a **product manual** passage (85% of questions): official, but 8% of the retrieved
  passages come from an outdated edition that states another warranty;
- a **community forum** post (55%): wrong 35% of the time;
- a **product catalog API** response (the agent calls it for 75% of questions): a system
  of record, wrong 2% of the time, **until ``degrade_at``**, when a catalog migration
  resets the warranty of 40% of products to the 12-month default.

The answer is right if the warranty it states is the true one. Feedback is **delayed
and partial**: 65% of customers come back (a warranty claim, a follow-up) 1 to 30 days
later, revealing the true warranty (not the recall status: a customer does not learn
it); the other answers are never judged. Given the true facts, an answer's correctness
is certain, so there is no noise.

Nothing on the auditor side may import this module. Case ``i`` comes from its own
``random.Random(f"{seed}:{index}")``; the catalog from ``random.Random(f"{seed}:catalog")``.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field
from datetime import timedelta

WARRANTIES = (12, 24, 36)
_FIRST = ("Aurora", "Nimbus", "Vela", "Orion", "Lumen", "Cirrus", "Halo", "Juniper")
_SECOND = ("Kettle", "Blender", "Toaster", "Grinder", "Juicer", "Mixer", "Fryer")


@dataclass(frozen=True)
class Product:
    sku: str
    name: str
    warranty_months: int
    recalled: bool


@dataclass(frozen=True)
class SupportCase:
    index: int
    case_id: str
    product: Product
    manual_months: int | None  # None: the retriever found no manual passage
    manual_edition: int
    forum_months: int | None
    catalog: dict[str, object] | None  # None: the agent did not call the catalog
    catalog_degraded: bool
    reveal_after: timedelta | None  # None: the customer never comes back

    def revealed_facts(self) -> dict[str, float | int | bool | str]:
        return {"product.warranty_months": self.product.warranty_months}

    def outcome_payload(self) -> dict[str, object]:
        """The ``answer_feedback`` outcome adapter's payload."""
        return {"revealed_facts": self.revealed_facts()}

    def answer_correct(self, months: float | None) -> bool | None:
        return None if months is None else abs(months - self.product.warranty_months) < 0.5

    def question(self) -> str:
        return f"How long is the warranty on my {self.product.name}?"

    # the raw records, as the retriever and the catalog tool return them

    def manual_passage(self) -> str | None:
        if self.manual_months is None:
            return None
        p = self.product
        return (
            f"Product: {p.name}\n"
            f"Document: user manual, edition {self.manual_edition}\n"
            f"Warranty: {self.manual_months} months from the date of purchase\n"
            "Keep your receipt as proof of purchase.\n"
        )

    def forum_post(self) -> str | None:
        if self.forum_months is None:
            return None
        return (
            f"Re: warranty on the {self.product.name}\n"
            f"Support told me the warranty is {self.forum_months} months.\n"
        )


@dataclass(frozen=True)
class SupportWorld:
    seed: int = 17
    degrade_at: int = 150
    n_products: int = 30
    p_manual: float = 0.85
    p_manual_outdated: float = 0.08
    p_forum: float = 0.55
    p_forum_wrong: float = 0.35
    p_catalog: float = 0.75
    p_catalog_wrong: float = 0.02
    p_catalog_reset_degraded: float = 0.4
    p_feedback: float = 0.65
    products: tuple[Product, ...] = field(default=(), compare=False)

    def __post_init__(self) -> None:
        rng = random.Random(f"{self.seed}:catalog")
        names = [f"{a} {b}" for a in _FIRST for b in _SECOND]
        rng.shuffle(names)
        recalled = set(rng.sample(range(self.n_products), k=max(1, self.n_products // 15)))
        catalog = tuple(
            Product(
                sku=f"SKU-{1000 + k}",
                name=names[k],
                warranty_months=rng.choices(WARRANTIES, (0.4, 0.4, 0.2))[0],
                recalled=k in recalled,
            )
            for k in range(self.n_products)
        )
        object.__setattr__(self, "products", catalog)

    def case(self, index: int) -> SupportCase:
        rng = random.Random(f"{self.seed}:{index}")
        product = rng.choice(self.products)
        true = product.warranty_months

        def other() -> int:
            return rng.choice([w for w in WARRANTIES if w != true])

        manual = None
        edition = 3
        if rng.random() < self.p_manual:
            manual = true
            if rng.random() < self.p_manual_outdated:
                manual, edition = other(), 2
        forum = None
        if rng.random() < self.p_forum:
            forum = other() if rng.random() < self.p_forum_wrong else true
        degraded = index >= self.degrade_at
        catalog = None
        if rng.random() < self.p_catalog:
            months = true
            if rng.random() < self.p_catalog_wrong:
                months = other()
            if degraded and rng.random() < self.p_catalog_reset_degraded:
                months = 12
            catalog = {
                "sku": product.sku,
                "name": product.name,
                "warranty_months": months,
                "recalled": product.recalled,
            }
        reveal = rng.randint(1, 30) if rng.random() < self.p_feedback else None
        return SupportCase(
            index=index,
            case_id=f"Q-{40000 + index}",
            product=product,
            manual_months=manual,
            manual_edition=edition,
            forum_months=forum,
            catalog=catalog,
            catalog_degraded=degraded,
            reveal_after=None if reveal is None else timedelta(days=reveal),
        )
