"""Orchestrator workers.

Four loops, each idempotent and safe to run on several replicas: expire cards, deliver
webhooks, recompute steering, and reconcile intents left open by a crash. None of them
decides whether an action may run -- that is the gate's job -- so a worker outage
degrades timeliness, never safety.
"""

from muster.worker.loops import Worker, WorkerConfig

__all__ = ["Worker", "WorkerConfig"]
