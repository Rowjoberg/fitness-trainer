"""Fitness trainer: workout scheduling with Discord notifications."""

from fitness_trainer.cli import main
from fitness_trainer.config import Settings, get_settings
from fitness_trainer.log import configure_logging
from fitness_trainer.workouts import (
    DayWorkout,
    Exercise,
    WorkoutPlan,
    get_builtin_plan,
    get_workout_for_date,
    progression_for_week,
)

__version__ = "0.1.0"

__all__ = [
    "DayWorkout",
    "Exercise",
    "Settings",
    "WorkoutPlan",
    "configure_logging",
    "get_builtin_plan",
    "get_settings",
    "get_workout_for_date",
    "main",
    "progression_for_week",
    "__version__",
]
