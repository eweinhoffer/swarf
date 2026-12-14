// SPDX-License-Identifier: GPL-3.0-or-later
// Spindle buttons, the G-code console and the settings dialog.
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

// ---------------------------------------------------------------- settings
function showSettings() {
  $("set-interlock").checked = state.interlock !== false;
  const fw = state.fw_interlock;
  $("settings-note").textContent = !state.connected ? "Saved now, and set on the mill when you connect."
    : fw === null || fw === undefined ? "This mill's firmware has no interlock setting: Swarf can only turn its own checks off."
      : `The mill's own interlock is ${fw ? "on" : "off"}.`;
}

function settingsRender() {
  if ($("settings-dialog").open) showSettings();
}

$("open-settings").onclick = () => { showSettings(); $("settings-dialog").showModal(); };
$("set-interlock").onchange = async (e) => {
  const on = e.target.checked;
  if (!on && !confirm("Turn the lid interlock off?\n\nThe spindle will be able to run with the lid open. "
      + "Keep hands clear and wear eye protection.")) {
    e.target.checked = true;
    return;
  }
  try {
    await post("/api/settings/interlock", { on });
  } catch (err) {
    e.target.checked = !on;
    showMessage(err.message, true);
  }
  setTimeout(showSettings, 300);
};
