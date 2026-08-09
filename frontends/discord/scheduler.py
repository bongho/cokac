"""Discord scheduler — polls the shared schedule store and fires jobs.

Telegram uses PTB's JobQueue (APScheduler). discord.py has `tasks.loop`,
which supports interval polling but not cron directly. This module wraps
that: a 30s-interval loop scans the schedule store for entries whose next
cron-fire time falls in the [last_scan, now] window and executes them.

Store: reuses `frontends.telegram.scheduler` (add/get/delete + parse_cron).
Because `state.data_dir()` lazily resolves COKAC_STATE_DIR, Discord's
schedules land at ~/.cokac-discord/data/schedules.json — cleanly isolated
from Telegram's schedules.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

import discord
from discord.ext import tasks

import config_store
import session as session_store
from backend_base import RunConfig
from backend_factory import get_backend
from frontends.telegram.scheduler import (
    get_schedules as _get_schedules,
)

logger = logging.getLogger(__name__)

SCAN_INTERVAL_SECONDS = 30

# Per-process cursor — schedules whose next-fire falls in
# (last_scan, now] are executed on each tick. Persisted only in-memory:
# on process restart the scheduler catches up from now(), not from the
# last recorded scan, so a missed window during a restart is silently
# skipped rather than replayed (safer for API-cost-bearing jobs).
_last_scan: datetime | None = None


def _next_fire_time(cron_str: str, tz: str, after: datetime) -> datetime | None:
    """Return the next datetime the cron expression fires strictly after `after`.

    Uses a minimal 5-field cron parser (minute hour day month dow) — the
    same fields `parse_cron` validates. Search bound: 8 days ahead to
    cover any monthly/weekly gap without runaway iteration.
    """
    try:
        parts = cron_str.strip().split()
        if len(parts) != 5:
            return None
        minute_f, hour_f, day_f, month_f, dow_f = parts
    except Exception:
        return None

    def _match(field: str, value: int, wraps: tuple[int, int]) -> bool:
        low, high = wraps
        if field == "*":
            return True
        for part in field.split(","):
            if "/" in part:
                base, step = part.split("/", 1)
                start = low if base in ("*", "") else int(base)
                try:
                    stp = int(step)
                except ValueError:
                    return False
                if stp <= 0:
                    return False
                return (value - start) % stp == 0 and value >= start
            if "-" in part:
                a, b = part.split("-", 1)
                try:
                    if int(a) <= value <= int(b):
                        return True
                except ValueError:
                    continue
                continue
            try:
                if int(part) == value:
                    return True
            except ValueError:
                continue
        return False

    # Discord Python bot is unaware of local tz for cron; APScheduler used
    # the config timezone. Approximate via naive local time — good enough
    # for personal-use scheduling (system local == Asia/Seoul in this repo).
    _ = tz
    candidate = after.replace(second=0, microsecond=0) + timedelta(minutes=1)
    stop = after + timedelta(days=8)
    while candidate <= stop:
        if (
            _match(minute_f, candidate.minute, (0, 59))
            and _match(hour_f, candidate.hour, (0, 23))
            and _match(day_f, candidate.day, (1, 31))
            and _match(month_f, candidate.month, (1, 12))
            and _match(dow_f, candidate.isoweekday() % 7, (0, 6))
        ):
            return candidate
        candidate += timedelta(minutes=1)
    return None


async def _run_scheduled_prompt(
    bot: discord.Client, entry: dict, channel_id: int,
) -> None:
    """Push a scheduled prompt through the backend and post the reply."""
    channel = bot.get_channel(channel_id) or await bot.fetch_channel(channel_id)
    if channel is None:
        logger.warning("scheduled channel %s not resolvable", channel_id)
        return
    prompt = entry.get("prompt") or ""
    session_id = entry.get("session_id") or session_store.get_latest_session_id(channel_id)
    cfg = config_store.get_config(channel_id)

    try:
        await channel.send(f":alarm_clock: 스케줄 실행: _{prompt[:80]}_")
    except Exception:
        pass

    try:
        run_cfg = RunConfig(
            prompt=prompt,
            session_id=session_id,
            model=cfg.get("claude_model") or None,
            effort=cfg.get("effort") or None,
            max_budget_usd=float(cfg["max_budget_usd"]) if cfg.get("max_budget_usd") else None,
            bare=bool(cfg.get("bare", False)),
        )
        result = await get_backend(channel_id).run(channel_id, run_cfg)
    except Exception as exc:
        logger.exception("scheduled run failed")
        try:
            await channel.send(f":x: 스케줄 오류: {exc}")
        except Exception:
            pass
        return

    if result.session_id:
        session_store.save_session(channel_id, result.session_id)
        session_store.update_session_stats(
            channel_id, result.session_id,
            cost_usd=result.cost_usd,
            input_tokens=result.input_tokens,
            output_tokens=result.output_tokens,
            cache_read_tokens=result.cache_read_tokens,
            cache_creation_tokens=result.cache_creation_tokens,
        )
    text = (result.text or "(응답 없음)")[:1900]
    try:
        await channel.send(text)
    except Exception as exc:
        logger.warning("scheduled reply send failed: %s", exc)


def start_scheduler(bot: discord.Client) -> None:
    """Attach the polling loop to `bot`. Called once at on_ready."""
    global _last_scan

    @tasks.loop(seconds=SCAN_INTERVAL_SECONDS)
    async def _scan() -> None:
        global _last_scan
        now = datetime.now()
        if _last_scan is None:
            # First tick: only mark the cursor; don't retro-fire anything.
            _last_scan = now
            return

        try:
            all_schedules = _get_schedules(None)  # every entry across every channel
        except Exception as exc:
            logger.warning("schedule scan failed: %s", exc)
            _last_scan = now
            return

        for entry in all_schedules:
            try:
                tz = "Asia/Seoul"
                # Look for a fire moment strictly after last_scan and up to now.
                fire = _next_fire_time(entry["cron"], tz, _last_scan)
                if fire is not None and fire <= now:
                    channel_id = int(entry["chat_id"])
                    await _run_scheduled_prompt(bot, entry, channel_id)
            except Exception as exc:
                logger.exception("schedule %s failed: %s", entry.get("id"), exc)

        _last_scan = now

    if _scan.is_running():
        return
    _scan.start()
    logger.info("scheduler started (interval=%ss)", SCAN_INTERVAL_SECONDS)


# Backwards-compat shim for phase-2 scaffold: get_schedules stub is now redundant
def get_schedules() -> list[dict]:
    """Deprecated: use frontends.telegram.scheduler.get_schedules."""
    return _get_schedules(None)
