"""Unit tests for the Discord webhook notifier.

Every test runs inside ``respx.mock``, which intercepts httpx at the transport
layer, so no test can hit the real network.
"""

from __future__ import annotations

import json
import random
import re
from pathlib import Path

import httpx
import pydantic
import pytest
import respx

from fitness_trainer import discord_notify
from fitness_trainer.config import get_settings
from fitness_trainer.discord_notify import (
    DiscordWebhookError,
    EmbedField,
    PayloadTooLargeError,
    WebhookConfigError,
    WorkoutPayload,
    redact_webhook_url,
    send_workout,
    send_workout_from_config,
)

WEBHOOK_URL = "https://discord.test/api/webhooks/123456/s3cr3t-t0k3n"
WEBHOOK_TOKEN = "***"


class SleepRecorder:
    """Records requested delays instead of actually sleeping."""

    def __init__(self) -> None:
        self.calls: list[float] = []

    def __call__(self, seconds: float) -> None:
        self.calls.append(seconds)


@pytest.fixture()
def payload() -> WorkoutPayload:
    return WorkoutPayload(
        title="Leg Day",
        description="5x5 squats, 3x10 RDL, 3x12 lunges.",
        footer="Week 3 of 12",
        thumbnail_url="https://img.test/thumb.png",
    )


# --- Success paths ---------------------------------------------------------------------------
@respx.mock
def test_success_204_posts_json_embed(payload):
    route = respx.post(WEBHOOK_URL).respond(204)
    response = send_workout(payload, WEBHOOK_URL, sleep=SleepRecorder())

    assert response.status_code == 204
    assert route.call_count == 1
    request = route.calls[0].request
    assert request.headers["content-type"] == "application/json"
    body = json.loads(request.content)
    embed = body["embeds"][0]
    assert embed["title"] == "Leg Day"
    assert embed["description"].startswith("5x5 squats")
    assert embed["footer"] == {"text": "Week 3 of 12"}
    assert embed["thumbnail"] == {"url": "https://img.test/thumb.png"}
    assert WEBHOOK_TOKEN not in json.dumps(body)


@respx.mock
def test_success_200(payload):
    route = respx.post(WEBHOOK_URL).respond(200, json={"id": "123"})
    response = send_workout(payload, WEBHOOK_URL, sleep=SleepRecorder())

    assert response.status_code == 200
    assert route.call_count == 1


# --- Rate-limit / retry behaviour ----------------------------------------------------------------
@respx.mock
def test_429_retry_honors_retry_after_header(payload):
    sleeps = SleepRecorder()
    route = respx.post(WEBHOOK_URL).mock(
        side_effect=[
            httpx.Response(429, headers={"Retry-After": "0.25"}),
            httpx.Response(204),
        ]
    )

    response = send_workout(payload, WEBHOOK_URL, sleep=sleeps)

    assert response.status_code == 204
    assert route.call_count == 2
    assert sleeps.calls == pytest.approx([0.25])


@respx.mock
def test_429_retry_honors_x_ratelimit_reset_header(payload):
    sleeps = SleepRecorder()
    fake_now = 1_700_000_000.0
    reset_epoch_ms = int((fake_now + 2.0) * 1000)
    route = respx.post(WEBHOOK_URL).mock(
        side_effect=[
            httpx.Response(429, headers={"X-RateLimit-Reset": str(reset_epoch_ms)}),
            httpx.Response(204),
        ]
    )

    response = send_workout(payload, WEBHOOK_URL, sleep=sleeps, clock=lambda: fake_now)

    assert response.status_code == 204
    assert route.call_count == 2
    assert sleeps.calls == pytest.approx([2.0])


@respx.mock
def test_5xx_retries_then_gives_up(payload):
    sleeps = SleepRecorder()
    route = respx.post(WEBHOOK_URL).respond(503)

    with pytest.raises(DiscordWebhookError) as exc_info:
        send_workout(payload, WEBHOOK_URL, max_attempts=3, sleep=sleeps, rng=random.Random(0))

    assert route.call_count == 3
    # Two sleeps between three attempts; equal-jitter bands: [0.5, 1.0] then [1.0, 2.0].
    assert len(sleeps.calls) == 2
    assert 0.5 <= sleeps.calls[0] <= 1.0
    assert 1.0 <= sleeps.calls[1] <= 2.0
    # The webhook token must never leak through the exception message.
    assert WEBHOOK_TOKEN not in str(exc_info.value)


@respx.mock
def test_transport_error_retries_then_succeeds(payload):
    sleeps = SleepRecorder()
    route = respx.post(WEBHOOK_URL).mock(
        side_effect=[httpx.ConnectError("connection refused"), httpx.Response(204)]
    )

    response = send_workout(
        payload, WEBHOOK_URL, max_attempts=3, sleep=sleeps, rng=random.Random(1)
    )

    assert response.status_code == 204
    assert route.call_count == 2


@respx.mock
def test_non_retryable_status_raises_immediately(payload):
    sleeps = SleepRecorder()
    route = respx.post(WEBHOOK_URL).respond(401)

    with pytest.raises(DiscordWebhookError, match="401"):
        send_workout(payload, WEBHOOK_URL, sleep=sleeps)

    assert route.call_count == 1
    assert sleeps.calls == []


# --- Payload validation -------------------------------------------------------------
def test_malformed_payload_types_rejected():
    with pytest.raises(pydantic.ValidationError):
        send_workout({"title": 123, "fields": "not-a-list"}, WEBHOOK_URL)

    with pytest.raises(pydantic.ValidationError):
        send_workout({"description": "no title here"}, WEBHOOK_URL)


@respx.mock
def test_oversize_description_is_truncated(payload):
    payload.description = "x" * 5000
    route = respx.post(WEBHOOK_URL).respond(204)

    send_workout(payload, WEBHOOK_URL, sleep=SleepRecorder())

    body = json.loads(route.calls[0].request.content)
    assert len(body["embeds"][0]["description"]) <= discord_notify.MAX_DESCRIPTION_CHARS


@respx.mock
def test_too_many_fields_are_truncated(payload):
    payload.fields = [EmbedField(name=f"f{i}", value=str(i)) for i in range(12)]
    route = respx.post(WEBHOOK_URL).respond(204)

    send_workout(payload, WEBHOOK_URL, sleep=SleepRecorder())

    body = json.loads(route.calls[0].request.content)
    assert len(body["embeds"][0]["fields"]) == discord_notify.MAX_EMBED_FIELDS


def test_unfixable_embed_raises_payload_too_large(payload):
    # 10 fields x 700-char values blow past the 6000-char embed budget; field
    # values are not truncated automatically, so this is unfixable.
    payload.fields = [EmbedField(name="name", value="v" * 700) for _ in range(10)]

    with pytest.raises(PayloadTooLargeError, match="6000"):
        send_workout(payload, WEBHOOK_URL)


def test_missing_or_insecure_webhook_url_rejected():
    with pytest.raises(WebhookConfigError):
        send_workout(WorkoutPayload(title="T"), "")

    with pytest.raises(WebhookConfigError):
        send_workout(WorkoutPayload(title="T"), "http://discord.test/api/webhooks/1/t")


# --- Dry run ------------------------------------------------------------------------------
@respx.mock
def test_dry_run_makes_no_http_call(payload, capsys):
    route = respx.post(WEBHOOK_URL).respond(204)

    result = send_workout(payload, WEBHOOK_URL, dry_run=True)

    assert result is None
    assert route.call_count == 0
    out = capsys.readouterr().out
    assert "DRY RUN" in out
    assert "Leg Day" in out
    assert "[REDACTED]" in out
    assert WEBHOOK_TOKEN not in out


# --- Config integration ------------------------------------------------------------------
@respx.mock
def test_webhook_url_read_from_config(monkeypatch):
    monkeypatch.setenv("DISCORD_WEBHOOK_URL", WEBHOOK_URL)
    get_settings.cache_clear()
    try:
        route = respx.post(WEBHOOK_URL).respond(204)
        response = send_workout_from_config(
            WorkoutPayload(title="Config day"), sleep=SleepRecorder()
        )
        assert response.status_code == 204
        assert route.call_count == 1
    finally:
        get_settings.cache_clear()


def test_missing_config_raises_clear_error(monkeypatch):
    monkeypatch.delenv("DISCORD_WEBHOOK_URL", raising=False)
    get_settings.cache_clear()
    try:
        with pytest.raises(WebhookConfigError) as exc_info:
            send_workout_from_config(WorkoutPayload(title="T"))
        assert WEBHOOK_TOKEN not in str(exc_info.value)
    finally:
        get_settings.cache_clear()


# --- Secret hygiene ---------------------------------------------------------------------------
def test_redact_webhook_url():
    assert redact_webhook_url(WEBHOOK_URL) == "https://discord.test/api/webhooks/123456/[REDACTED]"
    assert redact_webhook_url("") == "[REDACTED]"


def test_production_module_has_no_hardcoded_webhook_url():
    """The notifier module itself must never contain a literal webhook URL."""
    source = Path(discord_notify.__file__).read_text(encoding="utf-8")
    assert not re.search(r"https?://[^\s\"']+/api/webhooks/\d+/[^\s\"']+", source)
