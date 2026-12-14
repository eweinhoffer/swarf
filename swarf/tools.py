# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Swarf contributors
"""The tool library: cutters with their feeds and speeds, editable and saved per user.

Default feeds and speeds are based on the ones the Bantam Tools app uses for FR-1 circuit
board on the Othermill Pro, with spindle speeds capped at the firmware's 26,000 rpm. Edits
are saved to a JSON file in the user's settings folder (not in the project), and "reset"
brings back these defaults.
"""

import json
import os
import sys
import threading
from pathlib import Path

# feed and plunge are mm/min; pass_depth is mm; stepover is a fraction of the tool width.
DEFAULT_TOOLS = [
    {"id": "flat-1/64", "name": "1/64 in flat end mill", "kind": "flat", "diameter": 0.397,
     "rpm": 26000, "feed": 688, "plunge": 381, "pass_depth": 0.2, "stepover": 0.5},
    {"id": "flat-1/32", "name": "1/32 in flat end mill", "kind": "flat", "diameter": 0.794,
     "rpm": 26000, "feed": 1100, "plunge": 381, "pass_depth": 0.6, "stepover": 0.5},
    {"id": "flat-1/16", "name": "1/16 in flat end mill", "kind": "flat", "diameter": 1.588,
     "rpm": 26000, "feed": 1650, "plunge": 381, "pass_depth": 0.8, "stepover": 0.5},
    {"id": "flat-1/8", "name": "1/8 in flat end mill", "kind": "flat", "diameter": 3.175,
     "rpm": 26000, "feed": 1650, "plunge": 381, "pass_depth": 0.5, "stepover": 0.5},
    {"id": "flat-1/100", "name": "1/100 in flat end mill", "kind": "flat", "diameter": 0.254,
     "rpm": 16500, "feed": 203, "plunge": 127, "pass_depth": 0.1, "stepover": 0.15},
    {"id": "engrave-0.005", "name": "0.005 in PCB engraving bit", "kind": "vbit", "diameter": 0.127,
     "angle": 30, "rpm": 16500, "feed": 350, "plunge": 200, "pass_depth": 0.25, "stepover": 0.5},
    {"id": "engrave-0.003", "name": "0.003 in PCB engraving bit", "kind": "vbit", "diameter": 0.076,
     "angle": 30, "rpm": 16500, "feed": 350, "plunge": 200, "pass_depth": 0.25, "stepover": 0.5},
]

# field: (lowest, highest) allowed. Feeds stay under the machine's 2600 mm/min rapid limit.
LIMITS = {
    "diameter": (0.02, 6.35), "angle": (5, 120), "rpm": (8000, 26000), "feed": (10, 2600),
    "plunge": (5, 1000), "pass_depth": (0.01, 3.0), "stepover": (0.05, 0.95),
}
MAX_TOOLS = 100


class ToolError(ValueError):
    pass


def settings_dir():
    if sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return base / "Swarf"


def clean_tool(t):
    """Check one tool from the screen and return a tidy copy, or raise ToolError."""
    if not isinstance(t, dict):
        raise ToolError("Each tool must be an object.")
    name = str(t.get("name", "")).strip()[:60]
    if not name:
        raise ToolError("Every tool needs a name.")
    kind = t.get("kind", "flat")
    if kind not in ("flat", "vbit"):
        raise ToolError(f"{name}: type must be flat or V-bit.")
    tid = str(t.get("id") or name).strip()[:60]
    out = {"id": tid, "name": name, "kind": kind}
    for field, (lo, hi) in LIMITS.items():
        if field == "angle" and kind != "vbit":
            continue
        try:
            v = float(t.get(field))
        except (TypeError, ValueError):
            raise ToolError(f"{name}: {field.replace('_', ' ')} must be a number.")
        if not lo <= v <= hi:
            raise ToolError(f"{name}: {field.replace('_', ' ')} must be between {lo} and {hi}.")
        out[field] = int(v) if field in ("rpm",) else round(v, 4)
    return out


class Library:
    def __init__(self, path=None):
        self.path = Path(path) if path else settings_dir() / "tools.json"
        self.lock = threading.Lock()

    def tools(self):
        with self.lock:
            try:
                data = json.loads(self.path.read_text())
                tools = [clean_tool(t) for t in data.get("tools", [])]
                if tools:
                    return tools
            except (OSError, ValueError, ToolError, AttributeError):
                pass
            return [dict(t) for t in DEFAULT_TOOLS]

    def get(self, tool_id):
        for t in self.tools():
            if t["id"] == tool_id:
                return t
        raise ToolError(f"No tool '{tool_id}' in the library.")

    def save(self, tools):
        if not isinstance(tools, list) or not tools:
            raise ToolError("The library needs at least one tool.")
        if len(tools) > MAX_TOOLS:
            raise ToolError("Too many tools.")
        clean = [clean_tool(t) for t in tools]
        ids = [t["id"] for t in clean]
        if len(set(ids)) != len(ids):
            raise ToolError("Two tools have the same name.")
        with self.lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps({"version": 1, "tools": clean}, indent=2))
            tmp.replace(self.path)
        return clean

    def reset(self):
        with self.lock:
            try:
                self.path.unlink()
            except FileNotFoundError:
                pass
        return self.tools()
