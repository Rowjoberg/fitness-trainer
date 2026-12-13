"""Tests for the daily scheduler: dedupe state, dry runs, fire times, loop resilience."""

from __future__ import annotations

import json
import logging
import os
import signal
import threading
import time
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from fitness_trainer import scheduler
from fitness_trainer.config import get_settings
from fitness_trainer.discord_notify import DiscordWebhookError


@pytest.fixture()
def settings(tmp_path, monkeypatch):
    """Deterministic settings: UTC, isolated state file, no webhook configured."""
    monkeypatch.setenv("TIMEZONE", "UTC")
    monkeypatch.setenv("PROGRAM_PROFILE", "push_pull_legs")
    monkeypatch.setenv("SCHEDULE_TIME", "07:00")
    monkeypatch.setenv("STATE_FILE", str(tmp_path / "state.json"))
    monkeypatch.delenv("DISCORD_WEBHOOK_URL", raising=False)
    get_settings.cache_clear()
    yield get_settings()
    get_settings.cache_clear()


class RecordingSender:
    """Fake sender that records payloads and can be told to fail."""

    def __init__(self, fail_with: Exception | None = None):
        self.calls: list = []
        self.fail_with = fail_with

    def __call__(self, payload):
        self.calls.append(payload)
        if self.fail_with is not None:
            raise self.fail_with


# --- run_once: dedupe ---------------------------------------------------------------
def test_run_once_twice_on_same_date_sends_once(settings, tmp_path):
    sender = RecordingSender()
    rc1 = scheduler.run_once(date(2025, 1, 6), settings=settings, sender=sender)
    rc2 = scheduler.run_once(date(2025, 1, 6), settings=settings, sender=sender)

    assert rc1 == scheduler.EXIT_OK
    assert rc2 == scheduler.EXIT_OK
    assert len(sender.calls) == 1, "state file must prevent a second send on the same date"

    state = json.loads((tmp_path / "state.json").read_text(encoding="utf-8"))
    assert state["last_sent_date"] == "2025-01-06"


def test_run_once_different_dates_both_send(settings, tmp_path):
    sender = RecordingSender()
    assert scheduler.run_once(date(2025, 1, 6), settings=settings, sender=sender) == 0
    assert scheduler.run_once(date(2025, 1, 7), settings=settings, sender=sender) == 0
    assert len(sender.calls) == 2
    state = json.loads((tmp_path / "state.json").read_text(encoding="utf-8"))
    assert state["last_sent_date"] == "2025-01-07"


def test_run_once_backfill_older_date_is_skipped(settings, tmp_path):
    sender = RecordingSender()
    assert scheduler.run_once(date(2025, 1, 7), settings=settings, sender=sender) == 0
    assert scheduler.run_once(date(2025, 1, 6), settings=settings, sender=sender) == 0
    assert len(sender.calls) == 1


# --- run_once: dry run ----------------------------------------------------------------
def test_run_once_dry_run_sends_nothing_and_writes_no_state(settings, tmp_path, caplog):
    sender = RecordingSender()
    with caplog.at_level(logging.INFO, logger="fitness_trainer.scheduler"):
        rc = scheduler.run_once(date(2025, 1, 6), settings=settings, dry_run=True, sender=sender)

    assert rc == scheduler.EXIT_OK
    assert sender.calls == []
    assert not (tmp_path / "state.json").exists(), "dry run must not record state"
    assert "would send workout" in caplog.text


def test_run_once_dry_run_accepts_string_date(settings):
    assert scheduler.run_once("2025-01-06", settings=settings, dry_run=True) == 0


# --- run_once: failures -------------------------------------------------------------------
def test_run_once_send_failure_exits_nonzero_and_allows_retry(settings, tmp_path):
    sender = RecordingSender(fail_with=DiscordWebhookError("webhook down"))
    rc = scheduler.run_once(date(2025, 1, 6), settings=settings, sender=sender)

    assert rc == scheduler.EXIT_SEND_FAILED
    assert not (tmp_path / "state.json").exists(), "failed send must not record state"

    sender.fail_with = None
    assert scheduler.run_once(date(2025, 1, 6), settings=settings, sender=sender) == 0
    assert len(sender.calls) == 2


def test_run_once_does_not_log_exception_text_that_may_contain_webhook(settings, caplog):
    secret_url = "https://discord.test/api/webhooks/123456/secret-token"
    settings.discord_webhook_url = secret_url
    sender = RecordingSender(fail_with=RuntimeError(f"request failed: {secret_url}"))

    with caplog.at_level(logging.ERROR, logger="fitness_trainer.scheduler"):
        rc = scheduler.run_once(date(2025, 1, 6), settings=settings, sender=sender)

    assert rc == scheduler.EXIT_SEND_FAILED
    assert "RuntimeError" in caplog.text
    assert secret_url not in caplog.text
    assert "secret-token" not in caplog.text


def test_run_once_missing_webhook_url_is_config_error(settings):
    # No DISCORD_WEBHOOK_URL in env; the default sender must fail as a config error.
    assert scheduler.run_once(date(2025, 1, 6), settings=settings) == scheduler.EXIT_CONFIG_ERROR


def test_run_once_unknown_profile_is_config_error(settings, monkeypatch):
    monkeypatch.setenv("PROGRAM_PROFILE", "no-such-plan")
    from fitness_trainer.config import Settings

    broken = Settings()
    assert scheduler.run_once(date(2025, 1, 6), settings=broken) == scheduler.EXIT_CONFIG_ERROR


def test_run_once_bad_timezone_is_config_error(monkeypatch, tmp_path):
    monkeypatch.setenv("TIMEZONE", "Not/AZone")
    monkeypatch.setenv("STATE_FILE", str(tmp_path / "state.json"))
    get_settings.cache_clear()
    try:
        # date=None forces "today in TIMEZONE", which must fail on the bad zone.
        assert scheduler.run_once(None, settings=get_settings()) == scheduler.EXIT_CONFIG_ERROR
    finally:
        get_settings.cache_clear()


# --- state file ---------------------------------------------------------------------------
def test_corrupt_state_file_is_treated_as_empty(settings, tmp_path):
    state_path = tmp_path / "state.json"
    state_path.write_text("{{{ not json", encoding="utf-8")
    sender = RecordingSender()

    assert scheduler.run_once(date(2025, 1, 6), settings=settings, sender=sender) == 0
    assert len(sender.calls) == 1

    # The corrupt file was replaced with valid state.
    state = json.loads(state_path.read_text(encoding="utf-8"))
    assert state["last_sent_date"] == "2025-01-06"


def test_load_last_sent_roundtrip(tmp_path):
    path = tmp_path / "nested" / "state.json"
    assert scheduler.load_last_sent(path) is None
    scheduler.record_sent(path, date(2025, 1, 6))
    assert scheduler.load_last_sent(path) == date(2025, 1, 6)


# --- fire-time computation ------------------------------------------------------------------
@pytest.mark.parametrize(
    ("now_iso", "expected_iso"),
    [
        ("2025-01-06T06:00:00+00:00", "2025-01-06T07:00:00+00:00"),  # before fire time
        ("2025-01-06T08:00:00+00:00", "2025-01-07T07:00:00+00:00"),  # after fire time
        ("2025-01-06T07:00:00+00:00", "2025-01-07T07:00:00+00:00"),  # exactly at fire time
        ("2025-01-06T23:59:59+00:00", "2025-01-07T07:00:00+00:00"),
    ],
)
def test_next_fire_datetime(settings, now_iso, expected_iso):
    now = datetime.fromisoformat(now_iso)
    assert scheduler.next_fire_datetime(settings, now=now) == datetime.fromisoformat(expected_iso)


def test_next_fire_datetime_honors_schedule_time_and_timezone(settings, monkeypatch):
    monkeypatch.setenv("SCHEDULE_TIME", "21:30")
    monkeypatch.setenv("TIMEZONE", "Australia/Sydney")
    get_settings.cache_clear()
    try:
        # January in Sydney is AEDT (UTC+11). 10:00 UTC == 21:00 Sydney, so the
        # 21:30 Sydney fire time is still ahead -> 10:30 UTC same day.
        now = datetime(2025, 1, 6, 10, 0, tzinfo=ZoneInfo("UTC"))
        fire = scheduler.next_fire_datetime(get_settings(), now=now)
        assert fire == datetime(2025, 1, 6, 10, 30, tzinfo=ZoneInfo("UTC"))
    finally:
        get_settings.cache_clear()


# --- resolve helpers ------------------------------------------------------------------------
def test_resolve_day_variants(settings):
    assert scheduler.resolve_day("2025-01-06", "UTC") == date(2025, 1, 6)
    assert scheduler.resolve_day(date(2025, 1, 6), "UTC") == date(2025, 1, 6)
    assert isinstance(scheduler.resolve_day(None, "UTC"), date)
    with pytest.raises(ValueError, match="expected YYYY-MM-DD"):
        scheduler.resolve_day("06/01/2025", "UTC")


# --- scheduled loop ---------------------------------------------------------------------------
def _fire_fast(monkeypatch):
    """Make next_fire_datetime return ~5ms in the future so the loop spins fast."""
    monkeypatch.setattr(
        scheduler,
        "next_fire_datetime",
        lambda settings, now=None: datetime.now(ZoneInfo("UTC")) + timedelta(milliseconds=5),
    )


def test_run_scheduled_fires_and_stops_when_event_set(settings, monkeypatch):
    _fire_fast(monkeypatch)
    stop = threading.Event()
    sender = RecordingSender()

    def sender_that_stops(payload):
        sender(payload)
        stop.set()

    rc = scheduler.run_scheduled(settings=settings, sender=sender_that_stops, stop_event=stop)

    assert rc == scheduler.EXIT_OK
    assert stop.is_set()
    assert len(sender.calls) == 1  # dedupe state also keeps repeats from sending


def test_run_scheduled_sigterm_stops_the_loop(settings, monkeypatch):
    _fire_fast(monkeypatch)
    stop = threading.Event()
    sender = RecordingSender()

    def killer():
        time.sleep(0.05)
        os.kill(os.getpid(), signal.SIGTERM)

    thread = threading.Thread(target=killer, daemon=True)
    thread.start()
    started = time.monotonic()
    rc = scheduler.run_scheduled(settings=settings, sender=sender, stop_event=stop)
    elapsed = time.monotonic() - started
    thread.join(timeout=5)

    assert rc == scheduler.EXIT_OK
    assert stop.is_set()
    assert elapsed < 10, "loop should shut down promptly after SIGTERM"
    assert len(sender.calls) == 1  # dedupe: only the first fire actually sends


def test_run_scheduled_survives_sender_failures(settings, monkeypatch):
    _fire_fast(monkeypatch)
    stop = threading.Event()
    attempts: list = []

    def bad_sender(payload):
        attempts.append(payload)
        if len(attempts) >= 3:
            stop.set()
        raise DiscordWebhookError("always down")

    rc = scheduler.run_scheduled(settings=settings, sender=bad_sender, stop_event=stop)

    assert rc == scheduler.EXIT_OK, "the loop must not crash on send failures"
    assert len(attempts) == 3


def test_run_scheduled_logs_next_fire_time(settings, monkeypatch, caplog):
    _fire_fast(monkeypatch)
    stop = threading.Event()

    def sender_that_stops(payload):
        stop.set()

    with caplog.at_level(logging.INFO, logger="fitness_trainer.scheduler"):
        scheduler.run_scheduled(settings=settings, sender=sender_that_stops, stop_event=stop)

    assert "next fire at" in caplog.text
    assert "scheduler started" in caplog.text
    assert "scheduler: stopped" in caplog.text
