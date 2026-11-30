import json
import sys
from collections.abc import Mapping
from enum import StrEnum
from typing import Any

from argdantic.errors import ErrorReport, FieldError, InputRejected


class OutputFormat(StrEnum):
    HUMAN = "human"
    JSON = "json"


def resolve_format(flag: str | None, environ: Mapping[str, str]) -> tuple[OutputFormat, InputRejected | None]:
    """
    The output format of a run, and the error for an invalid value seen before the one that wins.

    The flag comes first, then ARGD_FORMAT. A missing or empty value is skipped. The first valid value wins, and
    with none the format is human.
    """
    rejected: InputRejected | None = None
    for value, source in ((flag, "flag"), (environ.get("ARGD_FORMAT"), "env")):
        if not value:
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
        print(data)
    else:
        print(json.dumps(data, indent=2, ensure_ascii=False))


def show_error(report: ErrorReport, output_format: OutputFormat) -> None:
    """Print an error: the JSON document on stdout, or the human text on stderr."""
    if output_format is OutputFormat.JSON:
        print(json.dumps(report.model_dump(mode="json", exclude_none=True)))
    else:
        print("".join(text for text, _ in _error_segments(report)), end="", file=sys.stderr)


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
        details.append(f"got {json.dumps(field_error.received, ensure_ascii=False)}")
    if field_error.source is not None:
        details.append(f"from {field_error.source}")
    suffix = f" ({', '.join(details)})" if details else ""
    segments.append((f"{field_error.message}{suffix}\n", ""))
    return segments
