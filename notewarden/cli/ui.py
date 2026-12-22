"""Small terminal helpers built on rich."""

from __future__ import annotations

import getpass
from collections.abc import Iterator
from contextlib import contextmanager

from rich.console import Console
from rich.markup import escape
from rich.panel import Panel
from rich.progress import BarColumn, MofNCompleteColumn, Progress, TextColumn, TimeRemainingColumn
from rich.prompt import Confirm, Prompt
from rich.table import Table

console = Console()

ICON = {"ok": "[green]✔[/]", "warn": "[yellow]![/]", "fail": "[red]✘[/]", "info": "[blue]i[/]"}


def title(text: str, sub: str = "") -> None:
    console.print()
    console.print(Panel.fit(f"[bold]{text}[/]" + (f"\n[dim]{sub}[/]" if sub else ""), border_style="cyan"))


def explain(text: str) -> None:
    console.print(f"[dim]{escape(text)}[/]")


def ok(text: str) -> None:
    console.print(f"[green]✔[/] {text}")


def warn(text: str) -> None:
    console.print(f"[yellow]![/] {text}")


def fail(text: str) -> None:
    console.print(f"[red]✘[/] {text}")


def ask(question: str, default: bool = True) -> bool:
    return Confirm.ask(escape(question), default=default, console=console)


def choose(question: str, choices: list[str], default: str | None = None) -> str:
    # Questions that already spell out the letters ("[y]es / [s]kip") don't repeat them.
    return Prompt.ask(escape(question), choices=choices, default=default, console=console,
                      show_choices="[" not in question)


def text(question: str, default: str = "") -> str:
    return Prompt.ask(escape(question), default=default or None, console=console) or ""


def password(prompt: str = "KeePassXC master password (not stored)") -> str:
    return getpass.getpass(f"{prompt}: ")


def wait(prompt: str = "Press Enter to continue") -> None:
    console.input(f"[cyan]{prompt}[/] ")


def table(columns: list[str], rows: list[list[str]]) -> None:
    t = Table(*columns, header_style="bold", box=None, pad_edge=False)
    for r in rows:
        t.add_row(*r)
    console.print(t)


@contextmanager
def busy(label: str) -> Iterator:
    """A spinner with elapsed time, for one long wait that has no count (such as a model call)."""
    from time import monotonic

    start = monotonic()
    with console.status(f"  {label}") as st:
        yield lambda: st.update(f"  {label} ({int(monotonic() - start)}s)")
    console.print(f"  [green]✓[/] {label} done in {int(monotonic() - start)}s")


@contextmanager
def progress(label: str, total: int | None) -> Iterator:
    with Progress(TextColumn("  {task.description}"), BarColumn(), MofNCompleteColumn(), TimeRemainingColumn(),
                  console=console, transient=False) as p:
        task = p.add_task(label, total=total)
        yield lambda i: p.update(task, completed=i)
