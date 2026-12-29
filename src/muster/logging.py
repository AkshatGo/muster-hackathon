"""Structured logging.

JSON by default so decisions are queryable in production; the request id, workspace and
task flow through every line. Secrets and untrusted free text never get logged, because
the journal is the record of what happened and logs are the record of how it ran.
"""

from __future__ import annotations

import logging
import sys
from typing import Any

import structlog

_configured = False


def configure(*, level: str = "INFO", json_output: bool = True, force: bool = False) -> None:
    """Configure logging once.

    ``force`` re-applies the configuration, which the CLI needs: importing the
    application touches a logger and therefore locks in the defaults before a command
    has had the chance to ask for quieter, human-readable output.
    """
    global _configured
    if _configured and not force:
        return
    logging.basicConfig(
        format="%(message)s", stream=sys.stdout, level=getattr(logging, level.upper(), logging.INFO)
    )
    processors: list[Any] = [
        structlog.contextvars.merge_contextvars,
        structlog.processors.add_log_level,
        structlog.processors.TimeStamper(fmt="iso", utc=True),
        structlog.processors.StackInfoRenderer(),
        structlog.processors.format_exc_info,
    ]
    processors.append(
        structlog.processors.JSONRenderer() if json_output else structlog.dev.ConsoleRenderer()
    )
    structlog.configure(
        processors=processors,
        wrapper_class=structlog.make_filtering_bound_logger(
            getattr(logging, level.upper(), logging.INFO)
        ),
        logger_factory=structlog.PrintLoggerFactory(),
        cache_logger_on_first_use=True,
    )
    _configured = True


def get_logger(name: str) -> Any:
    if not _configured:
        configure()
    return structlog.get_logger(name)


def bind(**values: Any) -> None:
    structlog.contextvars.bind_contextvars(**values)


def clear() -> None:
    structlog.contextvars.clear_contextvars()
