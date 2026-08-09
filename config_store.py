"""Per-chat configuration store."""
from __future__ import annotations

import json
from pathlib import Path

from state import data_dir


def _data_file() -> Path:
    return data_dir() / "configs.json"

DEFAULTS: dict[str, object] = {
    "agent_hint": "",          # system prompt prefix
    "shell_confirm": False,    # confirm before shell exec
    "auto_resume": True,       # auto-resume last session
    "work_dir": "",            # per-chat working directory
    "backend": "claude",       # backend: claude | openai | anthropic
    "openai_model": "gpt-4o",
    "anthropic_model": "claude-opus-4-6",
    "allowed_tools": "",       # comma-separated tool allowlist (empty = all)
    "max_upload_mb": 20,       # max file upload size in MB
    "timezone": "Asia/Seoul",  # scheduler timezone
    "silent": False,           # suppress tool status messages
    "debug": False,            # show timing + token cost per turn
    "file_threshold": 3000,    # auto-send as .md file if response > N chars (0 = off)
    "edit_interval": 1.5,      # streaming edit interval in seconds
    "pending_new_session": False,  # one-shot flag: force fresh session on next message
    "claude_model": "",           # --model (빈값 = CLI 기본값)
    "effort": "",                 # --effort low|medium|high|max (빈값 = CLI 기본값)
    "max_turns": 0,               # --max-turns N (0 = 제한 없음)
    "max_budget_usd": 0.0,        # --max-budget-usd (0.0 = 제한 없음)
    "append_system_prompt": "",   # --append-system-prompt
    "bare": False,                # --bare: 훅/플러그인 생략으로 응답속도 향상 (True = 훅 비활성화)
}


def _load() -> dict[str, dict]:
    p = _data_file()
    if p.exists():
        try:
            return json.loads(p.read_text())
        except (json.JSONDecodeError, OSError):
            pass
    return {}


def _save(data: dict) -> None:
    p = _data_file()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(data, ensure_ascii=False, indent=2))


def get_config(chat_id: int | str) -> dict:
    data = _load()
    stored = data.get(str(chat_id), {})
    return {**DEFAULTS, **stored}


def set_config(chat_id: int | str, key: str, value: str) -> str:
    """Set a config value. Returns error message or empty string on success."""
    if key not in DEFAULTS:
        return f"알 수 없는 키: `{key}`\n사용 가능: {', '.join(DEFAULTS.keys())}"
    data = _load()
    key_str = str(chat_id)
    cfg = data.get(key_str, {})

    # 타입 변환
    default = DEFAULTS[key]
    if isinstance(default, bool):
        if value.lower() in ("true", "1", "yes", "on"):
            cfg[key] = True
        elif value.lower() in ("false", "0", "no", "off"):
            cfg[key] = False
        else:
            return f"`{key}`은 true/false 값이어야 합니다"
    else:
        cfg[key] = value

    data[key_str] = cfg
    _save(data)
    return ""
