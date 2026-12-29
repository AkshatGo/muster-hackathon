"""Signed callbacks, delivered through an outbox.

Queued is not delivered: every attempt is recorded with its error and its next try, so
a customer whose endpoint was down for an hour can see exactly what is outstanding.
"""

from muster.webhooks.emitter import EventEmitter, WebhookEvent, sign_payload

__all__ = ["EventEmitter", "WebhookEvent", "sign_payload"]
