"""Message handler (scaffolding — backend wiring TODO in phase 3).

The stub echoes an ack and closes the loop so the bot is observably alive
before Claude is wired in. Streaming from `claude.stream_response` will
plug into `send_chunked` in phase 3.
"""
from __future__ import annotations

import asyncio
import logging

import discord

logger = logging.getLogger(__name__)

DISCORD_MESSAGE_LIMIT = 2000  # hard limit from Discord API
EDIT_MIN_INTERVAL = 0.25  # per-channel edit rate: 5/sec = 200ms; use 250ms margin


def _split_for_discord(text: str, limit: int = DISCORD_MESSAGE_LIMIT) -> list[str]:
    """Split streamed text into <=limit chunks, preferring newline boundaries."""
    if len(text) <= limit:
        return [text]
    chunks: list[str] = []
    remaining = text
    while len(remaining) > limit:
        cut = remaining.rfind("\n", 0, limit)
        if cut == -1 or cut < limit // 2:
            cut = limit
        chunks.append(remaining[:cut])
        remaining = remaining[cut:].lstrip("\n")
    if remaining:
        chunks.append(remaining)
    return chunks


async def send_chunked(channel: discord.abc.Messageable, text: str) -> list[discord.Message]:
    """Send text as one or more messages respecting the 2000-char limit."""
    sent: list[discord.Message] = []
    for chunk in _split_for_discord(text):
        msg = await channel.send(chunk)
        sent.append(msg)
        await asyncio.sleep(EDIT_MIN_INTERVAL)
    return sent


async def handle_message(bot: discord.Client, message: discord.Message) -> None:
    """Route an incoming user message to the backend (TODO)."""
    # TODO(phase-3): wire to backend_factory.get_backend().stream_response(...)
    # and stream via edit_message; for now, ack to prove the bot is alive.
    logger.info(
        "dm from %s (ch=%s): %s",
        message.author,
        message.channel.id,
        message.content[:80],
    )
    ack = (
        f":wrench: cokac-discord scaffolding online. "
        f"Backend wiring is Phase 3 work. You said: {message.content[:200]!r}"
    )
    await send_chunked(message.channel, ack)
