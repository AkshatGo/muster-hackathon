"""Runtime wiring.

One object holds everything a request needs, built once at startup: the database, the
tool registry, the plugs and the services. Tests build the same object against SQLite
and an in-process ledger, so the thing under test is the real application.
"""

from __future__ import annotations

import random
from dataclasses import dataclass
from typing import Annotated, Any

from fastapi import Depends, Request

from muster.clock import SYSTEM_CLOCK, Clock
from muster.config import Settings, get_settings
from muster.core.amendments import ReviewPolicy
from muster.core.cost import BreakerPolicy, CostPolicy
from muster.core.signing import PlanSigner
from muster.core.steering import SteeringPolicy
from muster.journal.db import Database
from muster.leases import Leases, RedisLeases
from muster.plugs.action import ActionPlug
from muster.plugs.model import DEFAULT_MODEL, DEFAULT_PRICES, ModelPlug, ModelProvider
from muster.plugs.recovery import Recovery
from muster.plugs.secrets import SecretStore, default_store
from muster.plugs.tools import ToolRegistry, default_registry
from muster.services.agents import AgentService
from muster.services.audit import AuditService
from muster.services.drills import DrillService
from muster.services.practice import PracticeService
from muster.services.review import ReviewService
from muster.services.scoreboard import ScoreboardService
from muster.services.workorders import RecordFetcher, SeededRecordFetcher, WorkOrderService


@dataclass
class Runtime:
    """Everything the application needs, assembled."""

    settings: Settings
    database: Database
    registry: ToolRegistry
    secrets: SecretStore
    leases: Leases
    clock: Clock
    action_plug: ActionPlug
    model_plug: ModelPlug
    recovery: Recovery
    work_orders: WorkOrderService
    review: ReviewService
    drills: DrillService
    scoreboard: ScoreboardService
    audit: AuditService
    agents: AgentService
    practice: PracticeService
    fetcher: RecordFetcher
    plan_signer: PlanSigner
    redis: Any | None = None

    async def aclose(self) -> None:
        await self.model_plug.aclose()
        closer = getattr(self.fetcher, "aclose", None)
        if closer is not None:
            await closer()
        if self.redis is not None:
            await self.redis.aclose()
        await self.database.dispose()


def build_runtime(
    *,
    settings: Settings | None = None,
    database: Database | None = None,
    registry: ToolRegistry | None = None,
    provider: ModelProvider | None = None,
    fetcher: RecordFetcher | None = None,
    clock: Clock = SYSTEM_CLOCK,
    rng: random.Random | None = None,
    leases: Leases | None = None,
) -> Runtime:
    settings = settings or get_settings()
    database = database or Database(settings)
    registry = registry or default_registry()
    secrets = default_store()
    redis_client: Any | None = None

    if leases is None:
        if settings.use_redis and not settings.sqlite:
            from redis.asyncio import Redis

            redis_client = Redis.from_url(settings.redis_url, decode_responses=True)
            leases = Leases(RedisLeases(redis_client))
        else:
            leases = Leases()

    review_policy = ReviewPolicy(
        card_ttl=settings.card_ttl,
        two_approver_threshold=settings.two_approver_threshold,
    )
    cost_policy = CostPolicy(
        loaded_wage_per_hour=settings.loaded_wage_per_hour,
        prices=DEFAULT_PRICES,
        default_price=DEFAULT_PRICES[DEFAULT_MODEL],
    )
    secret = settings.secret_key.get_secret_value()
    plan_signer = PlanSigner(secret)
    action_plug = ActionPlug(
        database=database,
        registry=registry,
        clock=clock,
        leases=leases,
        review_policy=review_policy,
        tool_timeout=settings.tool_timeout_seconds,
        max_attempts=settings.tool_max_attempts,
        rng=rng,
        plan_signer=plan_signer,
        input_key=secret,
    )
    model_plug = ModelPlug(
        database=database,
        leases=leases,
        provider=provider,
        cost_policy=cost_policy,
        breaker_policy=BreakerPolicy(
            idle_cycles=settings.breaker_idle_cycles,
            budget_fraction=settings.breaker_budget_fraction,
        ),
        settings=settings,
        clock=clock,
    )
    recovery = Recovery(database=database, registry=registry, clock=clock, leases=leases)
    if fetcher is None:
        from muster.connectors.routing import ConnectorRecordFetcher

        fetcher = ConnectorRecordFetcher(settings=settings, fallback=SeededRecordFetcher(database))

    work_orders = WorkOrderService(
        database=database, fetcher=fetcher, clock=clock, signer=plan_signer
    )
    agents = AgentService(
        database=database,
        action_plug=action_plug,
        model_plug=model_plug,
        recovery=recovery,
        clock=clock,
        work_orders=work_orders,
    )
    return Runtime(
        settings=settings,
        database=database,
        registry=registry,
        secrets=secrets,
        leases=leases,
        clock=clock,
        action_plug=action_plug,
        model_plug=model_plug,
        recovery=recovery,
        work_orders=work_orders,
        review=ReviewService(
            database=database,
            policy=review_policy,
            clock=clock,
            checker_mode=settings.checker,
        ),
        drills=DrillService(
            database=database,
            registry=registry,
            clock=clock,
            rng=rng,
            rate=settings.drill_rate,
            warmup_rate=settings.drill_warmup_rate,
            policy=review_policy,
            enabled=settings.drills_enabled,
        ),
        scoreboard=ScoreboardService(
            database=database,
            policy=SteeringPolicy(),
            cost_policy=cost_policy,
            clock=clock,
        ),
        audit=AuditService(
            database=database,
            signing_key=settings.export_signing_key.get_secret_value(),
            clock=clock,
            signer=plan_signer,
        ),
        agents=agents,
        practice=PracticeService(
            database=database,
            registry=registry,
            agents=agents,
            work_orders=work_orders,
            clock=clock,
        ),
        fetcher=fetcher,
        plan_signer=plan_signer,
        redis=redis_client,
    )


def get_runtime(request: Request) -> Runtime:
    runtime: Runtime = request.app.state.runtime
    return runtime


async def get_principal(request: Request) -> Any:
    from muster.api.auth import Authenticator

    runtime = get_runtime(request)
    authenticator: Authenticator = request.app.state.authenticator
    principal = await authenticator.authenticate(request)
    request.state.principal = principal
    _ = runtime
    return principal


RuntimeDep = Annotated[Runtime, Depends(get_runtime)]
PrincipalDep = Annotated[Any, Depends(get_principal)]
