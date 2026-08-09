"""Shell command execution for Discord.

Any message that starts with '!' is treated as a shell command:
- '!<cmd>'  — synchronous, 60s timeout
- '!&<cmd>' — background, notify when done

Output is trimmed to fit Discord's 2000-char message limit; anything
larger gets sent as a text attachment.
"""
from __future__ import annotations

import asyncio
import io
import logging
import os

import discord

from config_store import get_config

logger = logging.getLogger(__name__)

MAX_OUTPUT_INLINE = 1800   # leave room for command echo + status
SHELL_TIMEOUT = 60


def is_shell_message(content: str) -> bool:
    """Return True if the message content should be routed to the shell handler."""
    return content.startswith("!") and not content.startswith("!!")


async def _send_output(channel: discord.abc.Messageable, header: str, output: str) -> None:
    """Send output — inline if short, as a text attachment otherwise."""
    if len(output) <= MAX_OUTPUT_INLINE:
        content = f"{header}\n```\n{output or '(출력 없음)'}\n```"
        await channel.send(content[:2000])
        return
    truncated_preview = output[:800]
    buf = io.BytesIO(output.encode("utf-8", errors="replace"))
    await channel.send(
        f"{header}  · 출력 {len(output):,}자 (파일로 전송)\n```\n{truncated_preview}\n... (잘림)\n```",
        file=discord.File(buf, filename="shell-output.txt"),
    )


class _ShellConfirmView(discord.ui.View):
    """Confirm/Cancel gate when config `shell_confirm=true` is set.

    Discord doesn't have Telegram's InlineKeyboard reply_markup pattern, but
    a discord.ui.View with two Button children on the ack message gives the
    same "author-only 2-choice gate" UX. Timed out at 60s.
    """

    def __init__(
        self,
        author_id: int,
        cmd: str,
        work_dir: str,
        background: bool,
    ) -> None:
        super().__init__(timeout=60)
        self.author_id = author_id
        self.cmd = cmd
        self.work_dir = work_dir
        self.background = background
        self._ack: discord.Message | None = None

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.author_id:
            await interaction.response.send_message(
                ":no_entry: 요청한 사용자만 확인할 수 있습니다.", ephemeral=True,
            )
            return False
        return True

    @discord.ui.button(label="실행", style=discord.ButtonStyle.success, emoji="\N{WHITE HEAVY CHECK MARK}")
    async def _confirm(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.response.defer()
        try:
            if self._ack is not None:
                await self._ack.delete()
        except Exception:
            pass
        self.stop()
        if self.background:
            await _run_background(interaction.channel, self.cmd, self.work_dir)
        else:
            await _run_sync(interaction.channel, self.cmd, self.work_dir)

    @discord.ui.button(label="취소", style=discord.ButtonStyle.danger, emoji="\N{CROSS MARK}")
    async def _cancel(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.response.defer()
        try:
            if self._ack is not None:
                await self._ack.edit(content=f":x: 취소됨: `{self.cmd[:120]}`", view=None)
        except Exception:
            pass
        self.stop()


async def handle_shell(message: discord.Message) -> None:
    """Entry point invoked from on_message when content starts with '!'."""
    text = (message.content or "")
    channel = message.channel
    chat_id = channel.id
    cfg = get_config(chat_id)
    work_dir = cfg.get("work_dir") or os.path.expanduser("~")

    background = text.startswith("!&")
    cmd = text[2:].strip() if background else text[1:].strip()

    if not cmd:
        await channel.send(
            "사용법: `!<명령>` — 동기 60s · `!&<명령>` — 백그라운드",
        )
        return

    if cfg.get("shell_confirm"):
        # Gate execution behind a confirm/cancel View. Same "safety net" pattern
        # Telegram had via InlineKeyboard.
        view = _ShellConfirmView(message.author.id, cmd, work_dir, background)
        mode = " (백그라운드)" if background else ""
        ack = await channel.send(
            f":shield: 셸 실행 확인{mode}:\n```\n{cmd[:1800]}\n```",
            view=view,
        )
        view._ack = ack
        return

    if background:
        await _run_background(channel, cmd, work_dir)
    else:
        await _run_sync(channel, cmd, work_dir)


async def _run_sync(channel: discord.abc.Messageable, cmd: str, work_dir: str) -> None:
    ack = await channel.send(f":hourglass: 실행 중: `{cmd[:120]}`")
    try:
        proc = await asyncio.create_subprocess_shell(
            cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            cwd=work_dir,
        )
        stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=SHELL_TIMEOUT)
        output = stdout.decode("utf-8", errors="replace").strip()
        status = ":white_check_mark:" if proc.returncode == 0 else f":x: (rc={proc.returncode})"
        header = f"{status} `{cmd[:120]}`"
        try:
            await ack.delete()
        except Exception:
            pass
        await _send_output(channel, header, output)
    except asyncio.TimeoutError:
        await ack.edit(content=f":stopwatch: 타임아웃 ({SHELL_TIMEOUT}s): `{cmd[:120]}`")
    except Exception as exc:
        logger.exception("shell sync failed")
        await ack.edit(content=f":x: 오류: {exc}")


async def _run_background(channel: discord.abc.Messageable, cmd: str, work_dir: str) -> None:
    ack = await channel.send(f":arrows_counterclockwise: 백그라운드 시작: `{cmd[:120]}`")

    async def _bg() -> None:
        try:
            proc = await asyncio.create_subprocess_shell(
                cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
                cwd=work_dir,
            )
            stdout, _ = await proc.communicate()
            output = stdout.decode("utf-8", errors="replace").strip()
            status = ":white_check_mark:" if proc.returncode == 0 else f":x: (rc={proc.returncode})"
            header = f"{status} 완료: `{cmd[:120]}`"
            try:
                await ack.delete()
            except Exception:
                pass
            await _send_output(channel, header, output)
        except Exception as exc:
            logger.exception("shell background failed")
            try:
                await channel.send(f":x: 백그라운드 오류: {exc}")
            except Exception:
                pass

    asyncio.get_event_loop().create_task(_bg())
