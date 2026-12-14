const get = (id) => document.getElementById(id);
const label = (value) => value.replaceAll("_", " ");
const money = new Intl.NumberFormat("en-IN", { style: "currency", currency: "INR", maximumFractionDigits: 0 });
const fixtures = new Map();
const form = get("fixture");
const feedback = get("feedback");
let report;
let traces;
let trialsByRun;
let manualReplay;

function formatResult(fixture, outcome) {
  const result = fixture.result.path.reduce((value, key) => value?.[key], outcome);
  if (result == null) return "—";
  return fixture.result.format === "inr" ? money.format(result) : String(result);
}

function element(tag, content) {
  const node = document.createElement(tag);
  node.textContent = content;
  return node;
}

function showTrace(eventId) {
  const run = traces.get(get("trace-source").value);
  const nodes = fixtures.get(report.workflow).nodes;
  const active = run.events.find((event) => event.id === eventId) ?? run.events[0];
  get("steps").replaceChildren(...run.events.map((event) => {
    const button = element("button", "");
    button.type = "button";
    button.append(element("small", event.id.slice(-2)), document.createTextNode(nodes[event.node] ?? label(event.node)));
    button.setAttribute("aria-pressed", String(event.id === active.id));
    button.addEventListener("click", () => {
      showTrace(event.id);
      get("steps").querySelector('[aria-pressed="true"]').focus();
    });
    return button;
  }));
  get("event-title").textContent = nodes[active.node] ?? label(active.node);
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
  const fixture = fixtures.get(report.workflow);
  const correction = report.experiments.find((trial) =>
    report.supported_interventions.some((group) => JSON.stringify(group) === JSON.stringify(trial.interventions)));
  get("agent-title").textContent = fixture.title;
  const resultLabel = fixture.result.label;
  get("original-label").textContent = "Original " + resultLabel;
  get("fixed-label").textContent = "Verified " + resultLabel;
  get("result-column").textContent = resultLabel[0].toUpperCase() + resultLabel.slice(1);
  get("run-id").textContent = "Investigation " + report.investigation_id.slice(0, 8);
  const outcome = get("status");
  outcome.textContent = report.evidence_level + " · " + label(report.status);
  outcome.className = "badge " + (report.status === "inconclusive" ? "bad" : "good");
  get("summary").textContent = report.summary;
  get("original").textContent = formatResult(fixture, report.original.outcome);
  get("fixed").textContent = formatResult(fixture, correction?.run?.outcome);
  get("experiments-count").textContent = report.experiments.length;
  get("download").hidden = !correction;
  traces = new Map([[report.original.run_id, report.original]]);
  trialsByRun = new Map();
  const options = [new Option("Original", report.original.run_id)];
  const trials = manualReplay ? [...report.experiments, manualReplay] : report.experiments;
  const rows = trials.map((trial) => {
    const intervention = trial.interventions.map((fix) => fixture.interventions[fix] ?? label(fix)).join(" + ") || "Control";
    const title = trial === manualReplay ? "Saved replay · " + intervention : intervention;
    if (trial.run) {
      traces.set(trial.run.run_id, trial.run);
      trialsByRun.set(trial.run.run_id, trial);
      options.push(new Option(title, trial.run.run_id));
    }
    const row = document.createElement("tr");
    const status = element("td", trial.status);
    status.className = trial.status === "passed" ? "good" : "bad";
    row.append(
      element("td", title), status,
      element("td", formatResult(fixture, trial.run?.outcome)),
      element("td", trial.detail ?? (trial.run?.outcome.violations?.map(label).join(", ") || "—"))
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
  if (!response.ok) {
    const error = await response.json().catch(() => ({}));
    throw new Error(typeof error.detail === "string" ? error.detail : "Request failed (" + response.status + "). Check the run settings.");
  }
  return response;
}

async function runInvestigation() {
  const button = form.querySelector("button");
  button.disabled = true;
  feedback.textContent = "Investigating…";
  const workflow = get("workflow").value;
  const fixture = fixtures.get(workflow);
  const inputs = Object.fromEntries(Object.entries(fixture.inputs).map(([name, field]) => {
    const input = get(workflow + "-" + name);
    const value = field.kind === "boolean" ? input.checked
      : field.kind === "integer" ? input.valueAsNumber : input.value;
    return [name, value];
  }));
  try {
    const response = await post("/v1/investigations", {
      workflow, inputs, faults: new FormData(form).getAll("fault"),
    });
    manualReplay = undefined;
    render(await response.json());
    const url = new URL(location.href);
    url.searchParams.set("investigation", report.investigation_id);
    history.replaceState(null, "", url);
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
function showSettings() {
  const selected = get("workflow").value;
  for (const workflow of fixtures.keys()) {
    const settings = get(workflow + "-settings");
    settings.hidden = settings.disabled = workflow !== selected;
  }
}

function settingsFor(fixture) {
  const settings = element("fieldset", "");
  settings.id = fixture.id + "-settings";
  const types = { integer: "number", time: "time", boolean: "checkbox", text: "text" };
  for (const [name, field] of Object.entries(fixture.inputs)) {
    const input = element("input", "");
    input.id = fixture.id + "-" + name;
    input.type = types[field.kind];
    if (field.kind === "boolean") {
      input.checked = field.default;
      const fieldLabel = element("label", "");
      fieldLabel.append(input, document.createTextNode(field.label));
      settings.append(fieldLabel);
    } else {
      const fieldLabel = element("label", field.label);
      fieldLabel.className = "field";
      fieldLabel.htmlFor = input.id;
      input.value = field.default;
      input.required = field.kind !== "text";
      if (field.min != null) input.min = field.min;
      if (field.max != null) input.max = field.max;
      settings.append(fieldLabel, input);
    }
  }
  if (Object.keys(fixture.faults).length) {
    const faults = element("fieldset", "");
    faults.append(element("legend", "Injected faults"));
    for (const [name, description] of Object.entries(fixture.faults)) {
      const input = element("input", "");
      input.type = "checkbox";
      input.name = "fault";
      input.value = name;
      input.checked = fixture.default_faults.includes(name);
      const fault = element("label", "");
      fault.append(input, document.createTextNode(description));
      faults.append(fault);
    }
    settings.append(faults);
  }
  return settings;
}

get("workflow").addEventListener("change", showSettings);
get("trace-source").addEventListener("change", () => showTrace());
get("download").addEventListener("click", async () => {
  try {
    const { investigation_id: id, workflow } = report;
    const response = await fetch("/v1/investigations/" + encodeURIComponent(id) + "/regression");
    if (!response.ok) throw new Error("Regression export failed (" + response.status + ").");
    const url = URL.createObjectURL(await response.blob());
    const link = document.createElement("a");
    link.href = url;
    link.download = "test_" + workflow + "_regression.py";
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  } catch (error) {
    feedback.textContent = error.message;
  }
});
get("replay-saved").addEventListener("click", async (event) => {
  const saved = report;
  const button = event.currentTarget;
  const selected = trialsByRun.get(get("trace-source").value);
  button.disabled = true;
  feedback.textContent = "Replaying saved checkpoint…";
  try {
    const response = await post("/v1/investigations/" + encodeURIComponent(saved.investigation_id) + "/replays",
      { interventions: selected?.interventions ?? [] });
    const trial = await response.json();
    if (report !== saved) return;
    manualReplay = trial;
    render(saved);
    if (trial.run) {
      get("trace-source").value = trial.run.run_id;
      showTrace();
    }
    feedback.textContent = trial.detail ?? "Saved replay complete.";
  } catch (error) {
    feedback.textContent = error.message;
  } finally {
    button.disabled = false;
  }
});

async function initialize() {
  try {
    const response = await fetch("/v1/workflows");
    if (!response.ok) throw new Error("Could not load workflows.");
    for (const fixture of await response.json()) {
      fixtures.set(fixture.id, fixture);
      get("workflow").append(new Option(fixture.title, fixture.id));
      get("workflow-settings").append(settingsFor(fixture));
    }
    const id = new URL(location.href).searchParams.get("investigation");
    let saved;
    if (id) {
      const stored = await fetch("/v1/investigations/" + encodeURIComponent(id));
      if (stored.ok) saved = await stored.json();
    }
    if (saved && fixtures.has(saved.workflow)) get("workflow").value = saved.workflow;
    get("workflow").disabled = false;
    form.querySelector("button").disabled = false;
    showSettings();
    if (saved && fixtures.has(saved.workflow)) {
      render(saved);
    } else if (id) {
      feedback.textContent = "Saved investigation or workflow could not be loaded.";
    } else {
      await runInvestigation();
    }
  } catch (error) {
    feedback.textContent = error.message;
  }
}

initialize();
