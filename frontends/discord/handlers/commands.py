"""Discord slash commands — port of frontends/telegram/handlers/commands.py.

Design principles (see phase-3 SPEC decisions):
- Ephemeral by default (`ephemeral=True`) so bot config/setup traffic
  stays private even when the bot is used in a public channel.
- Telegram's InlineKeyboard flows are flattened to slash subcommands
  (`/sessions action:list`, `/agent action:create name:X prompt:Y`, ...)
  — Discord-native typed args, no button juggling.
- Frontend-specific: uses `channel.id` as the per-conversation key
  (Telegram used `chat_id`).
"""
from __future__ import annotations

import asyncio
import logging
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from types import ModuleType

import discord
from discord import app_commands
from discord.ext import commands

import agents_store
import claude as _claude
import config_store
import session as session_store
import task_manager
import workspace_store
from backend_base import RunConfig
from backend_factory import get_backend
from frontends.telegram.scheduler import (
    add_schedule as _add_schedule,
    delete_schedule as _delete_schedule,
    get_schedules as _get_schedules,
    parse_cron as _parse_cron,
)

logger = logging.getLogger(__name__)

_KNOWN_TOOLS = {
    "Bash", "Read", "Write", "Edit", "Glob", "Grep",
    "WebFetch", "WebSearch", "Agent", "TodoWrite",
}


def _persist_result(chat_id: int, result, name: str | None = None) -> None:
    if not result.session_id:
        return
    session_store.save_session(chat_id, result.session_id, name)
    session_store.update_session_stats(
        chat_id, result.session_id,
        cost_usd=result.cost_usd,
        input_tokens=result.input_tokens,
        output_tokens=result.output_tokens,
        cache_read_tokens=result.cache_read_tokens,
        cache_creation_tokens=result.cache_creation_tokens,
    )


def _mask(val: str | None) -> str:
    if not val:
        return "(미설정)"
    return val[:6] + "..." if len(val) > 6 else "***"


def _cap(text: str, limit: int = 1900) -> str:
    """Ensure text fits in one Discord message; append '...' when trimmed."""
    if len(text) <= limit:
        return text
    return text[: limit - 3] + "..."


def mount_slash_commands(
    bot: commands.Bot,
    *,
    msg_store: ModuleType,
    allowed_user_ids: set[int],
) -> None:
    """Register all slash commands on `bot.tree`. Phase 3.2: 26 commands ported."""

    def _guard(interaction: discord.Interaction) -> bool:
        if allowed_user_ids and interaction.user.id not in allowed_user_ids:
            logger.warning(
                "Unauthorized slash use by user_id=%s (%s)",
                interaction.user.id, interaction.user,
            )
            return False
        return True

    async def _deny(interaction: discord.Interaction) -> None:
        await interaction.response.send_message(":no_entry: unauthorized", ephemeral=True)

    # ────────────────────────────────────────────────
    # /ping — liveness
    # ────────────────────────────────────────────────
    @bot.tree.command(name="ping", description="cokac-discord liveness check")
    async def _ping(interaction: discord.Interaction) -> None:
        if not _guard(interaction):
            return await _deny(interaction)
        await interaction.response.send_message(":ping_pong: pong", ephemeral=True)

    # ────────────────────────────────────────────────
    # /help — command overview
    # ────────────────────────────────────────────────
    @bot.tree.command(name="help", description="Show all available commands")
    async def _help(interaction: discord.Interaction) -> None:
        if not _guard(interaction):
            return await _deny(interaction)
        text = (
            "**COKAC — Claude Code Discord Bot**\n"
            "메시지 보내면 Claude가 응답합니다.\n\n"
            "**세션**: `/new` `/sessions` `/resume` `/fork` `/clear` `/cancel`\n"
            "**설정**: `/model` `/effort` `/budget` `/instruction` `/allowedtools` `/wd` "
            "`/config` `/silent` `/debug` `/envvars`\n"
            "**에이전트**: `/agent` `/delegate`\n"
            "**워크스페이스**: `/ws`\n"
            "**파일**: `/download` (첨부는 그냥 업로드)\n"
            "**셸**: 메시지 앞에 `!` 붙이면 실행 · `!&`는 백그라운드\n"
            "**스케줄**: `/schedule` `/schedules`\n"
            "**현황**: `/status` `/procs` `/usage` `/version` `/reload`\n"
            "**기타**: `/remote`"
        )
        await interaction.response.send_message(text, ephemeral=True)

    # ────────────────────────────────────────────────
    # /status
    # ────────────────────────────────────────────────
    @bot.tree.command(name="status", description="Show current task execution status")
    async def _status(interaction: discord.Interaction) -> None:
        if not _guard(interaction):
            return await _deny(interaction)
        chat_id = interaction.channel_id
        elapsed = task_manager.elapsed_seconds(chat_id)
        if elapsed is not None:
            msg = f":gear: 작업 실행 중 — 경과 {int(elapsed)}초"
        else:
            msg = ":white_check_mark: 실행 중인 작업 없음"
        await interaction.response.send_message(msg, ephemeral=True)

    # ────────────────────────────────────────────────
    # /model
    # ────────────────────────────────────────────────
    @bot.tree.command(name="model", description="Claude 모델 선택 (sonnet/opus/haiku 등)")
    @app_commands.describe(name="sonnet / opus / haiku 등. 'off' 로 초기화")
    async def _model(interaction: discord.Interaction, name: str | None = None) -> None:
        if not _guard(interaction):
            return await _deny(interaction)
        chat_id = interaction.channel_id
        if not name:
            cfg = config_store.get_config(chat_id)
            current = cfg.get("claude_model") or "(CLI 기본값)"
            await interaction.response.send_message(
                f":robot: 현재 모델: `{current}`\n변경: `/model name:sonnet`  ·  초기화: `/model name:off`",
                ephemeral=True,
            )
            return
        val = name.strip().lower()
        if val == "off":
            config_store.set_config(chat_id, "claude_model", "")
            await interaction.response.send_message(":white_check_mark: 모델 초기화됨.", ephemeral=True)
            return
        config_store.set_config(chat_id, "claude_model", val)
        await interaction.response.send_message(f":white_check_mark: 모델: `{val}`", ephemeral=True)

    # ────────────────────────────────────────────────
    # /effort
    # ────────────────────────────────────────────────
    @bot.tree.command(name="effort", description="추론 깊이 (low/medium/high/max/off)")
    @app_commands.describe(level="low, medium, high, max, off")
    async def _effort(interaction: discord.Interaction, level: str | None = None) -> None:
        if not _guard(interaction):
            return await _deny(interaction)
        chat_id = interaction.channel_id
        valid = ("low", "medium", "high", "max")
        if not level:
            cfg = config_store.get_config(chat_id)
            current = cfg.get("effort") or "(기본값)"
            await interaction.response.send_message(
                f":zap: 현재 effort: **{current}**\n변경: `/effort level:high`  ·  초기화: `/effort level:off`",
                ephemeral=True,
            )
            return
        val = level.strip().lower()
        if val == "off":
            config_store.set_config(chat_id, "effort", "")
            await interaction.response.send_message(":white_check_mark: effort 초기화됨.", ephemeral=True)
            return
        if val not in valid:
            await interaction.response.send_message(
                f":x: 유효한 값: `{', '.join(valid)}` 또는 `off`", ephemeral=True,
            )
            return
        config_store.set_config(chat_id, "effort", val)
        await interaction.response.send_message(f":zap: effort = **{val}**", ephemeral=True)

    # ────────────────────────────────────────────────
    # /budget
    # ────────────────────────────────────────────────
    @bot.tree.command(name="budget", description="요청당 예산 상한 (USD, 0=제한없음)")
    @app_commands.describe(amount="달러 (예: 0.50). 'off' 로 해제")
    async def _budget(interaction: discord.Interaction, amount: str | None = None) -> None:
        if not _guard(interaction):
            return await _deny(interaction)
        chat_id = interaction.channel_id
        if not amount:
            cfg = config_store.get_config(chat_id)
            raw = cfg.get("max_budget_usd") or 0.0
            status = f"${float(raw):.2f}" if raw else "(제한 없음)"
            await interaction.response.send_message(
                f":moneybag: 현재 예산: **{status}**\n변경: `/budget amount:0.50`  ·  해제: `/budget amount:off`",
                ephemeral=True,
            )
            return
        val = amount.strip().lower()
        if val == "off":
            config_store.set_config(chat_id, "max_budget_usd", "0")
            await interaction.response.send_message(":white_check_mark: 예산 제한 해제됨.", ephemeral=True)
            return
        try:
            fv = float(val)
            if fv <= 0:
                raise ValueError
        except ValueError:
            await interaction.response.send_message(":x: 양수 금액이 필요합니다. 예: `/budget amount:0.50`", ephemeral=True)
            return
        config_store.set_config(chat_id, "max_budget_usd", str(fv))
        await interaction.response.send_message(f":moneybag: 예산 상한: `${fv:.2f}`", ephemeral=True)

    # ────────────────────────────────────────────────
    # /remote
    # ────────────────────────────────────────────────
    @bot.tree.command(name="remote", description="Claude.ai 원격 웹 세션 URL 생성")
    @app_commands.describe(description="원격 세션 설명 (선택)")
    async def _remote(interaction: discord.Interaction, description: str | None = None) -> None:
        if not _guard(interaction):
            return await _deny(interaction)
        await interaction.response.defer(ephemeral=True, thinking=True)
        desc = description or "Claude Code remote session"
        try:
            url = await _claude.create_remote_session(desc)
            if url:
                await interaction.followup.send(
                    f":globe_with_meridians: **원격 세션**\n`{desc}`\n{url}",
                    ephemeral=True,
                )
            else:
                await interaction.followup.send(":x: URL을 받지 못했습니다.", ephemeral=True)
        except Exception as exc:
            await interaction.followup.send(f":x: 오류: {exc}", ephemeral=True)

    # ────────────────────────────────────────────────
    # /instruction
    # ────────────────────────────────────────────────
    @bot.tree.command(name="instruction", description="커스텀 시스템 지침 (agent_hint) 설정")
    @app_commands.describe(text="설정할 지침. 'clear' 로 초기화. 비우면 현재 값 표시")
    async def _instruction(interaction: discord.Interaction, text: str | None = None) -> None:
        if not _guard(interaction):
            return await _deny(interaction)
        chat_id = interaction.channel_id
        if not text:
            cfg = config_store.get_config(chat_id)
            hint = cfg.get("agent_hint") or "(없음)"
            await interaction.response.send_message(
                f":clipboard: **현재 지침**\n{_cap(hint)}",
                ephemeral=True,
            )
            return
        if text.strip().lower() == "clear":
            config_store.set_config(chat_id, "agent_hint", "")
            await interaction.response.send_message(":white_check_mark: 커스텀 지침 초기화됨.", ephemeral=True)
            return
        config_store.set_config(chat_id, "agent_hint", text)
        await interaction.response.send_message(f":white_check_mark: 커스텀 지침 저장됨:\n_{_cap(text, 200)}_", ephemeral=True)

    # ────────────────────────────────────────────────
    # /allowedtools
    # ────────────────────────────────────────────────
    @bot.tree.command(name="allowedtools", description="허용 툴 설정 (콤마 구분, 'all' 로 해제)")
    @app_commands.describe(tools="예: Read,Grep,WebSearch 또는 'all'")
    async def _allowedtools(interaction: discord.Interaction, tools: str | None = None) -> None:
        if not _guard(interaction):
            return await _deny(interaction)
        chat_id = interaction.channel_id
        if not tools:
            cfg = config_store.get_config(chat_id)
            current = cfg.get("allowed_tools") or "(제한 없음)"
            await interaction.response.send_message(
                f":wrench: **현재**: `{current}`\n사용 가능: `{', '.join(sorted(_KNOWN_TOOLS))}`",
                ephemeral=True,
            )
            return
        if tools.strip().lower() == "all":
            config_store.set_config(chat_id, "allowed_tools", "")
            await interaction.response.send_message(":white_check_mark: 툴 제한 해제.", ephemeral=True)
            return
        tools_list = [t.strip() for t in tools.replace(",", " ").split() if t.strip()]
        unknown = [t for t in tools_list if t not in _KNOWN_TOOLS]
        if unknown:
            await interaction.response.send_message(
                f":warning: 알 수 없는 툴: `{', '.join(unknown)}`\n사용 가능: `{', '.join(sorted(_KNOWN_TOOLS))}`",
                ephemeral=True,
            )
            return
        value = ",".join(tools_list)
        config_store.set_config(chat_id, "allowed_tools", value)
        await interaction.response.send_message(f":white_check_mark: 허용 툴: `{value}`", ephemeral=True)

    # ────────────────────────────────────────────────
    # /wd
    # ────────────────────────────────────────────────
    @bot.tree.command(name="wd", description="작업 디렉토리 확인/변경")
    @app_commands.describe(path="새 경로 (없으면 현재 값 표시)")
    async def _wd(interaction: discord.Interaction, path: str | None = None) -> None:
        if not _guard(interaction):
            return await _deny(interaction)
        chat_id = interaction.channel_id
        cfg = config_store.get_config(chat_id)
        if not path:
            wd = cfg.get("work_dir") or os.environ.get("WORK_DIR") or os.path.expanduser("~")
            await interaction.response.send_message(f":file_folder: 현재: `{wd}`", ephemeral=True)
            return
        expanded = os.path.realpath(os.path.expanduser(os.path.expandvars(path)))
        if not os.path.isdir(expanded):
            await interaction.response.send_message(f":x: 존재하지 않는 디렉토리: `{expanded}`", ephemeral=True)
            return
        err = config_store.set_config(chat_id, "work_dir", expanded)
        if err:
            await interaction.response.send_message(f":x: {err}", ephemeral=True)
        else:
            await interaction.response.send_message(f":white_check_mark: 작업 디렉토리: `{expanded}`", ephemeral=True)

    # ────────────────────────────────────────────────
    # /silent, /debug (bool toggles)
    # ────────────────────────────────────────────────
    async def _bool_toggle(
        interaction: discord.Interaction, key: str, label: str, value: str | None,
    ) -> None:
        if not _guard(interaction):
            return await _deny(interaction)
        chat_id = interaction.channel_id
        if not value:
            cfg = config_store.get_config(chat_id)
            state = "ON" if cfg.get(key) else "OFF"
            await interaction.response.send_message(
                f"{label}: **{state}**\n변경: `on` 또는 `off`", ephemeral=True,
            )
            return
        val = value.strip().lower()
        if val in ("on", "true", "1"):
            config_store.set_config(chat_id, key, "true")
            await interaction.response.send_message(f"{label} **ON**", ephemeral=True)
        elif val in ("off", "false", "0"):
            config_store.set_config(chat_id, key, "false")
            await interaction.response.send_message(f"{label} **OFF**", ephemeral=True)
        else:
            await interaction.response.send_message(":x: `on` 또는 `off` 를 입력하세요.", ephemeral=True)

    @bot.tree.command(name="silent", description="툴 상태 메시지 표시 토글")
    @app_commands.describe(value="on 또는 off")
    async def _silent(interaction: discord.Interaction, value: str | None = None) -> None:
        await _bool_toggle(interaction, "silent", ":mute: Silent", value)

    @bot.tree.command(name="debug", description="응답 하단 타이밍/비용 표시 토글")
    @app_commands.describe(value="on 또는 off")
    async def _debug(interaction: discord.Interaction, value: str | None = None) -> None:
        await _bool_toggle(interaction, "debug", ":lady_beetle: Debug", value)

    # ────────────────────────────────────────────────
    # /config
    # ────────────────────────────────────────────────
    @bot.tree.command(name="config", description="설정 조회/변경")
    @app_commands.describe(
        action="list 또는 set",
        key="설정 키 (set 시)",
        value="설정 값 (set 시)",
    )
    async def _config(
        interaction: discord.Interaction,
        action: str = "list",
        key: str | None = None,
        value: str | None = None,
    ) -> None:
        if not _guard(interaction):
            return await _deny(interaction)
        chat_id = interaction.channel_id
        action = (action or "list").lower()
        if action == "list":
            cfg = config_store.get_config(chat_id)
            lines = [f"`{k}` = `{v}`" for k, v in cfg.items()]
            await interaction.response.send_message(
                ":gear: **현재 설정**\n" + _cap("\n".join(lines)), ephemeral=True,
            )
            return
        if action == "set":
            if not key or value is None:
                await interaction.response.send_message(":x: `key` 와 `value` 가 필요합니다.", ephemeral=True)
                return
            err = config_store.set_config(chat_id, key, value)
            if err:
                await interaction.response.send_message(f":x: {err}", ephemeral=True)
            else:
                await interaction.response.send_message(f":white_check_mark: `{key}` = `{value}`", ephemeral=True)
            return
        await interaction.response.send_message(":x: `action` 은 `list` 또는 `set`", ephemeral=True)

    # ────────────────────────────────────────────────
    # /envvars
    # ────────────────────────────────────────────────
    @bot.tree.command(name="envvars", description="환경변수 + 현재 설정 스냅샷")
    async def _envvars(interaction: discord.Interaction) -> None:
        if not _guard(interaction):
            return await _deny(interaction)
        chat_id = interaction.channel_id
        cfg = config_store.get_config(chat_id)
        env_lines = [
            f"`DISCORD_BOT_TOKEN` = `{_mask(os.environ.get('DISCORD_BOT_TOKEN'))}`",
            f"`ANTHROPIC_API_KEY` = `{_mask(os.environ.get('ANTHROPIC_API_KEY'))}`",
            f"`OPENAI_API_KEY` = `{_mask(os.environ.get('OPENAI_API_KEY'))}`",
            f"`CLAUDE_BIN` = `{os.environ.get('CLAUDE_BIN', '(기본값)')}`",
            f"`WORK_DIR` = `{os.environ.get('WORK_DIR', '(미설정)')}`",
            f"`COKAC_STATE_DIR` = `{os.environ.get('COKAC_STATE_DIR', '(기본값)')}`",
            f"`DISCORD_ALLOWED_USERS` = `{_mask(os.environ.get('DISCORD_ALLOWED_USERS'))}`",
        ]
        cfg_lines = [f"`{k}` = `{v}`" for k, v in cfg.items()]
        text = (
            ":earth_africa: **환경변수**\n" + "\n".join(env_lines)
            + "\n\n:gear: **채널 설정**\n" + "\n".join(cfg_lines)
        )
        await interaction.response.send_message(_cap(text), ephemeral=True)

    # ────────────────────────────────────────────────
    # /new, /clear, /cancel, /fork, /resume, /sessions
    # ────────────────────────────────────────────────
    @bot.tree.command(name="new", description="새 세션 시작 (다음 메시지부터 fresh)")
    @app_commands.describe(name="세션 이름 (선택)")
    async def _new(interaction: discord.Interaction, name: str | None = None) -> None:
        if not _guard(interaction):
            return await _deny(interaction)
        chat_id = interaction.channel_id
        await interaction.response.defer(ephemeral=True, thinking=True)
        cfg = config_store.get_config(chat_id)
        run_cfg = RunConfig(
            prompt="새 세션을 시작합니다. 준비 완료 메시지를 한 줄로 보내주세요.",
            model=cfg.get("claude_model") or None,
            effort=cfg.get("effort") or None,
            bare=bool(cfg.get("bare", False)),
        )
        try:
            result = await get_backend(chat_id).run(chat_id, run_cfg)
        except Exception as exc:
            await interaction.followup.send(f":x: 오류: {exc}", ephemeral=True)
            return
        if result.session_id:
            _persist_result(chat_id, result, name)
            await interaction.followup.send(
                f":white_check_mark: 새 세션: `{result.session_id[:12]}...` 이름: {name or '(없음)'}",
                ephemeral=True,
            )
        else:
            await interaction.followup.send(f":x: 세션 ID를 받지 못했습니다.\n{_cap(result.text or '', 500)}", ephemeral=True)

    @bot.tree.command(name="clear", description="봇이 보낸 메시지 일괄 삭제 + 다음 메시지 fresh 세션")
    async def _clear(interaction: discord.Interaction) -> None:
        if not _guard(interaction):
            return await _deny(interaction)
        chat_id = interaction.channel_id
        config_store.set_config(chat_id, "pending_new_session", "true")

        # Discord has no batch-delete for messages older than 14 days AND
        # no bulk-delete API in DMs at all. Iterate + best-effort per-message
        # delete (bot can always delete its own outgoing messages).
        await interaction.response.defer(ephemeral=True, thinking=True)
        ids = msg_store.pop_all(chat_id)
        channel = interaction.channel
        deleted, missing = 0, 0
        for mid in ids:
            try:
                msg = await channel.fetch_message(int(mid))
                await msg.delete()
                deleted += 1
            except discord.NotFound:
                missing += 1
            except discord.Forbidden:
                # DM to a different author or missing manage_messages —
                # can only delete own messages
                missing += 1
            except Exception as exc:
                logger.debug("clear delete skip mid=%s: %s", mid, exc)
                missing += 1
        tail = (
            f"\n_(추적됐으나 삭제 불가: {missing}개)_" if missing else ""
        )
        await interaction.followup.send(
            f":broom: **{deleted}개** 봇 메시지 삭제됨.{tail}"
            "\n다음 메시지부터 새 세션으로 시작합니다.",
            ephemeral=True,
        )

    @bot.tree.command(name="cancel", description="실행 중인 작업 취소")
    async def _cancel(interaction: discord.Interaction) -> None:
        if not _guard(interaction):
            return await _deny(interaction)
        chat_id = interaction.channel_id
        if task_manager.cancel_task(chat_id):
            await interaction.response.send_message(":stop_sign: 작업 취소됨.", ephemeral=True)
        else:
            await interaction.response.send_message("실행 중인 작업이 없습니다.", ephemeral=True)

    @bot.tree.command(name="fork", description="현재 세션 분기 (새 브랜치)")
    @app_commands.describe(name="분기 세션 이름 (선택)")
    async def _fork(interaction: discord.Interaction, name: str | None = None) -> None:
        if not _guard(interaction):
            return await _deny(interaction)
        chat_id = interaction.channel_id
        await interaction.response.defer(ephemeral=True, thinking=True)
        session_id = session_store.get_latest_session_id(chat_id)
        if not session_id:
            await interaction.followup.send(":warning: 활성 세션이 없습니다. `/new` 로 시작하세요.", ephemeral=True)
            return
        cfg = config_store.get_config(chat_id)
        run_cfg = RunConfig(
            prompt="세션이 분기됩니다. 준비 완료를 한 줄로 알려주세요.",
            session_id=session_id,
            fork=True,
            model=cfg.get("claude_model") or None,
            effort=cfg.get("effort") or None,
            bare=bool(cfg.get("bare", False)),
        )
        try:
            result = await get_backend(chat_id).run(chat_id, run_cfg)
        except Exception as exc:
            await interaction.followup.send(f":x: 오류: {exc}", ephemeral=True)
            return
        if result.session_id and result.session_id != session_id:
            fork_name = name or f"fork-{result.session_id[:6]}"
            _persist_result(chat_id, result, fork_name)
            session_store.set_active_session(chat_id, result.session_id)
            await interaction.followup.send(
                f":herb: 분기 완료\n원본: `{session_id[:12]}...`\n새: `{result.session_id[:12]}...` ({fork_name})",
                ephemeral=True,
            )
        else:
            await interaction.followup.send(f":warning: 분기된 세션 ID 확인 실패\n{_cap(result.text, 300)}", ephemeral=True)

    @bot.tree.command(name="resume", description="세션 이어받기 (ID 지정 없으면 최신)")
    @app_commands.describe(session_id="세션 ID (선택)")
    async def _resume(interaction: discord.Interaction, session_id: str | None = None) -> None:
        if not _guard(interaction):
            return await _deny(interaction)
        chat_id = interaction.channel_id
        if not session_id:
            session_id = session_store.get_latest_session_id(chat_id)
            if not session_id:
                await interaction.response.send_message(":x: 이어받을 세션이 없습니다.", ephemeral=True)
                return
        session_store.set_active_session(chat_id, session_id)
        await interaction.response.send_message(
            f":white_check_mark: 세션 `{session_id[:12]}...` 활성화됨.", ephemeral=True,
        )

    @bot.tree.command(name="sessions", description="세션 목록 (list/del)")
    @app_commands.describe(action="list 또는 del", session_id="del 시 삭제할 세션 ID")
    async def _sessions(
        interaction: discord.Interaction,
        action: str = "list",
        session_id: str | None = None,
    ) -> None:
        if not _guard(interaction):
            return await _deny(interaction)
        chat_id = interaction.channel_id
        action = (action or "list").lower()
        if action == "del":
            if not session_id:
                await interaction.response.send_message(":x: `session_id` 필요.", ephemeral=True)
                return
            ok = session_store.delete_session(chat_id, session_id)
            msg = ":white_check_mark: 삭제됨." if ok else ":x: 세션을 찾을 수 없습니다."
            await interaction.response.send_message(msg, ephemeral=True)
            return
        sessions = session_store.get_sessions(chat_id)
        if not sessions:
            await interaction.response.send_message("세션이 없습니다. `/new` 로 시작하세요.", ephemeral=True)
            return
        latest = session_store.get_latest_session_id(chat_id)
        lines = []
        for s in reversed(sessions):
            marker = "▶" if s["id"] == latest else " "
            dt = time.strftime("%m/%d %H:%M", time.localtime(s["created_at"]))
            lines.append(f"{marker} `{s['id'][:12]}` {s['name']} ({dt})")
        await interaction.response.send_message(
            ":clipboard: **세션 목록**\n" + _cap("\n".join(lines)), ephemeral=True,
        )

    # ────────────────────────────────────────────────
    # /agent (create/list/del/show/tools/session)
    # ────────────────────────────────────────────────
    @bot.tree.command(name="agent", description="에이전트 CRUD")
    @app_commands.describe(
        action="list, create, del, show, tools, session",
        name="에이전트 이름 (@ 없이)",
        prompt="create: 시스템 프롬프트",
        tools="tools: 콤마 구분 툴 목록 또는 'all'",
        session_op="session: 'clear' 만 지원",
    )
    async def _agent(
        interaction: discord.Interaction,
        action: str = "list",
        name: str | None = None,
        prompt: str | None = None,
        tools: str | None = None,
        session_op: str | None = None,
    ) -> None:
        if not _guard(interaction):
            return await _deny(interaction)
        chat_id = interaction.channel_id
        act = (action or "list").lower()
        clean_name = (name or "").lstrip("@").strip()

        if act == "list":
            agents = agents_store.list_agents(chat_id)
            if not agents:
                await interaction.response.send_message(
                    "등록된 에이전트가 없습니다.\n생성: `/agent action:create name:X prompt:...`",
                    ephemeral=True,
                )
                return
            lines = []
            for a in agents:
                mark = ":green_circle:" if a["session_id"] else ":white_circle:"
                lines.append(
                    f"{mark} **@{a['name']}** — _{a['system_prompt'][:80]}_"
                    f"\n  :wrench: `{a['allowed_tools'] or '전체'}`"
                )
            await interaction.response.send_message(
                ":robot: **에이전트**\n\n" + _cap("\n\n".join(lines)), ephemeral=True,
            )
            return

        if act == "create":
            if not clean_name or not prompt:
                await interaction.response.send_message(":x: `name` 과 `prompt` 필요.", ephemeral=True)
                return
            if not all(c.isalnum() or c == "_" for c in clean_name):
                await interaction.response.send_message(":x: 이름은 영문/숫자/언더스코어만.", ephemeral=True)
                return
            agents_store.create_agent(chat_id, clean_name, prompt)
            await interaction.response.send_message(
                f":white_check_mark: **@{clean_name}** 생성됨.", ephemeral=True,
            )
            return

        if act == "del":
            if not clean_name:
                await interaction.response.send_message(":x: `name` 필요.", ephemeral=True)
                return
            ok = agents_store.delete_agent(chat_id, clean_name)
            msg = ":white_check_mark: 삭제됨." if ok else ":x: 찾을 수 없습니다."
            await interaction.response.send_message(msg, ephemeral=True)
            return

        if act == "show":
            if not clean_name:
                await interaction.response.send_message(":x: `name` 필요.", ephemeral=True)
                return
            a = agents_store.get_agent(chat_id, clean_name)
            if not a:
                await interaction.response.send_message(f":x: `@{clean_name}` 찾을 수 없습니다.", ephemeral=True)
                return
            sess = a["session_id"][:12] + "..." if a["session_id"] else "(없음)"
            dt = time.strftime("%Y-%m-%d %H:%M", time.localtime(a["created_at"]))
            body = (
                f":robot: **@{a['name']}**\n\n"
                f"**시스템 프롬프트:**\n_{a['system_prompt']}_\n\n"
                f"**허용 툴:** `{a['allowed_tools'] or '전체'}`\n"
                f"**세션:** `{sess}`\n"
                f"**생성:** {dt}"
            )
            await interaction.response.send_message(_cap(body), ephemeral=True)
            return

        if act == "tools":
            if not clean_name or not tools:
                await interaction.response.send_message(":x: `name` 과 `tools` 필요.", ephemeral=True)
                return
            if not agents_store.get_agent(chat_id, clean_name):
                await interaction.response.send_message(f":x: `@{clean_name}` 찾을 수 없습니다.", ephemeral=True)
                return
            if tools.lower() == "all":
                agents_store.update_agent_tools(chat_id, clean_name, "")
                await interaction.response.send_message(f":white_check_mark: @{clean_name} 툴 제한 해제.", ephemeral=True)
            else:
                agents_store.update_agent_tools(chat_id, clean_name, tools)
                await interaction.response.send_message(f":white_check_mark: @{clean_name} 툴: `{tools}`", ephemeral=True)
            return

        if act == "session":
            if not clean_name or (session_op or "").lower() != "clear":
                await interaction.response.send_message(":x: `name` 과 `session_op:clear` 필요.", ephemeral=True)
                return
            ok = agents_store.reset_agent_session(chat_id, clean_name)
            msg = f":white_check_mark: @{clean_name} 세션 초기화." if ok else f":x: `@{clean_name}` 찾을 수 없습니다."
            await interaction.response.send_message(msg, ephemeral=True)
            return

        await interaction.response.send_message(":x: `action`: list, create, del, show, tools, session", ephemeral=True)

    # ────────────────────────────────────────────────
    # /delegate
    # ────────────────────────────────────────────────
    @bot.tree.command(name="delegate", description="다른 세션에 작업 위임")
    @app_commands.describe(session_name="대상 세션 이름", task="위임할 작업")
    async def _delegate(interaction: discord.Interaction, session_name: str, task: str) -> None:
        if not _guard(interaction):
            return await _deny(interaction)
        chat_id = interaction.channel_id
        await interaction.response.defer(ephemeral=False, thinking=True)
        sessions = session_store.get_sessions(chat_id)
        target = next((s for s in sessions if s["name"] == session_name), None)
        if not target:
            await interaction.followup.send(f":x: `{session_name}` 세션 없음.", ephemeral=True)
            return
        try:
            result = await get_backend(chat_id).run(
                chat_id, RunConfig(prompt=task, session_id=target["id"]),
            )
        except Exception as exc:
            await interaction.followup.send(f":x: 오류: {exc}", ephemeral=True)
            return
        _persist_result(chat_id, result, session_name)
        await interaction.followup.send(_cap(result.text or "(응답 없음)"))

    # ────────────────────────────────────────────────
    # /ws (list/create/switch/del)
    # ────────────────────────────────────────────────
    @bot.tree.command(name="ws", description="워크스페이스 관리")
    @app_commands.describe(
        action="list, create, switch, del",
        name="워크스페이스 이름",
        path="create: 디렉토리 경로",
        hint="create: 지침 (선택)",
    )
    async def _ws(
        interaction: discord.Interaction,
        action: str = "list",
        name: str | None = None,
        path: str | None = None,
        hint: str | None = None,
    ) -> None:
        if not _guard(interaction):
            return await _deny(interaction)
        chat_id = interaction.channel_id
        act = (action or "list").lower()
        if act == "list":
            workspaces = workspace_store.list_workspaces(chat_id)
            if not workspaces:
                await interaction.response.send_message(
                    "저장된 워크스페이스 없음. `/ws action:create name:X path:...`", ephemeral=True,
                )
                return
            cfg = config_store.get_config(chat_id)
            cur_wd = cfg.get("work_dir", "")
            lines = []
            for w in workspaces:
                marker = "▶" if w["work_dir"] == cur_wd else " "
                hint_p = f" — _{w['agent_hint'][:40]}_" if w["agent_hint"] else ""
                lines.append(f"{marker} **{w['name']}** `{w['work_dir']}`{hint_p}")
            await interaction.response.send_message(
                ":card_index_dividers: **워크스페이스**\n\n" + _cap("\n".join(lines)),
                ephemeral=True,
            )
            return
        if act == "create":
            if not name or not path:
                await interaction.response.send_message(":x: `name` 과 `path` 필요.", ephemeral=True)
                return
            expanded = os.path.realpath(os.path.expanduser(os.path.expandvars(path)))
            if not os.path.isdir(expanded):
                await interaction.response.send_message(f":x: 존재하지 않는 디렉토리: `{expanded}`", ephemeral=True)
                return
            workspace_store.save_workspace(chat_id, name, expanded, hint or "")
            await interaction.response.send_message(
                f":white_check_mark: **{name}** 저장 · `{expanded}`", ephemeral=True,
            )
            return
        if act == "switch":
            if not name:
                await interaction.response.send_message(":x: `name` 필요.", ephemeral=True)
                return
            w = workspace_store.get_workspace(chat_id, name)
            if not w:
                await interaction.response.send_message(f":x: `{name}` 없음.", ephemeral=True)
                return
            config_store.set_config(chat_id, "work_dir", w["work_dir"])
            if w["agent_hint"]:
                config_store.set_config(chat_id, "agent_hint", w["agent_hint"])
            await interaction.response.send_message(
                f":white_check_mark: **{name}** 활성화 · `{w['work_dir']}`", ephemeral=True,
            )
            return
        if act == "del":
            if not name:
                await interaction.response.send_message(":x: `name` 필요.", ephemeral=True)
                return
            ok = workspace_store.delete_workspace(chat_id, name)
            msg = f":white_check_mark: **{name}** 삭제." if ok else f":x: `{name}` 없음."
            await interaction.response.send_message(msg, ephemeral=True)
            return
        await interaction.response.send_message(":x: `action`: list, create, switch, del", ephemeral=True)

    # ────────────────────────────────────────────────
    # /usage
    # ────────────────────────────────────────────────
    @bot.tree.command(name="usage", description="세션 · 토큰 · 비용 현황")
    async def _usage(interaction: discord.Interaction) -> None:
        if not _guard(interaction):
            return await _deny(interaction)
        chat_id = interaction.channel_id
        cfg = config_store.get_config(chat_id)
        sessions = session_store.get_sessions(chat_id)
        latest = session_store.get_latest_session_id(chat_id)
        current = next((s for s in sessions if s["id"] == latest), None)
        work_dir = cfg.get("work_dir") or os.environ.get("WORK_DIR") or os.path.expanduser("~")
        if current:
            sess_block = (
                f"\n:chart_with_upwards_trend: **현재 세션** — {current.get('name', '')}\n"
                f"  요청: {current.get('turn_count', 0)}회\n"
                f"  입력: {current.get('total_input_tokens', 0):,} tok\n"
                f"  출력: {current.get('total_output_tokens', 0):,} tok\n"
                f"  비용: ${current.get('total_cost_usd', 0.0):.4f}"
            )
        else:
            sess_block = "\n_활성 세션 없음_"
        total = session_store.get_all_stats(chat_id)
        total_block = (
            f"\n:moneybag: **전체 합산**\n"
            f"  세션: {total['session_count']}개\n"
            f"  요청: {total['turn_count']}회\n"
            f"  입력: {total['total_input_tokens']:,} tok\n"
            f"  출력: {total['total_output_tokens']:,} tok\n"
            f"  비용: ${total['total_cost_usd']:.4f}"
        )
        text = (
            ":bar_chart: **사용량**\n"
            f":file_folder: `{work_dir}`{sess_block}{total_block}"
        )
        await interaction.response.send_message(_cap(text), ephemeral=True)

    # ────────────────────────────────────────────────
    # /procs
    # ────────────────────────────────────────────────
    def _get_local_claude_procs() -> list[dict]:
        try:
            result = subprocess.run(
                ["ps", "-eo", "pid,args"], capture_output=True, text=True, timeout=5,
            )
        except Exception:
            return []
        procs = []
        for line in result.stdout.splitlines():
            if "--session-id" not in line:
                continue
            if not re.search(r"claude\b", line):
                continue
            pid_m = re.match(r"\s*(\d+)\s+", line)
            sid_m = re.search(r"--session-id\s+([0-9a-f-]{36})", line)
            if not pid_m or not sid_m:
                continue
            procs.append({"pid": pid_m.group(1), "session_id": sid_m.group(1)})
        return procs

    @bot.tree.command(name="procs", description="실행 중인 로컬 Claude 세션 목록")
    async def _procs(interaction: discord.Interaction) -> None:
        if not _guard(interaction):
            return await _deny(interaction)
        procs = await asyncio.get_event_loop().run_in_executor(None, _get_local_claude_procs)
        if not procs:
            await interaction.response.send_message("실행 중인 로컬 Claude 세션 없음.", ephemeral=True)
            return
        lines = [f"• PID `{p['pid']}` — `{p['session_id'][:12]}...`" for p in procs]
        await interaction.response.send_message(
            ":desktop: **로컬 Claude 세션**\n" + "\n".join(lines), ephemeral=True,
        )

    # ────────────────────────────────────────────────
    # /version, /reload
    # ────────────────────────────────────────────────
    @bot.tree.command(name="version", description="버전 · 커밋 · 환경")
    async def _version(interaction: discord.Interaction) -> None:
        if not _guard(interaction):
            return await _deny(interaction)
        repo_dir = str(Path.home() / ".cokac")
        try:
            commit = subprocess.run(
                ["git", "log", "-1", "--format=%h %s (%ad)", "--date=short"],
                capture_output=True, text=True, timeout=5, cwd=repo_dir,
            ).stdout.strip()
            branch = subprocess.run(
                ["git", "rev-parse", "--abbrev-ref", "HEAD"],
                capture_output=True, text=True, timeout=5, cwd=repo_dir,
            ).stdout.strip()
            dirty = subprocess.run(
                ["git", "status", "--porcelain"],
                capture_output=True, text=True, timeout=5, cwd=repo_dir,
            ).stdout.strip()
        except Exception:
            commit = branch = "(조회 실패)"
            dirty = ""
        py_ver = sys.version.split()[0]
        claude_bin = os.environ.get("CLAUDE_BIN") or str(Path.home() / ".local/bin/claude")
        try:
            claude_ver = subprocess.run(
                [claude_bin, "--version"], capture_output=True, text=True, timeout=5,
            ).stdout.strip()
        except Exception:
            claude_ver = "(조회 실패)"
        status_mark = " :warning: 미커밋" if dirty else " :white_check_mark:"
        await interaction.response.send_message(
            ":robot: **COKAC — Discord**\n\n"
            f"**브랜치**: `{branch}`{status_mark}\n"
            f"**커밋**: `{commit}`\n"
            f"**Python**: `{py_ver}`\n"
            f"**Claude CLI**: `{claude_ver}`",
            ephemeral=True,
        )

    async def _do_exit() -> None:
        await asyncio.sleep(0.8)
        os._exit(0)

    @bot.tree.command(name="reload", description="git pull + 봇 재시작 (launchd KeepAlive)")
    async def _reload(interaction: discord.Interaction) -> None:
        if not _guard(interaction):
            return await _deny(interaction)
        await interaction.response.defer(ephemeral=True, thinking=True)
        repo_dir = str(Path.home() / ".cokac")
        try:
            result = subprocess.run(
                ["git", "pull", "--ff-only"],
                capture_output=True, text=True, timeout=30, cwd=repo_dir,
            )
            pull_out = result.stdout.strip() or result.stderr.strip()
            changed = "Already up to date" not in pull_out
        except Exception as exc:
            pull_out = f"git pull 실패: {exc}"
            changed = False
        await interaction.followup.send(
            f"{':white_check_mark: 변경 반영' if changed else ':information_source: 최신'}\n```\n{pull_out[:300]}\n```\n:arrows_counterclockwise: 재시작 중...",
            ephemeral=True,
        )
        asyncio.get_event_loop().create_task(_do_exit())

    # ────────────────────────────────────────────────
    # /schedule (list/add/del) + /schedules (list alias)
    # ────────────────────────────────────────────────
    @bot.tree.command(name="schedule", description="스케줄 관리 (add/list/del)")
    @app_commands.describe(
        action="list, add, del",
        cron="add: 5-field cron (예: '0 9 * * *')",
        prompt="add: 실행할 프롬프트",
        schedule_id="del: 스케줄 ID",
    )
    async def _schedule(
        interaction: discord.Interaction,
        action: str = "list",
        cron: str | None = None,
        prompt: str | None = None,
        schedule_id: str | None = None,
    ) -> None:
        if not _guard(interaction):
            return await _deny(interaction)
        chat_id = interaction.channel_id
        act = (action or "list").lower()
        if act == "list":
            schedules = _get_schedules(chat_id)
            if not schedules:
                await interaction.response.send_message("등록된 스케줄 없음.", ephemeral=True)
                return
            lines = [f"• `{s['id']}` `{s['cron']}` — {s['name']}" for s in schedules]
            await interaction.response.send_message(
                ":alarm_clock: **스케줄**\n" + _cap("\n".join(lines)), ephemeral=True,
            )
            return
        if act == "add":
            if not cron or not prompt:
                await interaction.response.send_message(":x: `cron` 과 `prompt` 필요.", ephemeral=True)
                return
            tz = config_store.get_config(chat_id).get("timezone") or "Asia/Seoul"
            try:
                _parse_cron(cron, tz)
            except ValueError as exc:
                await interaction.response.send_message(f":x: {exc}", ephemeral=True)
                return
            session_id = session_store.get_latest_session_id(chat_id) or ""
            entry = _add_schedule(chat_id, cron, prompt, session_id)
            await interaction.response.send_message(
                f":white_check_mark: 스케줄 `{entry['id']}` 등록\n`{cron}` — {prompt}", ephemeral=True,
            )
            return
        if act == "del":
            if not schedule_id:
                await interaction.response.send_message(":x: `schedule_id` 필요.", ephemeral=True)
                return
            ok = _delete_schedule(schedule_id)
            msg = f":white_check_mark: `{schedule_id}` 삭제." if ok else f":x: `{schedule_id}` 없음."
            await interaction.response.send_message(msg, ephemeral=True)
            return
        await interaction.response.send_message(":x: `action`: list, add, del", ephemeral=True)

    @bot.tree.command(name="schedules", description="스케줄 목록 (alias of /schedule action:list)")
    async def _schedules(interaction: discord.Interaction) -> None:
        if not _guard(interaction):
            return await _deny(interaction)
        chat_id = interaction.channel_id
        schedules = _get_schedules(chat_id)
        if not schedules:
            await interaction.response.send_message("등록된 스케줄 없음.", ephemeral=True)
            return
        lines = [f"• `{s['id']}` `{s['cron']}` — {s['name']}" for s in schedules]
        await interaction.response.send_message(
            ":alarm_clock: **스케줄**\n" + _cap("\n".join(lines)), ephemeral=True,
        )

    # ────────────────────────────────────────────────
    # /download — file path → Discord attachment
    # ────────────────────────────────────────────────
    _MAX_DOWNLOAD_BYTES = 25 * 1024 * 1024  # Discord non-nitro limit

    @bot.tree.command(name="download", description="로컬 파일을 Discord로 전송")
    @app_commands.describe(path="파일 경로")
    async def _download(interaction: discord.Interaction, path: str) -> None:
        if not _guard(interaction):
            return await _deny(interaction)
        await interaction.response.defer(ephemeral=False, thinking=True)
        expanded = os.path.realpath(os.path.expanduser(os.path.expandvars(path)))
        if not os.path.exists(expanded):
            await interaction.followup.send(f":x: 파일 없음: `{expanded}`", ephemeral=True)
            return
        if not os.path.isfile(expanded):
            await interaction.followup.send(f":x: 파일이 아닙니다: `{expanded}`", ephemeral=True)
            return
        size = os.path.getsize(expanded)
        if size > _MAX_DOWNLOAD_BYTES:
            mb = size / 1024 / 1024
            await interaction.followup.send(f":x: 파일 초과 ({mb:.1f}MB > 25MB)", ephemeral=True)
            return
        try:
            await interaction.followup.send(
                content=f"`{expanded}`",
                file=discord.File(expanded, filename=os.path.basename(expanded)),
            )
        except Exception as exc:
            await interaction.followup.send(f":x: 전송 실패: {exc}", ephemeral=True)
