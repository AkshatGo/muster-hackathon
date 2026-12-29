"""Beta catch rates and the steering rules.

The statistics matter because steering acts on them: too eager and a team gets a
second approver after one bad week, too slow and a broken check keeps passing work.
"""

from __future__ import annotations

import pytest

from muster.core.models import CheckKind
from muster.core.stats import CatchRate, beta_cdf, beta_quantile
from muster.core.steering import (
    Evidence,
    SteeringAction,
    SteeringPolicy,
    apply,
    earned_autonomy,
    evaluate_check_mix,
    evaluate_reviewer,
    evaluate_team,
)

POLICY = SteeringPolicy()


def test_the_estimate_is_the_specified_formula() -> None:
    assert CatchRate(catches=2, drills=12).estimate == pytest.approx(3 / 14)
    assert CatchRate(catches=0, drills=0).estimate == pytest.approx(0.5)


def test_the_prior_keeps_a_single_drill_from_being_a_verdict() -> None:
    one_catch = CatchRate(catches=1, drills=1)
    assert one_catch.estimate == pytest.approx(2 / 3)
    low, high = one_catch.interval
    # Beta(2,1): the 80% range spans sqrt(0.1) to sqrt(0.9) -- far too wide to act on.
    assert (low, high) == pytest.approx((0.3162, 0.9487), abs=1e-3)
    assert high - low > 0.6


def test_more_drills_narrow_the_interval() -> None:
    few = CatchRate(catches=5, drills=10).interval
    many = CatchRate(catches=50, drills=100).interval
    assert (many[1] - many[0]) < (few[1] - few[0])


@pytest.mark.parametrize(
    ("x", "alpha", "beta", "expected"),
    [
        (0.5, 1.0, 1.0, 0.5),
        (0.25, 1.0, 1.0, 0.25),
        (0.5, 2.0, 2.0, 0.5),
        (0.0, 3.0, 4.0, 0.0),
        (1.0, 3.0, 4.0, 1.0),
        # Beta(2,1) has CDF x^2.
        (0.3, 2.0, 1.0, 0.09),
    ],
)
def test_beta_cdf_matches_closed_forms(
    x: float, alpha: float, beta: float, expected: float
) -> None:
    assert beta_cdf(x, alpha, beta) == pytest.approx(expected, abs=1e-9)


def test_quantile_inverts_the_cdf() -> None:
    for p in (0.1, 0.25, 0.5, 0.8, 0.95):
        value = beta_quantile(p, 3.0, 7.0)
        assert beta_cdf(value, 3.0, 7.0) == pytest.approx(p, abs=1e-6)


def test_invalid_inputs_are_refused() -> None:
    with pytest.raises(ValueError, match="cannot exceed"):
        CatchRate(catches=3, drills=2)
    with pytest.raises(ValueError, match=r"\[0, 1\]"):
        beta_cdf(1.5, 1.0, 1.0)


def test_steering_does_nothing_below_ten_drills() -> None:
    """The evidence gate: a team with nine drills is not steered, however bad."""
    recommendation = evaluate_team(
        Evidence(subject="team:returns", catches=0, drills=9),
        policy=POLICY,
        currently_protected=False,
    )
    assert recommendation.action is SteeringAction.NONE
    assert "needs 10" in recommendation.reason


def test_a_poor_team_gets_a_second_approver() -> None:
    recommendation = evaluate_team(
        Evidence(subject="team:returns", catches=2, drills=14),
        policy=POLICY,
        currently_protected=False,
    )
    assert recommendation.action is SteeringAction.SECOND_APPROVER
    assert recommendation.enable is True


def test_protection_is_not_released_on_a_marginal_improvement() -> None:
    """Hysteresis: turning protection off needs stronger evidence than turning it on."""
    marginal = Evidence(subject="team:returns", catches=8, drills=10)
    recommendation = evaluate_team(marginal, policy=POLICY, currently_protected=True)
    assert recommendation.enable is True


def test_protection_is_released_once_the_evidence_is_strong() -> None:
    strong = Evidence(subject="team:returns", catches=48, drills=50)
    recommendation = evaluate_team(strong, policy=POLICY, currently_protected=True)
    assert recommendation.enable is False
    assert "no longer needed" in recommendation.reason


def test_a_good_team_is_not_protected() -> None:
    recommendation = evaluate_team(
        Evidence(subject="team:returns", catches=18, drills=20),
        policy=POLICY,
        currently_protected=False,
    )
    assert recommendation.action is SteeringAction.NONE


def test_a_weak_reviewer_is_rerouted_not_reported() -> None:
    recommendation = evaluate_reviewer(
        Evidence(subject="reviewer:sam@example.com", catches=1, drills=15), policy=POLICY
    )
    assert recommendation.action is SteeringAction.REROUTE_REVIEWER
    assert "private" in recommendation.reason


def test_the_ai_checker_takes_over_only_when_the_ranges_separate() -> None:
    clear = evaluate_check_mix(
        by_check={
            CheckKind.PEOPLE: Evidence(subject="people", catches=2, drills=40),
            CheckKind.AI_CHECKER: Evidence(subject="ai_checker", catches=36, drills=40),
        },
        policy=POLICY,
        drill_kind="subtle_intent",
    )
    assert any(item.action is SteeringAction.AI_CHECKER_BLOCKS and item.enable for item in clear)

    overlapping = evaluate_check_mix(
        by_check={
            CheckKind.PEOPLE: Evidence(subject="people", catches=7, drills=12),
            CheckKind.AI_CHECKER: Evidence(subject="ai_checker", catches=8, drills=12),
        },
        policy=POLICY,
        drill_kind="subtle_intent",
    )
    assert all(
        not item.enable for item in overlapping if item.action is SteeringAction.AI_CHECKER_BLOCKS
    )


def test_a_type_the_rules_always_catch_leaves_human_review() -> None:
    recommendations = evaluate_check_mix(
        by_check={CheckKind.RULES: Evidence(subject="rules", catches=60, drills=60)},
        policy=POLICY,
        drill_kind="injected_email",
    )
    assert any(
        item.action is SteeringAction.DROP_HUMAN_REVIEW and item.enable for item in recommendations
    )


def test_auto_signing_is_revoked_by_a_single_miss() -> None:
    recommendation = earned_autonomy(
        evidence=Evidence(subject="people", catches=199, drills=200),
        policy=POLICY,
        clean_streak=0,
        missed_recently=True,
    )
    assert recommendation.enable is False
    assert "revoked" in recommendation.reason


def test_auto_signing_needs_a_long_clean_run() -> None:
    short = earned_autonomy(
        evidence=Evidence(subject="people", catches=20, drills=20),
        policy=POLICY,
        clean_streak=5,
        missed_recently=False,
    )
    long_run = earned_autonomy(
        evidence=Evidence(subject="people", catches=60, drills=60),
        policy=POLICY,
        clean_streak=40,
        missed_recently=False,
    )
    assert short.enable is False
    assert long_run.enable is True


def test_apply_collapses_to_switch_settings() -> None:
    settings = apply(
        [
            evaluate_team(
                Evidence(subject="team:returns", catches=1, drills=12),
                policy=POLICY,
                currently_protected=False,
            )
        ]
    )
    assert settings == {"team:returns:second_approver_on_high_value": True}
