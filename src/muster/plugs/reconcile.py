"""Reconciliation: deciding what actually happened.

After a crash or a timeout the journal says an INTENT was written and says nothing
about the outcome. Guessing is not an option -- one guess in the wrong direction is a
double payment, and in the other it is a customer who never got their refund. So Muster
asks the downstream, using whichever of three strategies that system supports:

* ``NATIVE_KEY``  -- the downstream knows the idempotency key (Stripe-style). Ask it.
* ``EXTERNAL_REF`` -- it does not know keys, but the effect can be looked up by an
  external reference or verified in the system of record.
* ``COMPENSATING`` -- neither. The window cannot be closed by asking, so Muster either
  compensates a possible effect or hands the case to a person. It never re-runs blind.
"""

from __future__ import annotations

from collections.abc import Mapping
from enum import StrEnum
from typing import Any

from muster.plugs.tools import (
    KeyState,
    KeyStatus,
    ToolAdapter,
    ToolTimeout,
    ToolTransientError,
)


class Strategy(StrEnum):
    NATIVE_KEY = "native_key"
    EXTERNAL_REF = "external_reference"
    COMPENSATING = "compensating"


def strategy_for(adapter: ToolAdapter) -> Strategy:
    if adapter.supports_key_status:
        return Strategy.NATIVE_KEY
    return Strategy.COMPENSATING


class Resolution:
    """What reconciliation concluded, and what the caller may now do."""

    __slots__ = ("detail", "may_run", "needs_human", "state", "strategy")

    def __init__(
        self,
        *,
        strategy: Strategy,
        state: KeyState,
        may_run: bool,
        needs_human: bool = False,
        detail: str = "",
    ) -> None:
        self.strategy = strategy
        self.state = state
        self.may_run = may_run
        self.needs_human = needs_human
        self.detail = detail

    @property
    def done(self) -> bool:
        return self.state.status is KeyStatus.DONE

    def as_dict(self) -> dict[str, Any]:
        return {
            "strategy": self.strategy.value,
            "status": self.state.status.value,
            "external_ref": self.state.external_ref,
            "may_run": self.may_run,
            "needs_human": self.needs_human,
            "detail": self.detail,
        }


async def resolve(
    *,
    adapter: ToolAdapter,
    idempotency_key: str,
    arguments: Mapping[str, Any],
) -> Resolution:
    """Ask the downstream what happened to this key. Fails closed when it cannot say."""
    strategy = strategy_for(adapter)

    if strategy is Strategy.NATIVE_KEY:
        try:
            state = await adapter.key_status(idempotency_key)
        except (ToolTransientError, ToolTimeout) as exc:
            # Unable to ask right now: do not run, do not give up -- try again later.
            return Resolution(
                strategy=strategy,
                state=KeyState(status=KeyStatus.IN_PROGRESS),
                may_run=False,
                detail=f"status lookup failed, will retry: {exc}",
            )
        if state.status is KeyStatus.DONE:
            return Resolution(
                strategy=strategy, state=state, may_run=False, detail="downstream already acted"
            )
        if state.status is KeyStatus.UNKNOWN:
            return Resolution(
                strategy=strategy, state=state, may_run=True, detail="downstream never saw the key"
            )
        if state.status is KeyStatus.FAILED:
            return Resolution(
                strategy=strategy, state=state, may_run=True, detail="downstream failed the call"
            )
        if state.status is KeyStatus.IN_PROGRESS:
            return Resolution(
                strategy=strategy, state=state, may_run=False, detail="downstream is still working"
            )

    verified = await adapter.verify_effect(idempotency_key=idempotency_key, arguments=arguments)
    if verified is True:
        return Resolution(
            strategy=Strategy.EXTERNAL_REF,
            state=KeyState(status=KeyStatus.DONE),
            may_run=False,
            detail="effect confirmed in the system of record",
        )
    if verified is False:
        return Resolution(
            strategy=Strategy.EXTERNAL_REF,
            state=KeyState(status=KeyStatus.UNKNOWN),
            may_run=True,
            detail="system of record shows no effect",
        )

    return Resolution(
        strategy=Strategy.COMPENSATING,
        state=KeyState(status=KeyStatus.UNSUPPORTED),
        may_run=False,
        needs_human=True,
        detail=(
            "downstream supports neither key status nor verification: a person must "
            "confirm or compensate before this line is used again"
        ),
    )


async def compensate(
    *, adapter: ToolAdapter, idempotency_key: str, arguments: Mapping[str, Any]
) -> dict[str, Any] | None:
    """Undo a possible effect on a downstream that cannot be asked."""
    result = await adapter.compensate(idempotency_key=idempotency_key, arguments=arguments)
    if result is None:
        return None
    return {"status": result.status, "external_ref": result.external_ref}
