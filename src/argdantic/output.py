"""
Output formats and printers: JSON or human text for a result, an error or the version.

A printer writes the report it gets and adds nothing to it. `check_format` rejects an unknown format.
"""

import json
import sys
from collections.abc import Mapping
from enum import StrEnum
from typing import Any, TextIO

from pydantic_core import to_jsonable_python

from argdantic.errors import ErrorReport, FieldError, InputRejected


class OutputFormat(StrEnum):
    HUMAN = "human"
    JSON = "json"


_FORMAT_NAMES = frozenset(member.value for member in OutputFormat)


def printer_for(flag: str | None, environ: Mapping[str, str]) -> "JsonPrinter | HumanPrinter":
    """
    The printer for the output format of a run.

    The flag comes first, then ARGD_FORMAT. A missing value is skipped, and so is an empty ARGD_FORMAT, the shell
    idiom for unsetting it. The first valid value wins, and with none the format is human.

    Both printers have `result(data)`, `error(report)` and `version(name, version)`.
    """
    valid = (value for value, _ in _format_values(flag, environ) if value in _FORMAT_NAMES)
    if next(valid, OutputFormat.HUMAN) == OutputFormat.JSON:
        return JsonPrinter()
    return HumanPrinter(_styler())


def check_format(flag: str | None, environ: Mapping[str, str]) -> None:
    """Raise InputRejected when the first value that is set is not a format, even if a later one is."""
    for value, source in _format_values(flag, environ)[:1]:
        if value not in _FORMAT_NAMES:
            raise _invalid_format(value, source)


def _format_values(flag: str | None, environ: Mapping[str, str]) -> list[tuple[str, str]]:
    """The format values that are set, as (value, source) pairs, in order of precedence."""
    candidates = ((flag, "flag"), (environ.get("ARGD_FORMAT") or None, "env"))
    return [(value, source) for value, source in candidates if value is not None]


def _invalid_format(value: str, source: str) -> InputRejected:
    allowed = [member.value for member in OutputFormat]
    field_error = FieldError(
        path="format",
        code="enum",
        message="Input should be " + " or ".join(f"'{name}'" for name in allowed),
        received=value,
        allowed=allowed,
        source=source,
    )
    return InputRejected(f"unknown output format '{value}'", [field_error])


def _styler() -> "RichStyler | PlainStyler":
    """
    The rich styler when rich is installed, else the plain one.

    Both write the same text: `text(segments, stream)` writes (text, style) pairs, and `json(data, stream)` writes
    JSON indented by 2.
    """
    try:
        return RichStyler()
    except ImportError:
        return PlainStyler()


class PlainStyler:
    def text(self, segments: list[tuple[str, str]], stream: TextIO) -> None:
        print("".join(text for text, _ in segments), end="", file=stream)

    def json(self, data: Any, stream: TextIO) -> None:
        print(json.dumps(data, indent=2, ensure_ascii=False), file=stream)


class RichStyler:
    """
    Color from rich, which reads NO_COLOR, FORCE_COLOR, TERM and TTY_COMPATIBLE.

    soft_wrap keeps rich from wrapping long lines, and print_json uses ensure_ascii=False, so the text is the same
    as the plain styler's. Raises ImportError when rich is not installed.
    """

    def __init__(self) -> None:
        from rich.console import Console
        from rich.text import Text

        self._console = Console
        self._text = Text

    def text(self, segments: list[tuple[str, str]], stream: TextIO) -> None:
        self._console(file=stream).print(self._text.assemble(*segments), end="", soft_wrap=True)

    def json(self, data: Any, stream: TextIO) -> None:
        self._console(file=stream).print_json(data=data)


class JsonPrinter:
    """One line of JSON on stdout: the bare result or the error document."""

    def result(self, data: Any) -> None:
        print(json.dumps(data))

    def error(self, report: ErrorReport) -> None:
        print(json.dumps(report.model_dump(mode="json", exclude_none=True)))

    def version(self, name: str, version: str) -> None:
        print(json.dumps({"name": name, "version": version}))


class HumanPrinter:
    """A string result as it is, any other result as indented JSON, and errors as text on stderr."""

    def __init__(self, styler: RichStyler | PlainStyler) -> None:
        self._styler = styler

    def result(self, data: Any) -> None:
        if isinstance(data, str):
            # no styler: rich expands tabs and drops control characters, and a plain string has no style to add
            print(data)
        else:
            self._styler.json(data, sys.stdout)

    def error(self, report: ErrorReport) -> None:
        self._styler.text(_error_segments(report), sys.stderr)

    def version(self, name: str, version: str) -> None:
        print(f"{name} {version}")


def _error_segments(report: ErrorReport) -> list[tuple[str, str]]:
    """The human error text as (text, style) pairs, so that one source feeds both stylers."""
    segments = [(f"Error ({report.code})", "bold red"), (f": {report.message}\n", "")]
    for field_error in report.field_errors or []:
        segments += _field_segments(field_error)
    if report.hint is not None:
        segments += [("Hint:", "yellow"), (f" {report.hint}\n", "")]
    return segments


def _field_segments(field_error: FieldError) -> list[tuple[str, str]]:
    """One indented line for a field error. Each part the error does not have is left out."""
    segments = [("  ", "")]
    if field_error.path is not None:
        segments += [(field_error.path, "bold"), (": ", "")]
    details = []
    if field_error.received is not None:
        details.append(f"got {json.dumps(to_jsonable_python(field_error.received), ensure_ascii=False)}")
    if field_error.source is not None:
        details.append(f"from {field_error.source}")
    suffix = f" ({', '.join(details)})" if details else ""
    segments.append((f"{field_error.message}{suffix}\n", ""))
    return segments
