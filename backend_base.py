"""Backend abstraction — Protocol + shared result type + RunConfig."""
from __future__ import annotations

from collections.abc import AsyncGenerator
from dataclasses import dataclass, field
from typing import Protocol


@dataclass
class BackendResult:
    text: str
    session_id: str
    cost_usd: float = 0.0
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_creation_tokens: int = 0


@dataclass
class RunConfig:
    prompt: str
    session_id: str | None = None
    system_prompt: str | None = None
    work_dir: str | None = None
    allowed_tools: list[str] | None = None
    fork: bool = False
    model: str | None = None                  # --model sonnet|opus|haiku
    effort: str | None = None                 # --effort low|medium|high|max
    max_turns: int | None = None              # --max-turns N
    max_budget_usd: float | None = None       # --max-budget-usd X
    bare: bool = False                        # --bare (스케줄러 전용)
    append_system_prompt: str | None = None   # --append-system-prompt


class Backend(Protocol):
    async def stream(
        self,
        chat_id: int,
        run_cfg: RunConfig,
    ) -> AsyncGenerator[tuple[str, str | None, dict | None], None]: ...

    async def run(
        self,
        chat_id: int,
        run_cfg: RunConfig,
    ) -> BackendResult: ...
