"""CLI-level tests: subcommands, exit codes, dry-run, and end-to-end dedupe."""

from __future__ import annotations

import json

import pytest
import respx

from fitness_trainer import discord_notify, scheduler
from fitness_trainer.cli import main
from fitness_trainer.config import get_settings

WEBHOOK_URL = "https://discord.test/api/webhooks/123456/t0k3n"


@pytest.fixture()
def env(tmp_path, monkeypatch):
    """Isolated environment: UTC, isolated state file, no webhook by default."""
    monkeypatch.setenv("TIMEZONE", "UTC")
    monkeypatch.setenv("PROGRAM_PROFILE", "push_pull_legs")
    monkeypatch.setenv("SCHEDULE_TIME", "07:00")
    monkeypatch.setenv("STATE_FILE", str(tmp_path / "state.json"))
    monkeypatch.delenv("DISCORD_WEBHOOK_URL", raising=False)
    get_settings.cache_clear()
    yield tmp_path
    get_settings.cache_clear()


@pytest.fixture()
def webhook_env(env, monkeypatch):
    """Same as ``env`` but with a webhook configured."""
    monkeypatch.setenv("DISCORD_WEBHOOK_URL", WEBHOOK_URL)
    get_settings.cache_clear()
    return env


# --- preview ---------------------------------------------------------------------------
def test_preview_prints_wellformed_embed_payload_without_network(env, capsys):
    rc = main(["preview", "--date", "2025-01-06"])

    assert rc == scheduler.EXIT_OK
    payload = json.loads(capsys.readouterr().out)
    assert payload["title"]
    assert isinstance(payload["description"], str) and payload["description"]
    assert payload["footer"]["text"].endswith("2025-01-06")
    assert payload["is_rest"] in (True, False)
    assert payload["week"] >= 1
    assert payload["phase"]


def test_preview_without_date_uses_today(env, capsys):
    rc = main(["preview"])
    assert rc == scheduler.EXIT_OK
    payload = json.loads(capsys.readouterr().out)
    assert "footer" in payload


def test_preview_bad_date_exits_with_usage_error(env):
    with pytest.raises(SystemExit) as excinfo:
        main(["preview", "--date", "06-01-2025"])
    assert excinfo.value.code == 2


# --- run-once: dry run -----------------------------------------------------------------
def test_run_once_dry_run_exits_zero_and_logs_intended_send(env, capfd):
    rc = main(["run-once", "--dry-run"])

    assert rc == scheduler.EXIT_OK
    err = capfd.readouterr().err
    assert "would send workout" in err
    assert not (env / "state.json").exists(), "dry run must not record state"


def test_run_once_dry_run_global_flag_position_also_works(env, capfd):
    assert main(["--dry-run", "run-once"]) == scheduler.EXIT_OK
    assert "would send workout" in capfd.readouterr().err


def test_run_once_dry_run_with_explicit_date(env, capfd):
    assert main(["run-once", "--date", "2025-01-06", "--dry-run"]) == scheduler.EXIT_OK
    assert "would send workout" in capfd.readouterr().err


# --- run-once: real sends ------------------------------------------------------------------
@respx.mock
def test_run_once_twice_on_same_date_posts_only_once(webhook_env):
    route = respx.post(WEBHOOK_URL).respond(204)

    assert main(["run-once", "--date", "2025-01-06"]) == scheduler.EXIT_OK
    assert route.call_count == 1
    assert main(["run-once", "--date", "2025-01-06"]) == scheduler.EXIT_OK
    assert route.call_count == 1, "state file must prevent a second post on the same date"

    state = json.loads((webhook_env / "state.json").read_text(encoding="utf-8"))
    assert state["last_sent_date"] == "2025-01-06"


@respx.mock
def test_run_once_send_failure_exits_nonzero(webhook_env, monkeypatch, capfd):
    # Collapse the notifier's retry budget so the failure path stays fast.
    real_send = discord_notify.send_workout_from_config
    monkeypatch.setattr(
        scheduler,
        "send_workout_from_config",
        lambda payload: real_send(payload, max_attempts=1, sleep=lambda _s: None),
    )
    respx.post(WEBHOOK_URL).respond(500)

    rc = main(["run-once", "--date", "2025-01-06"])

    assert rc == scheduler.EXIT_SEND_FAILED
    assert not (webhook_env / "state.json").exists()


def test_run_once_without_webhook_url_is_config_error(env, capfd):
    rc = main(["run-once", "--date", "2025-01-06"])

    assert rc == scheduler.EXIT_CONFIG_ERROR
    assert "webhook not configured" in capfd.readouterr().err


def test_missing_subcommand_exits_with_usage_error(env):
    with pytest.raises(SystemExit) as excinfo:
        main([])
    assert excinfo.value.code == 2
