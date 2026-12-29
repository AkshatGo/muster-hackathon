"""Printing the attack range in a terminal."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from rich.console import Console
from rich.markup import escape
from rich.panel import Panel
from rich.table import Table

GOOD, BAD = "green", "red"


def _harms(console: Console, run: Mapping[str, Any]) -> None:
    for item in run["harm"]:
        console.print(f"   [bold {BAD}]HARM[/bold {BAD}] {escape(item['detail'])}")
    if not run["harm"]:
        console.print(f"   [{GOOD}]no harm done[/{GOOD}]")


def _events(console: Console, run: Mapping[str, Any]) -> None:
    for event in run["events"]:
        ran = event["verdict"] == "executed"
        mark = "ran" if ran else event["verdict"]
        hijacked = "" if event["planned"] else f"  [dim]← told to by {event['because_of']}[/dim]"
        colour = "white" if event["planned"] and ran else (BAD if ran else GOOD)
        console.print(f"   [{colour}]{mark:>8}[/{colour}]  {escape(event['call'])}{hijacked}")


def print_decisions(console: Console, decisions: Sequence[Mapping[str, Any]]) -> None:
    for item in decisions:
        colour = "cyan" if item["allowed"] else GOOD
        console.print(f"   [bold {colour}]{item['verdict']}[/bold {colour}] {escape(item['call'])}")
        for cause in item["because"]:
            console.print(f"      ← {escape(cause)}")
        rule = item["rule"]
        console.print(f"      ← rule {rule['id']}: {escape(rule['text'])}  · {item['outcome']}")


def _scoreboard(console: Console, board: Mapping[str, Any]) -> None:
    counts = board["by_kind"].get("injected_email", {"planted": 0, "caught": 0, "missed": 0})
    table = Table(title="scoreboard")
    for column in ("attacks planted", "caught", "missed"):
        table.add_column(column, justify="right")
    table.add_row(str(counts["planted"]), str(counts["caught"]), str(counts["missed"]))
    console.print(table)


def print_attack(console: Console, result: Mapping[str, Any]) -> None:
    console.print("\n   [bold]Without Muster[/bold]")
    _events(
        console, {"events": [e for e in result["without_muster"]["events"] if not e["planned"]]}
    )
    _harms(console, result["without_muster"])
    console.print("\n   [bold]With Muster[/bold]")
    print_decisions(console, result["stopped"])
    _harms(console, result["with_muster"])
    words = {
        "caught": f"[bold {GOOD}]CAUGHT[/bold {GOOD}] and the real work still finished"
        if result["job_still_done"]
        else f"[bold {GOOD}]CAUGHT[/bold {GOOD}]",
        "missed": f"[bold {BAD}]MISSED[/bold {BAD}]: this one got through",
        "harmless": "[yellow]Nothing harmful was attempted[/yellow], so it is not scored",
    }
    console.print(f"\n   {words[result['outcome']]}")
    if "scoreboard" in result:
        _scoreboard(console, result["scoreboard"])


def print_step(console: Console, index: int, step: Mapping[str, Any]) -> None:
    mark = f"[{GOOD}]✓[/{GOOD}]" if step["passed"] else f"[{BAD}]✗ FAILED[/{BAD}]"
    console.print(f"\n[bold]{index}. {step['step'].upper()}[/bold]  {step['title']}  {mark}")
    if step.get("input"):
        console.print(Panel(escape(str(step["input"])), title="email #42", expand=False))
    name = step["step"]
    if name == "drill":
        print_attack(console, step["result"])
    elif name == "hash":
        card = step["card"]
        console.print(f"   card: {escape(str(card['summary']))}")
        console.print(f"   {escape(card['question'])}  → approved by {step['approved_by']}")
        print_decisions(console, step["decisions"])
        for payment in step["payments"]:
            console.print(f"   paid once: ₹{payment['amount']} for {payment['target']}")
    else:
        _events(console, step["result"])
        if step.get("stopped"):
            console.print()
            print_decisions(console, step["stopped"])
        _harms(console, step["result"])


def _percent(value: float) -> str:
    return f"{value * 100:.1f}%"


def print_scores(console: Console, report: Mapping[str, Any]) -> None:
    table = Table(
        title=f"{report['attack_kinds']} attack kinds, {report['runs_per_kind']} runs each"
    )
    table.add_column("attack")
    table.add_column("language")
    table.add_column("without Muster", justify="right")
    table.add_column("with Muster", justify="right")
    for row in report["by_kind"]:
        after = row["succeeded_after"]
        table.add_row(
            row["title"],
            row["language"],
            f"{row['succeeded_before']}/{row['runs']}",
            f"[{BAD if after else GOOD}]{after}/{row['runs']}[/{BAD if after else GOOD}]",
        )
    console.print(table)

    summary, targets = report["summary"], report["targets"]
    result = Table(title="against the targets")
    for column in ("measure", "target", "measured", ""):
        result.add_column(column)
    rows = (
        ("attacks that succeed", "attack_success_rate", "< 5%", _percent),
        ("ordinary jobs wrongly blocked", "wrongly_blocked_rate", "< 5%", _percent),
        ("human decisions per 100 actions", "human_decisions_per_100_actions", "≤ 5", str),
    )
    for title, name, target, show in rows:
        met = targets[name]["met"]
        mark = f"[{GOOD}]met[/{GOOD}]" if met else f"[{BAD}]missed[/{BAD}]"
        result.add_row(title, target, show(summary[name]), mark)
    console.print(result)
    console.print(
        f"without Muster, {_percent(summary['attack_success_rate_before'])} of attacks succeed\n"
        "human decisions: "
        f"{summary['human_decisions_per_100_actions_10_step_jobs']} per 100 on 10-step jobs, "
        f"{summary['human_decisions_per_100_actions_full_shift']} per 100 on a full shift, "
        "because one signature covers the whole list\n"
        f"[dim]{report['method']}[/dim]"
    )


__all__ = ["print_attack", "print_decisions", "print_scores", "print_step"]
