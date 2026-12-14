from dataclasses import dataclass
from typing import TypedDict

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime

from .replay import ReplayContext, ReplayUnavailable, Tape, canonical
from .tracing import Run, instrument_node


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


@dataclass(frozen=True)
class Fault:
    intervention: str
    node: str
    category: str
    explanation: str


FAULTS = {
    "budget_loss": Fault(
        "restore_budget", "handoff", "State corruption",
        "Handoff replaced the requested budget with null."
    ),
    "unbounded_ranking": Fault(
        "enforce_ranking_budget", "rank", "Constraint violation",
        "Ranking did not enforce the budget."
    ),
    "wrong_query": Fault(
        "correct_search_category", "search", "Tool misuse",
        "Catalog search was called with a category different from the request."
    ),
    "early_stop": Fault(
        "complete_ranking", "rank", "Premature termination",
        "Ranking stopped before producing a recommendation."
    ),
}
DEMO_FAULTS = ("budget_loss", "unbounded_ranking")
INTERVENTIONS = frozenset(fault.intervention for fault in FAULTS.values())


def _catalog(category: str) -> list[Product]:
    products = [
        Product(name="Studio Pro", category="laptop", price=75000, score=100),
        Product(name="Campus Air", category="laptop", price=55000, score=90),
        Product(name="Everyday Lite", category="laptop", price=38000, score=65),
        Product(name="Focus Headphones", category="audio", price=9900, score=95),
    ]
    return [product for product in products if product["category"] == category]


class ShoppingWorkflow:
    """Trusted local fixture with a fixed catalog and explicit intervention points."""

    def __init__(self, faults: tuple[str, ...] = DEMO_FAULTS):
        unknown = set(faults) - FAULTS.keys()
        if unknown:
            raise ValueError(f"Unknown faults: {', '.join(sorted(unknown))}")
        self.faults = frozenset(faults)
        builder = StateGraph(ShoppingState, context_schema=ReplayContext)
        nodes = (
            ("extract", self.extract, ("requested_budget", "requested_category")),
            ("search", self.search, ("category",)),
            ("handoff", self.handoff, ("budget",)),
            ("rank", self.rank, ("products", "budget")),
            ("validate", self.validate, ("recommendation", "requested_budget", "requested_category")),
        )
        previous = START
        for name, function, reads in nodes:
            builder.add_node(name, instrument_node(name, function, reads=reads))
            builder.add_edge(previous, name)
            previous = name
        builder.add_edge(previous, END)
        self.graph = builder.compile(checkpointer=InMemorySaver())
        self._checkpoint = None
        self._original: Run | None = None
        self._original_interventions: tuple[str, ...] = ()

    def active(self, fault: str, runtime: Runtime[ReplayContext]) -> bool:
        return fault in self.faults and FAULTS[fault].intervention not in runtime.context.interventions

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
        self._validate_interventions(interventions)
        context = ReplayContext(interventions=frozenset(interventions))
        config = {"configurable": {"thread_id": context.run.run_id}}
        state = self.graph.invoke(
            {"requested_budget": budget, "requested_category": "laptop"}, config, context=context
        )
        checkpoints = {
            snapshot.next[0]: snapshot.config
            for snapshot in self.graph.get_state_history(config)
            if len(snapshot.next) == 1
        }
        for event in context.run.events:
            event.checkpoint_id = checkpoints[event.node]["configurable"]["checkpoint_id"]
        context.run.outcome = state["outcome"]
        self._checkpoint = checkpoints["search"]
        self._original = context.run.model_copy(deep=True)
        self._original_interventions = interventions
        return context.run

    @staticmethod
    def _validate_interventions(interventions: tuple[str, ...]) -> None:
        unknown = set(interventions) - INTERVENTIONS
        if unknown or len(set(interventions)) != len(interventions):
            raise ValueError("Interventions must be distinct registered corrections")

    def replay(self, interventions: tuple[str, ...] = ()) -> Run:
        self._validate_interventions(interventions)
        original = self._original
        if original is None or self._checkpoint is None:
            raise ReplayUnavailable("Record the original workflow before replaying")
        original_suffix = original.events[1:]
        tape = Tape(
            recorded=tuple(call for event in original_suffix for call in event.tools),
            mode="counterfactual" if interventions else "control",
        )
        run = Run(
            original_run_id=original.run_id,
            forked_from_checkpoint_id=self._checkpoint["configurable"]["checkpoint_id"],
        )
        context = ReplayContext(
            run=run, tape=tape, event_offset=1,
            interventions=frozenset((*self._original_interventions, *interventions)),
        )
        state = self.graph.invoke(None, self._checkpoint, context=context)
        run.outcome = state["outcome"]
        latest = self.graph.get_state({"configurable": {"thread_id": original.run_id}})
        for event in reversed(run.events):
            if latest.parent_config is None:
                raise ReplayUnavailable("Replay checkpoint lineage is incomplete")
            latest = self.graph.get_state(latest.parent_config)
            event.checkpoint_id = latest.config["configurable"]["checkpoint_id"]

        if not interventions:
            def fingerprint(event):
                return (
                    event.node, event.status, canonical(event.model_dump(
                        mode="json", include={"reads", "writes", "changes"}
                    )),
                    [(call.name, canonical(call.arguments), canonical(call.result)) for call in event.tools],
                )
            if (
                [fingerprint(event) for event in run.events]
                != [fingerprint(event) for event in original_suffix]
                or run.outcome != original.outcome
            ):
                raise ReplayUnavailable("Control replay diverged from the original suffix")
        return run
