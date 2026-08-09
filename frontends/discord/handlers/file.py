"""Discord attachment ingestion.

Downloads every `discord.Message.attachments` entry to ~/.cokac-discord/uploads/
and returns the resulting paths so `handle_message` can prepend
"[첨부파일: <path>]" markers to the Claude prompt.

Unlike Telegram (Documents vs Photos are separate), Discord surfaces
everything as `discord.Attachment` with `.url`, `.filename`, `.size`,
`.read()`. Files are cleaned up by best-effort TTL sweeps on the next
save (30 min) rather than a scheduled job — simpler than porting the
JobQueue callback.
"""
from __future__ import annotations

import logging
import time
from pathlib import Path

import discord

from config_store import get_config
from state import state_dir

logger = logging.getLogger(__name__)

UPLOAD_TTL = 1800  # 30 minutes
DEFAULT_MAX_UPLOAD_MB = 25  # Discord non-nitro default upload cap


def _upload_dir() -> Path:
    d = state_dir() / "uploads"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _sweep_expired(directory: Path, ttl: int = UPLOAD_TTL) -> None:
    """Best-effort TTL cleanup — remove files older than ttl seconds."""
    now = time.time()
    for p in directory.iterdir():
        try:
            if p.is_file() and (now - p.stat().st_mtime) > ttl:
                p.unlink(missing_ok=True)
        except Exception as exc:
            logger.debug("sweep skip %s: %s", p, exc)


async def save_attachments(message: discord.Message) -> list[Path]:
    """Persist every attachment to the state uploads dir. Returns saved paths.

    Attachments over `max_upload_mb` (channel config, default 25MB) are
    skipped with an inline reply so the user knows something was dropped.
    """
    if not message.attachments:
        return []

    directory = _upload_dir()
    _sweep_expired(directory)

    chat_id = message.channel.id
    cfg = get_config(chat_id)
    max_mb = int(cfg.get("max_upload_mb") or DEFAULT_MAX_UPLOAD_MB)
    max_bytes = max_mb * 1024 * 1024

    saved: list[Path] = []
    skipped: list[str] = []
    for att in message.attachments:
        if att.size and att.size > max_bytes:
            mb = att.size / 1024 / 1024
            skipped.append(f"{att.filename} ({mb:.1f}MB)")
            continue

        # Deduplicate filename with a timestamp when it already exists
        target = directory / att.filename
        if target.exists():
            stem, dot, ext = att.filename.rpartition(".")
            base = stem if dot else att.filename
            suffix = ("." + ext) if dot else ""
            target = directory / f"{base}_{int(time.time())}{suffix}"

        try:
            await att.save(fp=target)
            saved.append(target)
        except Exception as exc:
            logger.warning("attachment save failed (%s): %s", att.filename, exc)

    if skipped:
        try:
            await message.reply(
                f":warning: 크기 초과로 무시된 파일: `{', '.join(skipped)}` "
                f"(현재 상한 {max_mb}MB — `/config action:set key:max_upload_mb value:...`)",
                mention_author=False,
            )
        except Exception:
            pass

    return saved
