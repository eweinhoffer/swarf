# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Swarf contributors
"""Swarf's own settings, saved in the user's settings folder (never in the repo)."""

import json
import os
import tempfile
import threading
from pathlib import Path

from .tools import settings_dir

DEFAULTS = {"interlock": True}


class Settings:
    def __init__(self, path=None):
        self.path = Path(path) if path else settings_dir() / "settings.json"
        self.lock = threading.Lock()

    def get(self, key):
        with self.lock:
            try:
                saved = json.loads(self.path.read_text())
            except (OSError, ValueError):
                saved = {}
        value = saved.get(key, DEFAULTS[key]) if isinstance(saved, dict) else DEFAULTS[key]
        return value if isinstance(value, type(DEFAULTS[key])) else DEFAULTS[key]

    def set(self, key, value):
        if key not in DEFAULTS or not isinstance(value, type(DEFAULTS[key])):
            raise ValueError(f"Bad setting {key}.")
        with self.lock:
            try:
                saved = json.loads(self.path.read_text())
                saved = saved if isinstance(saved, dict) else {}
            except (OSError, ValueError):
                saved = {}
            saved = {k: v for k, v in saved.items() if k in DEFAULTS}
            saved[key] = value
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=self.path.parent, suffix=".tmp")
            with os.fdopen(fd, "w") as f:
                json.dump(saved, f, indent=1)
            os.replace(tmp, self.path)
