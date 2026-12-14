import pytest
from fastapi.testclient import TestClient

from agent_autopsy.api import app
from agent_autopsy.investigation import investigate_workflow
from agent_autopsy.scheduling import SchedulingWorkflow


def test_scheduling_replays_constraint_loss_and_skipped_validation():
    report = investigate_workflow(SchedulingWorkflow(), "15:00")

    assert report.workflow == "scheduling"
    assert report.evidence_level == "E3"
    assert report.original.outcome["meeting_start"] == "14:00"
    assert report.original.outcome["violations"] == ["meeting_too_early"]
    assert [trial.status for trial in report.experiments] == ["failed", "failed", "failed", "passed"]
    assert set(report.supported_interventions[0]) == {"restore_start_time", "enforce_start_time"}
    control, *_, corrected = report.experiments
    assert control.run.outcome == report.original.outcome
    assert corrected.run.outcome["meeting_start"] == "15:00"
    assert corrected.run.forked_from_checkpoint_id == report.original.events[1].checkpoint_id
    assert corrected.run.events[1].tools[0].source == "recorded"
    assert {hypothesis.event_id for hypothesis in report.hypotheses} == {"step-02", "step-04"}


def test_scheduling_abstains_when_no_slot_meets_the_request():
    report = investigate_workflow(SchedulingWorkflow(), "17:00")
    assert report.status == "inconclusive"
    assert report.evidence_level == "E2"
    assert not report.supported_interventions
    assert report.experiments[-1].run.outcome["violations"] == ["missing_meeting"]


def test_scheduling_accepts_a_healthy_workflow():
    report = investigate_workflow(SchedulingWorkflow(faults=()), "15:30")
    assert report.status == "healthy"
    assert report.original.outcome["meeting_start"] == "16:00"
    assert not report.experiments


def test_scheduling_api_exports_the_saved_regression(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_AUTOPSY_DB", str(tmp_path / "reports.sqlite3"))
    with TestClient(app) as client:
        response = client.post("/v1/investigations", json={"workflow": "scheduling", "start_after": "15:30"})
        assert response.status_code == 200
        report = response.json()
        url = "/v1/investigations/" + report["investigation_id"]
        assert client.get(url).json() == report
        regression = client.get(url + "/regression")
        assert regression.status_code == 200
        assert regression.headers["content-disposition"] == 'attachment; filename="test_scheduling_regression.py"'
        assert report["investigation_id"] in regression.text
        namespace = {}
        exec(regression.text, namespace)
        namespace["test_scheduling_regression"](tuple(report["supported_interventions"][0]))


@pytest.mark.parametrize("options", [
    {"workflow": "scheduling", "budget": 60000},
    {"workflow": "scheduling", "start_after": "24:00"},
    {"workflow": "scheduling", "faults": ["budget_loss"]},
    {"workflow": "shopping", "start_after": "15:00"},
])
def test_api_rejects_invalid_workflow_options(options):
    with TestClient(app) as client:
        assert client.post("/v1/investigations", json=options).status_code == 422
