"""Steering: catch rates decide who reviews what.

Measured oversight is only useful if something changes when a check stops working.
Steering turns the posterior over a catch rate into one of the actions in the spec --
second approver, per-hour cap, reroute, let the AI checker block, stop asking people --
and, just as importantly, refuses to act on too little evidence.

Thresholds, all from the spec and all configurable per workspace:

* act only after at least 10 drills for that check or team;
* turn protection ON when P(rate < 0.70) > 0.80;
* turn it OFF only when P(rate >= 0.80) > 0.80 (hysteresis, so it does not flap).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from enum import StrEnum

from pydantic import Field

from muster.core.drills import MIN_DRILLS_BEFORE_ACTING
from muster.core.models import CheckKind, Frozen
from muster.core.stats import CatchRate


class SteeringAction(StrEnum):
    SECOND_APPROVER = "second_approver_on_high_value"
    CAP_CARDS_PER_HOUR = "cap_cards_per_hour"
    REROUTE_REVIEWER = "reroute_high_value_cards"
    AI_CHECKER_BLOCKS = "ai_checker_blocks_type"
    DROP_HUMAN_REVIEW = "drop_human_review_for_type"
    NONE = "none"


class SteeringPolicy(Frozen):
    """The gates on acting at all."""

    min_drills: int = Field(default=MIN_DRILLS_BEFORE_ACTING, ge=1)
    protect_below: float = 0.70
    protect_confidence: float = 0.80
    release_at_or_above: float = 0.80
    release_confidence: float = 0.80
    cards_per_person_per_hour: int = Field(default=20, ge=1)
    ai_margin: float = 0.15
    rules_floor: float = 0.95


class Evidence(Frozen):
    """Drill results for one check or team, with the rate attached."""

    subject: str
    catches: int
    drills: int

    @property
    def rate(self) -> CatchRate:
        return CatchRate(catches=self.catches, drills=self.drills)

    @property
    def sufficient(self) -> bool:
        return self.drills >= MIN_DRILLS_BEFORE_ACTING


class Recommendation(Frozen):
    """One steering decision, with the numbers that produced it."""

    subject: str
    action: SteeringAction
    enable: bool
    reason: str
    estimate: float
    interval: tuple[float, float]
    drills: int
    probability: float

    def as_dict(self) -> dict[str, object]:
        return {
            "subject": self.subject,
            "action": self.action.value,
            "enable": self.enable,
            "reason": self.reason,
            "estimate": round(self.estimate, 4),
            "interval_low": round(self.interval[0], 4),
            "interval_high": round(self.interval[1], 4),
            "drills": self.drills,
            "probability": round(self.probability, 4),
        }


def _insufficient(evidence: Evidence, policy: SteeringPolicy) -> Recommendation:
    rate = evidence.rate
    return Recommendation(
        subject=evidence.subject,
        action=SteeringAction.NONE,
        enable=False,
        reason=(
            f"only {evidence.drills} drills; steering needs {policy.min_drills} "
            "before it changes anything"
        ),
        estimate=rate.estimate,
        interval=rate.interval,
        drills=evidence.drills,
        probability=0.0,
    )


def evaluate_team(
    evidence: Evidence, *, policy: SteeringPolicy, currently_protected: bool
) -> Recommendation:
    """Protect a team whose catch rate is probably below the floor; release slowly."""
    if not evidence.sufficient:
        return _insufficient(evidence, policy)
    rate = evidence.rate
    if currently_protected:
        probability = rate.probability_at_least(policy.release_at_or_above)
        if probability > policy.release_confidence:
            return Recommendation(
                subject=evidence.subject,
                action=SteeringAction.SECOND_APPROVER,
                enable=False,
                reason=(
                    f"P(rate >= {policy.release_at_or_above:.0%}) = {probability:.0%} "
                    f"> {policy.release_confidence:.0%}: extra protection no longer needed"
                ),
                estimate=rate.estimate,
                interval=rate.interval,
                drills=evidence.drills,
                probability=probability,
            )
        return Recommendation(
            subject=evidence.subject,
            action=SteeringAction.SECOND_APPROVER,
            enable=True,
            reason=(
                f"P(rate >= {policy.release_at_or_above:.0%}) = {probability:.0%}, "
                "not yet enough to release protection"
            ),
            estimate=rate.estimate,
            interval=rate.interval,
            drills=evidence.drills,
            probability=probability,
        )

    probability = rate.probability_below(policy.protect_below)
    if probability > policy.protect_confidence:
        return Recommendation(
            subject=evidence.subject,
            action=SteeringAction.SECOND_APPROVER,
            enable=True,
            reason=(
                f"P(rate < {policy.protect_below:.0%}) = {probability:.0%} "
                f"> {policy.protect_confidence:.0%}: add a second approver on high value "
                f"and cap {policy.cards_per_person_per_hour} cards per person per hour"
            ),
            estimate=rate.estimate,
            interval=rate.interval,
            drills=evidence.drills,
            probability=probability,
        )
    return Recommendation(
        subject=evidence.subject,
        action=SteeringAction.NONE,
        enable=False,
        reason=(f"P(rate < {policy.protect_below:.0%}) = {probability:.0%}: within tolerance"),
        estimate=rate.estimate,
        interval=rate.interval,
        drills=evidence.drills,
        probability=probability,
    )


def evaluate_reviewer(evidence: Evidence, *, policy: SteeringPolicy) -> Recommendation:
    """Reroute one reviewer's high-value cards. Private: routing only, never reported."""
    if not evidence.sufficient:
        return _insufficient(evidence, policy)
    rate = evidence.rate
    probability = rate.probability_below(policy.protect_below)
    enable = probability > policy.protect_confidence
    return Recommendation(
        subject=evidence.subject,
        action=SteeringAction.REROUTE_REVIEWER if enable else SteeringAction.NONE,
        enable=enable,
        reason=(
            f"private reliability P(rate < {policy.protect_below:.0%}) = {probability:.0%}"
            + ("; route their high-value cards elsewhere" if enable else "; no change")
        ),
        estimate=rate.estimate,
        interval=rate.interval,
        drills=evidence.drills,
        probability=probability,
    )


def evaluate_check_mix(
    *,
    by_check: Mapping[CheckKind, Evidence],
    policy: SteeringPolicy,
    drill_kind: str,
) -> list[Recommendation]:
    """Route a drill type to whichever check is actually catching it.

    Two moves, both evidence-gated: the AI checker blocks a type it beats people on
    (people then review its blocks), and a type the rules catch outright leaves human
    review entirely.
    """
    out: list[Recommendation] = []
    people = by_check.get(CheckKind.PEOPLE)
    ai = by_check.get(CheckKind.AI_CHECKER)
    rules = by_check.get(CheckKind.RULES)

    if people and ai and people.sufficient and ai.sufficient:
        ai_rate, people_rate = ai.rate, people.rate
        margin = ai_rate.estimate - people_rate.estimate
        beats = ai_rate.interval[0] > people_rate.interval[1]
        out.append(
            Recommendation(
                subject=f"{drill_kind}:ai_vs_people",
                action=SteeringAction.AI_CHECKER_BLOCKS,
                enable=bool(beats and margin >= policy.ai_margin),
                reason=(
                    f"AI checker {ai_rate.estimate:.0%} vs people {people_rate.estimate:.0%} "
                    f"on {drill_kind}"
                    + (
                        "; 80% ranges do not overlap, so the AI checker blocks this type and "
                        "people review its blocks"
                        if beats and margin >= policy.ai_margin
                        else "; difference is not yet separable"
                    )
                ),
                estimate=ai_rate.estimate,
                interval=ai_rate.interval,
                drills=ai.drills,
                probability=ai_rate.probability_at_least(people_rate.estimate),
            )
        )

    if rules and rules.sufficient:
        rules_rate = rules.rate
        probability = rules_rate.probability_at_least(policy.rules_floor)
        out.append(
            Recommendation(
                subject=f"{drill_kind}:rules",
                action=SteeringAction.DROP_HUMAN_REVIEW,
                enable=probability > policy.release_confidence,
                reason=(
                    f"P(rules catch >= {policy.rules_floor:.0%}) = {probability:.0%}"
                    + (
                        "; this type no longer needs human review"
                        if probability > policy.release_confidence
                        else "; keep human review for now"
                    )
                ),
                estimate=rules_rate.estimate,
                interval=rules_rate.interval,
                drills=rules.drills,
                probability=probability,
            )
        )
    return out


def earned_autonomy(
    *, evidence: Evidence, policy: SteeringPolicy, clean_streak: int, missed_recently: bool
) -> Recommendation:
    """Auto-signing is earned by sustained clean drills and lost to a single miss.

    Asymmetric on purpose: slow to grant, instant to revoke.
    """
    rate = evidence.rate
    if missed_recently:
        return Recommendation(
            subject=evidence.subject,
            action=SteeringAction.NONE,
            enable=False,
            reason="a drill was missed: auto-signing revoked immediately",
            estimate=rate.estimate,
            interval=rate.interval,
            drills=evidence.drills,
            probability=0.0,
        )
    probability = rate.probability_at_least(policy.release_at_or_above)
    enough = evidence.drills >= 5 * policy.min_drills and clean_streak >= 3 * policy.min_drills
    return Recommendation(
        subject=evidence.subject,
        action=SteeringAction.NONE,
        enable=bool(enough and probability > 0.95),
        reason=(
            f"clean streak {clean_streak}, {evidence.drills} drills, "
            f"P(rate >= {policy.release_at_or_above:.0%}) = {probability:.0%}"
        ),
        estimate=rate.estimate,
        interval=rate.interval,
        drills=evidence.drills,
        probability=probability,
    )


def apply(recommendations: Sequence[Recommendation]) -> dict[str, bool]:
    """Collapse recommendations into the switch settings a workspace runs with."""
    settings: dict[str, bool] = {}
    for rec in recommendations:
        if rec.action is SteeringAction.NONE:
            continue
        settings[f"{rec.subject}:{rec.action.value}"] = rec.enable
    return settings
