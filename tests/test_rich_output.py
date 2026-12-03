import importlib.metadata
import json
import re

import pytest
from conftest import Outcome, Run, hide_rich

from argdantic import App

_ESCAPE_CODE = re.compile(r"\x1b\[[0-9;]*m")


def _plain(outcome: Outcome) -> Outcome:
    """The outcome with the terminal escape codes removed."""
    return outcome._replace(out=_ESCAPE_CODE.sub("", outcome.out), err=_ESCAPE_CODE.sub("", outcome.err))


_RICH_CASES = [
    ["info"],
    ["say", "--text", "done 42 [bold]x[/bold] :smile: " + "long " * 30],
    ["say", "--text", "a\tb\r"],
    ["fail"],
    ["fail", "--priority", "x", "extra"],
]


@pytest.mark.usefixtures("human")
@pytest.mark.parametrize("argv", _RICH_CASES)
def test_rich_text_equals_plain_text(run: Run, echo_app: App, monkeypatch: pytest.MonkeyPatch, argv: list[str]) -> None:
    monkeypatch.setenv("FORCE_COLOR", "1")

    styled = run(echo_app, argv)
    hide_rich(monkeypatch)
    plain = run(echo_app, argv)

    assert _plain(styled) == plain


@pytest.mark.usefixtures("human")
@pytest.mark.parametrize("argv", [["info"], ["fail"]])
def test_rich_styles_results_and_errors(
    run: Run, echo_app: App, monkeypatch: pytest.MonkeyPatch, argv: list[str]
) -> None:
    monkeypatch.setenv("FORCE_COLOR", "1")

    outcome = run(echo_app, argv)

    assert "\x1b[" in outcome.out + outcome.err


@pytest.mark.usefixtures("human")
@pytest.mark.parametrize("env", [{"NO_COLOR": "1"}, {"FORCE_COLOR": "1"}, {"TERM": "dumb"}, {"TTY_COMPATIBLE": "1"}])
@pytest.mark.parametrize("prefix", [[], ["--json"]])
@pytest.mark.parametrize("argv", _RICH_CASES)
def test_styling_variables_never_change_the_format(
    run: Run,
    echo_app: App,
    monkeypatch: pytest.MonkeyPatch,
    env: dict[str, str],
    prefix: list[str],
    argv: list[str],
) -> None:
    baseline = run(echo_app, [*prefix, *argv])
    for name, value in env.items():
        monkeypatch.setenv(name, value)

    outcome = run(echo_app, [*prefix, *argv])

    assert _plain(outcome) == _plain(baseline)


def test_json_output_has_no_escape_codes(run: Run, echo_app: App, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FORCE_COLOR", "1")

    outcome = run(echo_app, ["info"])

    assert outcome == (0, json.dumps({"name": "caffè", "note": "long " * 30}) + "\n", "")


def test_rich_is_not_a_core_dependency() -> None:
    requirements = importlib.metadata.requires("argdantic") or []

    rich = [requirement for requirement in requirements if requirement.startswith("rich")]

    assert rich
    assert all("extra == 'rich'" in requirement for requirement in rich)
