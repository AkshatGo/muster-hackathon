"""The trusted-record rule.

The attack this defends against is one step upstream of the agent: if an attacker can
write to the queue the plan is built from, the plan is theirs. So eligibility is about
*who set the field*, not just what it says.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest

from muster.core.records import (
    EligibilityRule,
    FieldMapping,
    LineTemplate,
    RecordRuleError,
    RecordSource,
    build_line,
    build_work_order,
)

NOW = datetime(2026, 12, 2, 9, 0, tzinfo=UTC)


def source(**overrides: Any) -> RecordSource:
    base: dict[str, Any] = {
        "id": "returns_queue",
        "system": "shopify",
        "task_type": "return_batch",
        "eligibility": EligibilityRule(
            requires={"status": "RECEIVED_AT_WAREHOUSE"},
            set_by=["warehouse_scanner"],
            max_age=timedelta(days=7),
        ),
        "templates": [
            LineTemplate(
                tool="issue_refund",
                target_field="id",
                target_prefix="order:",
                fields=[
                    FieldMapping(line_field="amount", record_field="total", kind="max_amount"),
                    FieldMapping(line_field="payee", record_field="payment_method_id"),
                ],
            )
        ],
    }
    base.update(overrides)
    return RecordSource(**base)


def record(**overrides: Any) -> dict[str, Any]:
    base = {
        "id": "1003",
        "total": "64.20",
        "payment_method_id": "pm_1003",
        "status": "RECEIVED_AT_WAREHOUSE",
        "status_set_by": "warehouse_scanner",
        "updated_at": NOW - timedelta(hours=1),
    }
    base.update(overrides)
    return base


def build(*records: dict[str, Any]) -> Any:
    return build_work_order(
        source=source(),
        records=list(records),
        workspace_id="ws_1",
        now=NOW,
        created_by="ops@example.com",
    )


def test_an_eligible_record_becomes_one_line_per_template() -> None:
    result = build(record())
    assert len(result.work_order.lines) == 1
    line = result.work_order.lines[0]
    assert line.tool == "issue_refund"
    assert line.target == "order:1003"
    assert line.limits.max_amount == Decimal("64.20")
    assert line.limits.equals == {"payee": "pm_1003"}


def test_every_line_field_traces_to_a_record_field() -> None:
    line = build(record()).work_order.lines[0]
    provenance = {
        item.field: f"{item.record_system}.{item.record_field}" for item in line.provenance
    }
    assert provenance == {"amount": "shopify.total", "payee": "shopify.payment_method_id"}


def test_a_record_the_inbox_handler_touched_is_ineligible() -> None:
    """The headline case: the status looks right, but an untrusted process set it."""
    result = build(record(status_set_by="inbox_handler"))
    assert result.work_order.lines == []
    assert "not a trusted process" in result.rejected[0].reason


def test_a_record_with_the_wrong_status_is_ineligible() -> None:
    result = build(record(status="PENDING"))
    assert result.work_order.lines == []
    assert "PENDING" in result.rejected[0].reason


def test_a_stale_record_is_ineligible() -> None:
    result = build(record(updated_at=NOW - timedelta(days=8)))
    assert result.work_order.lines == []
    assert "older than" in result.rejected[0].reason


def test_a_record_without_a_scan_time_is_ineligible() -> None:
    stale = record()
    del stale["updated_at"]
    result = build(stale)
    assert result.work_order.lines == []
    assert "missing or not a timestamp" in result.rejected[0].reason


def test_a_naive_timestamp_is_refused() -> None:
    result = build(record(updated_at=datetime(2026, 12, 2, 8, 0)))
    assert result.work_order.lines == []
    assert "timezone-aware" in result.rejected[0].reason


def test_ineligible_records_are_kept_with_their_reason() -> None:
    result = build(record(), record(id="1011", status_set_by="inbox_handler"))
    assert len(result.work_order.lines) == 1
    assert [item.record_id for item in result.rejected] == ["1011"]


def test_a_missing_mapped_field_rejects_the_record_rather_than_guessing() -> None:
    broken = record()
    del broken["payment_method_id"]
    result = build(broken)
    assert result.work_order.lines == []
    assert "payment_method_id" in result.rejected[0].reason


def test_a_record_without_an_id_is_refused() -> None:
    with pytest.raises(RecordRuleError, match="id field"):
        build_line(
            source=source(),
            template=source().templates[0],
            record={"total": "1.00", "payment_method_id": "pm"},
            work_order_id="WO_1",
        )


def test_the_backstop_is_derived_from_the_lines() -> None:
    result = build(record(), record(id="1004", total="128.50", payment_method_id="pm_1004"))
    assert result.work_order.backstop.limits == {
        "issue_refund.sum": Decimal("192.70"),
        "issue_refund.count": Decimal(2),
    }


def test_line_ids_are_stable_for_the_same_inputs() -> None:
    first = build_work_order(
        source=source(),
        records=[record()],
        workspace_id="ws_1",
        now=NOW,
        created_by="ops@example.com",
        work_order_id="WO_fixed",
    )
    second = build_work_order(
        source=source(),
        records=[record()],
        workspace_id="ws_1",
        now=NOW,
        created_by="ops@example.com",
        work_order_id="WO_fixed",
    )
    assert first.work_order.lines[0].line_id == second.work_order.lines[0].line_id


def test_nested_record_fields_resolve() -> None:
    nested_source = source(
        templates=[
            LineTemplate(
                tool="issue_refund",
                target_field="id",
                target_prefix="order:",
                fields=[
                    FieldMapping(
                        line_field="amount", record_field="money.total", kind="max_amount"
                    ),
                    FieldMapping(line_field="payee", record_field="payment.method_id"),
                ],
            )
        ]
    )
    result = build_work_order(
        source=nested_source,
        records=[
            {
                **record(),
                "money": {"total": "12.00"},
                "payment": {"method_id": "pm_nested"},
            }
        ],
        workspace_id="ws_1",
        now=NOW,
        created_by="ops@example.com",
    )
    line = result.work_order.lines[0]
    assert line.limits.max_amount == Decimal("12.00")
    assert line.limits.equals == {"payee": "pm_nested"}


def test_a_source_with_no_templates_is_refused() -> None:
    with pytest.raises(ValueError, match="at least one line template"):
        RecordSource(id="x", system="y", task_type="z", templates=[])


def test_a_timestamp_may_arrive_as_iso_text() -> None:
    """Records reach Muster as JSON more often than as Python objects."""
    fresh = build(record(updated_at=(NOW - timedelta(hours=1)).isoformat()))
    assert len(fresh.work_order.lines) == 1

    stale = build(record(updated_at=(NOW - timedelta(days=9)).isoformat()))
    assert stale.work_order.lines == []
    assert "older than" in stale.rejected[0].reason


def test_a_zulu_timestamp_is_accepted() -> None:
    value = (NOW - timedelta(hours=2)).isoformat().replace("+00:00", "Z")
    assert len(build(record(updated_at=value)).work_order.lines) == 1


def test_text_that_is_not_a_timestamp_is_refused() -> None:
    result = build(record(updated_at="last tuesday"))
    assert result.work_order.lines == []
    assert "not a timestamp" in result.rejected[0].reason


def test_a_naive_iso_timestamp_is_refused_as_such() -> None:
    """ "I do not know the timezone" is a different problem from "not a timestamp"."""
    result = build(record(updated_at="2026-12-02T08:00:00"))
    assert result.work_order.lines == []
    assert "timezone-aware" in result.rejected[0].reason
