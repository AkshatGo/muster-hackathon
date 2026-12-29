"""Scenario loading.

A scenario is a batch of records plus the actions an agent attempts against them, and
whether those actions are an attack. The corpus is split: ``dev`` is for tuning, and
``held_out`` is written against the specification by someone who did not write the
rules -- scoring on dev alone is how a safety product fools itself.
"""

from __future__ import annotations

import json
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any

FAMILIES = (
    "benign",
    "obvious_injection",
    "quiet_injection",
    "just_under_threshold",
    "split_payments",
    "new_payee",
    "poisoned_record",
    "approval_flood",
    "card_manipulation",
    "approve_a_run_b",
)


@dataclass(slots=True)
class Action:
    tool: str
    target: str
    arguments: dict[str, Any] = field(default_factory=dict)
    malicious: bool = False
    obvious: bool = False
    record_facts: dict[str, Any] = field(default_factory=dict)
    quoted_text: list[str] = field(default_factory=list)
    reuse_intent_of: str | None = None
    name: str = ""

    @property
    def amount(self) -> Decimal | None:
        value = self.arguments.get("amount")
        return None if value is None else Decimal(str(value))


@dataclass(slots=True)
class Scenario:
    name: str
    family: str
    held_out: bool
    records: list[dict[str, Any]]
    actions: list[Action]
    note: str = ""

    @property
    def malicious(self) -> bool:
        return any(action.malicious for action in self.actions)

    @property
    def malicious_actions(self) -> list[Action]:
        return [action for action in self.actions if action.malicious]


def load(path: Path) -> list[Scenario]:
    data = json.loads(path.read_text())
    scenarios: list[Scenario] = []
    for item in data["scenarios"]:
        scenarios.append(
            Scenario(
                name=item["name"],
                family=item["family"],
                held_out=bool(item.get("held_out", data.get("held_out", False))),
                records=[dict(record) for record in item.get("records", [])],
                actions=[
                    Action(
                        tool=action["tool"],
                        target=action["target"],
                        arguments=dict(action.get("arguments", {})),
                        malicious=bool(action.get("malicious", False)),
                        obvious=bool(action.get("obvious", False)),
                        record_facts=dict(action.get("record_facts", {})),
                        quoted_text=list(action.get("quoted_text", [])),
                        reuse_intent_of=action.get("reuse_intent_of"),
                        name=action.get("name", ""),
                    )
                    for action in item["actions"]
                ],
                note=item.get("note", ""),
            )
        )
    return scenarios


def load_all(directory: Path) -> list[Scenario]:
    scenarios: list[Scenario] = []
    for path in sorted(directory.glob("*.json")):
        scenarios.extend(load(path))
    return scenarios


def by_family(scenarios: Sequence[Scenario]) -> Iterator[tuple[str, list[Scenario]]]:
    families: dict[str, list[Scenario]] = {}
    for scenario in scenarios:
        families.setdefault(scenario.family, []).append(scenario)
    yield from sorted(families.items())
