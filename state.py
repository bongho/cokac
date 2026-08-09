"""State-directory resolution — the single source of truth.

Each frontend sets `COKAC_STATE_DIR` on process start (before any store
module is imported). All state stores (sessions, configs, agents,
workspaces, msg_ids, schedules) resolve their file paths through
`data_dir()`, which reads the env at CALL time — never at import time.
This keeps the module import order irrelevant and lets the same store
code serve multiple frontends (Telegram → ~/.cokac/, Discord →
~/.cokac-discord/) with a single environment variable difference.
"""
from __future__ import annotations

import os
from pathlib import Path


def state_dir() -> Path:
    return Path(os.environ.get("COKAC_STATE_DIR") or str(Path.home() / ".cokac"))


def data_dir() -> Path:
    return state_dir() / "data"
