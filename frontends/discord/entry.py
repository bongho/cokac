"""Discord frontend entrypoint (scaffolding).

Establishes a minimal discord.py 2.x bot that:
  - authenticates as a user-application bot via DISCORD_BOT_TOKEN
  - enforces a DISCORD_ALLOWED_USERS allowlist (personal DM only)
  - logs incoming/outgoing message IDs (for /clear parity with Telegram)
  - dispatches DMs to a message handler stub and mounts /ping /status
    slash commands

Backend (claude.py) wiring is deliberately deferred — this file must
import cleanly and go online without touching Claude yet. Phase 3 will:
  1. port /model /effort /budget /remote /clear /wd /reload /version /usage
  2. wire on_message to backend.stream_response with 2000-char chunking
     and 250ms edit rate-limit
  3. port scheduler + file upload/download
"""
from __future__ import annotations

import logging
import os
import sys
from pathlib import Path

# CRITICAL: set COKAC_STATE_DIR BEFORE importing any store module that
# reads it lazily (session, config_store, agents_store, workspace_store,
# msg_store, scheduler). Without this the Discord frontend would clobber
# the Telegram bot's state files at ~/.cokac/data/.
STATE_DIR = Path.home() / ".cokac-discord"
STATE_DIR.mkdir(parents=True, exist_ok=True)
(STATE_DIR / "data").mkdir(exist_ok=True)
(STATE_DIR / "uploads").mkdir(exist_ok=True)
os.environ["COKAC_STATE_DIR"] = str(STATE_DIR)

try:
    from dotenv import load_dotenv
    load_dotenv(Path.home() / ".cokac" / ".env")
except ImportError:
    pass

import discord
from discord.ext import commands

from . import msg_store


class _TokenRedactor(logging.Filter):
    """Mask DISCORD_BOT_TOKEN in log records."""

    def __init__(self) -> None:
        super().__init__()
        self._token: str | None = None

    def _get_token(self) -> str | None:
        if self._token is None:
            self._token = os.environ.get("DISCORD_BOT_TOKEN")
        return self._token

    def filter(self, record: logging.LogRecord) -> bool:
        token = self._get_token()
        if not token:
            return True
        if record.args:
            try:
                record.msg = record.getMessage().replace(token, "***")
            except Exception:
                record.msg = str(record.msg).replace(token, "***")
            record.args = None
        else:
            record.msg = str(record.msg).replace(token, "***")
        if record.exc_info and record.exc_info[1]:
            exc_msg = str(record.exc_info[1])
            if token in exc_msg:
                record.exc_info = None
                record.exc_text = exc_msg.replace(token, "***")
        return True


_redactor = _TokenRedactor()

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    handlers=[
        logging.StreamHandler(sys.stdout),
        logging.FileHandler(STATE_DIR / "bot.log"),
    ],
)
for _h in logging.root.handlers:
    _h.addFilter(_redactor)
logging.getLogger("discord").addFilter(_redactor)

logger = logging.getLogger(__name__)


def _get_allowed_user_ids() -> set[int]:
    raw = os.environ.get("DISCORD_ALLOWED_USERS", "").strip()
    if not raw:
        return set()
    return {int(x.strip()) for x in raw.split(",") if x.strip().isdigit()}


ALLOWED_USER_IDS = _get_allowed_user_ids()


def _authorized(user_id: int) -> bool:
    if not ALLOWED_USER_IDS:
        return True
    return user_id in ALLOWED_USER_IDS


def _build_bot() -> commands.Bot:
    intents = discord.Intents.default()
    intents.message_content = True
    intents.dm_messages = True
    intents.guild_messages = True

    bot = commands.Bot(
        command_prefix="!!__unused__",  # slash-first; text prefix unused
        intents=intents,
        help_command=None,
    )

    @bot.event
    async def on_ready() -> None:
        logger.info(
            "Bot online as %s (id=%s). allowed_users=%s guilds=%d",
            bot.user,
            bot.user.id if bot.user else "?",
            sorted(ALLOWED_USER_IDS) or "OPEN",
            len(bot.guilds),
        )
        try:
            if bot.guilds:
                guild = bot.guilds[0]
                bot.tree.copy_global_to(guild=guild)
                synced = await bot.tree.sync(guild=guild)
                logger.info(
                    "Synced %d slash command(s) to guild '%s' (%s).",
                    len(synced),
                    guild.name,
                    guild.id,
                )
            else:
                synced = await bot.tree.sync()
                logger.info("Synced %d global slash command(s).", len(synced))
        except Exception as exc:
            logger.warning("Slash sync failed: %s", exc)

        # Scheduler polling loop
        try:
            from .scheduler import start_scheduler
            start_scheduler(bot)
        except Exception as exc:
            logger.warning("scheduler init failed: %s", exc)

    @bot.event
    async def on_message(message: discord.Message) -> None:
        # Log bot's OWN outgoing messages for /clear batch-delete support.
        # Every path (channel.send / message.reply / interaction.followup /
        # interaction.response.send_message) surfaces here as an on_message
        # event with author == bot.user — one place to hook them all.
        if bot.user is not None and message.author.id == bot.user.id:
            msg_store.log(message.channel.id, message.id)
            return

        if message.author.bot:
            return
        if not _authorized(message.author.id):
            logger.warning(
                "Unauthorized message from user_id=%s (%s)",
                message.author.id,
                message.author,
            )
            return

        msg_store.log(message.channel.id, message.id)

        # Shell prefix routing (!cmd, !&cmd) — but not the double-'!' escape.
        text = message.content or ""
        if text.startswith("!") and not text.startswith("!!"):
            from .handlers.shell import handle_shell
            await handle_shell(message)
            return

        # Default: route to Claude Code via message handler.
        from .handlers.message import handle_message
        await handle_message(bot, message)

    # Slash commands are mounted lazily as well, so `handlers.commands`
    # can evolve without breaking the entry contract.
    from .handlers.commands import mount_slash_commands
    mount_slash_commands(bot, msg_store=msg_store, allowed_user_ids=ALLOWED_USER_IDS)

    return bot


def main() -> None:
    token = os.environ.get("DISCORD_BOT_TOKEN")
    if not token:
        logger.error(
            "DISCORD_BOT_TOKEN is not set. Add it to ~/.cokac/.env "
            "before running with COKAC_FRONTEND=discord."
        )
        sys.exit(1)

    bot = _build_bot()
    logger.info("Discord bot starting…")
    bot.run(token, log_handler=None)  # reuse root logging config


if __name__ == "__main__":
    main()
