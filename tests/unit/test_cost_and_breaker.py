"""Cost, value and the spend-without-progress breaker."""

from __future__ import annotations

from decimal import Decimal

import pytest

from muster.core.cost import (
    BreakerPolicy,
    BreakerState,
    CostPolicy,
    ModelPrice,
    ResultTally,
    check_breaker,
    human_baseline_cost,
    replay_savings,
    retried_step_success,
    step_success_probability,
)
from muster.plugs.model import DEFAULT_PRICES

POLICY = CostPolicy(
    loaded_wage_per_hour=Decimal("65.00"),
    prices=DEFAULT_PRICES,
    default_price=DEFAULT_PRICES["claude-opus-5"],
)


def test_model_cost_uses_published_prices() -> None:
    cost = POLICY.model_cost("claude-opus-5", input_tokens=1_000_000, output_tokens=0)
    assert cost == Decimal("5.000000")
    cost = POLICY.model_cost("claude-opus-5", input_tokens=0, output_tokens=1_000_000)
    assert cost == Decimal("25.000000")


def test_cached_input_is_cheaper_and_not_double_counted() -> None:
    price = ModelPrice(
        input_per_mtok=Decimal("5"),
        output_per_mtok=Decimal("25"),
        cached_input_per_mtok=Decimal("0.5"),
    )
    cost = price.cost(input_tokens=1_000_000, output_tokens=0, cached_tokens=900_000)
    # 100k billed at full price, 900k at the cached rate.
    assert cost == Decimal("0.950000")


def test_an_unknown_model_falls_back_rather_than_charging_zero() -> None:
    assert POLICY.model_cost("some-new-model", input_tokens=1_000_000, output_tokens=0) == Decimal(
        "5.000000"
    )


def test_reviewer_minutes_are_part_of_the_cost() -> None:
    assert POLICY.reviewer_cost(3600) == Decimal("65.000000")
    assert POLICY.reviewer_cost(30) == Decimal("0.541667")


def test_cost_per_correct_result_includes_people() -> None:
    tally = ResultTally(
        model_cost=Decimal("0.40"),
        reviewer_seconds=Decimal("120"),
        correct_results=4,
        attempted_results=5,
        failed_verification=1,
    )
    total = tally.total_cost(POLICY)
    # Model spend plus 120 reviewer-seconds at $65/hour, kept at micro scale so
    # sub-cent amounts are not rounded away.
    assert total == Decimal("2.566667")
    assert tally.cost_per_correct_result(POLICY) == Decimal("0.641667")
    assert tally.verification_rate() == pytest.approx(0.8)


def test_cost_per_correct_result_is_none_before_anything_is_verified() -> None:
    tally = ResultTally(model_cost=Decimal("1.00"))
    assert tally.cost_per_correct_result(POLICY) is None


def test_the_human_baseline_is_the_comparison_that_matters() -> None:
    assert human_baseline_cost(minutes_per_case=6, cases=10, policy=POLICY) == Decimal("65.00")


def test_the_breaker_trips_after_four_idle_cycles() -> None:
    state = BreakerState()
    for _ in range(4):
        state = state.model_call(Decimal("0.05"))
    verdict = check_breaker(state=state, policy=BreakerPolicy())
    assert verdict.tripped is True
    assert verdict.money_stopped == Decimal("0.20")


def test_consuming_a_line_resets_progress() -> None:
    state = BreakerState()
    for _ in range(3):
        state = state.model_call(Decimal("0.05"))
    state = state.line_consumed()
    assert check_breaker(state=state, policy=BreakerPolicy()).tripped is False
    assert state.total_spend == Decimal("0.15")


def test_the_breaker_trips_on_a_budget_share_before_the_cycle_count() -> None:
    state = BreakerState().model_call(Decimal("3.00"))
    verdict = check_breaker(state=state, policy=BreakerPolicy(task_budget=Decimal("10.00")))
    assert verdict.tripped is True
    assert "30%" in verdict.reason


def test_a_free_idle_cycle_does_not_trip_the_breaker() -> None:
    state = BreakerState()
    for _ in range(10):
        state = state.model_call(Decimal(0))
    assert check_breaker(state=state, policy=BreakerPolicy()).tripped is False


def test_the_long_task_arithmetic_from_the_specification() -> None:
    assert step_success_probability(0.85, 10) == pytest.approx(0.1969, abs=1e-4)
    per_step = retried_step_success(0.15, 3)
    assert per_step == pytest.approx(0.996625)
    assert step_success_probability(per_step, 10) == pytest.approx(0.967, abs=1e-3)


def test_replay_savings_sum_exactly() -> None:
    assert replay_savings(cached_calls=[Decimal("0.01"), Decimal("0.02")]) == Decimal("0.03")
