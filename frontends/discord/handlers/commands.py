"""Slash command scaffolding.

Phase 2 mounts only /ping and /status to prove slash-command sync end-to-end.
Phase 3 will port these Telegram commands (existing implementations live in
`frontends/telegram/handlers/commands.py`):

    /model /effort /budget /remote /clear /wd /reload /version /usage
    /agent /new /fork /sessions /resume /schedule /delegate /config
    /instruction /allowedtools /download /cancel /status /procs /silent
    /debug /envvars /ws

The porting strategy is per-command extraction of the pure logic (RunConfig
mutation, config_store reads, backend calls) into shared helpers, then
frontend-specific adapters (Telegram InlineKeyboard vs Discord View/Button).
"""
from __future__ import annotations

import logging
from types import ModuleType

import discord
from discord import app_commands
from discord.ext import commands

logger = logging.getLogger(__name__)


def mount_slash_commands(
    bot: commands.Bot,
    *,
    msg_store: ModuleType,
    allowed_user_ids: set[int],
) -> None:
    """Register slash commands on `bot.tree`.

    Only /ping and /status are wired in Phase 2. All others are Phase 3 TODOs.
    """

    def _guard(interaction: discord.Interaction) -> bool:
        if allowed_user_ids and interaction.user.id not in allowed_user_ids:
            logger.warning(
                "Unauthorized slash use by user_id=%s (%s)",
                interaction.user.id,
                interaction.user,
            )
            return False
        return True

    @bot.tree.command(name="ping", description="cokac-discord scaffolding liveness check")
    async def _ping(interaction: discord.Interaction) -> None:
        if not _guard(interaction):
            await interaction.response.send_message(":no_entry: unauthorized", ephemeral=True)
            return
        await interaction.response.send_message(":ping_pong: pong", ephemeral=True)

    @bot.tree.command(name="status", description="Show bot runtime status (scaffolding)")
    async def _status(interaction: discord.Interaction) -> None:
        if not _guard(interaction):
            await interaction.response.send_message(":no_entry: unauthorized", ephemeral=True)
            return
        lines = [
            f"**cokac-discord** (Phase 2 scaffolding)",
            f"user: `{interaction.user}` id=`{interaction.user.id}`",
            f"guilds: {len(bot.guilds)}",
            f"allowlist: {sorted(allowed_user_ids) or 'OPEN (no allowlist)'}",
            f"backend wiring: **not yet — Phase 3**",
        ]
        await interaction.response.send_message("\n".join(lines), ephemeral=True)
