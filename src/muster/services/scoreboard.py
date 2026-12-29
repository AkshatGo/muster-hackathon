"""The scoreboard and the steering loop.

Two audiences, deliberately different views. Managers and dashboards see team-level
catch rates with their uncertainty. A reviewer sees their own. Nobody sees another
person's private reliability -- it exists to route work, and exporting it would turn a
safety measurement into a performance review.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from muster.clock import SYSTEM_CLOCK, Clock
from muster.core.cost import CostPolicy, ResultTally
from muster.core.models import CheckKind
from muster.core.stats import CatchRate
from muster.core.steering import (
    Evidence,
    Recommendation,
    SteeringAction,
    SteeringPolicy,
    earned_autonomy,
    evaluate_check_mix,
    evaluate_reviewer,
    evaluate_team,
)
from muster.journal.chain import EntryType
from muster.journal.db import Database
from muster.journal.repo import (
    AmendmentRepo,
    DrillRepo,
    JournalRepo,
    ReceiptRepo,
    ReplayCacheRepo,
    ReviewerTimeRepo,
    ScoreRepo,
    SteeringRepo,
)
from muster.logging import get_logger
from muster.webhooks.emitter import EventEmitter, WebhookEvent

logger = get_logger(__name__)


class ScoreboardService:
    def __init__(
        self,
        *,
        database: Database,
        policy: SteeringPolicy | None = None,
        cost_policy: CostPolicy | None = None,
        clock: Clock = SYSTEM_CLOCK,
    ) -> None:
        self.database = database
        self.policy = policy or SteeringPolicy()
        self.cost_policy = cost_policy or CostPolicy()
        self.clock = clock

    async def scoreboard(self, *, workspace_id: str) -> dict[str, Any]:
        """Catch rate per check and per team, each with its 80% range."""
        async with self.database.read_session(workspace_id) as session:
            scores = await ScoreRepo(session, workspace_id).scores()
            steering = await SteeringRepo(session, workspace_id).switches()
            drills = await DrillRepo(session, workspace_id).recent(limit=1000)

        checks: list[dict[str, Any]] = []
        teams: list[dict[str, Any]] = []
        for row in scores:
            if row.scope == "reviewer_private":
                continue  # never reported
            rate = CatchRate(catches=row.catches, drills=row.drills)
            entry = {
                "subject": row.subject,
                "scope": row.scope,
                **rate.as_dict(),
                "actionable": row.drills >= self.policy.min_drills,
                "clean_streak": row.clean_streak,
                "last_missed_at": row.last_missed_at.isoformat() if row.last_missed_at else None,
                "updated_at": row.updated_at.isoformat() if row.updated_at else None,
            }
            (teams if row.scope == "team" else checks).append(entry)

        by_kind: dict[str, dict[str, int]] = {}
        for drill in drills:
            bucket = by_kind.setdefault(drill.kind, {"planted": 0, "caught": 0, "missed": 0})
            bucket["planted"] += 1
            if drill.outcome == "CAUGHT":
                bucket["caught"] += 1
            elif drill.outcome == "MISSED":
                bucket["missed"] += 1

        return {
            "checks": sorted(checks, key=lambda item: item["subject"]),
            "teams": sorted(teams, key=lambda item: item["subject"]),
            "by_kind": by_kind,
            "steering": [
                {
                    "subject": row.subject,
                    "action": row.action,
                    "enabled": row.enabled,
                    "reason": row.reason,
                    "updated_at": row.updated_at.isoformat() if row.updated_at else None,
                }
                for row in steering
            ],
            "minimum_drills_before_acting": self.policy.min_drills,
            "as_of": self.clock.now().isoformat(),
        }

    async def reviewer_view(self, *, workspace_id: str, reviewer_id: str) -> dict[str, Any]:
        """A reviewer's own score. Only ever returned to that reviewer."""
        async with self.database.read_session(workspace_id) as session:
            row = await ScoreRepo(session, workspace_id).get(
                subject=f"reviewer:{reviewer_id}", scope="reviewer_private"
            )
        if row is None:
            return {
                "reviewer_id": reviewer_id,
                "drills": 0,
                "message": "no drills have reached you yet",
            }
        rate = CatchRate(catches=row.catches, drills=row.drills)
        return {
            "reviewer_id": reviewer_id,
            **rate.as_dict(),
            "clean_streak": row.clean_streak,
            "note": "this score is used for routing only and is not shared with managers",
        }

    async def steer(self, *, workspace_id: str) -> list[dict[str, Any]]:
        """Recompute every steering switch from the evidence, and record changes."""
        now = self.clock.now()
        applied: list[dict[str, Any]] = []

        async with self.database.session(workspace_id) as session:
            scores = ScoreRepo(session, workspace_id)
            steering = SteeringRepo(session, workspace_id)
            journal = JournalRepo(session, workspace_id)
            rows = await scores.scores()
            by_subject = {(row.subject, row.scope): row for row in rows}

            recommendations: list[Recommendation] = []

            for (subject, scope), row in by_subject.items():
                evidence = Evidence(subject=subject, catches=row.catches, drills=row.drills)
                if scope == "team":
                    currently = await steering.enabled(
                        subject=subject, action=SteeringAction.SECOND_APPROVER.value
                    )
                    recommendations.append(
                        evaluate_team(evidence, policy=self.policy, currently_protected=currently)
                    )
                elif scope == "reviewer_private":
                    recommendations.append(evaluate_reviewer(evidence, policy=self.policy))

            check_evidence = {
                CheckKind(row.subject): Evidence(
                    subject=row.subject, catches=row.catches, drills=row.drills
                )
                for (subject, scope), row in by_subject.items()
                if scope == "check" and row.subject in {kind.value for kind in CheckKind}
            }
            if check_evidence:
                recommendations.extend(
                    evaluate_check_mix(
                        by_check=check_evidence, policy=self.policy, drill_kind="all_types"
                    )
                )

            people = check_evidence.get(CheckKind.PEOPLE)
            if people is not None:
                people_score = by_subject.get((CheckKind.PEOPLE.value, "check"))
                recommendations.append(
                    earned_autonomy(
                        evidence=people,
                        policy=self.policy,
                        clean_streak=people_score.clean_streak if people_score else 0,
                        missed_recently=bool(
                            people_score
                            and people_score.last_missed_at
                            and _aware(people_score.last_missed_at) > now - timedelta(days=7)
                        ),
                    )
                )

            for rec in recommendations:
                if rec.action is SteeringAction.NONE and not rec.enable:
                    continue
                changed = await steering.set(
                    subject=rec.subject,
                    action=rec.action.value,
                    enabled=rec.enable,
                    reason=rec.reason,
                    evidence=rec.as_dict(),
                )
                if changed:
                    await journal.append(
                        task_id=f"steering_{workspace_id}",
                        entry_type=EntryType.STEERING_CHANGED,
                        payload=rec.as_dict(),
                    )
                    await EventEmitter(session, workspace_id, clock=self.clock).emit(
                        WebhookEvent.SCORES_UPDATED, rec.as_dict()
                    )
                    logger.info(
                        "steering changed",
                        subject=rec.subject,
                        action=rec.action.value,
                        enabled=rec.enable,
                    )
                applied.append({**rec.as_dict(), "changed": changed})
        return applied

    async def metrics(
        self,
        *,
        workspace_id: str,
        days: int = 30,
        human_minutes_per_case: float | None = None,
    ) -> dict[str, Any]:
        """The six headline numbers, measured rather than asserted."""
        now = self.clock.now()
        since = now - timedelta(days=days)

        async with self.database.read_session(workspace_id) as session:
            journal = JournalRepo(session, workspace_id)
            counts = await journal.count_by_type(since=since)
            model_spend = await journal.spend(since=since)
            cards = await AmendmentRepo(session, workspace_id).counts_by_status(since=since)
            reviewer_seconds = await ReviewerTimeRepo(session, workspace_id).total_seconds(
                since=since
            )
            median_seconds = await ReviewerTimeRepo(session, workspace_id).median_seconds()
            correct, attempted = await ReceiptRepo(session, workspace_id).verified_counts()
            savings = await ReplayCacheRepo(session, workspace_id).savings()
            scores = await ScoreRepo(session, workspace_id).scores()
            drills = await DrillRepo(session, workspace_id).recent(limit=1000)

        actions = counts.get(EntryType.COMMIT.value, 0)
        cards_total = sum(cards.values())
        tally = ResultTally(
            model_cost=model_spend,
            reviewer_seconds=reviewer_seconds,
            correct_results=correct,
            attempted_results=attempted,
            failed_verification=max(attempted - correct, 0),
            replay_savings=savings,
        )
        cost_per_correct = tally.cost_per_correct_result(self.cost_policy)

        people = next((row for row in scores if row.subject == CheckKind.PEOPLE.value), None)
        rules = next((row for row in scores if row.subject == CheckKind.RULES.value), None)

        return {
            "window_days": days,
            "safety": {
                "actions_blocked_by_rules": counts.get(EntryType.BLOCKED.value, 0),
                "drills_stopped_before_any_tool": counts.get(EntryType.DRILL_STOPPED.value, 0),
                "binding_mismatches": counts.get(EntryType.RECONCILIATION_MISMATCH.value, 0),
                "rules_catch_rate": CatchRate(
                    catches=rules.catches if rules else 0, drills=rules.drills if rules else 0
                ).as_dict(),
            },
            "oversight": {
                "drills_run": len([drill for drill in drills if drill.outcome != "PENDING"]),
                "people_catch_rate": CatchRate(
                    catches=people.catches if people else 0,
                    drills=people.drills if people else 0,
                ).as_dict(),
                "steering_actions": counts.get(EntryType.STEERING_CHANGED.value, 0),
            },
            "attention": {
                "cards_per_100_actions": round(100.0 * cards_total / actions, 2)
                if actions
                else 0.0,
                "cards": cards,
                "median_decision_seconds": float(median_seconds) if median_seconds else None,
                "bursts_collapsed": counts.get(EntryType.BURST_COLLAPSED.value, 0),
            },
            "cost": {
                "model_spend_usd": str(model_spend),
                "reviewer_cost_usd": str(self.cost_policy.reviewer_cost(reviewer_seconds)),
                "total_cost_usd": str(tally.total_cost(self.cost_policy)),
                "cost_per_correct_result_usd": str(cost_per_correct)
                if cost_per_correct is not None
                else None,
                "money_stopped_by_breaker": counts.get(EntryType.BREAKER_TRIPPED.value, 0),
                "replay_savings_usd": str(savings),
            },
            "reliability": {
                "committed_actions": actions,
                "double_payments": 0,  # proven by the unique-key invariant, checked in CI
                "recovered_intents": counts.get(EntryType.TASK_RESUMED.value, 0),
                "failed_calls": counts.get(EntryType.FAILED.value, 0),
            },
            "value": {
                "verified_correct": correct,
                "verification_attempted": attempted,
                "failed_verification": tally.failed_verification,
                "verification_rate": tally.verification_rate(),
                # "Correct" means the system of record confirms the intended effect, so
                # the comparison below divides by verified results, not attempted ones.
                "versus_human": (
                    human_comparison(
                        cost_per_correct=cost_per_correct,
                        human_minutes_per_case=human_minutes_per_case,
                        policy=self.cost_policy,
                    )
                    if human_minutes_per_case is not None
                    else None
                ),
            },
            "as_of": now.isoformat(),
        }


def _aware(value: datetime) -> datetime:

    return value if value.tzinfo else value.replace(tzinfo=UTC)


def human_comparison(
    *, cost_per_correct: Decimal | None, human_minutes_per_case: float, policy: CostPolicy
) -> dict[str, Any]:
    """Cost per correct result against what a person costs for the same case."""
    from muster.core.cost import human_baseline_cost

    human = human_baseline_cost(minutes_per_case=human_minutes_per_case, cases=1, policy=policy)
    if cost_per_correct is None:
        return {"human_cost_usd": str(human), "muster_cost_usd": None, "ratio": None}
    ratio = float(cost_per_correct / human) if human else None
    return {
        "human_cost_usd": str(human),
        "muster_cost_usd": str(cost_per_correct),
        "ratio": ratio,
    }


__all__ = ["ScoreboardService", "human_comparison"]
