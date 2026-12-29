"""The application: one process serving the data plane and the control plane.

Deployments split them -- the data plane can run in a customer's own cloud while the
control plane stays with Muster -- and ``MUSTER_CONSOLE_ENABLED`` plus network policy
decide which surfaces a given process exposes.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, RedirectResponse
from starlette.staticfiles import StaticFiles

from muster.api.auth import Authenticator
from muster.api.deps import Runtime, build_runtime
from muster.config import Settings, get_settings
from muster.errors import MusterError
from muster.logging import bind, clear, configure, get_logger
from muster.telemetry import (
    REQUEST_LATENCY,
    REQUESTS,
    instrument_app,
    render_metrics,
)

logger = get_logger(__name__)

REQUEST_ID_HEADER = "x-request-id"
STARTUP_WAIT_SECONDS = 90.0
RESERVED_PATHS = frozenset({"v1", "console", "docs", "healthz", "readyz", "metrics"})


async def _prepare(runtime: Runtime) -> None:
    """What `muster start` does before serving: migrations, then first-boot bootstrap."""
    from muster.bootstrap import bootstrap
    from muster.migrate import apply_migrations

    report = await apply_migrations(runtime.database.engine, sql_dir=Path("migrations/sql"))
    logger.info("migrations checked", applied=len(report.applied), skipped=len(report.skipped))
    if runtime.settings.bootstrap_workspace:
        await bootstrap(runtime)


def create_app(*, settings: Settings | None = None, runtime: Runtime | None = None) -> FastAPI:
    settings = settings or get_settings()
    configure(level=settings.log_level, json_output=settings.log_json)

    for problem in settings.production_warnings():
        logger.error("unsafe production setting", problem=problem)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        built = runtime or build_runtime(settings=settings)
        app.state.runtime = built
        app.state.authenticator = Authenticator(database=built.database, settings=settings)
        if built.database.is_sqlite:
            # SQLite is the development and test path; production applies the SQL
            # migrations, which also install row-level security and partitions.
            await built.database.create_all()
        logger.info(
            "muster started",
            environment=settings.environment,
            console=settings.console_enabled,
            provider=settings.model_provider,
            tools=built.registry.names(),
        )
        worker_task: asyncio.Task[None] | None = None
        worker: Any = None
        ready = asyncio.Event()
        app.state.ready = ready
        app.state.prepare_error = None

        def start_worker() -> None:
            nonlocal worker, worker_task
            if settings.embedded_worker:
                from muster.worker.loops import Worker

                worker = Worker(runtime=built)
                worker_task = asyncio.create_task(worker.run())
                app.state.worker = worker
                app.state.worker_task = worker_task
                logger.info("embedded worker started")

        prepare_task: asyncio.Task[None] | None = None
        if settings.prepare_on_start and not built.database.is_sqlite:

            async def prepare() -> None:
                started = time.perf_counter()
                try:
                    await _prepare(built)
                except Exception as exc:
                    # Fail closed: keep refusing traffic rather than serve a schema the
                    # code does not expect. /readyz says why, so a deploy never goes live.
                    app.state.prepare_error = str(exc)[:200]
                    logger.error("startup preparation failed", error=app.state.prepare_error)
                    return
                start_worker()
                ready.set()
                logger.info("ready", seconds=round(time.perf_counter() - started, 1))

            prepare_task = asyncio.create_task(prepare())
        else:
            start_worker()
            ready.set()
        try:
            yield
        finally:
            if prepare_task is not None and not prepare_task.done():
                prepare_task.cancel()
                with contextlib.suppress(BaseException):
                    await prepare_task
            if worker is not None and worker_task is not None:
                worker.stop()
                with contextlib.suppress(Exception):
                    await asyncio.wait_for(worker_task, timeout=10)
                await worker.aclose()
            await app.state.approval_desk.aclose()
            await app.state.record_desk.aclose()
            await app.state.model_desk.aclose()
            if runtime is None:
                await built.aclose()

    app = FastAPI(
        title="Muster",
        version="0.1.0",
        summary="Sign the plan once, enforce it line by line, prove the gates work.",
        docs_url="/docs" if settings.docs_enabled else None,
        redoc_url=None,
        openapi_url="/openapi.json" if settings.docs_enabled else None,
        lifespan=lifespan,
    )

    from muster.shield.approval import ApprovalDesk
    from muster.shield.line import LineCache
    from muster.shield.model_agent import ModelDesk
    from muster.shield.room import RoomDesk
    from muster.shield.tamper import RecordDesk

    app.state.approval_desk = ApprovalDesk()
    app.state.line_cache = LineCache()
    app.state.room_desk = RoomDesk()
    app.state.model_desk = ModelDesk(settings)
    app.state.record_desk = RecordDesk()

    if settings.cors_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=settings.cors_origins,
            allow_credentials=True,
            allow_methods=["*"],
            allow_headers=["*"],
        )

    @app.middleware("http")
    async def wait_until_ready(request: Request, call_next: Any) -> Any:
        # Only while `muster start` is still preparing: hold requests briefly instead
        # of failing them. Liveness and readiness answer at once.
        ready: asyncio.Event | None = getattr(request.app.state, "ready", None)
        if ready is None or ready.is_set() or request.url.path in ("/healthz", "/readyz"):
            return await call_next(request)
        error = request.app.state.prepare_error
        if error is None:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(ready.wait(), timeout=STARTUP_WAIT_SECONDS)
        if not ready.is_set():
            return JSONResponse(
                status_code=503,
                headers={"retry-after": "5"},
                content={"status": "starting", "reason": request.app.state.prepare_error},
            )
        return await call_next(request)

    @app.middleware("http")
    async def observe(request: Request, call_next: Any) -> Any:
        request_id = request.headers.get(REQUEST_ID_HEADER) or f"req_{int(time.time() * 1e6):x}"
        request.state.request_id = request_id
        started = time.perf_counter()
        bind(request_id=request_id, path=request.url.path, method=request.method)
        try:
            response = await call_next(request)
        except MusterError as exc:  # pragma: no cover - handled by the exception handler
            clear()
            raise exc
        finally:
            elapsed = time.perf_counter() - started
            REQUEST_LATENCY.labels(request.method, _route_of(request)).observe(elapsed)
        REQUESTS.labels(request.method, _route_of(request), str(response.status_code)).inc()
        response.headers[REQUEST_ID_HEADER] = request_id
        response.headers["x-muster-decision-ms"] = f"{elapsed * 1000:.1f}"
        clear()
        return response

    @app.exception_handler(MusterError)
    async def muster_error_handler(request: Request, exc: MusterError) -> JSONResponse:
        # Blocks are expected traffic, not incidents: log them at info, not error.
        logger.info(
            "refused",
            code=exc.code,
            message=exc.message,
            path=request.url.path,
            details=exc.details,
        )
        if (
            exc.http_status == 401
            and request.method == "GET"
            and request.url.path.startswith("/console")
            and not request.url.path.startswith("/console/login")
        ):
            # A person in a browser, not an API client: send them to sign in. A failed
            # SSO round trip says why, so they are not left guessing.
            target = "/console/login"
            if request.url.path.startswith("/console/oidc"):
                target += "?" + urlencode({"error": exc.message[:200]})
            return RedirectResponse(url=target, status_code=303)  # type: ignore[return-value]
        return JSONResponse(status_code=exc.http_status, content=exc.to_dict())

    @app.get("/healthz", include_in_schema=False)
    async def healthz() -> dict[str, Any]:
        return {"status": "ok", "version": app.version}

    @app.get("/readyz", include_in_schema=False)
    async def readyz(request: Request) -> JSONResponse:
        """Readiness means the journal is writable. If it is not, Muster fails closed."""
        ready: asyncio.Event | None = getattr(request.app.state, "ready", None)
        if ready is not None and not ready.is_set():
            reason = (
                "preparation failed"
                if request.app.state.prepare_error
                else "applying migrations and bootstrap"
            )
            return JSONResponse(status_code=503, content={"status": "starting", "reason": reason})
        built: Runtime = request.app.state.runtime
        try:
            from sqlalchemy import text

            reason = "database write check failed"
            async with asyncio.timeout(3):
                async with built.database.read_session() as session:
                    # Exercise write permissions and read-only replicas without changing data.
                    await session.execute(text("UPDATE workspaces SET name = name WHERE 1=0"))
                    await session.rollback()
                if built.redis is not None:
                    reason = "Redis unavailable"
                    if not await built.redis.ping():
                        raise RuntimeError(reason)
                reason = "worker unavailable"
                if built.settings.embedded_worker:
                    state = request.app.state
                    if state.worker_task.done() or not state.worker.healthy():
                        raise RuntimeError(reason)
                elif built.settings.require_worker_heartbeat:
                    from muster.worker.loops import heartbeat_keys

                    if built.redis is None or not all(await built.redis.mget(heartbeat_keys())):
                        raise RuntimeError(reason)
        except Exception:
            return JSONResponse(status_code=503, content={"status": "not ready", "reason": reason})
        return JSONResponse(content={"status": "ready"})

    @app.get("/metrics", include_in_schema=False)
    async def metrics(request: Request) -> PlainTextResponse:
        if not request.app.state.runtime.settings.metrics_enabled:
            return PlainTextResponse("metrics are disabled\n", status_code=404)
        body, content_type = render_metrics()
        return PlainTextResponse(body, media_type=content_type)

    from muster.api.routes import (
        actions,
        amendments,
        audit,
        drills,
        mcp,
        model,
        session,
        shield,
        steering,
        tasks,
        webhooks,
        workorders,
        workspaces,
    )
    from muster.api.routes import (
        metrics as metrics_routes,
    )

    app.include_router(model.router)
    app.include_router(actions.router)
    app.include_router(mcp.router)
    app.include_router(workorders.router)
    app.include_router(amendments.router)
    app.include_router(drills.router)
    app.include_router(metrics_routes.router)
    app.include_router(tasks.router)
    app.include_router(shield.router)
    app.include_router(audit.router)
    app.include_router(steering.router)
    app.include_router(webhooks.router)
    app.include_router(workspaces.router)
    app.include_router(session.router)

    from muster.api.routes import integrations

    app.include_router(integrations.router)

    if settings.web_dir is not None and (settings.web_dir / "index.html").is_file():
        _serve_site(app, settings.web_dir)

    if settings.console_enabled:
        from muster.console.accounts import router as accounts_router
        from muster.console.routes import router as console_router

        app.include_router(accounts_router)
        app.include_router(console_router)
    else:

        @app.get("/", include_in_schema=False)
        async def root() -> dict[str, Any]:
            return {"service": "muster", "version": app.version, "health": "/healthz"}

    instrument_app(app, settings)
    return app


def _serve_site(app: FastAPI, web_dir: Path) -> None:
    """Serve the website (web/), built to static files, on the API's own origin.

    Each page is mounted by name. One mount at "/" would answer for every path the API
    does not know, and turn its errors into HTML.
    """

    def serve(path: str, file: Path) -> None:
        async def send() -> FileResponse:
            return FileResponse(file)

        app.add_api_route(path, send, methods=["GET", "HEAD"], include_in_schema=False)

    serve("/", web_dir / "index.html")
    for entry in sorted(web_dir.iterdir()):
        if entry.name in RESERVED_PATHS:
            continue
        if entry.is_dir():
            app.mount(f"/{entry.name}", StaticFiles(directory=entry, html=True), name=entry.name)
        elif entry.suffix != ".html":
            serve(f"/{entry.name}", entry)


def _route_of(request: Request) -> str:
    route = request.scope.get("route")
    return getattr(route, "path", request.url.path)
