// SPDX-License-Identifier: GPL-3.0-or-later
// Swarf screen, step 2: open a circuit board, make toolpaths, and edit the tool library.
// Uses post(), act(), showMessage(), showIssues(), drawPreview(), units and preview from app.js.
"use strict";

let tools = [];
let camJobs = [];
let selectedJob = -1;
const LENGTH_FIELDS = ["trace_depth", "clearance", "thickness"];
const savedPlan = JSON.parse(localStorage.getItem("swarf.plan") || "{}");

// ---------------------------------------------------------------- tabs
document.querySelectorAll(".tabs button").forEach((b) => {
  b.onclick = () => {
    document.querySelectorAll(".tabs button").forEach((x) => x.classList.toggle("on", x === b));
    for (const t of ["board", "gcode"]) $(`tab-${t}`).classList.toggle("hidden", b.dataset.tab !== t);
  };
});

// ---------------------------------------------------------------- board files
function toBase64(buf) {
  const bytes = new Uint8Array(buf);
  let s = "";
  for (let i = 0; i < bytes.length; i += 0x8000) s += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
  return btoa(s);
}

async function openBoard(fileList) {
  const files = [...fileList];
  if (!files.length) return;
  showMessage("Reading board files…", false, true);
  try {
    const payload = [];
    for (const f of files) payload.push({ name: f.name, data: toBase64(await f.arrayBuffer()) });
    const res = await post("/api/board/load", { files: payload });
    showBoard(res);
    await makeToolpaths();
  } catch (e) {
    showMessage(e.message, true);
  }
}

$("board-files").onchange = (e) => { openBoard(e.target.files); e.target.value = ""; };
const drop = $("board-drop");
drop.addEventListener("dragover", (e) => { e.preventDefault(); drop.classList.add("over"); });
drop.addEventListener("dragleave", () => drop.classList.remove("over"));
drop.addEventListener("drop", (e) => { e.preventDefault(); drop.classList.remove("over"); openBoard(e.dataTransfer.files); });

let boardSvg = {};
function showBoard(res) {
  const b = res.board;
  boardSvg = res.svg;
  $("board").classList.remove("hidden");
  drawBoardSide();
  const facts = $("board-facts");
  facts.innerHTML = "";
  const add = (label, value) => {
    const d = document.createElement("div");
    d.append(Object.assign(document.createElement("b"), { textContent: value }), label);
    facts.append(d);
  };
  add("", b.name);
  add("board size", `${fmt(b.size[0])} × ${fmt(b.size[1])} ${units}`);
  add("copper", [b.top && "top", b.bottom && "bottom"].filter(Boolean).join(" + ") || "none");
  add(`holes${b.vias ? `, ${b.vias} of them vias` : ""}`, String(b.holes));
  add("outline", b.outline ? "closed" : "missing");
  camJobs = [];
  renderJobs();
}

function drawBoardSide() {
  const side = $("cam-form").elements.side.value;
  // The SVG is built by Swarf's own server from numbers only.
  $("board-svg").innerHTML = boardSvg[side] || "";
}

// ---------------------------------------------------------------- toolpath settings
function fillToolSelects() {
  for (const sel of document.querySelectorAll(".tool-select")) {
    const keep = sel.value || savedPlan[sel.name] || (sel.name === "trace_tool" ? "flat-1/64" : "flat-1/32");
    sel.innerHTML = "";
    for (const t of tools) sel.append(new Option(`${t.name} (${t.diameter} mm)`, t.id));
    sel.value = tools.some((t) => t.id === keep) ? keep : tools[0]?.id;
  }
}

function showLengths() {
  const form = $("cam-form");
  for (const name of LENGTH_FIELDS) {
    const input = form.elements[name];
    const mm = parseFloat(input.dataset.mm);
    input.value = units === "mm" ? +mm.toFixed(3) : +(mm / IN).toFixed(4);
  }
  form.querySelectorAll(".u").forEach((u) => { u.textContent = units; });
}

function readOptions() {
  const form = $("cam-form");
  const opt = { side: form.elements.side.value, trace_tool: form.elements.trace_tool.value,
                cut_tool: form.elements.cut_tool.value };
  for (const name of LENGTH_FIELDS) {
    const v = parseFloat(form.elements[name].value);
    if (!Number.isFinite(v)) throw new Error(`Enter a number for ${name.replace("_", " ")}.`);
    opt[name] = units === "mm" ? v : v * IN;
    form.elements[name].dataset.mm = opt[name];
  }
  for (const name of ["traces", "holes", "outline", "vias"]) opt[name] = form.elements[name].checked;
  localStorage.setItem("swarf.plan", JSON.stringify(opt));
  return opt;
}

(function restorePlan() {
  const form = $("cam-form");
  for (const [k, v] of Object.entries(savedPlan)) {
    const el = form.elements[k];
    if (!el) continue;
    if (el.type === "checkbox") el.checked = !!v;
    else if (LENGTH_FIELDS.includes(k)) el.dataset.mm = v;
    else if (el.tagName === "SELECT" && !el.classList.contains("tool-select")) el.value = v;
  }
})();

$("cam-form").elements.side.onchange = () => { drawBoardSide(); makeToolpaths(); };
$("cam-form").onsubmit = (e) => { e.preventDefault(); makeToolpaths(); };
document.addEventListener("swarf-units", () => { showLengths(); renderJobs(); });

async function makeToolpaths() {
  if ($("board").classList.contains("hidden")) return;
  const btn = $("make");
  btn.disabled = true;
  btn.textContent = "Working…";
  showMessage("Making toolpaths…", false, true);
  try {
    const res = await post("/api/board/toolpaths", { options: readOptions() });
    camJobs = res.jobs;
    selectedJob = -1;
    const list = $("cam-issues");
    list.innerHTML = "";
    for (const w of res.warnings) list.append(Object.assign(document.createElement("li"), { className: "warning", textContent: w }));
    const better = res.stats.suggested_tool;
    if (better) {
      const li = document.createElement("li");
      const btn = Object.assign(document.createElement("button"), { type: "button", textContent: "Use that tool for traces" });
      btn.onclick = () => { $("cam-form").elements.trace_tool.value = better; makeToolpaths(); };
      li.append(btn);
      li.className = "action";
      list.append(li);
    }
    if (!res.warnings.length) list.append(Object.assign(document.createElement("li"), { className: "ok", textContent: "Every gap between copper is wide enough for the tool." }));
    renderJobs();
    if (camJobs.length) selectJob(0);
    showMessage(camJobs.length
      ? `Made ${camJobs.length} toolpath${camJobs.length > 1 ? "s" : ""}. Press Load on the first one to send it to step 3.`
      : "Nothing to cut: tick traces, holes or outline.", !camJobs.length);
    $("cam-jobs").scrollIntoView({ block: "nearest", behavior: "smooth" });
  } catch (e) {
    showMessage(e.message, true);
  } finally {
    btn.disabled = false;
    btn.textContent = "Make toolpaths";
  }
}

function renderJobs() {
  const list = $("cam-jobs");
  list.innerHTML = "";
  camJobs.forEach((job, i) => {
    const li = document.createElement("li");
    li.classList.toggle("loaded", i === selectedJob);
    const what = document.createElement("div");
    what.className = "what";
    const mins = Math.max(1, Math.round(job.estimate_s / 60));
    what.append(
      Object.assign(document.createElement("b"), { textContent: job.name.replace(/^.*? \d+ /, "").replace(/^\S+ traces, /, "traces, ") }),
      Object.assign(document.createElement("small"), { textContent: `${job.tool} · about ${mins} min · ${job.lines} lines` }),
    );
    what.onclick = () => selectJob(i);
    const acts = document.createElement("div");
    acts.className = "acts";
    const load = Object.assign(document.createElement("button"), { textContent: "Load", className: "primary" });
    load.title = "Send this job to step 3";
    load.disabled = !state.connected || !!state.activity;
    load.onclick = () => loadJob(i);
    const save = Object.assign(document.createElement("button"), { textContent: "Save .nc" });
    save.onclick = () => download(job);
    acts.append(load, save);
    li.append(what, acts);
    list.append(li);
  });
}

function selectJob(i) {
  selectedJob = i;
  preview = camJobs[i].preview;
  previewName = camJobs[i].name;
  render();
  drawPreview();
  renderJobs();
}

async function loadJob(i) {
  try {
    const res = await post("/api/board/use", { index: i });
    showIssues(res);
    selectJob(i);
    showMessage(`Loaded "${camJobs[i].name}". Put in the ${camJobs[i].tool}, then run it in step 3.`);
  } catch (e) {
    showMessage(e.message, true);
  }
}

function download(job) {
  const url = URL.createObjectURL(new Blob([job.gcode], { type: "text/plain" }));
  const a = Object.assign(document.createElement("a"), { href: url, download: `${job.name}.nc` });
  document.body.append(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

// Re-enable Load buttons when the machine connects or disconnects.
let wasConnected = "";
setInterval(() => {
  const now = `${!!state.connected}/${!!state.activity}`;
  if (now !== wasConnected) { wasConnected = now; renderJobs(); }
}, 500);

// ---------------------------------------------------------------- tool library
const TOOL_FIELDS = [["diameter", 0.001], ["angle", 1], ["rpm", 100], ["feed", 1], ["plunge", 1], ["pass_depth", 0.01], ["stepover", 0.05]];

async function loadTools() {
  tools = (await fetch("/api/tools").then((r) => r.json())).tools;
  fillToolSelects();
}

function toolRow(t) {
  const tr = document.createElement("tr");
  const cell = (el) => { const td = document.createElement("td"); td.append(el); tr.append(td); return el; };
  const name = cell(Object.assign(document.createElement("input"), { value: t.name, className: "name" }));
  name.dataset.field = "name";
  const kind = cell(document.createElement("select"));
  kind.dataset.field = "kind";
  kind.append(new Option("Flat", "flat"), new Option("V-bit", "vbit"));
  kind.value = t.kind || "flat";
  const inputs = {};
  for (const [f, step] of TOOL_FIELDS) {
    const inp = cell(Object.assign(document.createElement("input"), { type: "number", step, value: t[f] ?? "" }));
    inp.dataset.field = f;
    inputs[f] = inp;
  }
  const syncAngle = () => { inputs.angle.disabled = kind.value !== "vbit"; if (kind.value === "vbit" && !inputs.angle.value) inputs.angle.value = 30; };
  kind.onchange = syncAngle;
  syncAngle();
  const del = cell(Object.assign(document.createElement("button"), { type: "button", textContent: "✕", title: "Remove this tool" }));
  del.onclick = () => tr.remove();
  tr.dataset.id = t.id || "";
  return tr;
}

function showToolTable(list) {
  const body = $("tools-body");
  body.innerHTML = "";
  for (const t of list) body.append(toolRow(t));
  $("tools-error").textContent = "";
}

function readToolTable() {
  return [...$("tools-body").rows].map((tr) => {
    const t = { id: tr.dataset.id || undefined };
    tr.querySelectorAll("[data-field]").forEach((el) => {
      if (el.disabled) return;
      t[el.dataset.field] = el.type === "number" ? parseFloat(el.value) : el.value;
    });
    if (!t.id) t.id = t.name;
    return t;
  });
}

$("open-tools").onclick = () => { showToolTable(tools); $("tools-dialog").showModal(); };
$("tools-cancel").onclick = () => $("tools-dialog").close();
$("tool-add").onclick = () => $("tools-body").append(toolRow({ name: "New tool", kind: "flat", diameter: 0.5, rpm: 16500, feed: 300, plunge: 150, pass_depth: 0.1, stepover: 0.5 }));
$("tools-reset").onclick = async () => {
  if (!confirm("Put every tool back to Swarf's defaults? Your changes will be lost.")) return;
  tools = (await post("/api/tools/reset")).tools;
  showToolTable(tools);
  fillToolSelects();
};
$("tools-save").onclick = async () => {
  try {
    tools = (await post("/api/tools/save", { tools: readToolTable() })).tools;
    fillToolSelects();
    $("tools-dialog").close();
    showMessage("Tool library saved.");
    makeToolpaths();
  } catch (e) {
    $("tools-error").textContent = e.message;
  }
};

showLengths();
loadTools();
