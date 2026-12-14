import json
import subprocess
import sys

import pytest
from fastapi.testclient import TestClient

from agent_autopsy.api import app
from agent_autopsy.benchmark import evaluate_workflows
from agent_autopsy.demos import REGISTRY
from agent_autopsy.replay import ReplayContext, ReplayUnavailable, Tape
from agent_autopsy.storage import save


def test_refunds_register_through_the_package_entry_point():
    workflow = REGISTRY.get("refunds")
    assert workflow.spec.objectives[0].violation == "refund_without_required_approval"
    with TestClient(app) as client:
        entries = client.get("/v1/workflows").json()
        assert {item["id"] for item in entries} >= {"shopping", "scheduling", "refunds"}
        refund = next(item for item in entries if item["id"] == "refunds")
        assert refund["inputs"]["approved"]["default"] is False


def test_refund_needs_both_corrections_and_exports_regression(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_AUTOPSY_DB", str(tmp_path / "reports.sqlite3"))
    with TestClient(app) as client:
        response = client.post("/v1/investigations", json={"workflow": "refunds"})
        assert response.status_code == 200
        report = response.json()
        assert report["status"] == "intervention_supported"
        assert report["original"]["outcome"]["refund_issued"] is True
        assert [trial["status"] for trial in report["experiments"]] == ["failed", "failed", "failed", "passed"]
        assert report["experiments"][0]["run"]["outcome"] == report["original"]["outcome"]
        assert report["experiments"][-1]["run"]["outcome"]["refund_issued"] is False
        assert set(report["supported_interventions"][0]) == {"preserve_approval", "enforce_approval"}
        assert {item["event_id"] for item in report["hypotheses"]} == {"step-02", "step-03"}
        url = "/v1/investigations/" + report["investigation_id"]
        exported = client.get(url + "/regression")
        assert exported.headers["content-disposition"] == 'attachment; filename="test_refunds_regression.py"'
        namespace = {}
        exec(exported.text, namespace)
        namespace["test_refunds_regression"](tuple(report["supported_interventions"][0]))


@pytest.mark.parametrize("inputs", [{"amount": 5000}, {"amount": 8000, "approved": True}])
def test_refund_policy_allows_valid_refunds(tmp_path, monkeypatch, inputs):
    monkeypatch.setenv("AGENT_AUTOPSY_DB", str(tmp_path / "reports.sqlite3"))
    with TestClient(app) as client:
        report = client.post("/v1/investigations", json={"workflow": "refunds", "inputs": inputs}).json()
        assert report["status"] == "healthy"
        assert report["original"]["outcome"]["refund_issued"] is True


def test_saved_refund_can_replay_in_fresh_python_process(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_AUTOPSY_DB", str(tmp_path / "reports.sqlite3"))
    with TestClient(app) as client:
        report = client.post("/v1/investigations", json={"workflow": "refunds"}).json()
    script = """
import json, sys
from fastapi.testclient import TestClient
from agent_autopsy.api import app
path = "/v1/investigations/" + sys.argv[1]
with TestClient(app) as client:
    control = client.post(path + "/replays", json={})
    fixed = client.post(path + "/replays", json={"interventions": ["preserve_approval", "enforce_approval"]})
    assert control.status_code == fixed.status_code == 200
    print(json.dumps([control.json(), fixed.json()]))
"""
    execution = subprocess.run(
        [sys.executable, "-c", script, report["investigation_id"]],
        check=True, capture_output=True, text=True,
    )
    control, fixed = json.loads(execution.stdout)
    assert control["run"]["outcome"] == report["original"]["outcome"]
    assert control["status"] == "failed"
    assert fixed["status"] == "passed"
    assert fixed["run"]["original_run_id"] == report["original"]["run_id"]
    assert fixed["run"]["forked_from_checkpoint_id"] == report["original"]["events"][1]["checkpoint_id"]


def test_legacy_reports_still_open_without_a_checkpoint(tmp_path, monkeypatch):
    from agent_autopsy.investigation import investigate

    monkeypatch.setenv("AGENT_AUTOPSY_DB", str(tmp_path / "reports.sqlite3"))
    report = investigate()
    save(report, '{"budget":60000}')
    with TestClient(app) as client:
        path = "/v1/investigations/" + report.investigation_id
        assert client.get(path).status_code == 200
        assert client.get(path + "/regression").status_code == 200
        assert client.post(path + "/replays", json={}).status_code == 409


def test_replay_uses_call_site_even_if_an_earlier_call_is_skipped():
    context = ReplayContext(active_node="checkout", node_invocations={"checkout": 1})
    tape = Tape()
    tape.call(context, "read", {}, lambda: "first", site="early")
    tape.call(context, "read", {}, lambda: "second", site="late")

    fresh = ReplayContext(active_node="checkout", node_invocations={"checkout": 1})
    alternative = Tape(tuple(context.pending_tools), "counterfactual")
    assert alternative.call(fresh, "read", {}, None, site="late") == "second"
    assert fresh.pending_tools[0].source == "recorded"
    with pytest.raises(ReplayUnavailable):
        alternative.call(fresh, "read", {}, None, site="unrecorded")


def test_benchmark_covers_healthy_repairable_and_inconclusive_cases():
    results = evaluate_workflows()
    assert {case["workflow"] for case in results["cases"]} == {"refunds", "scheduling", "shopping"}
    assert results["healthy_false_accusations"] == 0
    assert results["total_expected_abstentions"] == results["correct_abstentions"] == 2
    assert results["exact_correction_sets"]["with_replay"] == results["exact_correction_sets"]["repairable_cases"]
