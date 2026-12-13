# Program profiles and progression

Workout generation is in `src/fitness_trainer/workouts.py`. A `WorkoutPlan` contains a name, duration in weeks, start date, weekly `SessionTemplate`s, and a progression pattern. Each session is assigned an ISO weekday (`1` Monday through `7` Sunday) and contains `Exercise` entries with baseline sets, reps or time, rest, optional RPE/tempo, and optional kilogram load.

## Built-in progression

The default progression repeats a four-week mesocycle: **deload → build → build → peak**. Phase multipliers scale sets and load:

| Phase | Volume (sets) | Intensity (load) |
| --- | ---: | ---: |
| Deload | 0.60× | 0.90× |
| Build | 1.00× | 1.00× |
| Peak | 1.15× | 1.10× |

Each completed mesocycle adds a further 5% to the intensity multiplier. Set counts use Python's `round()` and stay at a minimum of one; loads are rounded to one decimal place. A plan's week number is calculated from its `start_date` and clamped to weeks 1 through `length_weeks`, so dates before or after the plan still resolve to a stable workout/rest day. For the built-in 12-week plans, dates after week 12 continue using week 12's phase and schedule; set an appropriate start date or edit/extend the plan if you want another cycle. Days without a session are explicit rest days.

## Add a profile

1. Add a builder in `workouts.py` that returns a `WorkoutPlan`. Use immutable tuples for the sessions/exercises, valid weekdays, at least one exercise per session, and a chosen start date and duration.
2. Register its canonical key in `BUILTIN_PLANS` and its builder in `_PLAN_BUILDERS`. Optionally add a short alias in `BUILTIN_PLANS` pointing to the same canonical key.
3. Set `PROGRAM_PROFILE=<canonical-key-or-alias>` in `.env` and confirm the date mapping with `uv run fitness-trainer preview --date YYYY-MM-DD`.
4. Add tests for the new plan's session days, rest days, date boundaries, and progression. Run `uv run pytest` and `uv run ruff check .`.

Example outline (add this in `workouts.py`, then register the builder as above):

```python
from datetime import date


def _my_program(start_date: date) -> WorkoutPlan:
    return WorkoutPlan(
        name="my_program",
        length_weeks=8,
        start_date=start_date,
        sessions=(
            SessionTemplate(
                name="Full Body A",
                weekday=1,  # Monday
                focus="full body",
                exercises=(Exercise("Goblet Squat", sets=3, muscle_group="legs", reps=10),),
            ),
        ),
    )
```

Use appropriate baseline loads (or `None` for bodyweight/unloaded movements) and adjust the sample exercises to your abilities. The built-in profiles use a fixed default start date; for a custom profile, choose a start date that matches when you intend the program week numbering to begin. This tool provides workout suggestions, not medical advice; adapt or stop exercise as needed and seek qualified guidance for health concerns.
