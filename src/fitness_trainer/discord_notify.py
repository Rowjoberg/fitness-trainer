"""Deliver rendered workout payloads to a Discord channel via webhook.

Design rules enforced here:

- The webhook URL is a secret. It is only ever read from configuration
  (``DISCORD_WEBHOOK_URL`` via :class:`fitness_trainer.config.Settings`) and
  is redacted from every log line, dry-run print and exception message.
- Discord payload limits are validated *before* sending. Anything that can be
  repaired by truncation is repaired; anything that cannot raises
  :class:`PayloadTooLargeError` with a clear message.
- Retries use exponential backoff with jitter on 429/5xx and honour Discord's
  ``Retry-After`` / ``X-RateLimit-Reset`` headers when present.
"""

from __future__ import annotations

import json
import logging
import random
import time
from collections.abc import Callable, Mapping
from typing import Any

import httpx
from pydantic import BaseModel, Field, ValidationError  # noqa: F401  (re-exported)

from fitness_trainer import __version__
from fitness_trainer.config import get_settings

log = logging.getLogger(__name__)

__all__ = [
    "DiscordWebhookError",
    "EmbedField",
    "ValidationError",
    "PayloadTooLargeError",
    "WebhookConfigError",
    "WorkoutPayload",
    "redact_webhook_url",
    "send_workout",
    "send_workout_from_config",
    "validate_payload",
]

# --- Discord payload limits -------------------------------------------------
MAX_TITLE_CHARS = 256
MAX_DESCRIPTION_CHARS = 4096
MAX_CONTENT_CHARS = 2000
MAX_EMBED_FIELDS = 10
MAX_EMBED_TOTAL_CHARS = 6000

# --- Retry tuning ----------------------------------------------------------------
DEFAULT_MAX_ATTEMPTS = 5
DEFAULT_BACKOFF_BASE = 1.0
DEFAULT_BACKOFF_CAP = 30.0
DEFAULT_RETRY_AFTER_CAP = 60.0
DEFAULT_TIMEOUT = httpx.Timeout(connect=5.0, read=15.0, write=15.0, pool=10.0)

_REDACTED = "[REDACTED]"

_HEADERS = {
    "Content-Type": "application/json",
    "User-Agent": f"fitness-trainer/{__version__}",
}


# --- Exceptions ---------------------------------------------------------------------
class PayloadTooLargeError(ValueError):
    """Raised when a payload exceeds a Discord limit that truncation cannot fix."""


class WebhookConfigError(ValueError):
    """Raised when the webhook URL is missing/unusable. Messages never contain the URL."""


class DiscordWebhookError(RuntimeError):
    """Raised when delivery ultimately fails (retries exhausted or non-retryable status)."""


# --- Payload models ------------------------------------------------------------------
class EmbedField(BaseModel):
    """A single Discord embed field."""

    name: str
    value: str
    inline: bool = False


class WorkoutPayload(BaseModel):
    """A rendered workout, ready to become a Discord embed."""

    title: str
    description: str = ""
    footer: str | None = None
    thumbnail_url: str | None = None
    content: str | None = None
    fields: list[EmbedField] = Field(default_factory=list)


# --- Secret handling -------------------------------------------------------------------
def redact_webhook_url(url: str) -> str:
    """Mask the webhook token (final path segment) so it never reaches logs or errors.

    ``https://host/api/webhooks/<app-id>/<token>`` becomes
    ``https://host/api/webhooks/<app-id>/[REDACTED]``.
    """
    if not url:
        return _REDACTED
    head, sep, _token = url.rpartition("/")
    if not sep:
        return _REDACTED
    return f"{head}/{_REDACTED}"


def _scrub(text: str, webhook_url: str) -> str:
    """Replace every occurrence of the webhook URL in ``text`` with its redacted form."""
    if not webhook_url or webhook_url not in text:
        return text
    return text.replace(webhook_url, redact_webhook_url(webhook_url))


def _require_webhook_url(webhook_url: str) -> str:
    if not webhook_url or not isinstance(webhook_url, str):
        raise WebhookConfigError(
            "Discord webhook URL is not configured; set DISCORD_WEBHOOK_URL in the "
            "environment or .env (see .env.example)."
        )
    if not webhook_url.startswith("https://"):
        raise WebhookConfigError(
            "Discord webhook URL must use https:// (the message never echoes the URL)."
        )
    return webhook_url


# --- Validation ----------------------------------------------------------------------------
def _truncate(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[: limit - 1] + "\u2026"


def validate_payload(payload: WorkoutPayload | Mapping[str, Any]) -> WorkoutPayload:
    """Validate a payload against Discord's limits and repair what can be repaired.

    Truncation is applied to the title (256), description (4096), top-level
    content (2000) and the field count (10). If the *total* embed size still
    exceeds Discord's 6000-character embed budget — i.e. the oversized parts are
    the title/footer/field values, which we refuse to silently mangle — a
    :class:`PayloadTooLargeError` is raised instead.
    """
    if not isinstance(payload, WorkoutPayload):
        payload = WorkoutPayload.model_validate(payload)

    title = _truncate(payload.title.strip(), MAX_TITLE_CHARS)
    description = _truncate(payload.description, MAX_DESCRIPTION_CHARS)
    content = payload.content
    if content:
        content = _truncate(content, MAX_CONTENT_CHARS)
    fields = payload.fields[:MAX_EMBED_FIELDS]

    total = (
        len(title)
        + len(description)
        + len(payload.footer or "")
        + sum(len(field.name) + len(field.value) for field in fields)
    )
    if total > MAX_EMBED_TOTAL_CHARS:
        raise PayloadTooLargeError(
            f"Discord embed would total {total} characters (limit {MAX_EMBED_TOTAL_CHARS}). "
            "The description was already truncated; reduce the title, footer or field "
            "values, which are not truncated automatically."
        )

    return WorkoutPayload(
        title=title,
        description=description,
        footer=payload.footer,
        thumbnail_url=payload.thumbnail_url,
        content=content,
        fields=fields,
    )


def build_webhook_body(payload: WorkoutPayload) -> dict[str, Any]:
    """Render a validated payload as the JSON body posted to the webhook."""
    embed: dict[str, Any] = {
        "title": payload.title,
        "description": payload.description,
    }
    if payload.footer:
        embed["footer"] = {"text": payload.footer}
    if payload.thumbnail_url:
        embed["thumbnail"] = {"url": payload.thumbnail_url}
    if payload.fields:
        embed["fields"] = [field.model_dump() for field in payload.fields]

    body: dict[str, Any] = {"embeds": [embed]}
    if payload.content:
        body["content"] = payload.content
    return body


# --- Retry helpers ------------------------------------------------------------------------------
def _backoff_delay(attempt: int, rng: random.Random | None = None) -> float:
    """Exponential backoff with equal jitter: half fixed, half random, capped."""
    generator = rng if rng is not None else random
    base = min(DEFAULT_BACKOFF_CAP, DEFAULT_BACKOFF_BASE * 2 ** (attempt - 1))
    half = base / 2.0
    return half + generator.uniform(0.0, half)


def _retry_delay(response: httpx.Response, attempt: int, clock: Callable[[], float]) -> float:
    """Delay before the next attempt, honouring Discord rate-limit headers.

    Priority: ``Retry-After`` (seconds) → ``X-RateLimit-Reset`` (epoch ms when
    the limit lifts) → exponential backoff with jitter.
    """
    retry_after = response.headers.get("Retry-After")
    if retry_after is not None:
        try:
            return max(0.0, min(float(retry_after), DEFAULT_RETRY_AFTER_CAP))
        except ValueError:
            pass

    reset = response.headers.get("X-RateLimit-Reset")
    if reset is not None:
        try:
            reset_epoch_s = float(reset) / 1000.0
            return max(0.0, min(reset_epoch_s - clock(), DEFAULT_RETRY_AFTER_CAP))
        except ValueError:
            pass

    return _backoff_delay(attempt)


def _is_retryable_status(status_code: int) -> bool:
    return status_code == 429 or 500 <= status_code < 600


def _post_with_retries(
    client: httpx.Client,
    body: dict[str, Any],
    webhook_url: str,
    *,
    max_attempts: int,
    sleep: Callable[[float], None],
    clock: Callable[[], float],
    rng: random.Random | None,
) -> httpx.Response:
    last_detail = "no attempt was made"
    for attempt in range(1, max_attempts + 1):
        try:
            response = client.post(webhook_url, json=body, headers=_HEADERS)
        except httpx.TransportError as exc:
            last_detail = _scrub(f"{type(exc).__name__}: {exc}", webhook_url)
            log.warning(
                "discord webhook transport error",
                extra={
                    "webhook": redact_webhook_url(webhook_url),
                    "attempt": attempt,
                    "error": last_detail,
                },
            )
            if attempt >= max_attempts:
                break
            sleep(_backoff_delay(attempt, rng))
            continue

        if _is_retryable_status(response.status_code):
            last_detail = f"HTTP {response.status_code}"
            if attempt >= max_attempts:
                log.error(
                    "discord webhook delivery gave up",
                    extra={
                        "webhook": redact_webhook_url(webhook_url),
                        "attempt": attempt,
                        "status": response.status_code,
                    },
                )
                break
            delay = _retry_delay(response, attempt, clock)
            log.warning(
                "discord webhook retrying",
                extra={
                    "webhook": redact_webhook_url(webhook_url),
                    "attempt": attempt,
                    "status": response.status_code,
                    "delay": round(delay, 3),
                },
            )
            sleep(delay)
            continue

        if 200 <= response.status_code < 300:
            log.info(
                "discord webhook delivered",
                extra={
                    "webhook": redact_webhook_url(webhook_url),
                    "status": response.status_code,
                    "attempt": attempt,
                },
            )
            return response

        # Non-retryable client error (e.g. 401/403/404): retrying will not help.
        raise DiscordWebhookError(
            f"Discord webhook rejected the payload with HTTP {response.status_code}; "
            "check that the webhook URL is valid and not deleted."
        )

    raise DiscordWebhookError(
        f"Discord webhook delivery failed after {max_attempts} attempt(s): {last_detail}"
    )


def _print_dry_run(webhook_url: str, body: dict[str, Any]) -> None:
    """Print the exact request that would be sent — with the webhook URL redacted."""
    print("[discord-notify] DRY RUN — no request sent")
    print(f"POST {redact_webhook_url(webhook_url)}")
    for name, value in _HEADERS.items():
        print(f"{name}: {value}")
    print(json.dumps(body, indent=2, ensure_ascii=False))


# --- Public API ---------------------------------------------------------------------------------
def send_workout(
    payload: WorkoutPayload | Mapping[str, Any],
    webhook_url: str,
    *,
    dry_run: bool = False,
    max_attempts: int = DEFAULT_MAX_ATTEMPTS,
    timeout: httpx.Timeout | float = DEFAULT_TIMEOUT,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.time,
    rng: random.Random | None = None,
    client: httpx.Client | None = None,
) -> httpx.Response | None:
    """Post a rendered workout to a Discord webhook and return the response.

    The webhook URL is a secret: it is never logged or echoed. Retries apply to
    429/5xx and transport errors; ``dry_run=True`` prints the request instead of
    performing any network call.

    Raises:
        WebhookConfigError: the URL is missing or not https.
        PayloadTooLargeError: the payload cannot be repaired within Discord's limits.
        ValidationError: the payload is not a valid :class:`WorkoutPayload`.
        DiscordWebhookError: delivery failed after exhausting retries, or a
            non-retryable status was returned.
    """
    url = _require_webhook_url(webhook_url)
    sanitized = validate_payload(payload)
    body = build_webhook_body(sanitized)

    if dry_run:
        _print_dry_run(url, body)
        return None

    managed_client = client is None
    if managed_client:
        client = httpx.Client(timeout=timeout)
    try:
        return _post_with_retries(
            client,
            body,
            url,
            max_attempts=max_attempts,
            sleep=sleep,
            clock=clock,
            rng=rng,
        )
    finally:
        if managed_client:
            client.close()


def send_workout_from_config(
    payload: WorkoutPayload | Mapping[str, Any], **kwargs: Any
) -> httpx.Response | None:
    """Send a workout using the webhook URL from application configuration.

    This is the only sanctioned way to obtain the URL in production code: it
    comes from ``DISCORD_WEBHOOK_URL`` (env / .env), never from a literal.
    """
    url = get_settings().discord_webhook_url
    if not url:
        raise WebhookConfigError(
            "DISCORD_WEBHOOK_URL is empty; set it in the environment or .env (see .env.example)."
        )
    return send_workout(payload, url, **kwargs)
