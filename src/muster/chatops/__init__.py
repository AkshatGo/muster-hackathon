"""Approvals where reviewers already are: Slack and Microsoft Teams.

A card reaches chat through the same outbox as every webhook, so it is queued in the
transaction that created it and retried like any other delivery. A decision made in
Slack goes through exactly the same service call as one made in the console: the same
role check, the same separation of duties, the same drill scoring, the same journal.
"""
