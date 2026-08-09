"""Entry point — Telegram bot for Claude Code."""
from __future__ import annotations

import logging
import os
import sys
from pathlib import Path

# .env 로드 (python-dotenv)
try:
    from dotenv import load_dotenv
    load_dotenv(Path.home() / ".cokac" / ".env")
except ImportError:
    pass

from . import msg_store
from telegram import Bot, Update
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)


class _TrackedBot(Bot):
    """Bot subclass that logs all sent message IDs for /clear support."""

    async def send_message(self, chat_id, *args, **kwargs):
        msg = await super().send_message(chat_id, *args, **kwargs)
        if msg:
            _log_out(chat_id, msg.message_id)
        return msg

    async def send_document(self, chat_id, *args, **kwargs):
        msg = await super().send_document(chat_id, *args, **kwargs)
        if msg:
            _log_out(chat_id, msg.message_id)
        return msg


def _log_out(chat_id, message_id: int) -> None:
    try:
        msg_store.log(int(chat_id), message_id)
    except Exception:
        pass


async def _log_incoming(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Log every incoming message ID (group=-1, runs before all handlers)."""
    if update.effective_chat and update.message:
        msg_store.log(update.effective_chat.id, update.message.message_id)

from .handlers.commands import (
    callback_query,
    cmd_agent,
    cmd_allowedtools,
    cmd_budget,
    cmd_cancel,
    cmd_clear,
    cmd_config,
    cmd_debug,
    cmd_delegate,
    cmd_download,
    cmd_effort,
    cmd_envvars,
    cmd_fork,
    cmd_instruction,
    cmd_model,
    cmd_new,
    cmd_procs,
    cmd_reload,
    cmd_remote,
    cmd_resume,
    cmd_schedule,
    cmd_sessions,
    cmd_silent,
    cmd_start,
    cmd_status,
    cmd_usage,
    cmd_version,
    cmd_wd,
    cmd_ws,
)
from .handlers.file import handle_file
from .handlers.message import handle_agent_message, handle_message
from .handlers.shell import handle_shell
from .scheduler import get_schedules, parse_cron

class _TokenRedactor(logging.Filter):
    """로그에서 봇 토큰을 마스킹합니다."""
    def __init__(self):
        super().__init__()
        self._token: str | None = None

    def _get_token(self) -> str | None:
        if self._token is None:
            self._token = os.environ.get("TELEGRAM_BOT_TOKEN")
        return self._token

    def filter(self, record: logging.LogRecord) -> bool:
        token = self._get_token()
        if not token:
            return True
        # args가 있으면 먼저 포맷팅 후 치환
        if record.args:
            try:
                record.msg = record.getMessage().replace(token, "***")
            except Exception:
                record.msg = str(record.msg).replace(token, "***")
            record.args = None
        else:
            record.msg = str(record.msg).replace(token, "***")
        # 예외 정보(traceback)에서도 토큰 제거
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
        logging.FileHandler(Path.home() / ".cokac" / "bot.log"),
    ],
)
# 모든 핸들러에 토큰 마스킹 필터 적용
for _h in logging.root.handlers:
    _h.addFilter(_redactor)

# httpx URL 로그도 마스킹 적용
logging.getLogger("httpx").addFilter(_redactor)

logger = logging.getLogger(__name__)


def _get_allowed_chat_ids() -> set[int]:
    raw = os.environ.get("ALLOWED_CHAT_IDS", "").strip()
    if not raw:
        return set()
    return {int(x.strip()) for x in raw.split(",") if x.strip().isdigit()}


ALLOWED_CHAT_IDS = _get_allowed_chat_ids()


async def _auth_check(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    if not ALLOWED_CHAT_IDS:
        return True
    chat_id = update.effective_chat.id if update.effective_chat else None
    if chat_id not in ALLOWED_CHAT_IDS:
        logger.warning("Unauthorized access attempt from chat_id=%s", chat_id)
        await update.message.reply_text("⛔ 접근 권한이 없습니다.")
        return False
    return True


def _wrap_auth(handler):
    """Decorator: 인증 통과한 업데이트만 핸들러에 전달."""
    async def wrapped(update: Update, context: ContextTypes.DEFAULT_TYPE):
        if await _auth_check(update, context):
            await handler(update, context)
    return wrapped


def _restore_schedules(app: Application) -> None:
    """봇 재시작 시 저장된 스케줄 복원."""
    schedules = get_schedules()
    restored = 0
    for s in schedules:
        try:
            cron_kwargs = parse_cron(s["cron"])
        except ValueError:
            logger.warning("Invalid cron for schedule %s: %s", s["id"], s["cron"])
            continue

        from config_store import get_config as _get_cfg
        tz = _get_cfg(int(s["chat_id"])).get("timezone") or "Asia/Seoul"
        try:
            cron_kwargs = parse_cron(s["cron"], tz)
        except ValueError:
            cron_kwargs = parse_cron(s["cron"])

        from .handlers.commands import _scheduled_job
        app.job_queue.run_custom(
            _scheduled_job,
            job_kwargs={"trigger": "cron", **cron_kwargs},
            data={
                "chat_id": int(s["chat_id"]),
                "prompt": s["prompt"],
                "session_id": s.get("session_id", ""),
                "sched_id": s["id"],
            },
            name=f"sched_{s['id']}",
        )
        restored += 1
    if restored:
        logger.info("Restored %d scheduled job(s).", restored)


def main() -> None:
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    if not token:
        logger.error("TELEGRAM_BOT_TOKEN is not set. Create ~/.cokac/.env with the token.")
        sys.exit(1)

    app = Application.builder().bot(_TrackedBot(token=token)).build()

    # Commands
    app.add_handler(CommandHandler("start", _wrap_auth(cmd_start)))
    app.add_handler(CommandHandler("agent", _wrap_auth(cmd_agent)))
    app.add_handler(CommandHandler("new", _wrap_auth(cmd_new)))
    app.add_handler(CommandHandler("fork", _wrap_auth(cmd_fork)))
    app.add_handler(CommandHandler("sessions", _wrap_auth(cmd_sessions)))
    app.add_handler(CommandHandler("resume", _wrap_auth(cmd_resume)))
    app.add_handler(CommandHandler("schedule", _wrap_auth(cmd_schedule)))
    app.add_handler(CommandHandler("schedules", _wrap_auth(cmd_schedule)))  # alias
    app.add_handler(CommandHandler("delegate", _wrap_auth(cmd_delegate)))
    app.add_handler(CommandHandler("config", _wrap_auth(cmd_config)))
    app.add_handler(CommandHandler("instruction", _wrap_auth(cmd_instruction)))
    app.add_handler(CommandHandler("allowedtools", _wrap_auth(cmd_allowedtools)))
    app.add_handler(CommandHandler("download", _wrap_auth(cmd_download)))
    app.add_handler(CommandHandler("reload", _wrap_auth(cmd_reload)))
    app.add_handler(CommandHandler("version", _wrap_auth(cmd_version)))
    app.add_handler(CommandHandler("usage", _wrap_auth(cmd_usage)))
    app.add_handler(CommandHandler("cancel", _wrap_auth(cmd_cancel)))
    app.add_handler(CommandHandler("clear", _wrap_auth(cmd_clear)))
    app.add_handler(CommandHandler("status", _wrap_auth(cmd_status)))
    app.add_handler(CommandHandler("procs", _wrap_auth(cmd_procs)))
    app.add_handler(CommandHandler("wd", _wrap_auth(cmd_wd)))
    app.add_handler(CommandHandler("silent", _wrap_auth(cmd_silent)))
    app.add_handler(CommandHandler("debug", _wrap_auth(cmd_debug)))
    app.add_handler(CommandHandler("envvars", _wrap_auth(cmd_envvars)))
    app.add_handler(CommandHandler("ws", _wrap_auth(cmd_ws)))
    app.add_handler(CommandHandler("model", _wrap_auth(cmd_model)))
    app.add_handler(CommandHandler("effort", _wrap_auth(cmd_effort)))
    app.add_handler(CommandHandler("budget", _wrap_auth(cmd_budget)))
    app.add_handler(CommandHandler("remote", _wrap_auth(cmd_remote)))

    # Log all incoming message IDs for /clear (runs before other handlers)
    app.add_handler(MessageHandler(filters.ALL, _log_incoming), group=-1)

    # Inline button callbacks
    app.add_handler(CallbackQueryHandler(callback_query))

    # @agentname routing (must be before generic text handler)
    app.add_handler(MessageHandler(
        filters.TEXT & filters.Regex(r"^@\w+") & ~filters.COMMAND,
        _wrap_auth(handle_agent_message),
    ))

    # Shell commands (! prefix — sync; !& prefix — background)
    app.add_handler(MessageHandler(
        filters.TEXT & filters.Regex(r"^!&?") & ~filters.COMMAND,
        _wrap_auth(handle_shell),
    ))

    # File uploads
    app.add_handler(MessageHandler(
        (filters.Document.ALL | filters.PHOTO) & ~filters.COMMAND,
        _wrap_auth(handle_file),
    ))

    # Regular messages → Claude
    app.add_handler(MessageHandler(
        filters.TEXT & ~filters.COMMAND,
        _wrap_auth(handle_message),
    ))

    # 에러 핸들러 — 처리되지 않은 예외를 사용자에게 알림
    async def _error_handler(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
        logger.error("Unhandled exception", exc_info=context.error)
        if not isinstance(update, Update):
            return
        chat_id = update.effective_chat.id if update.effective_chat else None
        if chat_id is None:
            return
        try:
            await context.bot.send_message(chat_id, f"❌ 오류가 발생했습니다: {context.error}")
        except Exception:
            pass

    app.add_error_handler(_error_handler)

    # 스케줄 복원
    _restore_schedules(app)

    logger.info("Bot starting (polling)...")
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
