"""Command-line entry point for the fitness trainer."""

import argparse
import logging

from fitness_trainer.config import get_settings
from fitness_trainer.log import configure_logging

log = logging.getLogger(__name__)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="fitness-trainer",
        description="Fitness training program scheduler with Discord notifications.",
    )
    parser.add_argument("--log-level", default=None, help="Override LOG_LEVEL (e.g. DEBUG).")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    settings = get_settings()
    configure_logging(args.log_level or settings.log_level)
    log.info(
        "fitness_trainer started",
        extra={"profile": settings.program_profile, "timezone": settings.timezone},
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
