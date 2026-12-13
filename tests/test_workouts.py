"""Unit tests for the pure workout generation logic."""

from datetime import date, timedelta

import pytest

from fitness_trainer.workouts import (
    DISCORD_DESCRIPTION_LIMIT,
    Exercise,
    SessionTemplate,
    WorkoutPlan,
    get_builtin_plan,
    get_workout_for_date,
    progression_for_week,
)

START = date(2026, 1, 5)  # a Monday, matches DEFAULT_START_DATE


# --------------------------------------------------------------------------- #
# Progression across weeks
# --------------------------------------------------------------------------- #


def test_progression_phases_follow_mesocycle_pattern():
    phases = [progression_for_week(w).phase for w in range(1, 13)]
    assert phases == ["deload", "build", "build", "peak"] * 3


def test_load_and_volume_progression_is_deterministic():
    # Bench press base 80 kg, 4 sets (Push day, week 1 = deload).
    plan = get_builtin_plan("push_pull_legs", start_date=START)

    w1 = get_workout_for_date(START, plan)  # Monday of week 1: deload
    bench = next(e for e in w1.exercises if e.name == "Barbell Bench Press")
    assert bench.load_kg == pytest.approx(72.0)  # 80 * 0.9
    assert bench.sets == 2  # round(4 * 0.6)

    w2 = get_workout_for_date(START + timedelta(days=7), plan)  # week 2: build
    bench2 = next(e for e in w2.exercises if e.name == "Barbell Bench Press")
    assert bench2.load_kg == pytest.approx(80.0)
    assert bench2.sets == 4

    w4 = get_workout_for_date(START + timedelta(days=21), plan)  # week 4: peak
    bench4 = next(e for e in w4.exercises if e.name == "Barbell Bench Press")
    assert bench4.load_kg == pytest.approx(88.0)  # 80 * 1.1
    assert bench4.sets == 5  # round(4 * 1.15)

    w5 = get_workout_for_date(START + timedelta(days=28), plan)  # week 5: deload, cycle 1
    bench5 = next(e for e in w5.exercises if e.name == "Barbell Bench Press")
    assert bench5.load_kg == pytest.approx(75.6)  # 80 * 0.9 * 1.05


def test_bodyweight_exercises_have_no_load():
    plan = get_builtin_plan("push_pull_legs", start_date=START)
    wed = START + timedelta(days=2)  # Wednesday = Pull day
    workout = get_workout_for_date(wed, plan)
    pullup = next(e for e in workout.exercises if e.name == "Pull-up")
    assert pullup.load_kg is None
    assert pullup.reps == 6


# --------------------------------------------------------------------------- #
# Rest days
# --------------------------------------------------------------------------- #


def test_rest_days_are_returned_explicitly():
    plan = get_builtin_plan("push_pull_legs", start_date=START)
    tuesday = START + timedelta(days=1)  # PPL trains Mon/Wed/Fri
    workout = get_workout_for_date(tuesday, plan)
    assert workout.is_rest is True
    assert workout.exercises == ()
    assert workout.session_name is None
    assert "Rest day" in workout.title
    payload = workout.payload()
    assert payload["is_rest"] is True
    assert len(payload["description"]) > 0


def test_upper_lower_split_has_four_days_and_correct_weekdays():
    plan = get_builtin_plan("upper_lower", start_date=START)
    assert plan.days_per_week == 4
    weekdays = sorted(s.weekday for s in plan.sessions)
    assert weekdays == [1, 2, 4, 6]  # Mon, Tue, Thu, Sat

    # Sunday is always rest in this plan.
    sunday = START + timedelta(days=6)
    assert get_workout_for_date(sunday, plan).is_rest is True


def test_week_index_clamps_before_start_and_after_plan_end():
    plan = get_builtin_plan("push_pull_legs", start_date=START)
    before = get_workout_for_date(START - timedelta(days=30), plan)
    assert before.week == 1

    after = get_workout_for_date(START + timedelta(days=365 * 3), plan)
    assert after.week == plan.length_weeks  # clamped, never raises


# --------------------------------------------------------------------------- #
# Determinism over a 12-week window
# --------------------------------------------------------------------------- #


def test_12_week_window_is_stable_and_reproducible():
    plan_a = get_builtin_plan("push_pull_legs", start_date=START)
    plan_b = get_builtin_plan("push_pull_legs", start_date=START)

    days_a = [get_workout_for_date(START + timedelta(days=i), plan_a).payload() for i in range(84)]
    days_b = [get_workout_for_date(START + timedelta(days=i), plan_b).payload() for i in range(84)]
    assert days_a == days_b

    # A second pass over the same plan yields identical results (no hidden state).
    days_a2 = [get_workout_for_date(START + timedelta(days=i), plan_a).payload() for i in range(84)]
    assert days_a == days_a2

    # Every payload respects the Discord description limit.
    for payload in days_a:
        assert len(payload["description"]) <= DISCORD_DESCRIPTION_LIMIT


# --------------------------------------------------------------------------- #
# Payload rendering
# --------------------------------------------------------------------------- #


def test_payload_shape_and_footer():
    plan = get_builtin_plan("push_pull_legs", start_date=START)
    payload = get_workout_for_date(START, plan).payload()
    assert payload["title"] == "Push · Week 1/12"
    assert payload["footer"]["text"] == "Week 1/12 · Mon · 2026-01-05"
    assert payload["week"] == 1
    assert payload["phase"] == "deload"
    assert "Barbell Bench Press" in payload["description"]
    assert "@ 72 kg" in payload["description"]


def test_description_truncates_to_discord_limit():
    # A pathological plan: 300 exercises on Monday with long names.
    fat_plan = WorkoutPlan(
        name="fat",
        length_weeks=12,
        start_date=START,
        sessions=(
            SessionTemplate(
                name="Marathon",
                weekday=1,
                focus="everything, forever",
                exercises=tuple(
                    Exercise(
                        f"Extremely Long Exercise Name Number {i} With Many Words",
                        sets=5,
                        muscle_group="group",
                        reps=10,
                        base_load_kg=100,
                    )
                    for i in range(300)
                ),
            ),
        ),
    )
    desc = get_workout_for_date(START, fat_plan).render_description()
    assert len(desc) <= DISCORD_DESCRIPTION_LIMIT
    assert desc.endswith("…(truncated)")
    # Header survives truncation.
    assert desc.startswith("**Marathon · Week 1/12**")


# --------------------------------------------------------------------------- #
# Profile selection + history
# --------------------------------------------------------------------------- #


def test_builtin_plan_selection_by_profile(monkeypatch):
    assert get_builtin_plan("push_pull_legs").name == "push_pull_legs"
    assert get_builtin_plan("PPL").name == "push_pull_legs"
    assert get_builtin_plan("upper-lower").name == "upper_lower"
    assert get_builtin_plan("default").name == "push_pull_legs"

    with pytest.raises(ValueError, match="unknown PROGRAM_PROFILE"):
        get_builtin_plan("does-not-exist")

    # Config-driven selection works end to end.
    from fitness_trainer.config import Settings

    monkeypatch.setenv("PROGRAM_PROFILE", "upper_lower")
    settings = Settings()
    assert get_builtin_plan(settings.program_profile).days_per_week == 4


def test_history_note_appears_in_payload():
    plan = get_builtin_plan("push_pull_legs", start_date=START)
    history = {START: "felt strong", START + timedelta(days=2): "skipped curls"}
    workout = get_workout_for_date(START, plan, history=history)
    assert "felt strong" in workout.payload()["description"]
    # Dates not in history are unaffected.
    unaffected = get_workout_for_date(START + timedelta(days=3), plan, history=history)
    assert unaffected.logged_note is None
