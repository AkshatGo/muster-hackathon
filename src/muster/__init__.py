"""Muster: sign the plan once, enforce it line by line, prove the gates work.

The package is layered so the decision logic can be reasoned about on its own:

``muster.core``      pure, deterministic domain logic (no I/O, no clock, no DB)
``muster.journal``   the append-only hash-chained record of every decision
``muster.plugs``     the model plug and the action plug (the agent's only paths out)
``muster.api``       HTTP surfaces: control plane APIs, model plug, MCP, console
``muster.worker``    orchestrator loops: resume, expire, reconcile, score, deliver
"""

__all__ = ["__version__"]

__version__ = "0.1.0"
