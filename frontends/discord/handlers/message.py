"""Discord message handler — wires DM/channel input to Claude Code.

Streaming pipe: Discord message → backend.stream() (subprocess claude CLI
stdin/stdout) → chunked message edit back to Discord.

Discord-specific tuning vs Telegram:
- 2000-char hard limit per message (Telegram: 4096) — chunk into multiple
  messages, editing only the tail.
- Edit rate ceiling ~5/sec/channel — 1.0s minimum interval between edits.
- No native "typing indicator" persistence; discord.py's async-context
  manager keeps it alive for the duration of the block.
"""
from __future__ import annotations

import asyncio
import logging
import tempfile
import time
from pathlib import Path

import discord

import session as session_store
import task_manager
from backend_factory import get_backend
from config_store import get_config, set_config

logger = logging.getLogger(__name__)

DISCORD_MSG_LIMIT = 2000
CHUNK_SIZE = 1900          # leave 100 chars for streaming suffix ("\n▌ 42s")
EDIT_INTERVAL = 1.0        # min seconds between edits (Discord: 5 edits/sec/channel)

TOOL_LABELS: dict[str, str] = {
    "Read": "📖 파일 읽는 중...",
    "Write": "✏️ 파일 작성 중...",
    "Edit": "✏️ 파일 수정 중...",
    "Bash": "💻 명령어 실행 중...",
    "Glob": "🔍 파일 검색 중...",
    "Grep": "🔍 코드 검색 중...",
    "WebFetch": "🌐 웹 요청 중...",
    "WebSearch": "🔍 웹 검색 중...",
    "Agent": "🤖 에이전트 실행 중...",
    "TodoWrite": "📝 할 일 정리 중...",
}


def _build_run_cfg(cfg: dict, prompt: str, session_id: str | None = None):
    """RunConfig factory — mirrors telegram/_build_run_cfg."""
    from backend_base import RunConfig

    allowed_tools: list[str] | None = (
        [t.strip() for t in cfg["allowed_tools"].split(",") if t.strip()]
        if cfg.get("allowed_tools") else None
    )
    return RunConfig(
        prompt=prompt,
        session_id=session_id,
        system_prompt=cfg.get("agent_hint") or None,
        work_dir=cfg.get("work_dir") or None,
        allowed_tools=allowed_tools,
        fork=False,
        model=cfg.get("claude_model") or None,
        effort=cfg.get("effort") or None,
        max_turns=int(cfg["max_turns"]) if cfg.get("max_turns") else None,
        max_budget_usd=float(cfg["max_budget_usd"]) if cfg.get("max_budget_usd") else None,
        append_system_prompt=cfg.get("append_system_prompt") or None,
        bare=bool(cfg.get("bare", False)),
    )


def _split_into_chunks(text: str, size: int = CHUNK_SIZE) -> list[str]:
    """Split text into <=size chunks, preferring newline boundaries.

    Returns at least one chunk (possibly empty string) so callers can
    unconditionally index [0].
    """
    if not text:
        return [""]
    chunks: list[str] = []
    remaining = text
    while len(remaining) > size:
        cut = remaining.rfind("\n", 0, size)
        if cut == -1 or cut < size // 2:
            cut = size
        chunks.append(remaining[:cut])
        remaining = remaining[cut:].lstrip("\n")
    chunks.append(remaining)
    return chunks


async def _apply_chunks_to_messages(
    channel: discord.abc.Messageable,
    messages: list[discord.Message],
    chunks: list[str],
    *,
    suffix: str = "",
) -> None:
    """Ensure messages[i].content == chunks[i] + (suffix on last).

    - Edits changed messages in place; sends new messages for chunks
      beyond len(messages). The `messages` list is mutated in place so
      callers can maintain state across successive calls.
    - Only the LAST chunk carries the streaming suffix (e.g. "▌ 42s")
      so intermediate messages read as clean finalized content.
    """
    for i, chunk in enumerate(chunks):
        is_last = i == len(chunks) - 1
        display = chunk + (suffix if is_last and suffix else "")
        # Discord rejects empty content on send; guarantee a placeholder glyph
        if not display.strip():
            display = "…"
        if i < len(messages):
            # Skip no-op edits to avoid rate-limit burn
            if messages[i].content != display:
                try:
                    await messages[i].edit(content=display)
                except discord.HTTPException as exc:
                    logger.debug("edit failed for chunk %d: %s", i, exc)
        else:
            try:
                sent = await channel.send(display)
                messages.append(sent)
            except discord.HTTPException as exc:
                logger.warning("send failed for chunk %d: %s", i, exc)
                break


async def _stream_claude_to_discord(
    channel: discord.abc.Messageable,
    chat_id: int,
    run_cfg,
    initial_msg: discord.Message,
) -> tuple[str, str | None, dict]:
    """Consume backend.stream() and mirror it into Discord messages.

    Returns (final_text, session_id_or_None, usage_dict).
    """
    backend = get_backend(chat_id)
    cfg = get_config(chat_id)
    silent = bool(cfg.get("silent", False))
    edit_interval = float(cfg.get("edit_interval") or EDIT_INTERVAL)

    messages: list[discord.Message] = [initial_msg]
    buffer = ""
    last_edit = 0.0
    start = time.monotonic()
    new_session_id: str | None = None
    final_usage: dict = {}
    first_token = True
    current_status: str | None = None  # tool label currently displayed on last msg

    async for delta, result_sid, usage in backend.stream(chat_id, run_cfg):
        if result_sid:
            new_session_id = result_sid
            final_usage = usage or {}
            break

        # Tool status events → briefly show label on the tail message; the
        # next content chunk will overwrite it.
        if delta.startswith("__STATUS__:"):
            tool_name = delta.split(":", 1)[1]
            if silent:
                continue
            label = TOOL_LABELS.get(tool_name, f"🔧 {tool_name} 실행 중...")
            current_status = label
            elapsed = int(time.monotonic() - start)
            chunks = _split_into_chunks(buffer)
            suffix = f"\n{label}  ·  _{elapsed}s_" if buffer else label
            try:
                await messages[-1].edit(content=(chunks[-1] + suffix)[:DISCORD_MSG_LIMIT])
                last_edit = time.monotonic()
            except discord.HTTPException:
                pass
            continue

        buffer += delta
        if first_token and buffer:
            first_token = False

        now = time.monotonic()
        if now - last_edit < edit_interval:
            continue
        last_edit = now
        elapsed = int(now - start)
        chunks = _split_into_chunks(buffer)
        await _apply_chunks_to_messages(
            channel, messages, chunks, suffix=f"\n▌ _{elapsed}s_"
        )
        current_status = None

    # Final flush — no streaming suffix
    chunks = _split_into_chunks(buffer)
    await _apply_chunks_to_messages(channel, messages, chunks, suffix="")

    return buffer, new_session_id, final_usage


async def handle_message(bot: discord.Client, message: discord.Message) -> None:
    """Route an incoming user message to Claude and stream the reply back."""
    from .file import save_attachments  # avoid module-load cycle

    text = (message.content or "").strip()
    channel = message.channel
    chat_id = channel.id  # Discord uses channel.id as the per-conversation key

    # Ingest attachments first — if the message is attachment-only, we still
    # want to inject the file paths into Claude's context.
    attachment_paths: list = []
    if message.attachments:
        attachment_paths = await save_attachments(message)

    if not text and not attachment_paths:
        return

    if task_manager.is_running(chat_id):
        await channel.send("⚠️ 이미 작업이 실행 중입니다. 완료를 기다려주세요.")
        return

    cfg = get_config(chat_id)
    session_id: str | None = None
    if cfg.get("pending_new_session"):
        set_config(chat_id, "pending_new_session", "false")
    elif cfg.get("auto_resume"):
        session_id = session_store.get_latest_session_id(chat_id)

    if attachment_paths:
        file_lines = "\n".join(f"[첨부파일: {p}]" for p in attachment_paths)
        prompt = f"{file_lines}\n\n{text}" if text else file_lines
    else:
        prompt = text

    run_cfg = _build_run_cfg(cfg, prompt, session_id)

    async def _worker() -> None:
        placeholder = await channel.send("⚡ 작업 시작됨")
        start_time = time.monotonic()
        try:
            async with channel.typing():
                final_text, new_sid, usage = await _stream_claude_to_discord(
                    channel, chat_id, run_cfg, placeholder
                )
        except asyncio.CancelledError:
            try:
                await placeholder.edit(content="🛑 작업이 취소되었습니다.")
            except Exception:
                pass
            raise
        except Exception as exc:
            logger.exception("stream failed")
            try:
                await placeholder.edit(content=f"❌ 오류: {exc}")
            except Exception:
                pass
            return

        elapsed = time.monotonic() - start_time
        debug = bool(cfg.get("debug", False))
        if debug and usage:
            cost = usage.get("cost_usd") or usage.get("total_cost_usd") or 0.0
            in_tok = usage.get("input_tokens", 0)
            out_tok = usage.get("output_tokens", 0)
            footer = (
                f"\n\n---\n⏱ {elapsed:.1f}s · 💰 ${cost:.4f}"
                f" · 📥{in_tok} 📤{out_tok}"
            )
            try:
                await channel.send(footer)
            except Exception:
                pass

        if new_sid:
            session_store.save_session(chat_id, new_sid)
            if usage:
                session_store.update_session_stats(
                    chat_id,
                    new_sid,
                    cost_usd=float(
                        usage.get("cost_usd") or usage.get("total_cost_usd") or 0.0
                    ),
                    input_tokens=int(usage.get("input_tokens", 0)),
                    output_tokens=int(usage.get("output_tokens", 0)),
                    cache_read_tokens=int(usage.get("cache_read_input_tokens", 0)),
                    cache_creation_tokens=int(
                        usage.get("cache_creation_input_tokens", 0)
                    ),
                )

    task_manager.start_task(chat_id, _worker())
