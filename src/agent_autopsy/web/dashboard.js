const get = (id) => document.getElementById(id);
const label = (value) => value.replaceAll("_", " ");
const money = new Intl.NumberFormat("en-IN", { style: "currency", currency: "INR", maximumFractionDigits: 0 });
const formatProduct = (product) => product ? money.format(product.price) : "—";
const form = get("fixture");
const feedback = get("feedback");
let report;
let traces;

const nodes = {
  extract: "Extract requirements",
  search: "Search catalog",
  handoff: "Transfer state",
  rank: "Rank products",
  validate: "Validate outcome",
};
const fixes = {
  restore_budget: "Restore budget",
  enforce_ranking_budget: "Enforce budget in ranking",
  correct_search_category: "Correct search category",
  complete_ranking: "Complete ranking",
};

function element(tag, content) {
  const node = document.createElement(tag);
  node.textContent = content;
  return node;
}

function showTrace(eventId) {
  const run = traces.get(get("trace-source").value);
  const active = run.events.find((event) => event.id === eventId) ?? run.events[0];
  get("steps").replaceChildren(...run.events.map((event) => {
    const button = element("button", "");
    button.type = "button";
    button.append(element("small", event.id.slice(-2)), document.createTextNode(nodes[event.node]));
    button.setAttribute("aria-pressed", String(event.id === active.id));
    button.addEventListener("click", () => {
      showTrace(event.id);
      get("steps").querySelector('[aria-pressed="true"]').focus();
    });
    return button;
  }));
  get("event-title").textContent = nodes[active.node];
  const edges = run === report.original ? report.dependencies.filter((edge) => edge.target === active.id) : [];
  get("event-deps").textContent = edges.length
    ? edges.map((edge) => edge.source + " → " + edge.fields.map(label).join(", ")).join(" · ")
    : active.id + " · " + active.duration_ms + " ms";
  get("event-detail").textContent = JSON.stringify({
    checkpoint: active.checkpoint_id,
    state_changes: active.changes,
    reads: active.reads,
    ...(active.tools.length ? { tools: active.tools } : {}),
  }, null, 2);
}

function render(data) {
  report = data;
  const correction = report.experiments.find((trial) =>
    report.supported_interventions.some((group) => JSON.stringify(group) === JSON.stringify(trial.interventions)));
  get("run-id").textContent = "Run " + report.original.run_id.slice(0, 8);
  const outcome = get("status");
  outcome.textContent = report.evidence_level + " · " + label(report.status);
  outcome.className = "badge " + (report.status === "inconclusive" ? "bad" : "good");
  get("summary").textContent = report.summary;
  get("original").textContent = formatProduct(report.original.outcome.recommendation);
  get("fixed").textContent = formatProduct(correction?.run?.outcome.recommendation);
  get("experiments-count").textContent = report.experiments.length;
  get("download").hidden = !correction;
  traces = new Map([[report.original.run_id, report.original]]);
  const options = [new Option("Original", report.original.run_id)];
  const rows = report.experiments.map((trial) => {
    const title = trial.interventions.map((fix) => fixes[fix]).join(" + ") || "Control";
    if (trial.run) {
      traces.set(trial.run.run_id, trial.run);
      options.push(new Option(title, trial.run.run_id));
    }
    const row = document.createElement("tr");
    const status = element("td", trial.status);
    status.className = trial.status === "passed" ? "good" : "bad";
    row.append(
      element("td", title), status,
      element("td", formatProduct(trial.run?.outcome.recommendation)),
      element("td", trial.detail ?? (trial.run?.outcome.violations.map(label).join(", ") || "—"))
    );
    return row;
  });
  if (!rows.length) {
    const row = document.createElement("tr");
    const cell = element("td", "No replay experiments ran.");
    cell.colSpan = 4;
    row.append(cell);
    rows.push(row);
  }
  get("replay").replaceChildren(...rows);
  get("trace-source").replaceChildren(...options);
  const items = report.hypotheses.map((hypothesis) => {
    const item = document.createElement("li");
    const link = element("button", hypothesis.event_id);
    link.type = "button";
    link.className = "secondary";
    link.setAttribute("aria-label", "Inspect evidence for " + hypothesis.category);
    link.addEventListener("click", () => {
      get("trace-source").value = hypothesis.evidence_run_id;
      showTrace(hypothesis.event_id);
      get("steps").querySelector('[aria-pressed="true"]').focus();
    });
    item.append(element("strong", hypothesis.category + ". "), document.createTextNode(hypothesis.observation + " "), link);
    return item;
  });
  get("hypotheses").replaceChildren(...(items.length ? items : [element("li", "No hypotheses generated.")]));
  get("workspace").hidden = false;
  showTrace(report.failure_step);
}

async function post(path, payload) {
  const response = await fetch(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  if (!response.ok) throw new Error("Request failed (" + response.status + "). Check the run settings and try again.");
  return response;
}

async function runInvestigation() {
  const button = form.querySelector("button");
  button.disabled = true;
  feedback.textContent = "Investigating…";
  const submitted = { budget: get("budget").valueAsNumber, faults: new FormData(form).getAll("fault") };
  try {
    const response = await post("/v1/investigations", submitted);
    render(await response.json());
    feedback.textContent = "Investigation complete.";
  } catch (error) {
    feedback.textContent = error.message;
  } finally {
    button.disabled = false;
  }
}

form.addEventListener("submit", (event) => {
  event.preventDefault();
  runInvestigation();
});
get("trace-source").addEventListener("change", () => showTrace());
get("download").addEventListener("click", async () => {
  try {
    const response = await fetch("/v1/investigations/" + encodeURIComponent(report.investigation_id) + "/regression");
    if (!response.ok) throw new Error("Regression export failed (" + response.status + ").");
    const url = URL.createObjectURL(await response.blob());
    const link = document.createElement("a");
    link.href = url;
    link.download = "test_shopping_regression.py";
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  } catch (error) {
    feedback.textContent = error.message;
  }
});
runInvestigation();
