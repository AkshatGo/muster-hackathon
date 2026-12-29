"""Muster client.

The whole integration is two settings -- a base URL and an API key -- because the
point of the plugs is that nothing else about the agent changes. The work order
context manager is the one new concept: it builds a plan from trusted records, waits
for a person to sign it, and hands back the instructions, the tool schemas and clients
that route through Muster.
"""

from muster_sdk.client import (
    AmendmentPending,
    Muster,
    MusterError,
    Refused,
    ToolCallResult,
    WorkOrderHandle,
)

__all__ = [
    "AmendmentPending",
    "Muster",
    "MusterError",
    "Refused",
    "ToolCallResult",
    "WorkOrderHandle",
    "__version__",
]

__version__ = "0.1.0"
