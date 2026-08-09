"""Discord shell handler stub — `!cmd` / `!&cmd` port is Phase 3 work.

Telegram parses text prefixed by `!` (sync) or `!&` (background). The
Discord adapter will apply the same regex to `message.content` before
Claude routing (see entry.py on_message).
"""
from __future__ import annotations
