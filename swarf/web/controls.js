// SPDX-License-Identifier: GPL-3.0-or-later
// Spindle buttons and the G-code console.
"use strict";

// ---------------------------------------------------------------- spindle
$("spindle-on").onclick = () => act("/api/spindle/on", { rpm: Number($("rpm").value) });
$("spindle-off").onclick = () => act("/api/spindle/off");

// ---------------------------------------------------------------- console
const sent = JSON.parse(localStorage.getItem("swarf.console") || "[]");
let recallAt = sent.length;

$("console").onsubmit = async (e) => {
  e.preventDefault();
  const input = $("console-line");
  const line = input.value.trim();
  if (!line) return;
  if (sent[sent.length - 1] !== line) sent.push(line);
  sent.splice(0, sent.length - 50);
  localStorage.setItem("swarf.console", JSON.stringify(sent));
  recallAt = sent.length;
  input.value = "";
  try {
    const res = await post("/api/console", { line });
    showMessage(res.status ? `The mill said: ${res.status_text}` : "", !!res.status);
  } catch (err) {
    if (!input.value) input.value = line;  // give it back to fix
    showMessage(err.message, true);
  }
};

$("console-line").onkeydown = (e) => {
  if (e.key !== "ArrowUp" && e.key !== "ArrowDown") return;
  e.preventDefault();
  recallAt = Math.max(0, Math.min(sent.length, recallAt + (e.key === "ArrowUp" ? -1 : 1)));
  e.target.value = sent[recallAt] || "";
};
