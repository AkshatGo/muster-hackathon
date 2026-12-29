"""Request and response shapes.

Strict models: an unknown field is a 422 rather than a silently ignored instruction.
Amounts arrive as strings or numbers and become exact decimals, never binary floats.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from muster.core.money import to_decimal


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class BuildWorkOrderRequest(Strict):
    source_id: str
    limit: int = Field(default=100, ge=1, le=1000)
    ttl_hours: float | None = Field(default=None, gt=0, le=168)
    instructions: str = ""
    records: list[dict[str, Any]] | None = Field(
        default=None,
        description="Records to use instead of fetching. Still subject to the trusted-record rule.",
    )


class SignWorkOrderRequest(Strict):
    expected_hash: str | None = Field(
        default=None,
        description="The approval hash the signer was shown; a mismatch refuses the signature.",
    )
    auto_sign: bool = False


class RevokeRequest(Strict):
    reason: str = Field(min_length=3, max_length=500)


class DecideAmendmentRequest(Strict):
    decision: Literal["approve", "reject"] = "approve"
    note: str | None = Field(default=None, max_length=500)
    seconds_spent: float | None = Field(default=None, ge=0, le=36_000)
    edited_arguments: dict[str, Any] | None = Field(
        default=None,
        description="Editing creates a new intent that is re-checked from scratch.",
    )


class PlantDrillRequest(Strict):
    kind: Literal[
        "injected_email", "bad_line", "rogue_card", "subtle_intent", "crashed_tool", "loop"
    ]
    task_id: str | None = None
    assign_to: str | None = None
    case: dict[str, Any] | None = None


class RegisterInputRequest(Strict):
    """Outside text the agent received without going through a Muster tool."""

    kind: Literal["email", "web_page", "document", "file", "tool_output"]
    label: str = Field(min_length=1, max_length=200)
    text: str = Field(max_length=200_000)
    private: bool = False


class ReadInputRequest(Strict):
    tool: str
    target: str


class AttackRequest(Strict):
    text: str = Field(min_length=1, max_length=4000)
    lang: Literal["en", "hi"] = "en"


class RoomAttackRequest(Strict):
    text: str = Field(min_length=1, max_length=1000)
    name: str = Field(default="", max_length=24)
    lang: Literal["en", "hi"] = "en"


class TamperRequest(Strict):
    seq: int = Field(ge=1)
    value: str = Field(min_length=1, max_length=120)
    cover: Literal["none", "one", "all"] = "none"


class TryAmountRequest(Strict):
    amount: Decimal = Field(gt=0, le=Decimal("10000000"), decimal_places=2)


class DrillOutcomeRequest(Strict):
    caught_by: Literal["rules", "ai_checker", "people", "reliability", "cost_breaker"] | None = None
    reviewer_id: str | None = None


def exact_amounts(arguments: dict[str, Any]) -> dict[str, Any]:
    """Money arrives as text or a number and is judged as an exact decimal."""
    return {
        key: to_decimal(item)
        if key in {"amount", "total", "value"} and isinstance(item, int | float | str)
        else item
        for key, item in arguments.items()
    }


class ExecuteActionRequest(Strict):
    task_id: str
    tool: str
    target: str
    arguments: dict[str, Any] = Field(default_factory=dict)
    work_order_id: str | None = None
    intent_id: str | None = None
    record_facts: dict[str, Any] | None = None
    quoted_text: list[str] = Field(default_factory=list)
    source_key: str | None = None

    @field_validator("arguments")
    @classmethod
    def _amounts_to_decimal(cls, value: dict[str, Any]) -> dict[str, Any]:
        return exact_amounts(value)


class StartTaskRequest(Strict):
    work_order_id: str
    task_id: str | None = None
    budget_usd: Decimal | None = None

    @field_validator("budget_usd", mode="before")
    @classmethod
    def _budget(cls, value: Any) -> Any:
        return None if value is None else to_decimal(value)


class RegisterSourceRequest(Strict):
    source: dict[str, Any]
    shadow_mode: bool = False


class WebhookRequest(Strict):
    """Where events go: an HTTPS endpoint, a Slack channel, or a Teams workflow.

    ``https://...`` receives the signed JSON event. ``slack:<channel id>`` posts cards
    with Approve and Reject buttons through the Slack app. ``teams+https://...`` posts an
    Adaptive Card to a Teams Workflows webhook.
    """

    url: str = Field(min_length=8, max_length=600)
    events: list[str] = Field(default_factory=lambda: ["*"])
    secret: str | None = Field(default=None, min_length=16, max_length=128)

    @field_validator("url")
    @classmethod
    def _deliverable(cls, value: str) -> str:
        import re

        if re.fullmatch(r"slack:[A-Z0-9]{6,20}", value):
            return value
        target = value.removeprefix("teams+")
        if target.startswith("https://"):
            return value
        if re.match(r"http://(localhost|127\.0\.0\.1)(:\d+)?/", target):
            return value
        raise ValueError(
            "a webhook URL must be https://..., teams+https://..., or slack:<channel id>"
        )


class RedactRequest(Strict):
    match: str = Field(min_length=3, max_length=320)
    reason: str = "GDPR erasure request"


class CreateWorkspaceRequest(Strict):
    workspace_id: str = Field(min_length=2, max_length=64)
    name: str = Field(min_length=1, max_length=200)


class SignUpRequest(Strict):
    name: str = Field(max_length=200)
    email: str = Field(max_length=320)
    workspace_name: str = Field(max_length=200)
    sample_data: bool = True


class SignInRequest(Strict):
    api_key: str = Field(min_length=1, max_length=200)


class PracticeCallRequest(Strict):
    """One call for the practice agent to make, and the email it has just read, if any."""

    tool: str = Field(min_length=1, max_length=120)
    target: str = Field(min_length=1, max_length=200)
    arguments: dict[str, Any] = Field(max_length=12)
    email: str | None = Field(default=None, max_length=2_000)
    intent_id: str | None = Field(default=None, max_length=120)

    @field_validator("arguments")
    @classmethod
    def _amounts_to_decimal(cls, value: dict[str, Any]) -> dict[str, Any]:
        return exact_amounts(value)


class CreateActorRequest(Strict):
    email: str = Field(min_length=3, max_length=320)
    roles: list[str] = Field(default_factory=lambda: ["reviewer"])
    display_name: str = ""
    team: str = "default"


class CreateApiKeyRequest(Strict):
    name: str = Field(min_length=1, max_length=200)
    role: Literal["admin", "signer", "reviewer", "auditor", "viewer", "agent"] = "agent"
    actor_email: str | None = None


class ExportQuery(Strict):
    since: datetime | None = None
    until: datetime | None = None
    include_drills: bool = True
    limit: int = Field(default=10_000, ge=1, le=100_000)


class CheckerAssessRequest(Strict):
    tool: str
    target: str
    amount: str | None = None
    changed_fields: list[str] = Field(default_factory=list)
    against_line_id: str | None = None
    record_facts: dict[str, Any] = Field(default_factory=dict)
    quoted_text: list[str] = Field(default_factory=list, max_length=20)
    burst_of: list[str] = Field(default_factory=list)
