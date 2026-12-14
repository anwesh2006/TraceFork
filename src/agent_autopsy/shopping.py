from typing import TypedDict

from langgraph.runtime import Runtime

from .replay import ReplayContext
from .tracing import Run
from .workflow import Fault, LocalWorkflow, field_was_cleared, wrote_flag


class Product(TypedDict):
    name: str
    category: str
    price: int
    score: int


class ShoppingState(TypedDict, total=False):
    requested_budget: int
    requested_category: str
    budget: int | None
    category: str
    products: list[Product]
    search_category: str
    recommendation: Product | None
    ranking_enforced: bool
    terminated_early: bool
    outcome: dict


FAULTS = {
    "budget_loss": Fault(
        "restore_budget", "handoff", "State corruption",
        "Handoff replaced the requested budget with null.",
        lambda event: field_was_cleared(event, "budget"),
    ),
    "unbounded_ranking": Fault(
        "enforce_ranking_budget", "rank", "Constraint violation",
        "Ranking did not enforce the budget.",
        lambda event: wrote_flag(event, "ranking_enforced", False),
    ),
    "wrong_query": Fault(
        "correct_search_category", "search", "Tool misuse",
        "Catalog search was called with a category different from the request.",
        lambda event: any(call.arguments.get("category") != event.reads["category"].value for call in event.tools),
    ),
    "early_stop": Fault(
        "complete_ranking", "rank", "Premature termination",
        "Ranking stopped before producing a recommendation.",
        lambda event: wrote_flag(event, "terminated_early", True),
    ),
}
DEMO_FAULTS = ("budget_loss", "unbounded_ranking")


def _catalog(category: str) -> list[Product]:
    products = [
        Product(name="Studio Pro", category="laptop", price=75000, score=100),
        Product(name="Campus Air", category="laptop", price=55000, score=90),
        Product(name="Everyday Lite", category="laptop", price=38000, score=65),
        Product(name="Focus Headphones", category="audio", price=9900, score=95),
    ]
    return [product for product in products if product["category"] == category]


class ShoppingWorkflow(LocalWorkflow):
    """Trusted local fixture with a fixed catalog and explicit intervention points."""

    name = "shopping"
    rules = FAULTS
    default_faults = DEMO_FAULTS

    def __init__(self, faults: tuple[str, ...] = DEMO_FAULTS):
        nodes = (
            ("extract", self.extract, ("requested_budget", "requested_category")),
            ("search", self.search, ("category",)),
            ("handoff", self.handoff, ("budget",)),
            ("rank", self.rank, ("products", "budget")),
            ("validate", self.validate, ("recommendation", "requested_budget", "requested_category")),
        )
        super().__init__(faults, ShoppingState, nodes, replay_from="search")

    @staticmethod
    def extract(state: ShoppingState, runtime: Runtime[ReplayContext]) -> dict:
        return {"budget": state["requested_budget"], "category": state["requested_category"]}

    def search(self, state: ShoppingState, runtime: Runtime[ReplayContext]) -> dict:
        category = "audio" if self.active("wrong_query", runtime) else state["category"]
        context = runtime.context
        products = context.tape.call(context, "catalog", {"category": category}, _catalog)
        return {"products": products, "search_category": category}

    def handoff(self, state: ShoppingState, runtime: Runtime[ReplayContext]) -> dict:
        if self.active("budget_loss", runtime):
            return {"budget": None}
        return {"budget": state["budget"]}

    def rank(self, state: ShoppingState, runtime: Runtime[ReplayContext]) -> dict:
        if self.active("early_stop", runtime):
            return {"recommendation": None, "terminated_early": True}
        products = state["products"]
        budget = state["budget"]
        enforce = not self.active("unbounded_ranking", runtime)
        if enforce and budget is not None:
            products = [product for product in products if product["price"] <= budget]
        return {
            "recommendation": max(products, key=lambda product: product["score"], default=None),
            "ranking_enforced": enforce,
            "terminated_early": False,
        }

    @staticmethod
    def validate(state: ShoppingState, runtime: Runtime[ReplayContext]) -> dict:
        product = state["recommendation"]
        violations = []
        if product is None:
            violations.append("missing_recommendation")
        else:
            if product["price"] > state["requested_budget"]:
                violations.append("budget_exceeded")
            if product["category"] != state["requested_category"]:
                violations.append("wrong_category")
        return {"outcome": {
            "passed": not violations,
            "violations": violations,
            "recommendation": product,
        }}

    def record(self, budget: int = 60000, interventions: tuple[str, ...] = ()) -> Run:
        if type(budget) is not int or budget < 1:
            raise ValueError("Budget must be a positive integer")
        return self._record_state(
            {"requested_budget": budget, "requested_category": "laptop"}, interventions
        )

    @staticmethod
    def regression_assertions(budget: int) -> tuple[str, ...]:
        return (
            'recommendation = corrected.outcome["recommendation"]',
            'assert recommendation is not None',
            'assert recommendation["category"] == "laptop"',
            f'assert recommendation["price"] <= {budget!r}',
        )
