"""Session persistence — chat_id → [{id, name, created_at}]."""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import TypedDict

from state import data_dir


def _data_file() -> Path:
    return data_dir() / "sessions.json"


class SessionEntry(TypedDict):
    id: str
    name: str
    created_at: float


def _load() -> dict[str, list[SessionEntry]]:
    p = _data_file()
    if p.exists():
        try:
            return json.loads(p.read_text())
        except (json.JSONDecodeError, OSError):
            pass
    return {}


def _save(data: dict[str, list[SessionEntry]]) -> None:
    p = _data_file()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(data, ensure_ascii=False, indent=2))


def save_session(chat_id: int | str, session_id: str, name: str = "") -> None:
    data = _load()
    key = str(chat_id)
    sessions = data.get(key, [])
    # 동일 id 업데이트
    for s in sessions:
        if s["id"] == session_id:
            if name:
                s["name"] = name
            return _save(data)
    sessions.append({"id": session_id, "name": name or session_id[:8], "created_at": time.time()})
    data[key] = sessions
    _save(data)


def get_sessions(chat_id: int | str) -> list[SessionEntry]:
    return _load().get(str(chat_id), [])


def get_latest_session_id(chat_id: int | str) -> str | None:
    sessions = get_sessions(chat_id)
    return sessions[-1]["id"] if sessions else None


def delete_session(chat_id: int | str, session_id: str) -> bool:
    data = _load()
    key = str(chat_id)
    before = data.get(key, [])
    after = [s for s in before if s["id"] != session_id]
    if len(before) == len(after):
        return False
    data[key] = after
    _save(data)
    return True


def set_active_session(chat_id: int | str, session_id: str) -> None:
    """Move session_id to the end (= latest)."""
    data = _load()
    key = str(chat_id)
    sessions = data.get(key, [])
    entry = next((s for s in sessions if s["id"] == session_id), None)
    if entry:
        sessions.remove(entry)
        sessions.append(entry)
        data[key] = sessions
        _save(data)


def update_session_stats(
    chat_id: int | str,
    session_id: str,
    cost_usd: float,
    input_tokens: int,
    output_tokens: int,
    cache_read_tokens: int = 0,
    cache_creation_tokens: int = 0,
) -> None:
    """Accumulate usage stats into the session entry."""
    data = _load()
    key = str(chat_id)
    sessions = data.get(key, [])
    for s in sessions:
        if s["id"] == session_id:
            s["total_cost_usd"] = s.get("total_cost_usd", 0.0) + cost_usd
            s["total_input_tokens"] = s.get("total_input_tokens", 0) + input_tokens
            s["total_output_tokens"] = s.get("total_output_tokens", 0) + output_tokens
            s["total_cache_read_tokens"] = s.get("total_cache_read_tokens", 0) + cache_read_tokens
            s["total_cache_creation_tokens"] = s.get("total_cache_creation_tokens", 0) + cache_creation_tokens
            s["turn_count"] = s.get("turn_count", 0) + 1
            data[key] = sessions
            _save(data)
            return


def get_all_stats(chat_id: int | str) -> dict:
    """Aggregate stats across all sessions for this chat."""
    sessions = get_sessions(chat_id)
    return {
        "session_count": len(sessions),
        "total_cost_usd": sum(s.get("total_cost_usd", 0.0) for s in sessions),
        "total_input_tokens": sum(s.get("total_input_tokens", 0) for s in sessions),
        "total_output_tokens": sum(s.get("total_output_tokens", 0) for s in sessions),
        "total_cache_read_tokens": sum(s.get("total_cache_read_tokens", 0) for s in sessions),
        "turn_count": sum(s.get("turn_count", 0) for s in sessions),
    }
