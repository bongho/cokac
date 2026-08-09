"""Discord scheduler stub — /schedule porting is Phase 3+ work.

Telegram uses PTB JobQueue backed by APScheduler. Discord.py exposes
`discord.ext.tasks.loop`, which does not support cron directly; the plan
is to reuse the existing cron parser from frontends.telegram.scheduler
and schedule via `tasks.loop(seconds=60)` polling next-fire-time.
"""
from __future__ import annotations

from pathlib import Path

from state import data_dir


def _data_file() -> Path:
    return data_dir() / "schedules.json"


def get_schedules() -> list[dict]:
    """TODO: mirror telegram/scheduler.get_schedules using _data_file()."""
    return []
