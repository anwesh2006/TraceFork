
import pytest
from fastapi.testclient import TestClient

from agent_autopsy.api import app
from agent_autopsy.dependencies import backward_slice, build_dependencies
from agent_autopsy.investigation import export_regression, investigate
from agent_autopsy.replay import ReplayContext, ReplayUnavailable, Tape
from agent_autopsy.shopping import DEMO_FAULTS, ShoppingWorkflow
from agent_autopsy.tracing import ToolCall


def test_joint_intervention_needs_both_corrections():
    report = investigate()
    assert report.status == "intervention_supported"
    assert report.evidence_level == "E3"
    assert report.original.outcome["recommendation"]["price"] == 75000
    assert set(report.supported_interventions[0]) == {"restore_budget", "enforce_ranking_budget"}
    assert [experiment.status for experiment in report.experiments] == ["failed", "failed", "failed", "passed"]
    corrected = report.experiments[-1].run
    assert corrected.outcome["recommendation"]["price"] == 55000
    assert corrected.original_run_id == report.original.run_id
    assert corrected.run_id != corrected.original_run_id


def test_branch_replays_from_original_checkpoint_and_preserves_original_run():
    workflow = ShoppingWorkflow()
    original = workflow.record()
    saved = original.model_dump_json()
    alternative = workflow.replay(("restore_budget", "enforce_ranking_budget"))
    control = workflow.replay()
    assert original.model_dump_json() == saved
    assert control.outcome == original.outcome
    assert control.forked_from_checkpoint_id == alternative.forked_from_checkpoint_id == original.events[1].checkpoint_id
    assert control.events[1].checkpoint_id != alternative.events[1].checkpoint_id
    assert control.events[0].tools[0].source == "recorded"


def test_tool_input_change_uses_fixture_simulation():
    report = investigate(faults=("wrong_query",))
    control, corrected = report.experiments
    assert control.run.events[0].tools[0].source == "recorded"
    call = corrected.run.events[0].tools[0]
    assert call.arguments == {"category": "laptop"}
    assert call.source == "simulation"
    assert corrected.status == "passed"


def test_strict_tape_refuses_stale_and_unavailable_results():
    recording = ToolCall(name="catalog", arguments={"category": "audio"}, result=[1], source="fixture")
    context = ReplayContext()
    with pytest.raises(ReplayUnavailable):
        Tape((recording,), "control").call(context, "catalog", {"category": "laptop"}, lambda **_: [])
    with pytest.raises(ReplayUnavailable):
        Tape((recording,), "counterfactual").call(context, "catalog", {"category": "laptop"}, None)
    assert not context.pending_tools


def test_masked_fault_is_attributed_to_new_replay_evidence():
    report = investigate(faults=("early_stop", "unbounded_ranking"))
    assert report.status == "intervention_supported"
    candidate = next(h for h in report.hypotheses if h.intervention == "enforce_ranking_budget")
    assert candidate.evidence_run_id != report.original.run_id
    assert any(
        trial.run and trial.run.run_id == candidate.evidence_run_id and trial.status == "failed"
        for trial in report.experiments
    )
    assert report.supported_interventions == [("complete_ranking", "enforce_ranking_budget")]


@pytest.mark.parametrize("max_experiments,level", [(0, "E1"), (1, "E2"), (3, "E2")])
def test_experiment_budget_preserves_abstention(max_experiments, level):
    report = investigate(max_experiments=max_experiments)
    assert report.status == "inconclusive"
    assert report.evidence_level == level
    assert len(report.experiments) == max_experiments
    assert not report.supported_interventions


def test_healthy_run_skips_experiments():
    report = investigate(faults=())
    assert report.status == "healthy"
    assert not report.experiments
    assert not report.hypotheses


def test_impossible_budget_remains_inconclusive():
    report = investigate(budget=100, faults=())
    assert report.status == "inconclusive"
    assert report.original.outcome["violations"] == ["missing_recommendation"]


def test_backward_slice_uses_last_writer_and_event_success_is_independent():
    run = ShoppingWorkflow().record()
    graph = build_dependencies(run)
    handoff, rank, validator = run.events[-3:]
    assert graph[handoff.id][rank.id]["fields"] == ["budget"]
    assert handoff.id in backward_slice(graph, validator.id)
    assert handoff.status == validator.status == "success"
    assert not run.outcome["passed"]


def test_generated_regression_runs():
    report = investigate()
    namespace = {}
    exec(export_regression(report, 60000, DEMO_FAULTS), namespace)
    namespace["test_shopping_regression"](report.supported_interventions[0])


def test_api_persists_report_and_exports_bound_regression(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_AUTOPSY_DB", str(tmp_path / "reports.sqlite3"))
    with TestClient(app) as client:
        assert client.get("/").status_code == 200
        assert client.get("/static/dashboard.js").status_code == 200
        response = client.post("/v1/investigations", json={})
        assert response.status_code == 200
        payload = response.json()
        report_url = "/v1/investigations/" + payload["investigation_id"]
        assert client.get(report_url).json() == payload
        exported = client.get(report_url + "/regression")
        assert exported.status_code == 200
        assert payload["investigation_id"] in exported.text
        assert client.get("/v1/investigations/unknown").status_code == 404
        assert client.post("/v1/investigations", json={"faults": ["early_stop", "early_stop"]}).status_code == 422
        healthy = client.post("/v1/investigations", json={"faults": []}).json()
        assert client.get("/v1/investigations/" + healthy["investigation_id"] + "/regression").status_code == 409
        assert (tmp_path / "reports.sqlite3").is_file()
