"""Fitness trainer: workout scheduling with Discord notifications."""

from fitness_trainer.cli import main
from fitness_trainer.config import Settings, get_settings
from fitness_trainer.log import configure_logging

__version__ = "0.1.0"

__all__ = ["Settings", "configure_logging", "get_settings", "main", "__version__"]
