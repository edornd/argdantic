import json
from pathlib import Path

import pytest
from conftest import Run
from pydantic import BaseModel, model_validator

from argdantic import App, CommandError

# the exact text must not depend on whether rich is installed; test_rich_output.py covers rich
pytestmark = pytest.mark.usefixtures("no_rich")


@pytest.mark.usefixtures("human")
def test_default_format_is_human(run: Run, echo_app: App) -> None:
    outcome = run(echo_app, ["say", "--text", "done"])

    assert outcome == (0, "done\n", "")


def test_env_selects_json(run: Run, echo_app: App) -> None:
    outcome = run(echo_app, ["say", "--text", "done"])

    assert outcome == (0, '"done"\n', "")


def test_flag_beats_env(run: Run, echo_app: App) -> None:
    outcome = run(echo_app, ["--format", "human", "say", "--text", "done"])

    assert outcome == (0, "done\n", "")


@pytest.mark.usefixtures("human")
def test_json_flag_equals_format_json(run: Run, echo_app: App) -> None:
    by_alias = run(echo_app, ["--json", "say", "--text", "done"])
    by_format = run(echo_app, ["--format", "json", "say", "--text", "done"])

    assert by_alias == by_format == (0, '"done"\n', "")


def test_empty_env_counts_as_unset(run: Run, echo_app: App, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ARGD_FORMAT", "")

    outcome = run(echo_app, ["say", "--text", "done"])

    assert outcome == (0, "done\n", "")


@pytest.mark.parametrize("argv", [["--format", "xml"], ["--format=xml"]])
def test_invalid_format_falls_through_to_json(run: Run, echo_app: App, argv: list[str]) -> None:
    outcome = run(echo_app, [*argv, "say"])

    assert outcome.code == 2
    assert outcome.json() == {
        "code": "VALIDATION_ERROR",
        "message": "unknown output format 'xml'",
        "retryable": False,
        "field_errors": [
            {
                "path": "format",
                "code": "enum",
                "message": "Input should be 'human' or 'json'",
                "received": "xml",
                "allowed": ["human", "json"],
                "source": "flag",
            }
        ],
    }


@pytest.mark.parametrize(
    ("argv", "env", "source"),
    [
        (["--format", "xml"], None, "flag"),
        ([], "xml", "env"),
        (["--format", "yaml"], "xml", "flag"),
    ],
)
def test_invalid_format_falls_through_to_human(
    run: Run, echo_app: App, monkeypatch: pytest.MonkeyPatch, argv: list[str], env: str | None, source: str
) -> None:
    if env is None:
        monkeypatch.delenv("ARGD_FORMAT")
    else:
        monkeypatch.setenv("ARGD_FORMAT", env)
    received = argv[1] if argv else env

    outcome = run(echo_app, [*argv, "say"])

    assert outcome == (
        2,
        "",
        f"Error (VALIDATION_ERROR): unknown output format '{received}'\n"
        f"  format: Input should be 'human' or 'json' (got \"{received}\", from {source})\n",
    )


def test_empty_format_flag_is_invalid(run: Run, echo_app: App) -> None:
    outcome = run(echo_app, ["--format=", "say"])

    field_error = outcome.json()["field_errors"][0]
    assert outcome.code == 2
    assert (field_error["path"], field_error["received"], field_error["source"]) == ("format", "", "flag")


def test_invalid_format_stops_the_command(run: Run, notes_app: App, calls: list[str]) -> None:
    outcome = run(notes_app, ["--format", "xml", "add"])

    assert outcome.code == 2
    assert calls == []


def test_bare_format_flag_is_missing_value(run: Run, echo_app: App) -> None:
    outcome = run(echo_app, ["--format"])

    assert outcome.code == 2
    assert outcome.json()["field_errors"] == [
        {
            "path": "format",
            "code": "missing_value",
            "message": "a value is required",
            "received": "--format",
            "source": "flag",
        }
    ]


@pytest.mark.usefixtures("human")
def test_json_flag_formats_command_not_found(run: Run, cli_app: App) -> None:
    outcome = run(cli_app, ["--json", "bogus"])

    assert outcome.code == 2
    assert outcome.json()["code"] == "COMMAND_NOT_FOUND"
    assert outcome.err == ""


@pytest.mark.usefixtures("human")
def test_json_flag_formats_a_subparser_error(run: Run, cli_app: App) -> None:
    outcome = run(cli_app, ["--json", "notes", "add", "--title"])

    assert outcome.code == 2
    assert outcome.json()["field_errors"][0]["code"] == "missing_value"
    assert outcome.err == ""


@pytest.mark.usefixtures("human")
def test_command_may_define_its_own_format_flag(run: Run) -> None:
    app = App("conv")

    @app.command
    def convert(format: str) -> str:
        return format

    outcome = run(app, ["--json", "convert", "--format", "xml"])

    assert outcome == (0, '"xml"\n', "")


@pytest.mark.usefixtures("human")
def test_ai_agent_keeps_human(run: Run, echo_app: App, monkeypatch: pytest.MonkeyPatch) -> None:
    # the run captures stdout, so it is not a TTY either
    monkeypatch.setenv("AI_AGENT", "1")

    outcome = run(echo_app, ["say", "--text", "done"])

    assert outcome == (0, "done\n", "")


@pytest.mark.usefixtures("human")
def test_human_prints_a_non_str_result_as_indented_json(run: Run, echo_app: App) -> None:
    outcome = run(echo_app, ["info"])

    assert outcome == (0, json.dumps({"name": "caffè", "note": "long " * 30}, indent=2, ensure_ascii=False) + "\n", "")
    assert "caffè" in outcome.out


@pytest.mark.usefixtures("human")
def test_human_error_goes_to_stderr_on_several_lines(run: Run, notes_app: App) -> None:
    outcome = run(notes_app, ["add", "--priority", "x", "extra"])

    assert outcome == (
        2,
        "",
        "Error (VALIDATION_ERROR): invalid input\n"
        '  unexpected argument extra (got "extra", from positional)\n'
        '  priority: Input should be a valid integer, unable to parse string as an integer (got "x", from flag)\n',
    )


@pytest.mark.usefixtures("human")
def test_human_error_ends_with_the_hint(run: Run) -> None:
    app = App("notes")

    @app.command
    def edit() -> None:
        raise CommandError("NOTE_LOCKED", "the note is locked", hint="unlock it with `notes unlock`")

    outcome = run(app, ["edit"])

    assert outcome == (1, "", "Error (NOTE_LOCKED): the note is locked\nHint: unlock it with `notes unlock`\n")


@pytest.mark.usefixtures("human")
def test_human_error_shows_the_closest_flag(run: Run, notes_app: App) -> None:
    outcome = run(notes_app, ["add", "--prio", "2"])

    assert outcome == (
        2,
        "",
        "Error (VALIDATION_ERROR): invalid input\n"
        '  prio: unknown flag --prio (got "--prio", from flag)\n'
        "Hint: did you mean --priority?\n",
    )


@pytest.mark.usefixtures("human")
def test_human_error_shows_the_placement_hint(run: Run, notes_app: App) -> None:
    outcome = run(notes_app, ["add", "--json"])

    assert outcome == (
        2,
        "",
        "Error (VALIDATION_ERROR): invalid input\n"
        '  json: unknown flag --json (got "--json", from flag)\n'
        "Hint: put --json before the command\n",
    )


@pytest.mark.usefixtures("human")
def test_human_field_line_drops_missing_parts(run: Run, notes_app: App) -> None:
    outcome = run(notes_app, [])

    assert outcome == (
        2,
        "",
        "Error (COMMAND_NOT_FOUND): a command is required in 'notes'\n  command: a command is required\n",
    )


@pytest.mark.usefixtures("human")
def test_human_field_line_shows_a_received_value_that_is_not_json(run: Run) -> None:
    class Config(BaseModel):
        out: Path = Path("runs")
        epochs: int = 3

        @model_validator(mode="after")
        def check(self) -> "Config":
            if self.epochs > 10:
                raise ValueError("too many epochs")
            return self

    app = App("ml")

    @app.command
    def train(setup: Config = Config()) -> None:  # noqa: B008
        pass

    outcome = run(app, ["train", "--setup.epochs", "20"])

    assert outcome == (
        2,
        "",
        "Error (VALIDATION_ERROR): invalid input\n"
        '  setup: Value error, too many epochs (got {"out": "runs", "epochs": "20"}, from flag)\n',
    )


def test_unknown_error_is_human_text(run: Run, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ARGD_FORMAT")
    app = App("notes")

    @app.command
    def add() -> None:
        raise RuntimeError("disk full")

    outcome = run(app, ["add"])

    assert outcome == (1, "", "Error (UNKNOWN): disk full\n")


def _versioned_app(calls: list[str]) -> App:
    """`cli` at version 1.2.3, with a group `notes` (command `add`, which records each call) at version 9.9."""
    notes = App("notes", version="9.9")

    @notes.command
    def add(title: str = "untitled") -> str:
        calls.append(title)
        return title

    app = App("cli", version="1.2.3")
    app.add(notes)
    return app


@pytest.mark.usefixtures("human")
def test_version_flag_prints_name_and_version(run: Run, calls: list[str]) -> None:
    outcome = run(_versioned_app(calls), ["--version"])

    assert outcome == (0, "cli 1.2.3\n", "")


@pytest.mark.parametrize("argv", [["--json", "--version"], ["--version", "--format", "json"]])
@pytest.mark.usefixtures("human")
def test_version_flag_prints_json(run: Run, calls: list[str], argv: list[str]) -> None:
    outcome = run(_versioned_app(calls), argv)

    assert outcome.code == 0
    assert outcome.json() == {"name": "cli", "version": "1.2.3"}


def test_version_flag_reads_the_format_from_env(run: Run, calls: list[str]) -> None:
    outcome = run(_versioned_app(calls), ["--version"])

    assert outcome == (0, '{"name": "cli", "version": "1.2.3"}\n', "")


def test_version_flag_does_not_run_the_command(run: Run, calls: list[str]) -> None:
    outcome = run(_versioned_app(calls), ["--version", "notes", "add", "--title", "milk", "--bogus"])

    assert outcome.code == 0
    assert outcome.json() == {"name": "cli", "version": "1.2.3"}
    assert calls == []


@pytest.mark.usefixtures("human")
def test_version_flag_with_an_invalid_format_is_rejected(run: Run, calls: list[str]) -> None:
    outcome = run(_versioned_app(calls), ["--version", "--format", "xml"])

    assert outcome.code == 2
    assert outcome.out == ""


def test_version_flag_needs_no_command(run: Run, calls: list[str]) -> None:
    outcome = run(_versioned_app(calls), ["--version", "notes"])

    assert outcome == (0, '{"name": "cli", "version": "1.2.3"}\n', "")


def test_unknown_command_wins_over_the_version_flag(run: Run, calls: list[str]) -> None:
    outcome = run(_versioned_app(calls), ["--version", "notes", "nope"])

    assert (outcome.code, outcome.json()["code"]) == (2, "COMMAND_NOT_FOUND")


def test_app_without_version_has_no_version_flag(run: Run, echo_app: App) -> None:
    outcome = run(echo_app, ["--version", "say"])

    assert outcome.code == 2
    assert outcome.json()["field_errors"][0]["code"] == "unknown_flag"
    assert outcome.json()["hint"] == "run the command with --help to list its flags"


def test_mounted_app_version_adds_no_flag(run: Run, calls: list[str]) -> None:
    outcome = run(_versioned_app(calls), ["notes", "--version", "add"])

    assert outcome.code == 2
    assert outcome.json()["hint"] == "put --version before the command"
    assert calls == []


def test_version_flag_after_the_command_gets_a_hint(run: Run, calls: list[str]) -> None:
    outcome = run(_versioned_app(calls), ["notes", "add", "--version"])

    assert outcome.code == 2
    assert outcome.json()["hint"] == "put --version before the command"
    assert calls == []
