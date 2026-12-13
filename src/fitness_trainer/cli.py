"""Command-line entry point for the fitness trainer.

Subcommands:

* ``run-once [--date YYYY-MM-DD]`` — send today's (or the given date's) workout.
* ``schedule`` — run forever, firing daily at ``SCHEDULE_TIME`` local time.
* ``preview [--date YYYY-MM-DD]`` — dry run: print the embed payload, no network.

``--dry-run`` is accepted both globally (before the subcommand) and on
``run-once`` / ``schedule`` (after it); it logs the intended send instead of
posting. Exit codes: 0 ok (sent / skipped / dry run), 1 send failed,
2 configuration error (also argparse usage errors).
"""

import argparse
import json
import logging
from datetime import date

from fitness_trainer import scheduler
from fitness_trainer.config import get_settings
from fitness_trainer.log import configure_logging

log = logging.getLogger(__name__)


def _parse_date(text: str) -> date:
    try:
        return date.fromisoformat(text)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"invalid date {text!r}; expected YYYY-MM-DD") from exc


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="fitness-trainer",
        description="Fitness training program scheduler with Discord notifications.",
    )
    parser.add_argument("--log-level", default=None, help="Override LOG_LEVEL (e.g. DEBUG).")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Log the intended send instead of posting to Discord.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")

    run_once = subparsers.add_parser(
        "run-once",
        help="Send one day's workout (default: today), deduped by the state file.",
    )
    run_once.add_argument("--date", type=_parse_date, default=None, metavar="YYYY-MM-DD")
    # Distinct dest: a subparser flag with the same dest would clobber the global one.
    run_once.add_argument("--dry-run", action="store_true", dest="dry_run_sub")

    schedule = subparsers.add_parser(
        "schedule",
        help="Run forever, firing daily at SCHEDULE_TIME local time.",
    )
    schedule.add_argument("--dry-run", action="store_true", dest="dry_run_sub")

    preview = subparsers.add_parser(
        "preview",
        help="Dry run: print the embed payload for a date; never touches the network.",
    )
    preview.add_argument("--date", type=_parse_date, default=None, metavar="YYYY-MM-DD")

    return parser


def _preview(day: date | None, settings) -> int:
    """Print the embed payload for ``day`` (None = today) as JSON on stdout."""
    try:
        workout = scheduler.resolve_day_workout(day, settings)
    except (ValueError, KeyError) as exc:
        log.error("configuration error: %s", exc)
        return scheduler.EXIT_CONFIG_ERROR
    print(json.dumps(workout.payload(), indent=2, ensure_ascii=False))
    return scheduler.EXIT_OK


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    settings = get_settings()
    configure_logging(args.log_level or settings.log_level)
    dry_run = bool(getattr(args, "dry_run", False) or getattr(args, "dry_run_sub", False))
    log.info(
        "fitness_trainer started",
        extra={
            "command": args.command,
            "dry_run": dry_run,
            "profile": settings.program_profile,
            "timezone": settings.timezone,
        },
    )

    try:
        if args.command == "preview":
            return _preview(args.date, settings)
        if args.command == "run-once":
            return scheduler.run_once(args.date, settings=settings, dry_run=dry_run)
        if args.command == "schedule":
            return scheduler.run_scheduled(settings=settings, dry_run=dry_run)
    except (ValueError, KeyError) as exc:  # bad timezone / profile / schedule time
        log.error("configuration error: %s", exc)
        return scheduler.EXIT_CONFIG_ERROR
    raise AssertionError(f"unhandled command {args.command!r}")  # pragma: no cover


if __name__ == "__main__":
    raise SystemExit(main())
