# TraceFork

TraceFork investigates semantic failures in a LangGraph workflow by recording execution, tracing where values came from, and testing corrections from a checkpoint. The project includes shopping, scheduling, and refund agents with offline fixtures, a Python SDK, a FastAPI dashboard and a synthetic benchmark. It runs locally with zero model calls.

## Run it

The Python package is `agent-autopsy` and the command is `autopsy`.

Requires Python 3.11 or newer.

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install ".[test]"
autopsy serve
```

Open [the dashboard](http://127.0.0.1:8000). The shopping investigation runs on load. Choose an agent under **Agent workflow** and select **Run investigation**. Bookmark the investigation URL to reopen it. In the trace selector, choose the original run for a control or an existing trial to repeat its interventions, then select **Replay from saved checkpoint**. Select a step to inspect its state changes and upstream data dependencies. Use the run selector to compare recorded execution with a control or a counterfactual. The dashboard can export a pytest regression test tied to the saved investigation.

The CLI provides the same investigation engine:

```bash
autopsy demo --regression test_shopping_regression.py > report.json
autopsy demo --workflow scheduling --start-after 15:00 --regression test_scheduling_regression.py
python -m pytest -q test_shopping_regression.py test_scheduling_regression.py
autopsy demo --workflow refunds --inputs '{"amount":8000,"approved":false}'
autopsy bench --suite multi-workflow
```

Use repeated `--fault` arguments to choose injected defects for the selected workflow, `--healthy` for a clean run, and `--max-experiments 1` to budget for just the control. The CLI regression export requires a new output path.

## What the default demo proves

The objective is to recommend a laptop within ₹60,000. The original run returns a ₹75,000 laptop. The trace shows the handoff clearing the budget and the recommender ranking products without enforcing it.

| Trial | Result | Recommendation |
| --- | --- | --- |
| Recorded execution | Budget exceeded | ₹75,000 |
| Control replay | Budget exceeded | ₹75,000 |
| Restore budget | Budget exceeded | ₹75,000 |
| Enforce budget in ranking | Budget exceeded | ₹75,000 |
| Both corrections | Objective met | ₹55,000 |

All proper subsets of the combined correction fail in this fixture. The report labels that result **E3**, meaning intervention-supported. If the control reproduces the failure but testing stops before a minimal correction is established, the report remains **E2**, reproduced and inconclusive. **E1** records the observed outcome when no matching control ran.

## Scheduling demo

The request allows meetings from **15:00** onwards. The original run selects **14:00**. The handoff cleared the earliest start and slot selection skipped its time check. Restoring the time alone or enabling the check alone still selects 14:00. Applying both corrections selects **15:00** and earns E3. With an earliest start after 16:00, the fixture has no valid slot and the investigation returns an inconclusive report.

## Refund demo

The policy requires approval for refunds above ₹5,000. The default fixture issues a simulated ₹8,000 refund without approval. The handoff discarded the approval status and the refund step skipped its guard. Only the combination of preserving the status and enforcing the guard holds the refund. Approved refunds and refunds at or below the threshold can proceed. This fixture uses a local tool simulator.

## Register a workflow

1. Define the workflow's inputs, defaults, result display, fault labels, candidate intervention IDs and workflow version in JSON. See the [refund spec](src/agent_autopsy/specs/refunds.json). JSON objectives support conditional field comparisons. Custom objectives can run in the adapter's validation node.
2. Implement a trusted local `LocalWorkflow` adapter. Declare sequential nodes, their state reads, the checkpoint before the first intervention, deterministic tool fixtures and evidence predicates. `record(**inputs, interventions=...)` records a fresh run, and `regression_assertions(**inputs)` returns the objective assertions for the generated pytest file. See the [refund adapter](src/agent_autopsy/refunds.py).
3. Publish a Python entry point in the `tracefork.workflows` group. Its callable returns a `(WorkflowSpec, adapter_class)` pair. Install the plugin in the same Python environment as TraceFork. The registry exposes it through the CLI, API and dashboard.

```toml
[project.entry-points."tracefork.workflows"]
my_workflow = "my_plugin:registration"
```

Run the registered workflow with `autopsy demo --workflow my_workflow --inputs '{"name":"value"}'`. Include the JSON spec in the plugin package and increment its version when replay behavior or checkpoint state changes.

## How it works

- **Instrumentation.** Register mapping-state nodes with `instrument_node(name, function, reads=(...))` and pass a fresh `TraceContext` through LangGraph runtime context. Synchronous nodes return their state updates. Trace events record declared reads, returned writes, state diffs, timing and fixture tool calls. The shared adapter links node invocations to the corresponding checkpoint and records the replay's source checkpoint.
- **Dependencies.** NetworkX links each declared field read to its last writer and computes a backward slice from the validation event. The MVP adapter supports sequential synchronous nodes with plain state updates. Parallel nodes, reducers and dynamically inferred reads require additional adapter work.
- **Investigation.** A second LangGraph workflow detects the failure, slices its dependencies, generates rule-based hypotheses, chooses intervention sets and validates replay outcomes. Failed alternatives can expose previously masked faults and supply their own evidence. The search checks proper subsets before claiming a minimal set and stops at its experiment budget.
- **Controlled replay.** A LangGraph checkpoint resumes the recorded prefix. The control compares the suffix's tool calls, state inputs and writes, and final outcome. A counterfactual reuses recorded tool results when the node invocation, tool call site, occurrence, operation and canonical inputs match. Give separate call sites distinct `site` names when a node makes optional calls to the same tool. A registered simulator handles changed inputs. A missing fixture or mismatched control results in abstention. LangGraph re-executes nodes after the selected checkpoint. [LangGraph time-travel documentation](https://docs.langchain.com/oss/python/langgraph/use-time-travel)
- **Saved replay.** The API stores the report, tool recordings, workflow version and selected checkpoint state in SQLite at `.autopsy/reports.sqlite3`. Set `AGENT_AUTOPSY_DB` to use a different path. A saved replay restores the state onto a fresh LangGraph thread and runs a matched control before trying interventions. Reports created before checkpoint storage can still be opened and exported.
- **Regression export.** The generated fixture test reproduces the original failure and exercises the correction in a fresh run against the original objective. The export uses the selected workflow's registered interventions and checks its objective.

The built-in fixtures use deterministic, synthetic data. Use trusted installed adapters with sequential, synchronous LangGraph workflows and JSON-compatible state. Saved replay restores a completed investigation's checkpoint. Automatic recovery of an in-progress investigation, parallel graph execution, live tool calls and production redaction remain outside this release.

## Benchmark

`autopsy bench` enumerates all subsets of four injected faults across eight feasible budgets. The reference labels come from fresh executions of the injected fixture and its registered corrections. For each failed run, the comparison checks the exact set of corrections across all reference minimal passing sets.

| Method | Correct exact sets |
| --- | ---: |
| Validator only | 0 / 117 |
| Flat trace rules | 82 / 117 |
| Dependency rules | 82 / 117 |
| Dependency rules and replay | 117 / 117 |

The [recorded benchmark output](benchmarks/shopping-fixture.json) reproduced all 117 failures and left all 11 healthy runs unflagged. The validator-only method reports symptoms and therefore emits no root-cause sets. The benchmark shares a workflow, catalog and correction vocabulary between the reference and investigator. The scores apply to this fixture. External attribution, stochastic replay and LLM comparisons remain unmeasured.

`autopsy bench --suite multi-workflow` covers hand-labeled healthy, repairable and infeasible cases across all three workflows. The checked-in output records attribution with and without replay and the number of correctly unresolved cases. These results measure the local fixtures. [Multi-workflow benchmark output](benchmarks/multi-workflow.json)

## API

| Method and path | Use |
| --- | --- |
| `GET /v1/workflows` | List registered workflows and their input settings |
| `POST /v1/investigations` | Run a registered workflow with optional `inputs`, `faults`, and `max_experiments` |
| `POST /v1/investigations/{id}/replays` | Restore the saved checkpoint and replay the control or supplied `interventions` |
| `GET /v1/investigations/{id}` | Read a saved investigation |
| `GET /v1/investigations/{id}/regression` | Export the corresponding fixture regression test as Python |
| `GET /docs` | OpenAPI explorer |

The development server listens on localhost. A multi-user deployment needs access controls and separate replay workers.
