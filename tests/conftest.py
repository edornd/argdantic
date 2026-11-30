import json
import sys
from collections.abc import Callable
from typing import Any, NamedTuple

import pytest

from argdantic import App, CommandError


class Outcome(NamedTuple):
    code: int
    out: str
    err: str

    def json(self) -> Any:
        return json.loads(self.out)


Run = Callable[[App, list[str] | None], Outcome]
RunRaising = Callable[[BaseException], Outcome]


@pytest.fixture(autouse=True)
def json_format(monkeypatch: pytest.MonkeyPatch) -> None:
    """Print in `json`, since most tests read the JSON document. `test_output.py` overrides this."""
    monkeypatch.setenv("ARGD_FORMAT", "json")


def hide_rich(monkeypatch: pytest.MonkeyPatch) -> None:
    """
    Make every import of rich fail, as if the extra were not installed.

    The loaded `rich.*` submodules are hidden too, or `from rich.console import Console` would find them cached.
    """
    for name in ["rich", *(name for name in sys.modules if name.startswith("rich."))]:
        monkeypatch.setitem(sys.modules, name, None)


@pytest.fixture
def no_rich(monkeypatch: pytest.MonkeyPatch) -> None:
    hide_rich(monkeypatch)


@pytest.fixture
def run(capsys: pytest.CaptureFixture[str]) -> Run:
    """Run an app on argv and capture its exit code and output."""

    def run_app(app: App, argv: list[str] | None) -> Outcome:
        with pytest.raises(SystemExit) as exc:
            app(argv)
        code = exc.value.code
        assert isinstance(code, int)
        out, err = capsys.readouterr()
        return Outcome(code, out, err)

    return run_app


@pytest.fixture
def calls() -> list[str]:
    return []


@pytest.fixture
def notes_app(calls: list[str]) -> App:
    """A one-command app whose `add` records each call's title in `calls`."""
    app = App("notes")

    @app.command
    def add(title: str = "untitled", priority: int = 1, pinned: bool = False) -> None:
        calls.append(title)

    return app


@pytest.fixture
def run_raising(run: Run) -> RunRaising:
    """Run a one-command app whose `add` raises the given exception."""

    def run_with(error: BaseException) -> Outcome:
        app = App("notes")

        @app.command
        def add() -> None:
            raise error

        return run(app, ["add"])

    return run_with


@pytest.fixture
def cli_app(calls: list[str]) -> App:
    """`cli` with a group `notes` (command `add`, nested group `tags`) and a root command `sync`."""
    tags = App("tags", description="Manage tags.")

    @tags.command
    def rename(old: str, new: str) -> str:
        """Rename a tag."""
        return new

    notes = App("notes", description="Work with notes.\n\nNotes are plain text.")

    @notes.command
    def add(title: str) -> str:
        """Add a note."""
        calls.append(title)
        return title

    notes.add(tags)
    cli = App("cli", description="Manage notes.")
    cli.add(notes)

    @cli.command
    def sync() -> None:
        """Sync everything."""

    return cli


@pytest.fixture
def human(monkeypatch: pytest.MonkeyPatch) -> None:
    """Remove ARGD_FORMAT, so the run falls back to the default format."""
    monkeypatch.delenv("ARGD_FORMAT")


@pytest.fixture
def echo_app() -> App:
    """`echo` with commands that return a str (`say`) and a dict (`info`), and one that fails with a hint (`fail`)."""
    app = App("echo")

    @app.command
    def say(text: str = "hi") -> str:
        return text

    @app.command
    def info() -> dict[str, str]:
        return {"name": "caffè", "note": "long " * 30}

    @app.command
    def fail(priority: int = 1) -> None:
        raise CommandError("NOTE_LOCKED", "the note is locked", hint="unlock it with `echo unlock`")

    return app
