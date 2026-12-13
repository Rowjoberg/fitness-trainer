"""Daily scheduling: resolve one workout per day, dedupe, and deliver it.

Two entry points:

* :func:`run_once` — resolve the workout for a date (default: today in the
  configured timezone) and send it. A small JSON state file records the last
  successfully sent date so restarts never double-post on the same day.
* :func:`run_scheduled` — a sleep-until-next-occurrence loop that fires
  :func:`run_once` daily at ``SCHEDULE_TIME`` local time (``TIMEZONE`` via
  :mod:`zoneinfo`). It shuts down gracefully on SIGINT/SIGTERM and survives
  send failures by logging and continuing.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import signal
import threading
from collections.abc import Callable
from datetime import date, datetime, timedelta
from datetime import time as dtime
from pathlib import Path
from types import FrameType
from zoneinfo import ZoneInfo

from fitness_trainer.config import Settings, get_settings
from fitness_trainer.discord_notify import (
    WebhookConfigError,
    WorkoutPayload,
    send_workout_from_config,
)
from fitness_trainer.workouts import DayWorkout, get_builtin_plan, get_workout_for_date

log = logging.getLogger(__name__)

#: Process exit codes returned by the CLI / ``run_once``.
EXIT_OK = 0
EXIT_SEND_FAILED = 1
EXIT_CONFIG_ERROR = 2

#: Maximum seconds a single interruptible wait chunk may block. Keeps shutdown
#: prompt after SIGINT/SIGTERM without busy-waiting.
_WAIT_CHUNK_SECONDS = 1.0

#: A sender delivers an validated webhook payload; raise to signal failure.
Sender = Callable[[WorkoutPayload], object]

#: Whatever :func:`signal.signal` accepts as a handler (callable, constant, None).
_SignalHandler = Callable[[int, FrameType | None], object] | int | None


# --- Date / time helpers -------------------------------------------------------------
def parse_schedule_time(text: str) -> dtime:
    """Parse a ``HH:MM`` (or ``HH:MM:SS``) local-time schedule setting."""
    try:
        return dtime.fromisoformat(text.strip())
    except ValueError as exc:
        raise ValueError(f"invalid SCHEDULE_TIME {text!r}; expected HH:MM") from exc


def resolve_day(day: date | str | None, tz_name: str) -> date:
    """Normalize ``None`` / ``'YYYY-MM-DD'`` / :class:`date` to a :class:`date`.

    ``None`` means "today" in the configured timezone.
    """
    if day is None:
        return datetime.now(ZoneInfo(tz_name)).date()
    if isinstance(day, datetime):
        return day.date()
    if isinstance(day, str):
        try:
            return date.fromisoformat(day)
        except ValueError as exc:
            raise ValueError(f"invalid date {day!r}; expected YYYY-MM-DD") from exc
    return day


def next_fire_datetime(settings: Settings, now: datetime | None = None) -> datetime:
    """Next aware local datetime at which the daily job should fire.

    Returns ``now``'s calendar day at ``SCHEDULE_TIME`` if that is still ahead,
    otherwise the following day.
    """
    tz = ZoneInfo(settings.timezone)
    if now is None:
        now = datetime.now(tz)
    elif now.tzinfo is None:
        now = now.replace(tzinfo=tz)
    now = now.astimezone(tz)
    when = parse_schedule_time(settings.schedule_time)
    candidate = now.replace(hour=when.hour, minute=when.minute, second=0, microsecond=0)
    if candidate <= now:
        candidate += timedelta(days=1)
    return candidate


# --- Workout resolution -------------------------------------------------------------------
def resolve_day_workout(day: date | str | None, settings: Settings) -> DayWorkout:
    """Resolve a date (None = today) to its workout using the configured plan."""
    resolved = resolve_day(day, settings.timezone)
    plan = get_builtin_plan(settings.program_profile)
    return get_workout_for_date(resolved, plan)


def to_webhook_payload(workout: DayWorkout) -> WorkoutPayload:
    """Adapt a :class:`DayWorkout` payload to the notifier's model.

    ``workouts.DayWorkout.payload()`` renders the footer as ``{"text": ...}``
    (embed shape); :class:`discord_notify.WorkoutPayload` takes a plain string.
    """
    payload = workout.payload()
    footer = payload.get("footer") or {}
    footer_text = footer.get("text", "") if isinstance(footer, dict) else str(footer)
    return WorkoutPayload(
        title=payload["title"],
        description=payload["description"],
        footer=footer_text or None,
    )


# --- Dedupe state file ----------------------------------------------------------------------
def load_last_sent(state_path: str | os.PathLike) -> date | None:
    """Read the last successfully sent date; a missing or corrupt file means "never"."""
    path = Path(state_path)
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except OSError as exc:
        log.warning(
            "state file unreadable; treating as no prior send",
            extra={"state_file": str(path), "error": str(exc)},
        )
        return None
    try:
        data = json.loads(raw)
        value = data.get("last_sent_date") if isinstance(data, dict) else None
        return date.fromisoformat(value) if value else None
    except (json.JSONDecodeError, ValueError, AttributeError) as exc:
        log.warning(
            "state file corrupt; treating as no prior send",
            extra={"state_file": str(path), "error": str(exc)},
        )
        return None


def record_sent(state_path: str | os.PathLike, day: date) -> None:
    """Atomically record ``day`` as the last sent date (tmp file + os.replace)."""
    path = Path(state_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps({"last_sent_date": day.isoformat()}), encoding="utf-8")
    os.replace(tmp, path)


# --- One-shot run ---------------------------------------------------------------------------------
def run_once(
    date: date | str | None = None,
    *,
    settings: Settings | None = None,
    dry_run: bool = False,
    state_path: str | os.PathLike | None = None,
    sender: Sender | None = None,
) -> int:
    """Resolve the workout for ``date`` (default: today) and send it once.

    The state file (``STATE_FILE``) prevents double-posting: a date at or before
    the recorded ``last_sent_date`` is skipped. Dry runs log the intended send
    and never touch the network or the state file.

    Returns :data:`EXIT_OK` (sent, skipped, or dry run), :data:`EXIT_CONFIG_ERROR`
    (missing webhook URL / bad profile / bad timezone), or
    :data:`EXIT_SEND_FAILED` (delivery failed after the notifier's retries).
    """
    settings = settings or get_settings()
    try:
        workout = resolve_day_workout(date, settings)
    except (ValueError, KeyError) as exc:
        log.error("cannot resolve workout for %r: %s", date, exc)
        return EXIT_CONFIG_ERROR

    if dry_run:
        log.info(
            "dry run: would send workout",
            extra={
                "date": workout.date.isoformat(),
                "title": workout.title,
                "is_rest": workout.is_rest,
                "week": workout.week,
                "description_chars": len(workout.payload()["description"]),
            },
        )
        return EXIT_OK

    path = Path(state_path) if state_path is not None else Path(settings.state_file)
    last_sent = load_last_sent(path)
    if last_sent is not None and last_sent >= workout.date:
        log.info(
            "skipping send: already sent",
            extra={
                "date": workout.date.isoformat(),
                "last_sent_date": last_sent.isoformat(),
                "state_file": str(path),
            },
        )
        return EXIT_OK

    try:
        (sender or send_workout_from_config)(to_webhook_payload(workout))
    except WebhookConfigError as exc:
        log.error("webhook not configured: %s", exc)
        return EXIT_CONFIG_ERROR
    except Exception as exc:
        # Arbitrary transport/client exception text or tracebacks may embed the
        # configured webhook URL. Log only the exception type, never its message.
        log.error(
            "send failed (%s); state not updated so the next run retries",
            type(exc).__name__,
        )
        return EXIT_SEND_FAILED

    record_sent(path, workout.date)
    log.info(
        "sent workout",
        extra={
            "date": workout.date.isoformat(),
            "title": workout.title,
            "is_rest": workout.is_rest,
            "week": workout.week,
            "state_file": str(path),
        },
    )
    return EXIT_OK


# --- Scheduled loop -------------------------------------------------------------------------------
def _install_signal_handlers(stop: threading.Event) -> dict[signal.Signals, _SignalHandler]:
    """Point SIGINT/SIGTERM at ``stop`` so the loop shuts down gracefully."""
    previous: dict[signal.Signals, _SignalHandler] = {}

    def _handler(signum: int, frame: FrameType | None) -> None:
        stop.set()

    for name in ("SIGINT", "SIGTERM"):
        sig = getattr(signal, name, None)
        if sig is None:
            continue
        with contextlib.suppress(ValueError):
            # ValueError: not the main thread (e.g. embedded use); leave alone.
            previous[sig] = signal.signal(sig, _handler)
    return previous


def _restore_signal_handlers(previous: dict[signal.Signals, _SignalHandler]) -> None:
    for sig, handler in previous.items():
        with contextlib.suppress(ValueError, TypeError):
            signal.signal(sig, handler)


def _wait_until(stop: threading.Event, target: datetime) -> None:
    """Block until ``target`` or ``stop`` is set, in interruptible chunks."""
    while not stop.is_set():
        remaining = (target - datetime.now(target.tzinfo)).total_seconds()
        if remaining <= 0:
            return
        stop.wait(timeout=min(remaining, _WAIT_CHUNK_SECONDS))


def run_scheduled(
    *,
    settings: Settings | None = None,
    sender: Sender | None = None,
    stop_event: threading.Event | None = None,
    dry_run: bool = False,
) -> int:
    """Fire :func:`run_once` daily at ``SCHEDULE_TIME`` local time, forever.

    Timezone comes from ``TIMEZONE`` (via :mod:`zoneinfo`). A failed send is
    logged and the loop continues; SIGINT/SIGTERM (or a pre-set ``stop_event``)
    ends the loop cleanly. Always returns :data:`EXIT_OK` unless the scheduler
    itself could not start (bad timezone / schedule time).
    """
    settings = settings or get_settings()
    stop = stop_event if stop_event is not None else threading.Event()

    try:
        ZoneInfo(settings.timezone)  # validates TIMEZONE up front
        parse_schedule_time(settings.schedule_time)
    except (ValueError, KeyError) as exc:
        log.error("invalid schedule configuration: %s", exc)
        return EXIT_CONFIG_ERROR

    previous_handlers = _install_signal_handlers(stop)
    try:
        log.info(
            "scheduler started",
            extra={
                "timezone": settings.timezone,
                "schedule_time": settings.schedule_time,
                "state_file": settings.state_file,
                "dry_run": dry_run,
            },
        )
        while not stop.is_set():
            target = next_fire_datetime(settings)
            wait_seconds = (target - datetime.now(target.tzinfo)).total_seconds()
            log.info(
                "scheduler: next fire at %s (in %.1fs)",
                target.isoformat(),
                wait_seconds,
                extra={"next_fire": target.isoformat(), "wait_seconds": round(wait_seconds, 1)},
            )
            _wait_until(stop, target)
            if stop.is_set():
                break
            try:
                run_once(settings=settings, sender=sender, dry_run=dry_run)
            except Exception:
                log.exception("scheduled run failed; continuing the loop")
    finally:
        _restore_signal_handlers(previous_handlers)

    log.info("scheduler: stopped")
    return EXIT_OK
