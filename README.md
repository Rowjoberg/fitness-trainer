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
make run    # uv run fitness-trainer
```

## Layout

- `src/fitness_trainer/config.py` — settings from env / `.env` (pydantic-settings)
- `src/fitness_trainer/log.py` — `configure_logging()`, JSON-lines structured logs
- `src/fitness_trainer/cli.py` — `fitness-trainer` console entry point
- `workouts.py`, `discord_notify.py`, `scheduler.py` — placeholder modules