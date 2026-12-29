"""Amendment cards: the review queue and the decision."""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Query

from muster.api.deps import PrincipalDep, RuntimeDep
from muster.api.schemas import CheckerAssessRequest, DecideAmendmentRequest
from muster.checkers import assess_card_async

router = APIRouter(prefix="/v1", tags=["amendments"])


@router.get("/amendments")
async def list_amendments(
    runtime: RuntimeDep,
    principal: PrincipalDep,
    status: str = Query(default="PENDING"),
    mine: bool = Query(default=False),
    limit: int = Query(default=50, ge=1, le=200),
    lang: Literal["en", "hi"] = Query(default="en"),
) -> dict[str, Any]:
    """The cards awaiting a decision. Nothing here says whether a card is a drill."""
    cards = await runtime.review.queue(
        workspace_id=principal.workspace_id,
        reviewer_id=principal.actor_id if mine else None,
        status=status,
        limit=limit,
        lang=lang,
    )
    return {"amendments": cards}


@router.get("/amendments/{amendment_id}")
async def get_amendment(
    amendment_id: str,
    runtime: RuntimeDep,
    principal: PrincipalDep,
    lang: Literal["en", "hi"] = Query(default="en"),
) -> dict[str, Any]:
    return await runtime.review.get(
        workspace_id=principal.workspace_id, amendment_id=amendment_id, lang=lang
    )


@router.post("/amendments/{amendment_id}:decide")
async def decide_amendment(
    amendment_id: str,
    body: DecideAmendmentRequest,
    runtime: RuntimeDep,
    principal: PrincipalDep,
) -> dict[str, Any]:
    """Approve, reject or edit.

    Separation of duties is enforced here: the requester cannot approve, nobody votes
    twice, and above the configured amount two approvals are required. If the card was
    a drill, the response tells the reviewer so, and why it was planted.
    """
    return await runtime.review.decide(
        workspace_id=principal.workspace_id,
        amendment_id=amendment_id,
        actor=principal.actor_id,
        actor_roles=principal.roles,
        decision=body.decision,
        note=body.note,
        seconds_spent=body.seconds_spent,
        edited_arguments=body.edited_arguments,
    )


@router.post("/amendments:expire")
async def expire_amendments(runtime: RuntimeDep, principal: PrincipalDep) -> dict[str, Any]:
    """Run the expiry sweep now. The worker does this continuously."""
    principal.require("admin")
    expired = await runtime.review.expire_due(workspace_id=principal.workspace_id)
    return {"expired": expired, "effect": "expired cards count as rejections"}


@router.post("/checker:assess")
async def assess(
    body: CheckerAssessRequest, runtime: RuntimeDep, principal: PrincipalDep
) -> dict[str, Any]:
    """Ask the built-in checker about a proposed action, before or instead of a card.

    The verdict is advice. It approves nothing and is not journalled; what a reviewer
    or a steering rule does with it is.
    """
    _ = principal
    verdict = await assess_card_async(
        body.model_dump(),
        mode=runtime.settings.checker if runtime.settings.checker != "off" else "heuristic",
        provider=runtime.model_plug.provider,
    )
    return {"verdict": verdict}
