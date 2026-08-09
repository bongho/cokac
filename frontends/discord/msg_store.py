"""Discord message-ID tracker (per channel) for /clear support.

Mirrors the Telegram msg_store interface (log/pop_all) but keyed by
channel_id since Discord's DM/guild-channel unit is the channel, not the chat.
"""
from __future__ import annotations

import json
from pathlib import Path

from state import data_dir


def _data_file() -> Path:
    return data_dir() / "msg_ids.json"


def _load() -> dict[str, list[int]]:
    p = _data_file()
    if not p.exists():
        return {}
    try:
        return json.loads(p.read_text())
    except (json.JSONDecodeError, OSError):
        return {}


def _save(data: dict[str, list[int]]) -> None:
    p = _data_file()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(data))


def log(channel_id: int, message_id: int) -> None:
    data = _load()
    key = str(channel_id)
    data.setdefault(key, []).append(int(message_id))
    _save(data)


def pop_all(channel_id: int) -> list[int]:
    data = _load()
    key = str(channel_id)
    ids = data.pop(key, [])
    _save(data)
    return list(ids)
