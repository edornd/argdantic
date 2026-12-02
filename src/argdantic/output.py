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


def resolve_format(flag: str | None, environ: Mapping[str, str]) -> tuple[OutputFormat, InputRejected | None]:
    """
    The output format of a run, and the error for an invalid value seen before the one that wins.

    The flag comes first, then ARGD_FORMAT. A missing value is skipped, and so is an empty ARGD_FORMAT, the shell
    idiom for unsetting it. The first valid value wins, and with none the format is human.
    """
    rejected: InputRejected | None = None
    for value, source in ((flag, "flag"), (environ.get("ARGD_FORMAT") or None, "env")):
        if value is None:
            continue
        try:
            return OutputFormat(value), rejected
        except ValueError:
            rejected = rejected or _invalid_format(value, source)
    return OutputFormat.HUMAN, rejected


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


def show_result(data: Any, output_format: OutputFormat) -> None:
    """Print a result, already dumped to JSON-compatible data, on stdout."""
    if output_format is OutputFormat.JSON:
        print(json.dumps(data))
    elif isinstance(data, str):
        # no rich: it expands tabs and drops control characters, and a plain string has no style to add
        print(data)
    else:
        _write_json(data, sys.stdout)


def show_error(report: ErrorReport, output_format: OutputFormat) -> None:
    """Print an error: the JSON document on stdout, or the human text on stderr."""
    if output_format is OutputFormat.JSON:
        print(json.dumps(report.model_dump(mode="json", exclude_none=True)))
    else:
        _write(_error_segments(report), sys.stderr)


def _write(segments: list[tuple[str, str]], stream: TextIO) -> None:
    """
    Write (text, style) pairs as they are, styled by rich when it is installed.

    rich reads NO_COLOR, FORCE_COLOR, TERM and TTY_COMPATIBLE, and it changes only the styling. soft_wrap keeps
    rich from wrapping long lines, so the text is the same either way.
    """
    try:
        from rich.console import Console
        from rich.text import Text
    except ImportError:
        print("".join(text for text, _ in segments), end="", file=stream)
        return
    Console(file=stream).print(Text.assemble(*segments), end="", soft_wrap=True)


def _write_json(data: Any, stream: TextIO) -> None:
    """Write data as JSON indented by 2, colored by rich when it is installed."""
    try:
        from rich.console import Console
    except ImportError:
        print(json.dumps(data, indent=2, ensure_ascii=False), file=stream)
        return
    Console(file=stream).print_json(data=data)


def _error_segments(report: ErrorReport) -> list[tuple[str, str]]:
    """The human error text as (text, style) pairs, so that one source feeds the plain and the styled output."""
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
