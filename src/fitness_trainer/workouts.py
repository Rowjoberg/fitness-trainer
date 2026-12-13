"""Pure workout-generation logic: plans, deterministic progression, day resolution.

This module performs no I/O and opens no network connections. Every function is
a pure function of its inputs: the same ``date`` + ``WorkoutPlan`` (+ optional
history mapping) always produces the same :class:`DayWorkout`. There is no RNG
anywhere in here.

Progression model
----------------
Weeks are organised into repeating mesocycles defined by
:data:`MESOCYCLE_PATTERN` (default: deload, build, build, peak). Within each
phase the volume factor scales sets and the intensity factor scales load. On top
of the phase multipliers, a *linear* progression adds
:data:`LINEAR_STEP_PER_CYCLE` (5%) to the intensity factor for every completed
mesocycle, so the program keeps getting harder across cycles. Load is rounded to
1 decimal place; sets are rounded half-to-even via :func:`round` (deterministic).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date

__all__ = [
    "BUILTIN_PLANS",
    "DEFAULT_START_DATE",
    "DISCORD_DESCRIPTION_LIMIT",
    "Exercise",
    "MESOCYCLE_PATTERN",
    "PlannedExercise",
    "SessionTemplate",
    "WeekAdjustment",
    "WorkoutPlan",
    "adjusted_load",
    "adjusted_sets",
    "get_builtin_plan",
    "get_workout_for_date",
    "progression_for_week",
]

# --------------------------------------------------------------------------- #
# Progression
# --------------------------------------------------------------------------- #

#: Repeating 4-week mesocycle pattern. Extend or replace per plan via
#: ``WorkoutPlan.progression``.
MESOCYCLE_PATTERN: tuple[str, ...] = ("deload", "build", "build", "peak")

_PHASE_VOLUME: dict[str, float] = {"deload": 0.6, "build": 1.0, "peak": 1.15}
_PHASE_INTENSITY: dict[str, float] = {"deload": 0.90, "build": 1.00, "peak": 1.10}

#: Linear progression: each completed mesocycle adds this fraction (5%) to base
#: load, on top of the phase intensity factor.
LINEAR_STEP_PER_CYCLE = 0.05


@dataclass(frozen=True, slots=True)
class WeekAdjustment:
    """Deterministic volume/intensity adjustment for one program week."""

    week: int
    phase: str
    volume_factor: float
    intensity_factor: float


def progression_for_week(week: int, pattern: tuple[str, ...] = MESOCYCLE_PATTERN) -> WeekAdjustment:
    """Return the volume/intensity adjustment for a 1-based program week.

    The phase is ``pattern[(week - 1) % len(pattern)``; every completed cycle
    of ``len(pattern)`` weeks multiplies base intensity by
    ``1 + LINEAR_STEP_PER_CYCLE`` (linear cross-cycle progression).
    """
    if week < 1:
        raise ValueError(f"week must be >= 1, got {week}")
    if not pattern:
        raise ValueError("progression pattern must not be empty")
    phase = pattern[(week - 1) % len(pattern)]
    cycles_completed = (week - 1) // len(pattern)
    intensity = _PHASE_INTENSITY.get(phase, 1.0) * (1 + LINEAR_STEP_PER_CYCLE * cycles_completed)
    volume = _PHASE_VOLUME.get(phase, 1.0)
    return WeekAdjustment(week=week, phase=phase, volume_factor=volume, intensity_factor=intensity)


def adjusted_sets(base_sets: int, volume_factor: float) -> int:
    """Scale a set count by ``volume_factor``; at least 1 set, rounded half-to-even."""
    return max(1, round(base_sets * volume_factor))


def adjusted_load(base_load_kg: float | None, intensity_factor: float) -> float | None:
    """Scale a base load in kg; bodyweight/unloaded lifts (``None``) stay ``None``."""
    if base_load_kg is None:
        return None
    return round(base_load_kg * intensity_factor, 1)


# --------------------------------------------------------------------------- #
# Plan models
# --------------------------------------------------------------------------- #


@dataclass(frozen=True, slots=True)
class Exercise:
    """A single exercise in a session template (pre-progression baseline)."""

    name: str
    sets: int
    muscle_group: str = ""
    reps: int | None = None  # fixed rep target for rep-based work
    time_seconds: int | None = None  # alternative to reps, for timed work
    rest_seconds: int = 90
    rpe: float | None = None  # target perceived exertion
    tempo: str | None = None  # e.g. "3-0-1" or a free-form note
    base_load_kg: float | None = None  # None => bodyweight / unloaded


@dataclass(frozen=True, slots=True)
class SessionTemplate:
    """One weekly session: which weekday it lands on and what it contains."""

    name: str
    weekday: int  # ISO weekday: 1 = Monday .. 7 = Sunday
    focus: str  # short muscle-group summary for the embed subtitle
    exercises: tuple[Exercise, ...]


@dataclass(frozen=True, slots=True)
class WorkoutPlan:
    """A full program: length, start date, weekly split and progression pattern."""

    name: str
    length_weeks: int
    start_date: date
    sessions: tuple[SessionTemplate, ...]
    progression: tuple[str, ...] = MESOCYCLE_PATTERN

    def __post_init__(self) -> None:
        if self.length_weeks < 1:
            raise ValueError("length_weeks must be >= 1")
        if not self.sessions:
            raise ValueError("a plan needs at least one session")
        for session in self.sessions:
            if not 1 <= session.weekday <= 7:
                raise ValueError(f"session {session.name!r} has invalid weekday {session.weekday}")
            if not session.exercises:
                raise ValueError(f"session {session.name!r} has no exercises")
            for exercise in session.exercises:
                if exercise.sets < 1:
                    raise ValueError(f"exercise {exercise.name!r} in {session.name!r} has sets < 1")
        if not self.progression:
            raise ValueError("progression pattern must not be empty")

    @property
    def days_per_week(self) -> int:
        """Number of scheduled training days per week."""
        return len(self.sessions)

    def week_index(self, day: date) -> int:
        """1-based program week for ``day``, clamped to ``[1, length_weeks]``.

        Days before the start date clamp to week 1; days after the plan ends
        clamp to the final week, so results stay stable forever.
        """
        raw = (day - self.start_date).days // 7 + 1
        return max(1, min(raw, self.length_weeks))


# --------------------------------------------------------------------------- #
# Built-in plans (selected by config PROGRAM_PROFILE)
# --------------------------------------------------------------------------- #

#: Fixed epoch used when a caller does not supply a start date (a Monday).
DEFAULT_START_DATE = date(2026, 1, 5)

_WEEKDAY_LABELS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")


def _push_pull_legs(start_date: date) -> WorkoutPlan:
    return WorkoutPlan(
        name="push_pull_legs",
        length_weeks=12,
        start_date=start_date,
        sessions=(
            SessionTemplate(
                name="Push",
                weekday=1,
                focus="chest · shoulders · triceps",
                exercises=(
                    Exercise(
                        "Barbell Bench Press",
                        sets=4,
                        muscle_group="chest",
                        reps=8,
                        rest_seconds=180,
                        rpe=8,
                        tempo="3-0-1",
                        base_load_kg=80,
                    ),
                    Exercise(
                        "Overhead Press",
                        sets=3,
                        muscle_group="shoulders",
                        reps=10,
                        rest_seconds=150,
                        rpe=8,
                        base_load_kg=40,
                    ),
                    Exercise(
                        "Incline Dumbbell Press",
                        sets=3,
                        muscle_group="chest",
                        reps=10,
                        rest_seconds=120,
                        rpe=8,
                        base_load_kg=30,
                    ),
                    Exercise(
                        "Lateral Raise",
                        sets=3,
                        muscle_group="shoulders",
                        reps=15,
                        rest_seconds=60,
                        rpe=9,
                        base_load_kg=10,
                    ),
                    Exercise(
                        "Triceps Pushdown",
                        sets=3,
                        muscle_group="triceps",
                        reps=12,
                        rest_seconds=60,
                        rpe=9,
                        base_load_kg=25,
                    ),
                ),
            ),
            SessionTemplate(
                name="Pull",
                weekday=3,
                focus="back · biceps · rear delts",
                exercises=(
                    Exercise(
                        "Deadlift",
                        sets=3,
                        muscle_group="back",
                        reps=5,
                        rest_seconds=240,
                        rpe=8,
                        base_load_kg=120,
                    ),
                    Exercise(
                        "Pull-up",
                        sets=4,
                        muscle_group="back",
                        reps=6,
                        rest_seconds=150,
                        rpe=9,
                    ),
                    Exercise(
                        "Barbell Row",
                        sets=4,
                        muscle_group="back",
                        reps=8,
                        rest_seconds=150,
                        rpe=8,
                        base_load_kg=70,
                    ),
                    Exercise(
                        "Face Pull",
                        sets=3,
                        muscle_group="rear delts",
                        reps=15,
                        rest_seconds=60,
                        rpe=8,
                        base_load_kg=20,
                    ),
                    Exercise(
                        "Barbell Curl",
                        sets=3,
                        muscle_group="biceps",
                        reps=10,
                        rest_seconds=60,
                        rpe=9,
                        base_load_kg=30,
                    ),
                ),
            ),
            SessionTemplate(
                name="Legs",
                weekday=5,
                focus="quads · hamstrings · glutes · calves",
                exercises=(
                    Exercise(
                        "Back Squat",
                        sets=4,
                        muscle_group="quads",
                        reps=6,
                        rest_seconds=240,
                        rpe=8,
                        base_load_kg=100,
                    ),
                    Exercise(
                        "Leg Press",
                        sets=4,
                        muscle_group="quads",
                        reps=10,
                        rest_seconds=150,
                        rpe=8,
                        base_load_kg=150,
                    ),
                    Exercise(
                        "Romanian Deadlift",
                        sets=3,
                        muscle_group="hamstrings",
                        reps=8,
                        rest_seconds=150,
                        rpe=8,
                        base_load_kg=80,
                    ),
                    Exercise(
                        "Leg Curl",
                        sets=3,
                        muscle_group="hamstrings",
                        reps=12,
                        rest_seconds=60,
                        rpe=9,
                        base_load_kg=40,
                    ),
                    Exercise(
                        "Standing Calf Raise",
                        sets=4,
                        muscle_group="calves",
                        reps=15,
                        rest_seconds=45,
                        rpe=9,
                        base_load_kg=60,
                    ),
                    Exercise(
                        "Plank",
                        sets=3,
                        muscle_group="core",
                        time_seconds=45,
                        rest_seconds=60,
                        rpe=7,
                    ),
                ),
            ),
        ),
    )


def _upper_lower(start_date: date) -> WorkoutPlan:
    return WorkoutPlan(
        name="upper_lower",
        length_weeks=12,
        start_date=start_date,
        sessions=(
            SessionTemplate(
                name="Upper A",
                weekday=1,
                focus="chest · back · shoulders (heavy)",
                exercises=(
                    Exercise(
                        "Barbell Bench Press",
                        sets=4,
                        muscle_group="chest",
                        reps=6,
                        rest_seconds=180,
                        rpe=8,
                        base_load_kg=80,
                    ),
                    Exercise(
                        "Barbell Row",
                        sets=4,
                        muscle_group="back",
                        reps=8,
                        rest_seconds=150,
                        rpe=8,
                        base_load_kg=70,
                    ),
                    Exercise(
                        "Overhead Press",
                        sets=3,
                        muscle_group="shoulders",
                        reps=8,
                        rest_seconds=150,
                        rpe=8,
                        base_load_kg=40,
                    ),
                    Exercise(
                        "Lat Pulldown",
                        sets=3,
                        muscle_group="back",
                        reps=10,
                        rest_seconds=90,
                        rpe=8,
                        base_load_kg=60,
                    ),
                    Exercise(
                        "Hammer Curl",
                        sets=3,
                        muscle_group="biceps",
                        reps=12,
                        rest_seconds=60,
                        rpe=9,
                        base_load_kg=20,
                    ),
                ),
            ),
            SessionTemplate(
                name="Lower A",
                weekday=2,
                focus="quads · glutes (squat focus)",
                exercises=(
                    Exercise(
                        "Back Squat",
                        sets=4,
                        muscle_group="quads",
                        reps=6,
                        rest_seconds=240,
                        rpe=8,
                        base_load_kg=100,
                    ),
                    Exercise(
                        "Leg Press",
                        sets=3,
                        muscle_group="quads",
                        reps=10,
                        rest_seconds=150,
                        rpe=8,
                        base_load_kg=150,
                    ),
                    Exercise(
                        "Romanian Deadlift",
                        sets=3,
                        muscle_group="hamstrings",
                        reps=8,
                        rest_seconds=150,
                        rpe=8,
                        base_load_kg=80,
                    ),
                    Exercise(
                        "Leg Extension",
                        sets=3,
                        muscle_group="quads",
                        reps=12,
                        rest_seconds=60,
                        rpe=9,
                        base_load_kg=35,
                    ),
                    Exercise(
                        "Standing Calf Raise",
                        sets=4,
                        muscle_group="calves",
                        reps=15,
                        rest_seconds=45,
                        rpe=9,
                        base_load_kg=60,
                    ),
                ),
            ),
            SessionTemplate(
                name="Upper B",
                weekday=4,
                focus="chest · back · arms (volume)",
                exercises=(
                    Exercise(
                        "Incline Dumbbell Press",
                        sets=3,
                        muscle_group="chest",
                        reps=10,
                        rest_seconds=120,
                        rpe=8,
                        base_load_kg=30,
                    ),
                    Exercise(
                        "Pull-up",
                        sets=4,
                        muscle_group="back",
                        reps=6,
                        rest_seconds=150,
                        rpe=9,
                    ),
                    Exercise(
                        "Cable Row",
                        sets=3,
                        muscle_group="back",
                        reps=12,
                        rest_seconds=90,
                        rpe=8,
                        base_load_kg=50,
                    ),
                    Exercise(
                        "Lateral Raise",
                        sets=3,
                        muscle_group="shoulders",
                        reps=15,
                        rest_seconds=60,
                        rpe=9,
                        base_load_kg=10,
                    ),
                    Exercise(
                        "Triceps Pushdown",
                        sets=3,
                        muscle_group="triceps",
                        reps=12,
                        rest_seconds=60,
                        rpe=9,
                        base_load_kg=25,
                    ),
                ),
            ),
            SessionTemplate(
                name="Lower B",
                weekday=6,
                focus="hamstrings · glutes (hinge focus)",
                exercises=(
                    Exercise(
                        "Deadlift",
                        sets=3,
                        muscle_group="hamstrings",
                        reps=5,
                        rest_seconds=240,
                        rpe=8,
                        base_load_kg=120,
                    ),
                    Exercise(
                        "Bulgarian Split Squat",
                        sets=3,
                        muscle_group="glutes",
                        reps=10,
                        rest_seconds=120,
                        rpe=8,
                        base_load_kg=20,
                    ),
                    Exercise(
                        "Leg Curl",
                        sets=3,
                        muscle_group="hamstrings",
                        reps=12,
                        rest_seconds=60,
                        rpe=9,
                        base_load_kg=40,
                    ),
                    Exercise(
                        "Hip Thrust",
                        sets=3,
                        muscle_group="glutes",
                        reps=10,
                        rest_seconds=120,
                        rpe=8,
                        base_load_kg=80,
                    ),
                    Exercise(
                        "Plank",
                        sets=3,
                        muscle_group="core",
                        time_seconds=45,
                        rest_seconds=60,
                        rpe=7,
                    ),
                ),
            ),
        ),
    )


#: Built-in plans keyed by normalised profile name. ``PROGRAM_PROFILE`` in
#: config selects among these (see :func:`get_builtin_plan`).
BUILTIN_PLANS: dict[str, str] = {
    "push_pull_legs": "push_pull_legs",
    "ppl": "push_pull_legs",
    "upper_lower": "upper_lower",
    "ul": "upper_lower",
    "default": "push_pull_legs",
}

_PLAN_BUILDERS = {
    "push_pull_legs": _push_pull_legs,
    "upper_lower": _upper_lower,
}


def get_builtin_plan(profile: str, start_date: date | None = None) -> WorkoutPlan:
    """Return the built-in plan for a ``PROGRAM_PROFILE`` value.

    Matching is case-insensitive; aliases like ``ppl`` / ``ul`` resolve to the
    canonical plan. Raises :class:`ValueError` listing available profiles when
    the name is unknown. ``start_date`` defaults to :data:`DEFAULT_START_DATE`.
    """
    key = profile.strip().lower().replace("-", "_").replace(" ", "_")
    canonical = BUILTIN_PLANS.get(key)
    builder = _PLAN_BUILDERS.get(canonical or "")
    if builder is None:
        available = ", ".join(sorted(set(BUILTIN_PLANS)))
        raise ValueError(f"unknown PROGRAM_PROFILE {profile!r}; available: {available}")
    return builder(start_date or DEFAULT_START_DATE)


# --------------------------------------------------------------------------- #
# Day resolution
# --------------------------------------------------------------------------- #

#: Discord embed description hard limit.
DISCORD_DESCRIPTION_LIMIT = 4096


@dataclass(frozen=True, slots=True)
class PlannedExercise:
    """An exercise as rendered for a specific week (post-progression)."""

    name: str
    muscle_group: str
    sets: int
    reps: int | None
    time_seconds: int | None
    rest_seconds: int
    load_kg: float | None
    rpe: float | None
    tempo: str | None

    def line(self) -> str:
        """One compact markdown line for the embed description."""
        if self.time_seconds is not None:
            volume = f"{self.sets} × {self.time_seconds}s"
        else:
            volume = f"{self.sets} × {self.reps}"
        if self.load_kg is not None:
            volume += f" @ {self.load_kg:g} kg"
        extras = [f"rest {self.rest_seconds}s"]
        if self.rpe is not None:
            extras.append(f"RPE {self.rpe:g}")
        if self.tempo:
            extras.append(f"tempo {self.tempo}")
        group = f" ({self.muscle_group})" if self.muscle_group else ""
        return f"**{self.name}**{group}: {volume} · {' · '.join(extras)}"


@dataclass(frozen=True, slots=True)
class DayWorkout:
    """The resolved answer to 'what is today's workout?'."""

    date: date
    week: int
    total_weeks: int
    phase: str
    is_rest: bool
    session_name: str | None = None
    focus: str | None = None
    exercises: tuple[PlannedExercise, ...] = ()
    logged_note: str | None = None  # populated from the history mapping

    @property
    def weekday_label(self) -> str:
        return _WEEKDAY_LABELS[self.date.isoweekday() - 1]

    @property
    def title(self) -> str:
        if self.is_rest:
            return f"Rest day · Week {self.week}/{self.total_weeks}"
        return f"{self.session_name} · Week {self.week}/{self.total_weeks}"

    def render_description(self, max_chars: int = DISCORD_DESCRIPTION_LIMIT) -> str:
        """Compact markdown description, guaranteed <= ``max_chars`` characters.

        Lines are dropped from the end (with a truncation marker) rather than
        mid-line cuts, so the payload always fits Discord's embed limit.
        """
        header = f"**{self.title}**"
        if not self.is_rest and self.focus:
            header += f" — {self.focus}"
        header += f" · {self.phase} phase"
        if self.logged_note:
            header += f" · {self.logged_note}"

        lines: list[str] = [header]
        if self.is_rest:
            lines.append("No scheduled session — recovery day. Light walk / mobility encouraged.")
        else:
            lines.extend(ex.line() for ex in self.exercises)

        description = "\n".join(lines)
        if len(description) <= max_chars:
            return description
        # Drop trailing lines until it fits, keeping at least the header.
        while len(lines) > 1:
            lines.pop()
            candidate = "\n".join(lines) + "\n…(truncated)"
            if len(candidate) <= max_chars:
                return candidate
        return description[:max_chars]

    def payload(self) -> dict:
        """JSON-ready payload suitable for a Discord embed."""
        footer_text = (
            f"Week {self.week}/{self.total_weeks} · {self.weekday_label} · {self.date.isoformat()}"
        )
        return {
            "title": self.title,
            "description": self.render_description(),
            "footer": {"text": footer_text},
            "is_rest": self.is_rest,
            "week": self.week,
            "phase": self.phase,
        }


def get_workout_for_date(
    day: date,
    plan: WorkoutPlan,
    history: Mapping[date, str] | None = None,
) -> DayWorkout:
    """Resolve a calendar date to a rest day or a fully progressed session.

    Pure: the same inputs always yield the same :class:`DayWorkout`. Rest days
    are returned explicitly (``is_rest=True``), never raised. ``history`` is an
    optional mapping of logged dates to notes; when the date is present the note
    is appended to the payload header.
    """
    week = plan.week_index(day)
    adjustment = progression_for_week(week, plan.progression)

    session = next((s for s in plan.sessions if s.weekday == day.isoweekday()), None)
    logged_note = history.get(day) if history is not None and day in history else None

    if session is None:
        return DayWorkout(
            date=day,
            week=week,
            total_weeks=plan.length_weeks,
            phase=adjustment.phase,
            is_rest=True,
            logged_note=logged_note,
        )

    exercises = tuple(
        PlannedExercise(
            name=ex.name,
            muscle_group=ex.muscle_group,
            sets=adjusted_sets(ex.sets, adjustment.volume_factor),
            reps=ex.reps,
            time_seconds=ex.time_seconds,
            rest_seconds=ex.rest_seconds,
            load_kg=adjusted_load(ex.base_load_kg, adjustment.intensity_factor),
            rpe=ex.rpe,
            tempo=ex.tempo,
        )
        for ex in session.exercises
    )
    return DayWorkout(
        date=day,
        week=week,
        total_weeks=plan.length_weeks,
        phase=adjustment.phase,
        is_rest=False,
        session_name=session.name,
        focus=session.focus,
        exercises=exercises,
        logged_note=logged_note,
    )
