"""Fitness trainer: workout scheduling with Discord notifications."""

# Defined before the imports below: discord_notify reads ``__version__`` from
# this package at import time, and the package __init__ runs first for any
# ``import fitness_trainer.*``. Keeping it early avoids a partial-import error.
__version__ = "0.1.0"

from fitness_trainer.cli import main  # noqa: E402
from fitness_trainer.config import Settings, get_settings  # noqa: E402
from fitness_trainer.log import configure_logging  # noqa: E402
from fitness_trainer.scheduler import (  # noqa: E402
    load_last_sent,
    next_fire_datetime,
    record_sent,
    resolve_day,
    resolve_day_workout,
    run_once,
    run_scheduled,
)
from fitness_trainer.workouts import (  # noqa: E402
    DayWorkout,
    Exercise,
    WorkoutPlan,
    get_builtin_plan,
    get_workout_for_date,
    progression_for_week,
)

__all__ = [
    "DayWorkout",
    "Exercise",
    "Settings",
    "WorkoutPlan",
    "configure_logging",
    "get_builtin_plan",
    "get_settings",
    "get_workout_for_date",
    "load_last_sent",
    "main",
    "next_fire_datetime",
    "progression_for_week",
    "record_sent",
    "resolve_day",
    "resolve_day_workout",
    "run_once",
    "run_scheduled",
    "__version__",
]
