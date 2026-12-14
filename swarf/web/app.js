// SPDX-License-Identifier: GPL-3.0-or-later
// Swarf screen: shows the machine state pushed by the local server and sends commands.
"use strict";

const $ = (id) => document.getElementById(id);
const IN = 25.4;
const STEPS = { mm: [0.01, 0.1, 1, 10], in: [0.001, 0.01, 0.1, 1] };
let state = { connected: false };
let units = localStorage.getItem("swarf.units") || "mm";
let jogMode = "hold"; // "hold" or a step size in the current units
let preview = [];
let previewName = "";   // set by the planner when showing a job that isn't loaded yet
let fit = localStorage.getItem("swarf.fit") || "job";
let lastSeq = null;     // the server's message counter, so repeated messages show again
let toastTimer = null;

// ---------------------------------------------------------------- server calls
async function post(path, body = {}) {
  const res = await fetch(path, {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
  return data;
}

// Send a command. While it runs, the button looks busy and `working` (if given) shows at
// the bottom of the window; the server's own message then says how it went.
async function act(path, body, btn, working) {
  const seq = state.message_seq;
  if (btn) btn.classList.add("working");
  if (working) showMessage(working, false, true);
  try {
    const res = await post(path, body);
    if (working && state.message_seq === seq && !state.activity) showMessage("");
    return res;
  } catch (e) {
    showMessage(e.message, true);
  } finally {
    if (btn) btn.classList.remove("working");
  }
}

// A note at the bottom of the window. Good news fades after a few seconds, problems stay
// longer, and "working" notes stay until something replaces them. Click to close.
function showMessage(text, bad = false, busy = false) {
  const el = $("message");
  clearTimeout(toastTimer);
  el.textContent = text;
  el.classList.toggle("hidden", !text);
  el.classList.toggle("bad", bad);
  el.classList.toggle("busy", busy);
  // Restart the slide-in so a repeated note is noticed.
  el.style.animation = "none"; void el.offsetWidth; el.style.animation = "";
  if (text && !busy) toastTimer = setTimeout(() => el.classList.add("hidden"), bad ? 15000 : 5000);
}
$("message").onclick = () => $("message").classList.add("hidden");

// ---------------------------------------------------------------- ports
async function loadPorts() {
  const sel = $("port");
  const { ports } = await fetch("/api/ports").then((r) => r.json());
  sel.innerHTML = "";
  for (const p of ports) {
    const o = document.createElement("option");
    o.value = p.path;
    o.textContent = p.name ? `${p.name} (${p.path})` : p.path;
    sel.append(o);
  }
  const sim = document.createElement("option");
  sim.value = "sim";
  sim.textContent = "Simulated mill (for trying Swarf)";
  sel.append(sim);
}

$("refresh").onclick = loadPorts;
$("connect").onclick = () => {
  if (state.connected) return act("/api/disconnect");
  showMessage("Connecting…");
  act("/api/connect", { port: $("port").value }, $("connect"));
};

// ---------------------------------------------------------------- units and position
function fmt(mm) {
  if (mm === null || mm === undefined) return "—";
  return units === "mm" ? mm.toFixed(3) : (mm / IN).toFixed(4);
}

document.querySelectorAll(".units button").forEach((b) => {
  b.onclick = () => {
    units = b.dataset.units;
    localStorage.setItem("swarf.units", units);
    document.querySelectorAll(".units button").forEach((x) => x.classList.toggle("on", x === b));
    buildJogModes();
    render();
    document.dispatchEvent(new Event("swarf-units"));
  };
});

function buildJogModes() {
  const box = $("jog-modes");
  box.innerHTML = "";
  const modes = [["hold", "Hold to move"], ...STEPS[units].map((s) => [s, `${s} ${units}`])];
  if (jogMode !== "hold" && !STEPS[units].includes(jogMode)) jogMode = "hold";
  for (const [value, label] of modes) {
    const b = document.createElement("button");
    b.textContent = label;
    b.classList.toggle("on", value === jogMode);
    b.onclick = () => { jogMode = value; buildJogModes(); };
    box.append(b);
  }
  $("jog-hint").textContent = jogMode === "hold"
    ? "Hold a button to move; let go to stop. Speed builds up the longer you hold."
    : `Each press moves ${jogMode} ${units}.`;
}

// ---------------------------------------------------------------- jogging
let beat = null;
let holding = null;

function jogDown(e) {
  const btn = e.currentTarget;
  if (btn.disabled) return;
  e.preventDefault();
  const axis = btn.dataset.axis;
  const dir = Number(btn.dataset.dir);
  if (jogMode !== "hold") {
    const mm = dir * jogMode * (units === "in" ? IN : 1);
    act("/api/jog/step", { axis, mm });
    return;
  }
  btn.setPointerCapture?.(e.pointerId);
  holding = btn;
  btn.classList.add("active");
  act("/api/jog/start", { axis, dir });
  // Heartbeat: if it stops (tab closed, Wi-Fi drop), the server stops the jog itself.
  beat = setInterval(() => post("/api/jog/beat").catch(() => {}), 100);
}

function jogUp() {
  if (!holding) return;
  holding.classList.remove("active");
  holding = null;
  clearInterval(beat);
  beat = null;
  act("/api/jog/stop");
}

document.querySelectorAll(".pad .j").forEach((b) => {
  b.addEventListener("pointerdown", jogDown);
  b.addEventListener("pointerup", jogUp);
  b.addEventListener("pointercancel", jogUp);
  b.addEventListener("lostpointercapture", jogUp);
  b.addEventListener("contextmenu", (e) => e.preventDefault());
});
window.addEventListener("blur", jogUp);
document.addEventListener("visibilitychange", jogUp);

// ---------------------------------------------------------------- buttons
$("stop").onclick = () => { jogUp(); act("/api/stop"); };
$("home").onclick = (e) => act("/api/home", {}, e.currentTarget, "Homing…");
$("loading").onclick = (e) => act("/api/loading", {}, e.currentTarget, "Moving to the loading position…");
$("origin").onclick = (e) => act("/api/origin", {}, e.currentTarget, "Moving back to the work origin…");
$("set-xy").onclick = (e) => act("/api/set-origin", { axes: "xy" }, e.currentTarget);
$("set-z").onclick = (e) => {
  if (confirm("Set Z zero at the current tool tip height?")) act("/api/set-origin", { axes: "z" }, e.currentTarget);
};
$("probe-z").onclick = (e) => {
  if (confirm("The tool will move down slowly (up to 20 mm) until it touches, then set Z zero " +
              "there. The spindle stays off. Is the probe clip on the copper, and is your hand " +
              "near the E-stop?")) act("/api/probe-z", {}, e.currentTarget, "Touching off…");
};
$("run").onclick = (e) => act("/api/job/run", {}, e.currentTarget, "Starting the job…");
$("pause").onclick = (e) => act("/api/pause", {}, e.currentTarget);
$("resume").onclick = (e) => act("/api/resume", {}, e.currentTarget);

$("file").onchange = async (e) => {
  const file = e.target.files[0];
  if (!file) return;
  const text = await file.text();
  e.target.value = "";
  try {
    showMessage(`Checking ${file.name}…`, false, true);
    const res = await post("/api/job/load", { name: file.name, text });
    showIssues(res);
    if (!res.errors?.length) showMessage(`Loaded ${file.name}. Check the preview, then press Run job.`);
    const data = await fetch("/api/job/preview").then((r) => r.json());
    preview = data.preview;
    drawPreview();
  } catch (err) {
    showMessage(err.message, true);
  }
};

function showIssues(res) {
  const list = $("job-issues");
  list.innerHTML = "";
  for (const t of res.errors || []) list.append(Object.assign(document.createElement("li"), { className: "error", textContent: t }));
  for (const t of res.warnings || []) list.append(Object.assign(document.createElement("li"), { className: "warning", textContent: t }));
  if (res.errors?.length) {
    preview = [];
    drawPreview();
    showMessage("The file has problems Swarf won't send to the mill. See the list under Mill.", true);
  }
}

// ---------------------------------------------------------------- preview
function drawPreview() {
  const c = $("preview");
  const ctx = c.getContext("2d");
  const dpr = window.devicePixelRatio || 1;
  const w = c.clientWidth, h = Math.min(Math.round(c.clientWidth * 0.75), 420);
  c.style.height = `${h}px`;
  c.width = w * dpr; c.height = h * dpr;
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, w, h);

  // Machine bed in work coordinates (work = machine - origin offset).
  const lim = state.limits || { x: { min: 0, max: 145.6 }, y: { min: 0, max: 119.1 } };
  const off = state.machine && state.work && state.machine.x !== null && state.work.x !== null
    ? { x: state.machine.x - state.work.x, y: state.machine.y - state.work.y } : { x: 0, y: 0 };
  const bed = { x0: lim.x.min - off.x, x1: lim.x.max - off.x, y0: lim.y.min - off.y, y1: lim.y.max - off.y };
  let view = bed;
  if (fit === "job" && preview.length) {
    view = { x0: 0, x1: 0, y0: 0, y1: 0 };  // the job plus the origin
    for (const [x0, y0, x1, y1] of preview) {
      view.x0 = Math.min(view.x0, x0, x1); view.x1 = Math.max(view.x1, x0, x1);
      view.y0 = Math.min(view.y0, y0, y1); view.y1 = Math.max(view.y1, y0, y1);
    }
    const m = Math.max(view.x1 - view.x0, view.y1 - view.y0) * 0.08 + 1;
    view = { x0: view.x0 - m, x1: view.x1 + m, y0: view.y0 - m, y1: view.y1 + m };
  }
  const pad = 14;
  const s = Math.min((w - 2 * pad) / (view.x1 - view.x0), (h - 2 * pad) / (view.y1 - view.y0));
  const ox = (w - s * (view.x1 - view.x0)) / 2, oy = (h - s * (view.y1 - view.y0)) / 2;
  const X = (x) => ox + (x - view.x0) * s;
  const Y = (y) => h - oy - (y - view.y0) * s;

  ctx.fillStyle = "#efece6"; ctx.strokeStyle = "#c9c4ba";
  ctx.fillRect(X(bed.x0), Y(bed.y1), (bed.x1 - bed.x0) * s, (bed.y1 - bed.y0) * s);
  ctx.strokeRect(X(bed.x0), Y(bed.y1), (bed.x1 - bed.x0) * s, (bed.y1 - bed.y0) * s);
  // Work origin: the + (see the legend under the preview)
  ctx.strokeStyle = "#1f6f5c"; ctx.lineWidth = 1.5;
  ctx.beginPath(); ctx.moveTo(X(0) - 8, Y(0)); ctx.lineTo(X(0) + 8, Y(0)); ctx.moveTo(X(0), Y(0) - 8); ctx.lineTo(X(0), Y(0) + 8); ctx.stroke();

  for (const [cut, colour, width, dash] of [[0, "#9a958b", 0.8, [3, 3]], [1, "#b87333", 1.2, []]]) {
    ctx.strokeStyle = colour; ctx.lineWidth = width; ctx.setLineDash(dash);
    ctx.beginPath();
    for (const [x0, y0, x1, y1, kind] of preview) {
      if (kind !== cut) continue;
      ctx.moveTo(X(x0), Y(y0)); ctx.lineTo(X(x1), Y(y1));
    }
    ctx.stroke();
  }
  ctx.setLineDash([]);
  if (state.work && state.work.x !== null && state.homed) {
    ctx.fillStyle = "#d84315";
    ctx.beginPath(); ctx.arc(X(state.work.x), Y(state.work.y), 4, 0, Math.PI * 2); ctx.fill();
  }
}
window.addEventListener("resize", drawPreview);
document.querySelectorAll(".view-toggle button").forEach((b) => {
  b.classList.toggle("on", b.dataset.fit === fit);
  b.onclick = () => {
    fit = b.dataset.fit;
    localStorage.setItem("swarf.fit", fit);
    document.querySelectorAll(".view-toggle button").forEach((x) => x.classList.toggle("on", x === b));
    drawPreview();
  };
});

// ---------------------------------------------------------------- live state
function chip(id, text, cls, show = true) {
  const el = $(id);
  el.textContent = text;
  el.className = `chip ${cls || ""}`;
  el.classList.toggle("hidden", !show);
}

function render() {
  const s = state;
  const on = !!s.connected;
  $("connect").textContent = on ? "Disconnect" : "Connect";
  $("port").disabled = on;
  if (on) $("port").value = s.sim ? "sim" : s.port;
  const doing = { homing: "Homing…", move: "Moving…", jog: "Jogging…", "jog-hold": "Jogging…", probe: "Probing…", job: "Running job…" };
  const jobPaused = s.activity === "job" && s.job && s.job.state === "paused";
  chip("chip-state", on ? (jobPaused ? "Job paused" : doing[s.activity] || s.stat_name) : "Not connected", on ? "" : "bad");
  chip("chip-home", s.homed ? "Homed" : "Not homed", s.homed ? "good" : "warn", on);
  chip("chip-estop", s.estop & 1 ? "E-stop pressed" : "E-stop not cleared", "bad", on && !!s.estop);
  const lid = on && (s.lid_open || s.spindle_locked);
  chip("chip-lid", s.lid_open ? "Lid open" : "Spindle power returning…", "warn", lid);
  chip("chip-spindle", `Spindle ${Math.round(s.spindle || 0)} rpm`, "spin", on && s.spindle > 0);
  const banner = $("lid-banner");
  banner.classList.toggle("hidden", !(lid || s.lid_paused));
  banner.classList.toggle("bad", !!s.lid_paused);
  banner.textContent = s.lid_paused
    ? "The lid opened during the job: it's paused and the spindle is off. Press Stop, then run the job again."
    : s.lid_open ? "Lid open: the spindle is off and won't start. Moves still work."
      : "Lid closed. Spindle power comes back in a few seconds.";
  chip("chip-sim", "Simulated mill", "sim", on && s.sim);

  for (const a of ["x", "y", "z"]) {
    $(`w${a}`).textContent = on ? fmt(s.work?.[a]) : "—";
    $(`m${a}`).textContent = on ? fmt(s.machine?.[a]) : "";
  }
  document.querySelector(".dro").classList.toggle("untrusted", on && !s.homed);

  const idle = on && !s.activity && !s.estop && [1, 3, 4].includes(s.stat);
  const ready = idle && s.homed;
  $("home").disabled = !on || !!s.activity || (s.estop & 1);
  for (const id of ["loading", "origin", "set-xy", "set-z", "probe-z"]) $(id).disabled = !ready;
  document.querySelectorAll(".pad .j").forEach((b) => { b.disabled = !(ready || (holding && s.activity === "jog-hold")); });
  const job = s.job;
  $("run").disabled = !ready || !job || job.state === "running";
  $("pause").disabled = !(s.activity === "job" && s.stat === 5);
  $("resume").disabled = !(s.activity === "job" && s.hold) || !!s.lid_paused;
  $("stop").disabled = !on;
  $("spindle-on").disabled = !idle || s.lid_open || s.spindle_locked;
  $("spindle-off").disabled = !on || s.activity === "job" || !!s.estop;

  if (job) {
    $("job-name").textContent = `${job.name} — ${job.state}${job.error ? `: ${job.error}` : ""}`;
    const b = job.bounds || {};
    const size = (a) => (b[a] ? `${fmt(b[a][1] - b[a][0])}` : "?");
    const mins = Math.round(job.estimate_s / 60);
    $("job-facts").textContent =
      `${job.total} lines · ${size("x")} × ${size("y")} ${units} · about ${mins < 1 ? "<1" : mins} min` +
      (job.state === "running" || job.state === "paused" ? ` · cutting line ${job.line} of ${job.total}` : "");
    const doneLines = job.state === "done" ? job.total : job.line || 0;
    $("progress-bar").style.width = `${job.total ? (100 * doneLines) / job.total : 0}%`;
  } else {
    $("job-name").textContent = previewName
      ? `Preview: ${previewName}. Press Load to send it to the mill.` : "No job loaded yet.";
    $("job-facts").textContent = "";
    $("progress-bar").style.width = "0";
  }
  if (s.message_seq !== undefined && s.message_seq !== lastSeq) {
    const first = lastSeq === null;  // don't replay an old message when the page opens
    lastSeq = s.message_seq;
    // The lid banner already says what a lid message would.
    if (!first && s.message && !/^The lid opened/.test(s.message)) {
      showMessage(s.message, /E-stop|Lost|rejected|refused|Timed out|stuck|doesn't fit|Close the lid|Couldn't/.test(s.message));
      if (/zero set/.test(s.message)) {
        const dro = document.querySelector(".dro");
        dro.classList.add("flash");
        clearTimeout(dro.flashTimer);
        dro.flashTimer = setTimeout(() => dro.classList.remove("flash"), 1200);
      }
    }
  }
  const log = $("log");
  const atEnd = log.scrollTop + log.clientHeight >= log.scrollHeight - 8;
  log.textContent = (s.log || []).join("\n");
  if (atEnd) log.scrollTop = log.scrollHeight;
  drawPreview();
}

function listen() {
  const es = new EventSource("/api/events");
  es.onmessage = (e) => { state = JSON.parse(e.data); render(); };
  es.onerror = () => {
    state = { connected: false };
    render();
    showMessage("Lost contact with the Swarf service. Retrying…", true);
  };
  es.onopen = () => { if ($("message").textContent.startsWith("Lost contact")) showMessage(""); };
}

document.querySelectorAll(".units button").forEach((b) => b.classList.toggle("on", b.dataset.units === units));
buildJogModes();
loadPorts();
listen();
render();
