# fitness-trainer

`fitness-trainer` generates a deterministic daily workout from a program profile and can post it to a Discord channel through a webhook. It supports a no-network preview, one-shot delivery, and a daily scheduler with retry handling and same-day duplicate protection.

## Requirements

- Python 3.11 or newer
- [`uv`](https://docs.astral.sh/uv/getting-started/installation/)
- A Discord server/channel where you have permission to manage webhooks

## Install

```sh
git clone <repository-url>
cd fitness-trainer
uv sync
```

`uv sync` creates the project environment and installs the runtime dependencies. To install the test and lint tools too, use `uv sync --extra dev` (or `uv sync --all-extras`).

## Configure Discord and the program

1. In Discord, open **Server Settings → Integrations → Webhooks**.
2. Select **New Webhook**, choose the target channel, and copy the webhook URL. Treat this URL like a password: anyone who has it can post to that channel.
3. Copy the example environment file and set the secret locally:

   ```sh
   cp .env.example .env
   ```

   Edit `.env` and set `DISCORD_WEBHOOK_URL` to the copied URL. Keep `.env` private and do not commit or share it; it is ignored by Git. The app redacts the webhook token in its own logs and dry-run output, but you should still avoid putting the URL in shell history, screenshots, or support logs.

4. Choose `PROGRAM_PROFILE` in `.env`:
   - `push_pull_legs` (alias `ppl`)
   - `upper_lower` (alias `ul`)
   - `default` (same as `push_pull_legs`)

   The built-in program uses a fixed start date (2026-01-05). See [the plan and progression guide](docs/program-profiles.md) to understand how dates map to the plan and how to define another profile.

Other settings in `.env`:

| Setting | Default | Meaning |
| --- | --- | --- |
| `TIMEZONE` | `Australia/Sydney` | IANA timezone used for today's date and the schedule |
| `SCHEDULE_TIME` | `07:00` | Daily local time for `schedule`, in `HH:MM` format |
| `STATE_FILE` | `state.json` | File recording the last successfully sent date |
| `LOG_LEVEL` | `INFO` | Logging verbosity |

## Run

Preview a workout without a webhook or network access:

```sh
uv run fitness-trainer preview
uv run fitness-trainer preview --date 2026-01-05
```

Send one workout immediately (requires `DISCORD_WEBHOOK_URL`):

```sh
uv run fitness-trainer run-once
uv run fitness-trainer run-once --date 2026-01-05
```

`run-once` records successful delivery in `STATE_FILE`; repeating the same date (or an earlier date) skips delivery. Use `--dry-run` to exercise the command without sending or updating that state:

```sh
uv run fitness-trainer run-once --dry-run
```

Run continuously to post once per day at `SCHEDULE_TIME` in `TIMEZONE`:

```sh
uv run fitness-trainer schedule
```

Keep this process running on an always-on computer or server (for example, under a service manager such as systemd or Docker restart policy). It handles SIGINT/SIGTERM for graceful shutdown and continues after a failed scheduled delivery. Stop it with Ctrl-C. `schedule --dry-run` logs the intended runs without making network calls.

The state file is local to the current working directory by default; set an absolute `STATE_FILE` path if the service runs from a different directory. Back it up or preserve it across restarts if duplicate protection matters. This is a single-process scheduler, not a distributed lock.

## Tests and lint

```sh
uv sync --extra dev
uv run pytest
uv run ruff check .
uv run ruff format --check .
```

Or use `make test` and `make lint`. `make fmt` applies Ruff formatting and safe lint fixes.

## Review notes

- Reviewed the source for unused code, repeated logic, error handling, and webhook-secret exposure. The notifier redacts the webhook token from its own logs, transport-error details, exceptions, and dry-run output. Found and fixed a defense-in-depth leak path: the scheduler used to log arbitrary send-exception tracebacks, which could contain a URL; it now logs only the exception type, covered by a regression test. `.env` is ignored by Git.
- Fixed the `ValidationError` public-export mismatch: the notifier documents/imports it as a re-export, so it is now listed in that module's `__all__`.
- No other dead or duplicated logic requiring a change was identified. Deferred: scheduler state is a local JSON file and does not provide locking for multiple scheduler processes; run exactly one scheduler for a given state file. Custom profile definitions currently require editing the Python plan registry; user-managed external profile files are not implemented.
