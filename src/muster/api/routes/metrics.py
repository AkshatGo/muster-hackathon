"""The six goals' headline numbers.

Measured from the journal rather than asserted: blocked actions, catch rates with their
ranges, cards per 100 actions, cost per correct result, double payments and verified
results. If a number here cannot be derived from what was recorded, it is not reported.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Query

from muster.api.deps import PrincipalDep, RuntimeDep

router = APIRouter(prefix="/v1/metrics", tags=["metrics"])


@router.get("/headline")
async def headline_metrics(
    runtime: RuntimeDep,
    principal: PrincipalDep,
    days: int = Query(default=30, ge=1, le=365),
    human_minutes_per_case: float | None = Query(
        default=None,
        ge=0,
        le=600,
        description=(
            "Minutes a person takes on one case. Supply it to get cost per correct "
            "result against the human baseline."
        ),
    ),
) -> dict[str, Any]:
    """The six goals' headline numbers, measured from the journal."""
    return await runtime.scoreboard.metrics(
        workspace_id=principal.workspace_id,
        days=days,
        human_minutes_per_case=human_minutes_per_case,
    )
