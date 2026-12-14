from itertools import combinations
from typing import Literal, TypedDict
from uuid import uuid4

from langgraph.graph import END, START, StateGraph
from pydantic import BaseModel

from .dependencies import backward_slice, build_dependencies
from .replay import ReplayUnavailable
from .shopping import DEMO_FAULTS, FAULTS, ShoppingWorkflow
from .tracing import Event, Run


class Hypothesis(BaseModel):
    intervention: str
    event_id: str
    evidence_run_id: str
    category: str
    observation: str
    priority: int


class Experiment(BaseModel):
    interventions: tuple[str, ...]
    status: Literal["passed", "failed", "unavailable"]
    run: Run | None = None
    detail: str | None = None


class Edge(BaseModel):
    source: str
    target: str
    fields: list[str]


class Report(BaseModel):
    investigation_id: str
    status: Literal["healthy", "intervention_supported", "inconclusive"]
    evidence_level: Literal["E1", "E2", "E3"]
    summary: str
    original: Run
    dependencies: list[Edge]
    failure_step: str | None
    upstream_steps: list[str]
    hypotheses: list[Hypothesis]
    experiments: list[Experiment]
    supported_interventions: list[tuple[str, ...]]


class InvestigationState(TypedDict, total=False):
    original: Run
    failure_step: str | None
    upstream_steps: list[str]
    hypotheses: list[Hypothesis]
    pending: list[tuple[str, ...]]
    experiments: list[Experiment]
    supported: list[tuple[str, ...]]
    report: Report


def _observed(fault_name: str, event: Event) -> bool:
    if fault_name == "budget_loss":
        change = event.changes.get("budget")
        return change is not None and change.before.value is not None and change.after.value is None
    if fault_name == "wrong_query":
        return any(call.arguments.get("category") != event.reads["category"].value for call in event.tools)
    if fault_name == "unbounded_ranking":
        ranking = event.writes.get("ranking_enforced")
        return ranking is not None and ranking.value is False

    terminated = event.writes.get("terminated_early")
    return terminated is not None and terminated.value is True


def generate_hypotheses(run: Run, upstream_steps: list[str]) -> list[Hypothesis]:
    proximity = {step: index + 1 for index, step in enumerate(upstream_steps)}
    candidates = [
        Hypothesis(
            intervention=fault.intervention, event_id=event.id, category=fault.category,
            observation=fault.explanation, priority=proximity[event.id], evidence_run_id=run.run_id
        )
        for event in run.events if event.id in proximity
        for name, fault in FAULTS.items()
        if event.node == fault.node and _observed(name, event)
    ]
    return sorted(candidates, key=lambda candidate: -candidate.priority)


def _is_minimal(candidate: tuple[str, ...], experiments: list[Experiment]) -> bool:
    failed = {
        frozenset(experiment.interventions) for experiment in experiments if experiment.status == "failed"
    }
    return all(
        frozenset(subset) in failed
        for size in range(len(candidate))
        for subset in combinations(candidate, size)
    )


def investigate(
    budget: int = 60000, faults: tuple[str, ...] = DEMO_FAULTS, max_experiments: int = 16
) -> Report:
    if not 0 <= max_experiments <= 16:
        raise ValueError("Experiment budget must be between 0 and 16")
    workflow = ShoppingWorkflow(faults)
    original = workflow.record(budget)
    dependency_graph = build_dependencies(original)

    def detect(state: InvestigationState) -> dict:
        if state["original"].outcome["passed"]:
            return {"failure_step": None}
        return {"failure_step": original.events[-1].id}

    def analyse(state: InvestigationState) -> dict:
        return {"upstream_steps": backward_slice(dependency_graph, state["failure_step"])}

    def hypothesise(state: InvestigationState) -> dict:
        return {"hypotheses": generate_hypotheses(original, state["upstream_steps"])}

    def candidate_sets(
        hypotheses: list[Hypothesis], experiments: list[Experiment], supported: list[tuple[str, ...]]
    ) -> list[tuple[str, ...]]:
        candidate_ids = [candidate.intervention for candidate in hypotheses]
        attempted = {frozenset(experiment.interventions) for experiment in experiments}
        return [
            interventions
            for size in range(len(candidate_ids) + 1)
            for interventions in combinations(candidate_ids, size)
            if frozenset(interventions) not in attempted
            and not any(set(passing).issubset(interventions) for passing in supported)
        ]

    def plan(state: InvestigationState) -> dict:
        return {"pending": candidate_sets(state["hypotheses"], [], [])}

    def replay(state: InvestigationState) -> dict:
        interventions, *remaining = state["pending"]
        try:
            run = workflow.replay(interventions)
            result = Experiment(
                interventions=interventions, status="passed" if run.outcome["passed"] else "failed", run=run
            )
        except ReplayUnavailable as error:
            result = Experiment(interventions=interventions, status="unavailable", detail=str(error))
        return {"experiments": [*state["experiments"], result], "pending": remaining}

    def verify(state: InvestigationState) -> dict:
        experiments = state["experiments"]
        latest = experiments[-1]
        hypotheses = state["hypotheses"]
        if latest.status == "failed" and latest.interventions and latest.run is not None:
            # A failed alternative can expose a downstream fault masked in the original run.
            full_replay = latest.run.model_copy(update={"events": [original.events[0], *latest.run.events]})
            graph = build_dependencies(full_replay)
            upstream = backward_slice(graph, full_replay.events[-1].id)
            known = {hypothesis.intervention for hypothesis in hypotheses}
            hypotheses = [
                *hypotheses,
                *(candidate for candidate in generate_hypotheses(full_replay, upstream)
                  if candidate.intervention not in known),
            ]

        supported = [
            experiment.interventions for experiment in experiments
            if experiment.status == "passed" and experiment.interventions
            and _is_minimal(experiment.interventions, experiments)
        ]
        return {
            "hypotheses": hypotheses,
            "supported": supported,
            "pending": candidate_sets(hypotheses, experiments, supported),
        }

    def next_experiment(state: InvestigationState) -> str:
        experiments = state["experiments"]
        if experiments and experiments[0].status != "failed":
            return "report"
        return "replay" if state["pending"] and len(experiments) < max_experiments else "report"

    def report_result(state: InvestigationState) -> dict:
        experiments = state["experiments"]
        supported = state["supported"]
        if state["failure_step"] is None:
            status, level, summary = "healthy", "E1", "The recorded run met its objective."
        elif supported:
            status, level, summary = (
                "intervention_supported", "E3",
                "The control reproduced the failure. Each listed correction set passed, and every proper subset failed.",
            )
        elif experiments and experiments[0].status == "failed":
            status, level, summary = (
                "inconclusive", "E2",
                "The control reproduced the failure. The attempted experiments established no minimal correction set.",
            )
        else:
            status, level, summary = (
                "inconclusive", "E1", "The recorded failure has no matching control replay in this investigation.",
            )
        return {"report": Report(
            investigation_id=uuid4().hex,
            status=status, evidence_level=level, summary=summary, original=original,
            dependencies=[
                Edge(source=source, target=target, fields=data["fields"])
                for source, target, data in dependency_graph.edges(data=True)
            ],
            failure_step=state["failure_step"], upstream_steps=state["upstream_steps"],
            hypotheses=state["hypotheses"], experiments=experiments, supported_interventions=supported,
        )}

    builder = StateGraph(InvestigationState)
    for name, task in (
        ("detect", detect), ("analyse", analyse), ("hypothesise", hypothesise), ("plan", plan),
        ("replay", replay), ("verify", verify), ("report", report_result),
    ):
        builder.add_node(name, task)
    builder.add_edge(START, "detect")
    builder.add_conditional_edges("detect", lambda state: "analyse" if state["failure_step"] else "report",
                                  {"analyse": "analyse", "report": "report"})
    builder.add_edge("analyse", "hypothesise")
    builder.add_edge("hypothesise", "plan")
    builder.add_conditional_edges("plan", next_experiment, {"replay": "replay", "report": "report"})
    builder.add_edge("replay", "verify")
    builder.add_conditional_edges("verify", next_experiment, {"replay": "replay", "report": "report"})
    builder.add_edge("report", END)

    result = builder.compile().invoke({
        "original": original, "upstream_steps": [], "hypotheses": [],
        "experiments": [], "supported": [],
    }, {"recursion_limit": 2 * max_experiments + 8})
    return result["report"]


def export_regression(report: Report, budget: int, faults: tuple[str, ...]) -> str:
    if not report.supported_interventions:
        raise ValueError("A supported intervention is required to export a regression test")
    return f'''"""Regression test generated from TraceFork investigation {report.investigation_id}."""

import pytest

from agent_autopsy.shopping import ShoppingWorkflow


@pytest.mark.parametrize("interventions", {report.supported_interventions!r})
def test_shopping_regression(interventions):
    workflow = ShoppingWorkflow(faults={faults!r})
    original = workflow.record(budget={budget!r})
    assert not original.outcome["passed"]
    assert workflow.replay().outcome == original.outcome

    corrected = ShoppingWorkflow(faults={faults!r}).record(budget={budget!r}, interventions=interventions)
    assert corrected.outcome["passed"], corrected.outcome["violations"]
    recommendation = corrected.outcome["recommendation"]
    assert recommendation is not None
    assert recommendation["category"] == "laptop"
    assert recommendation["price"] <= {budget!r}
'''
