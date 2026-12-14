from itertools import combinations
from statistics import mean
from time import perf_counter

from .investigation import generate_hypotheses, investigate
from .shopping import FAULTS, ShoppingWorkflow


def _subsets(values: tuple[str, ...]):
    return (
        subset for size in range(len(values) + 1)
        for subset in combinations(values, size)
    )


def _expected_causes(faults: tuple[str, ...], budget: int) -> tuple[bool, set[str]]:
    """Reference trials start from fresh inputs and use the injected fault labels."""
    workflow = ShoppingWorkflow(faults)
    original = workflow.record(budget)
    if original.outcome["passed"]:
        return False, set()

    injected = tuple(FAULTS[fault].intervention for fault in faults)
    successful: list[set[str]] = []
    for correction in _subsets(injected):
        if not correction or any(passing.issubset(correction) for passing in successful):
            continue
        if workflow.record(budget, correction).outcome["passed"]:
            successful.append(set(correction))
    return True, set().union(*successful)


def evaluate() -> dict:
    results = {
        "validator_only": [],
        "trace_rules": [],
        "dependency_rules": [],
        "dependency_rules_and_replay": [],
    }
    controls = repairs = failures = false_accusations = healthy = 0
    timing = []
    for faults in _subsets(tuple(FAULTS)):
        for budget in (39000, 42000, 50000, 54000, 55000, 60000, 74000, 80000):
            failed, expected = _expected_causes(faults, budget)
            started = perf_counter()
            report = investigate(budget, faults)
            timing.append((perf_counter() - started) * 1000)
            trace_candidates = generate_hypotheses(report.original, [event.id for event in report.original.events], FAULTS)
            graph_candidates = [
                candidate for candidate in report.hypotheses
                if candidate.evidence_run_id == report.original.run_id
            ]
            predictions = {
                "validator_only": set(),
                "trace_rules": {candidate.intervention for candidate in trace_candidates},
                "dependency_rules": {candidate.intervention for candidate in graph_candidates},
                "dependency_rules_and_replay": set().union(*map(set, report.supported_interventions)),
            }

            if failed:
                failures += 1
                experiments = report.experiments
                controls += bool(experiments and experiments[0].status == "failed")
                repairs += bool(report.supported_interventions)
                for method, prediction in predictions.items():
                    results[method].append(prediction == expected)
            else:
                healthy += 1
                false_accusations += report.status != "healthy"

    return {
        "design": "All subsets of four injected faults across eight feasible laptop budgets, with fresh-run oracle trials",
        "scenarios": healthy + failures,
        "healthy": healthy,
        "failed": failures,
        "exact_cause_set_accuracy_on_failed_cases": {
            method: {"correct": sum(matches), "total": len(matches), "rate": mean(matches)}
            for method, matches in results.items()
        },
        "healthy_false_accusations": false_accusations,
        "reproduced_failures": controls,
        "failures_with_a_verified_correction": repairs,
        "mean_investigation_ms": round(mean(timing), 2),
    }


def evaluate_workflows() -> dict:
    """Compare trace-only attribution and replay against hand-labeled fixture cases."""
    from .demos import DemoRequest
    from .investigation import investigate_workflow

    cases = [
        ("lost_budget", "shopping", {}, ("budget_loss",), ("restore_budget",)),
        ("joint_budget", "shopping", {}, None, ("restore_budget", "enforce_ranking_budget")),
        ("wrong_catalog", "shopping", {}, ("wrong_query",), ("correct_search_category",)),
        ("masked_ranking", "shopping", {}, ("early_stop", "unbounded_ranking"),
         ("complete_ranking", "enforce_ranking_budget")),
        ("healthy_shopping", "shopping", {}, (), None),
        ("no_affordable_product", "shopping", {"budget": 1}, (), ()),
        ("lost_start", "scheduling", {}, ("lost_start_time",), ("restore_start_time",)),
        ("joint_scheduling", "scheduling", {}, None, ("restore_start_time", "enforce_start_time")),
        ("healthy_scheduling", "scheduling", {"start_after": "15:30"}, (), None),
        ("no_meeting_slot", "scheduling", {"start_after": "17:00"}, None, ()),
        ("lost_approval", "refunds", {}, ("lost_approval",), ("preserve_approval",)),
        ("skipped_guard", "refunds", {}, ("skipped_guard",), ("enforce_approval",)),
        ("joint_refund", "refunds", {}, None, ("preserve_approval", "enforce_approval")),
        ("refund_at_threshold", "refunds", {"amount": 5000}, None, None),
        ("approved_refund", "refunds", {"approved": True}, None, None),
    ]
    details = []
    for name, workflow_name, inputs, faults, expected in cases:
        request = DemoRequest(workflow=workflow_name, inputs=inputs, faults=faults)
        workflow = request.make_workflow()
        report = investigate_workflow(workflow, request.input_values())
        candidates = generate_hypotheses(report.original, [event.id for event in report.original.events], workflow.rules)
        attributed = set().union(*map(set, report.supported_interventions))
        expected_status = (
            "healthy" if expected is None else "intervention_supported" if expected else "inconclusive"
        )
        details.append({
            "case": name, "workflow": workflow_name, "expected_status": expected_status,
            "actual_status": report.status, "trace_candidates": sorted(candidate.intervention for candidate in candidates),
            "verified_interventions": sorted(attributed), "expected_interventions": sorted(expected or ()),
        })

    repairable = [case for case in details if case["expected_status"] == "intervention_supported"]
    return {
        "design": "Hand-labeled local fixtures with healthy, repairable, and infeasible requests",
        "scenarios": len(details),
        "healthy_false_accusations": sum(
            case["expected_status"] == "healthy" and case["actual_status"] != "healthy" for case in details
        ),
        "correct_abstentions": sum(
            case["expected_status"] == case["actual_status"] == "inconclusive" for case in details
        ),
        "total_expected_abstentions": sum(case["expected_status"] == "inconclusive" for case in details),
        "exact_correction_sets": {
            "repairable_cases": len(repairable),
            "trace_only": sum(case["trace_candidates"] == case["expected_interventions"] for case in repairable),
            "with_replay": sum(case["verified_interventions"] == case["expected_interventions"] for case in repairable),
        },
        "cases": details,
    }
