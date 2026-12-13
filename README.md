# fitness-trainer

Fitness training program scheduler with Discord notifications.

## Setup

```sh
make install           # uv sync --all-extras
cp .env.example .env   # then fill in real values (never commit .env)
```

## Everyday commands

```sh
make test   # uv run pytest
make lint   # ruff check + format check
make fmt    # auto-fix formatting/lint
```

## CLI

```sh
uv run fitness-trainer preview [--date YYYY-MM-DD]  # print the embed payload (no network)
uv run fitness-trainer run-once [--date YYYY-MM-DD] [--dry-run]  # send today's (or a date's) workout
uv run fitness-trainer schedule [--dry-run]         # run forever, firing daily at SCHEDULE_TIME
```

`run-once` records the last sent date in `STATE_FILE` (default `state.json`), so
restarts never double-post on the same day. `schedule` fires daily at
`SCHEDULE_TIME` (HH:MM) in `TIMEZONE` and shuts down gracefully on SIGINT/SIGTERM.

## Layout

- `src/fitness_trainer/config.py` — settings from env / `.env` (pydantic-settings)
- `src/fitness_trainer/log.py` — `configure_logging()`, JSON-lines structured logs
- `src/fitness_trainer/workouts.py` — pure workout generation: plans, progression, day resolution
- `src/fitness_trainer/discord_notify.py` — webhook delivery with retries / rate-limit handling
- `src/fitness_trainer/scheduler.py` — `run_once()` / `run_scheduled()` + dedupe state file
- `src/fitness_trainer/cli.py` — `fitness-trainer` console entry point