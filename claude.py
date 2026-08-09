"""Claude Code subprocess wrapper with streaming support."""
from __future__ import annotations

import asyncio
import json
import os
from collections.abc import AsyncGenerator
from dataclasses import replace
from pathlib import Path

from backend_base import RunConfig

CLAUDE_BIN = os.environ.get("CLAUDE_BIN") or str(Path.home() / ".local/bin/claude")
WORK_DIR = os.environ.get("WORK_DIR") or str(Path.home())
READLINE_TIMEOUT = int(os.environ.get("CLAUDE_READLINE_TIMEOUT", "120"))
EXCLUDE_DYNAMIC = os.environ.get("CLAUDE_EXCLUDE_DYNAMIC", "").lower() in ("1", "true")


class ClaudeResult:
    def __init__(
        self,
        text: str,
        session_id: str,
        cost_usd: float,
        input_tokens: int = 0,
        output_tokens: int = 0,
        cache_read_tokens: int = 0,
        cache_creation_tokens: int = 0,
    ):
        self.text = text
        self.session_id = session_id
        self.cost_usd = cost_usd
        self.input_tokens = input_tokens
        self.output_tokens = output_tokens
        self.cache_read_tokens = cache_read_tokens
        self.cache_creation_tokens = cache_creation_tokens


def _build_cmd(output_format: str, run_cfg: RunConfig) -> list[str]:
    cmd = [
        CLAUDE_BIN,
        "--print",
        "--output-format", output_format,
        "--permission-mode", "auto",
    ]
    if output_format == "stream-json":
        cmd += ["--verbose", "--include-partial-messages"]
    if run_cfg.model:
        cmd += ["--model", run_cfg.model]
    if run_cfg.effort:
        cmd += ["--effort", run_cfg.effort]
    if run_cfg.max_turns:
        cmd += ["--max-turns", str(run_cfg.max_turns)]
    if run_cfg.max_budget_usd:
        cmd += ["--max-budget-usd", str(run_cfg.max_budget_usd)]
    if run_cfg.bare:
        cmd.append("--bare")
    if run_cfg.session_id:
        cmd += ["--resume", run_cfg.session_id]
    if run_cfg.fork and run_cfg.session_id:
        cmd.append("--fork-session")
    if run_cfg.system_prompt:
        cmd += ["--system-prompt", run_cfg.system_prompt]
    if run_cfg.append_system_prompt:
        cmd += ["--append-system-prompt", run_cfg.append_system_prompt]
    if run_cfg.allowed_tools:
        cmd += ["--allowed-tools", ",".join(run_cfg.allowed_tools)]
    if EXCLUDE_DYNAMIC:
        cmd.append("--exclude-dynamic-system-prompt-sections")
    cmd.append(run_cfg.prompt)
    return cmd


class SessionNotFoundError(RuntimeError):
    """세션 ID가 Claude 스토어에 없을 때."""


async def _stream_once(
    run_cfg: RunConfig,
) -> AsyncGenerator[tuple[str, str | None, dict | None], None]:
    cmd = _build_cmd("stream-json", run_cfg)
    cwd = run_cfg.work_dir or WORK_DIR
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        cwd=cwd,
        limit=4 * 1024 * 1024,
    )

    seen_text = ""
    got_any_output = False

    try:
        while True:
            try:
                raw_line = await asyncio.wait_for(proc.stdout.readline(), timeout=READLINE_TIMEOUT)
            except asyncio.TimeoutError:
                raise TimeoutError(f"Claude 응답 없음 ({READLINE_TIMEOUT}초 초과)")
            if not raw_line:
                break
            got_any_output = True
            line = raw_line.decode("utf-8", errors="replace").strip()
            if not line:
                continue
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue

            event_type = event.get("type")

            if event_type == "assistant":
                content = event.get("message", {}).get("content", [])
                for block in content:
                    if block.get("type") == "tool_use":
                        tool_name = block.get("name", "")
                        yield f"__STATUS__:{tool_name}", None, None
                full_text = "".join(
                    block.get("text", "") for block in content if block.get("type") == "text"
                )
                if full_text and full_text != seen_text:
                    delta = full_text[len(seen_text):]
                    seen_text = full_text
                    yield delta, None, None

            elif event_type == "result":
                result_session_id = event.get("session_id")
                usage = event.get("usage", {})
                yield "", result_session_id, usage  # signal completion

        await proc.wait()

        # stdout이 없고 exit != 0 이면 stderr에서 이유 확인
        if not got_any_output and proc.returncode != 0:
            try:
                stderr_out = (await asyncio.wait_for(proc.stderr.read(), timeout=5)).decode("utf-8", errors="replace")
            except Exception:
                stderr_out = ""
            if "No conversation found with session ID" in stderr_out:
                raise SessionNotFoundError(stderr_out.strip())
    finally:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()


async def stream_response(
    run_cfg: RunConfig,
) -> AsyncGenerator[tuple[str, str | None, dict | None], None]:
    """
    Yield (text_chunk, session_id_or_None, usage_or_None) tuples.
    세션 ID가 유효하지 않으면 자동으로 새 세션으로 재시도.
    """
    try:
        async for item in _stream_once(run_cfg):
            yield item
    except SessionNotFoundError:
        # 무효 세션 — session_id 없이 새 세션으로 재시도
        async for item in _stream_once(replace(run_cfg, session_id=None, fork=False)):
            yield item


async def run(run_cfg: RunConfig) -> ClaudeResult:
    """Run Claude and return full result (non-streaming). Retries once on failure."""
    cmd = _build_cmd("json", run_cfg)
    cwd = run_cfg.work_dir or WORK_DIR

    for attempt in range(2):
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            cwd=cwd,
        )
        try:
            stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=READLINE_TIMEOUT)
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()
            return ClaudeResult(text=f"⏱ 타임아웃 ({READLINE_TIMEOUT}초 초과)", session_id="", cost_usd=0.0)
        try:
            data = json.loads(stdout.decode("utf-8", errors="replace"))
            if not data.get("result") and attempt == 0:
                await asyncio.sleep(2)
                continue
            usage = data.get("usage", {})
            return ClaudeResult(
                text=data.get("result", ""),
                session_id=data.get("session_id", ""),
                cost_usd=data.get("total_cost_usd", 0.0),
                input_tokens=usage.get("input_tokens", 0),
                output_tokens=usage.get("output_tokens", 0),
                cache_read_tokens=usage.get("cache_read_input_tokens", 0),
                cache_creation_tokens=usage.get("cache_creation_input_tokens", 0),
            )
        except (json.JSONDecodeError, AttributeError):
            if attempt == 0:
                await asyncio.sleep(2)
                continue
            return ClaudeResult(
                text=stdout.decode("utf-8", errors="replace"),
                session_id="",
                cost_usd=0.0,
            )

    return ClaudeResult(text="", session_id="", cost_usd=0.0)


async def create_remote_session(description: str) -> str:
    """--remote 플래그로 claude.ai 웹 세션 생성 후 URL 반환."""
    cmd = [CLAUDE_BIN, "--remote", description]
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        cwd=WORK_DIR,
    )
    stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=30)
    output = stdout.decode("utf-8", errors="replace").strip()
    try:
        data = json.loads(output)
        return data.get("url") or data.get("result") or output
    except json.JSONDecodeError:
        return output
