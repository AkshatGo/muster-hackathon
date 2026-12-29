"""Cost, value and the spend-without-progress breaker.

The headline number is cost per correct result, and "correct" means the system of
record confirms the intended effect -- not that the agent said "done". Reviewer minutes
are part of the cost, because moving work from a model to a person is not free.

The breaker exists because a looping agent spends money without consuming lines. Two
independent triggers, either of which stops the task:

* money spent across ``idle_cycles`` model calls with no line consumed;
* spend since the last consumed line above ``budget_fraction`` of the task budget.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from decimal import Decimal

from pydantic import Field

from muster.core.models import Frozen
from muster.core.money import micro, quantise, to_decimal

DEFAULT_LOADED_WAGE_PER_HOUR = Decimal("65.00")


class ModelPrice(Frozen):
    """Per-million-token prices, as providers publish them."""

    input_per_mtok: Decimal
    output_per_mtok: Decimal
    cached_input_per_mtok: Decimal | None = None

    def cost(self, *, input_tokens: int, output_tokens: int, cached_tokens: int = 0) -> Decimal:
        million = Decimal(1_000_000)
        billable_input = max(input_tokens - cached_tokens, 0)
        total = (
            Decimal(billable_input) * self.input_per_mtok / million
            + Decimal(output_tokens) * self.output_per_mtok / million
        )
        if cached_tokens and self.cached_input_per_mtok is not None:
            total += Decimal(cached_tokens) * self.cached_input_per_mtok / million
        return total.quantize(Decimal("0.000001"))


class CostPolicy(Frozen):
    """What a workspace pays for people and models."""

    loaded_wage_per_hour: Decimal = DEFAULT_LOADED_WAGE_PER_HOUR
    prices: dict[str, ModelPrice] = Field(default_factory=dict)
    default_price: ModelPrice | None = None

    def model_cost(
        self, model: str, *, input_tokens: int, output_tokens: int, cached_tokens: int = 0
    ) -> Decimal:
        price = self.prices.get(model, self.default_price)
        if price is None:
            return Decimal("0.000000")
        return price.cost(
            input_tokens=input_tokens, output_tokens=output_tokens, cached_tokens=cached_tokens
        )

    def reviewer_cost(self, seconds: float | int | Decimal) -> Decimal:
        hours = to_decimal(seconds) / Decimal(3600)
        return (hours * self.loaded_wage_per_hour).quantize(Decimal("0.000001"))


class ResultTally(Frozen):
    """Everything spent on a batch of work, and what came out verified."""

    model_cost: Decimal = Decimal(0)
    reviewer_seconds: Decimal = Decimal(0)
    correct_results: int = 0
    attempted_results: int = 0
    failed_verification: int = 0
    replay_savings: Decimal = Decimal(0)
    breaker_savings: Decimal = Decimal(0)

    def total_cost(self, policy: CostPolicy) -> Decimal:
        return micro(self.model_cost + policy.reviewer_cost(self.reviewer_seconds))

    def cost_per_correct_result(self, policy: CostPolicy) -> Decimal | None:
        """``None`` when nothing has been verified yet -- never a divide-by-zero zero."""
        if self.correct_results <= 0:
            return None
        return micro(self.total_cost(policy) / Decimal(self.correct_results))

    def verification_rate(self) -> float | None:
        if self.attempted_results <= 0:
            return None
        return self.correct_results / self.attempted_results


def human_baseline_cost(
    *, minutes_per_case: float | Decimal, cases: int, policy: CostPolicy
) -> Decimal:
    """What the same work costs when people do all of it -- the comparison that matters."""
    seconds = to_decimal(minutes_per_case) * Decimal(60) * Decimal(cases)
    return quantise(policy.reviewer_cost(seconds))


class BreakerPolicy(Frozen):
    idle_cycles: int = Field(default=4, ge=1)
    budget_fraction: Decimal = Decimal("0.25")
    task_budget: Decimal | None = None


class BreakerState(Frozen):
    """Spend since the last consumed line, and how many model calls ago that was."""

    cycles_since_line: int = 0
    spend_since_line: Decimal = Decimal(0)
    total_spend: Decimal = Decimal(0)

    def model_call(self, cost: Decimal) -> BreakerState:
        return BreakerState(
            cycles_since_line=self.cycles_since_line + 1,
            spend_since_line=self.spend_since_line + cost,
            total_spend=self.total_spend + cost,
        )

    def line_consumed(self) -> BreakerState:
        return BreakerState(
            cycles_since_line=0, spend_since_line=Decimal(0), total_spend=self.total_spend
        )


class BreakerVerdict(Frozen):
    tripped: bool
    reason: str = ""
    money_stopped: Decimal = Decimal(0)


def check_breaker(*, state: BreakerState, policy: BreakerPolicy) -> BreakerVerdict:
    """Stop a task that is spending without making progress."""
    if state.spend_since_line > 0 and state.cycles_since_line >= policy.idle_cycles:
        return BreakerVerdict(
            tripped=True,
            reason=(
                f"{state.cycles_since_line} model cycles and "
                f"${micro(state.spend_since_line)} spent without consuming a line"
            ),
            money_stopped=micro(state.spend_since_line),
        )
    if policy.task_budget is not None and policy.task_budget > 0:
        share = state.spend_since_line / policy.task_budget
        if share > policy.budget_fraction:
            return BreakerVerdict(
                tripped=True,
                reason=(
                    f"${micro(state.spend_since_line)} since the last consumed line is "
                    f"{share:.0%} of the ${quantise(policy.task_budget)} task budget "
                    f"(limit {policy.budget_fraction:.0%})"
                ),
                money_stopped=micro(state.spend_since_line),
            )
    return BreakerVerdict(tripped=False)


def step_success_probability(per_step: float, steps: int) -> float:
    """The arithmetic behind "long tasks break": 0.85 ** 10 is about 0.20."""
    if not 0.0 <= per_step <= 1.0:
        raise ValueError("per-step success must lie in [0, 1]")
    if steps < 0:
        raise ValueError("steps must be non-negative")
    return per_step**steps


def retried_step_success(transient_failure: float, attempts: int) -> float:
    """Per-step success once transient failures are retried with the same key."""
    if not 0.0 <= transient_failure <= 1.0:
        raise ValueError("failure rate must lie in [0, 1]")
    if attempts < 1:
        raise ValueError("attempts must be at least 1")
    return 1.0 - transient_failure**attempts


def replay_savings(*, cached_calls: Sequence[Decimal] | Mapping[str, Decimal]) -> Decimal:
    """What replaying finished steps from cache saved on a resumed task."""
    values = cached_calls.values() if isinstance(cached_calls, Mapping) else cached_calls
    return micro(sum(values, Decimal(0)))
