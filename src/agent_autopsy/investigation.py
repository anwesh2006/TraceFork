from itertools import combinations, islice
from typing import Literal, TypedDict
from uuid import uuid4

from langgraph.graph import END, START, StateGraph
from pydantic import BaseModel

from .dependencies import backward_slice, build_dependencies
from .replay import ReplayUnavailable
from .tracing import Run
from .workflow import Fault, LocalWorkflow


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
    workflow: str = "shopping"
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


def generate_hypotheses(run: Run, upstream_steps: list[str], rules: dict[str, Fault]) -> list[Hypothesis]:
    proximity = {step: index + 1 for index, step in enumerate(upstream_steps)}
    candidates = [
        Hypothesis(
            intervention=fault.intervention, event_id=event.id, category=fault.category,
            observation=fault.explanation, priority=proximity[event.id], evidence_run_id=run.run_id
        )
        for event in run.events if event.id in proximity
        for fault in rules.values()
        if event.node == fault.node and fault.observed(event)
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


def investigate_workflow(workflow: LocalWorkflow, input_value: int | str | dict, max_experiments: int = 16) -> Report:
    if not 0 <= max_experiments <= 16:
        raise ValueError("Experiment budget must be between 0 and 16")
    original = workflow.record(**input_value) if isinstance(input_value, dict) else workflow.record(input_value)
    dependency_graph = build_dependencies(original)

    def detect(state: InvestigationState) -> dict:
        if state["original"].outcome["passed"]:
            return {"failure_step": None}
        return {"failure_step": original.events[-1].id}

    def analyse(state: InvestigationState) -> dict:
        return {"upstream_steps": backward_slice(dependency_graph, state["failure_step"])}

    def hypothesise(state: InvestigationState) -> dict:
        return {"hypotheses": generate_hypotheses(original, state["upstream_steps"], workflow.rules)}

    def candidate_sets(
        hypotheses: list[Hypothesis], experiments: list[Experiment], supported: list[tuple[str, ...]]
    ) -> list[tuple[str, ...]]:
        candidate_ids = list(dict.fromkeys(candidate.intervention for candidate in hypotheses))
        attempted = {frozenset(experiment.interventions) for experiment in experiments}
        largest = max_experiments.bit_length() - 1
        candidates = (
            interventions
            for size in range(largest + 1)
            for interventions in combinations(candidate_ids, size)
            if frozenset(interventions) not in attempted
            and not any(set(passing).issubset(interventions) for passing in supported)
        )
        return list(islice(candidates, max_experiments - len(experiments)))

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
            start = next(
                index for index, event in enumerate(original.events)
                if event.checkpoint_id == latest.run.forked_from_checkpoint_id
            )
            prefix = original.events[:start]
            full_replay = latest.run.model_copy(update={"events": [*prefix, *latest.run.events]})
            graph = build_dependencies(full_replay)
            upstream = backward_slice(graph, full_replay.events[-1].id)
            known = {hypothesis.intervention for hypothesis in hypotheses}
            prefix_ids = {event.id for event in prefix}
            for candidate in generate_hypotheses(full_replay, upstream, workflow.rules):
                if candidate.intervention not in known:
                    if candidate.event_id in prefix_ids:
                        candidate.evidence_run_id = original.run_id
                    hypotheses = [*hypotheses, candidate]
                    known.add(candidate.intervention)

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
            investigation_id=uuid4().hex, workflow=workflow.name,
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


def investigate(
    budget: int = 60000, faults: tuple[str, ...] | None = None, max_experiments: int = 16
) -> Report:
    """Run the original shopping demo through the shared investigator."""
    from .shopping import ShoppingWorkflow

    workflow = ShoppingWorkflow(ShoppingWorkflow.default_faults if faults is None else faults)
    return investigate_workflow(workflow, budget, max_experiments)


def export_workflow_regression(report: Report, workflow: LocalWorkflow, input_value: int | str | dict) -> str:
    if not report.supported_interventions:
        raise ValueError("A supported intervention is required to export a regression test")
    adapter = type(workflow)
    invocation = f"{adapter.__name__}(faults={workflow.faults!r})"
    if isinstance(input_value, dict):
        arguments = f"**{input_value!r}"
        checks = workflow.regression_assertions(**input_value)
    else:
        arguments = repr(input_value)
        checks = workflow.regression_assertions(input_value)
    assertions = "\n".join(f"    {line}" for line in checks)
    return f'''"""Regression test generated from TraceFork investigation {report.investigation_id}."""

import pytest

from {adapter.__module__} import {adapter.__name__}


@pytest.mark.parametrize("interventions", {report.supported_interventions!r})
def test_{workflow.name}_regression(interventions):
    workflow = {invocation}
    original = workflow.record({arguments})
    assert not original.outcome["passed"]
    assert workflow.replay().outcome == original.outcome

    corrected = {invocation}.record({arguments}, interventions=interventions)
    assert corrected.outcome["passed"], corrected.outcome["violations"]
{assertions}
'''


def export_regression(report: Report, budget: int, faults: tuple[str, ...]) -> str:
    """Export a regression for the original shopping demo."""
    from .shopping import ShoppingWorkflow

    return export_workflow_regression(report, ShoppingWorkflow(faults), budget)
