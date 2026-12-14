# TraceFork

TraceFork investigates semantic failures in a LangGraph workflow by recording execution, tracing where values came from, and testing corrections from a checkpoint. The first release includes a shopping agent with an offline catalog, a Python SDK, a FastAPI dashboard and a synthetic benchmark. It runs locally with zero model calls.

## Run it

The Python package is `agent-autopsy` and the command is `autopsy`.

Requires Python 3.11 or newer.

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install ".[test]"
autopsy serve
```

Open [the dashboard](http://127.0.0.1:8000). The default investigation runs on load. Select a step to inspect its state changes and upstream data dependencies. Use the run selector to compare recorded execution with a control or a counterfactual. The dashboard can export a pytest regression test tied to the saved investigation.

The CLI provides the same investigation engine:

```bash
autopsy demo --regression test_shopping_regression.py > report.json
python -m pytest -q
autopsy bench
```

Use repeated `--fault` arguments to choose injected defects, `--healthy` for a clean run, and `--max-experiments 1` to budget for just the control. The CLI regression export requires a new output path.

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

## How it works

- **Instrumentation.** Register mapping-state nodes with `instrument_node(name, function, reads=(...))` and pass a fresh `TraceContext` through LangGraph runtime context. Synchronous nodes return their state updates. Trace events record declared reads, returned writes, state diffs, timing and fixture tool calls. The shopping adapter links node invocations to the corresponding checkpoint and records the replay's source checkpoint.
- **Dependencies.** NetworkX links each declared field read to its last writer and computes a backward slice from the validation event. The MVP adapter supports sequential synchronous nodes with plain state updates. Parallel nodes, reducers and dynamically inferred reads require additional adapter work.
- **Investigation.** A second LangGraph workflow detects the failure, slices its dependencies, generates rule-based hypotheses, chooses intervention sets and validates replay outcomes. Failed alternatives can expose previously masked faults and supply their own evidence. The search checks proper subsets before claiming a minimal set and stops at its experiment budget.
- **Controlled replay.** A LangGraph checkpoint resumes the recorded prefix. The control compares the suffix's tool calls, state inputs and writes, and final outcome. A counterfactual reuses recorded tool results only when the call position, operation and canonical inputs match. The registered catalog simulator handles changed inputs. A missing fixture or mismatched control results in abstention. LangGraph re-executes nodes after the selected checkpoint. [LangGraph time-travel documentation](https://docs.langchain.com/oss/python/langgraph/use-time-travel)
- **Results.** The API persists completed reports and request parameters in SQLite at `.autopsy/reports.sqlite3`. Set `AGENT_AUTOPSY_DB` to use a different path. LangGraph checkpoints stay in memory for the lifetime of one investigation.
- **Regression export.** The generated fixture test reproduces the original failure and exercises the correction in a fresh run against the original objective. The export uses the local shopping workflow's registered intervention functions.

The fixture is deterministic and contains synthetic data. This local MVP does not support arbitrary workflow uploads, live model or tool calls, sandboxed workers, or durable investigation resume. Treat the trace wrapper as a development API for trusted local code. It currently captures declared values without production redaction.

## Benchmark

`autopsy bench` enumerates all subsets of four injected faults across eight feasible budgets. The reference labels come from fresh executions of the injected fixture and its registered corrections. For each failed run, the comparison checks the exact set of corrections across all reference minimal passing sets.

| Method | Correct exact sets |
| --- | ---: |
| Validator only | 0 / 117 |
| Flat trace rules | 82 / 117 |
| Dependency rules | 82 / 117 |
| Dependency rules and replay | 117 / 117 |

The [recorded benchmark output](benchmarks/shopping-fixture.json) reproduced all 117 failures and left all 11 healthy runs unflagged. The validator-only method reports symptoms and therefore emits no root-cause sets. The benchmark shares a workflow, catalog and correction vocabulary between the reference and investigator. The scores apply to this fixture. External attribution, stochastic replay and LLM comparisons remain unmeasured.

## API

| Method and path | Use |
| --- | --- |
| `POST /v1/investigations` | Run a fixture investigation with optional `budget`, `faults` and `max_experiments` |
| `GET /v1/investigations/{id}` | Read a saved investigation |
| `GET /v1/investigations/{id}/regression` | Export the corresponding fixture regression test as Python |
| `GET /docs` | OpenAPI explorer |

The development server listens on localhost. A multi-user deployment needs access controls and separate replay workers.
