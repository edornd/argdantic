"""
Error types, and the mapping from pydantic and argparse problems to an `ErrorReport`.

`output` prints the reports. This module prints only the `ARGD_DEBUG` traceback, in `report_for`.
"""

import dataclasses
import difflib
import enum
import os
import re
import sys
import traceback
import typing
from collections.abc import Collection, Mapping
from types import NoneType
from typing import Any, ForwardRef, Self, get_args, get_origin

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    RootModel,
    Secret,
    SecretBytes,
    SecretStr,
    TypeAdapter,
    ValidationError,
    field_validator,
)
from pydantic_core import ErrorDetails
from pydantic_settings import SettingsError
from typing_extensions import is_typeddict
from typing_inspection import typing_objects
from typing_inspection.introspection import AnnotationSource, get_literal_values, inspect_annotation, is_union_origin

_NEGATIVE_NUMBER = re.compile(r"-\.?\d")


class ExitCode(enum.IntEnum):
    OK = 0
    FAILED = 1
    REJECTED = 2


class FieldError(BaseModel):
    """One problem with one input value."""

    model_config = ConfigDict(frozen=True)

    path: str | None = None
    code: str
    message: str
    expected: str | None = None
    received: Any = None
    allowed: list[Any] | None = None
    source: str | None = None


class ErrorReport(BaseModel):
    """A failed run: the error object plus the exit code that goes with it."""

    model_config = ConfigDict(frozen=True)

    code: str = Field(pattern=r"^[A-Z][A-Z0-9]*(_[A-Z0-9]+)*$")
    message: str
    retryable: bool = False
    hint: str | None = None
    field_errors: list[FieldError] | None = None
    exit_code: int = Field(exclude=True)

    @field_validator("message")
    @classmethod
    def _first_line(cls, message: str) -> str:
        return message.strip().partition("\n")[0]


class CommandError(Exception):
    """
    A failure the command reports on purpose, rendered with its own code instead of UNKNOWN.

    Args:
        code: a stable SCREAMING_CASE name that programs match on.
        message: one short line for the reader. Only the first line is shown.
        retryable: whether the same call may succeed if tried again.
        hint: what the caller can do about it.
        exit_code: the process exit code. 0 and 2 are reserved for success and rejected input.
    """

    def __init__(
        self,
        code: str,
        message: str,
        *,
        retryable: bool = False,
        hint: str | None = None,
        exit_code: int = ExitCode.FAILED,
    ) -> None:
        if exit_code in (ExitCode.OK, ExitCode.REJECTED):
            raise ValueError(f"exit code {exit_code} is reserved for success and rejected input")
        super().__init__(message)
        self.report = ErrorReport(code=code, message=message, retryable=retryable, hint=hint, exit_code=exit_code)


class InputRejected(Exception):
    """Raised inside a run when the input is rejected, before the command is called."""

    def __init__(
        self,
        message: str,
        field_errors: list[FieldError] | None = None,
        *,
        code: str = "VALIDATION_ERROR",
        hint: str | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.field_errors = field_errors or None
        self.code = code
        self.hint = hint

    @classmethod
    def command_not_found(cls, level: str, allowed: list[str], token: str | None = None) -> Self:
        """An unknown command `token`, or a missing one when it is None, in the group `level`, such as "cli notes"."""
        code, message, field_message = (
            ("missing", f"a command is required in '{level}'", "a command is required")
            if token is None
            else ("unknown_command", f"unknown command '{token}' in '{level}'", f"unknown command {token}")
        )
        field_error = FieldError(
            path="command",
            code=code,
            message=field_message,
            received=token,
            allowed=allowed,
            source=None if token is None else "positional",
        )
        return cls(message, [field_error], code="COMMAND_NOT_FOUND")

    @classmethod
    def missing_value(cls, path: str, flag: str) -> Self:
        """A value flag given with no value, such as a bare `--title`."""
        field_error = FieldError(
            path=path,
            code="missing_value",
            message="a value is required",
            received=flag,
            source="flag",
        )
        return cls(f"{flag} needs a value", [field_error])

    @classmethod
    def from_parse(
        cls,
        model: type[BaseModel],
        leftovers: list[str],
        valid_flags: list[str],
        error: ValidationError | SettingsError | None = None,
        *,
        flat: frozenset[str],
        positionals: frozenset[str],
        global_flags: Collection[str],
    ) -> Self:
        """
        Every problem with a command's input as one rejection: leftover tokens first, then pydantic's errors.

        Args:
            valid_flags: the flags of the command.
            flat: the Flat parameters, whose name the error paths leave out.
            positionals: the positional parameters, whose errors get `source="positional"`.
            global_flags: the flags of the root parser, which go before the command.
        """
        field_errors = _leftover_errors(leftovers, valid_flags)
        unknown = list(dict.fromkeys(str(error.received) for error in field_errors if error.code == "unknown_flag"))
        misspelled = [flag for flag in unknown if flag not in valid_flags and flag not in global_flags]
        hints = (_placement_hint(unknown, valid_flags, global_flags), _suggestion_hint(misspelled, valid_flags))
        hint = "; ".join(hint for hint in hints if hint) or None
        if isinstance(error, SettingsError):
            # pydantic-settings names the field only in the message of a malformed JSON value
            return cls(str(error), field_errors, hint=hint)
        if error is not None:
            field_errors += [_field_error(model, item, flat, positionals) for item in error.errors()]
        return cls("invalid input", field_errors, hint=hint)

    @property
    def report(self) -> ErrorReport:
        return ErrorReport(
            code=self.code,
            message=self.message,
            hint=self.hint,
            field_errors=self.field_errors,
            exit_code=ExitCode.REJECTED,
        )


def _field_error(
    model: type[BaseModel],
    error: ErrorDetails,
    flat: frozenset[str],
    positionals: frozenset[str],
) -> FieldError:
    loc = error["loc"]
    path = _dotted(loc[1:] if loc and loc[0] in flat else loc)
    if error["type"] == "missing":
        # here input is the full parent input, not a value for this field
        return FieldError(path=path, code="missing", message=error["msg"])
    annotations = _annotations_at(model, loc)
    hidden = any(annotation is None or _holds_secret(annotation) for annotation in annotations)
    allowed = [choice for annotation in annotations if annotation is not None for choice in _choices(annotation)]
    return FieldError(
        path=path,
        code=error["type"],
        message=error["msg"],
        expected=error.get("ctx", {}).get("expected"),
        received=None if hidden else error["input"],
        allowed=allowed or None,
        source="positional" if loc and loc[0] in positionals else "flag",
    )


def _dotted(loc: tuple[int | str, ...]) -> str:
    return ".".join(str(part) for part in loc)


def _bare(annotation: Any) -> Any:
    """
    The type an annotation names, without `Annotated`, type aliases, qualifiers or a root model wrapper.

    A root model is unwrapped, because `loc` skips `root`.
    """
    inspected = inspect_annotation(annotation, annotation_source=AnnotationSource.ANY, unpack_type_aliases="eager")
    annotation = inspected.type
    if isinstance(annotation, type) and issubclass(annotation, RootModel):
        return _bare(annotation.model_fields["root"].annotation)
    return annotation


def _annotations_at(annotation: Any, loc: tuple[int | str, ...]) -> list[Any]:
    """
    Every annotation the input at `loc` can have. None marks a step the walk can't follow: callers hide it.

    `X | None` puts no member tag in `loc`. Other unions put a member tag first: the class name of a model, or a
    name only pydantic-core knows, such as a discriminator value or `list[int]`. A tag that names no member makes
    the walk follow every member.
    """
    annotation = _bare(annotation)
    origin, args = get_origin(annotation), get_args(annotation)
    if is_union_origin(origin):
        members = [member for member in args if member is not NoneType]
        if len(members) == 1:
            return _annotations_at(members[0], loc)
        if loc:
            named = [member for member in members if getattr(_bare(member), "__name__", None) == loc[0]]
            return [found for member in named or members for found in _annotations_at(member, loc[1:])]
    if not loc:
        return [annotation]
    part, rest = loc[0], loc[1:]
    if (fields := _fields(annotation)) is not None:
        child = fields.get(part)
    elif origin is tuple and args[-1:] == (Ellipsis,):
        child = args[0]
    elif origin is tuple:
        child = args[part] if isinstance(part, int) and 0 <= part < len(args) else None
    elif isinstance(origin, type) and issubclass(origin, Mapping) and len(args) == 2:
        child = args[1]
    elif isinstance(origin, type) and issubclass(origin, Collection) and len(args) == 1:
        child = args[0]
    else:
        child = None
    return [None] if child is None else _annotations_at(child, rest)


def _fields(annotation: Any) -> dict[int | str, Any] | None:
    """The annotation behind each key `loc` can use in a model, dataclass, TypedDict or NamedTuple; None otherwise."""
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        by_name: dict[int | str, Any] = {name: field.annotation for name, field in annotation.model_fields.items()}
        # pydantic reports the alias, so an alias wins over a field with the same name
        return by_name | {
            field.validation_alias: field.annotation
            for field in annotation.model_fields.values()
            if isinstance(field.validation_alias, str)
        }
    if dataclasses.is_dataclass(annotation) or is_typeddict(annotation):
        return {**typing.get_type_hints(annotation, include_extras=True)}
    if typing_objects.is_namedtuple(annotation):
        hints: dict[int | str, Any] = {**typing.get_type_hints(annotation, include_extras=True)}
        # loc names a NamedTuple field by name or by position, as the input does
        return hints | dict(enumerate(hints.values()))
    return None


def _choices(annotation: Any) -> list[Any]:
    """The `Literal` values and enum member values an annotation accepts, through unions."""
    annotation = _bare(annotation)
    if typing_objects.is_literal(get_origin(annotation)):
        values = get_literal_values(annotation, unpack_type_aliases="eager")
        return [value.value if isinstance(value, enum.Enum) else value for value in values]
    if isinstance(annotation, type) and issubclass(annotation, enum.Enum):
        return [member.value for member in annotation]
    if is_union_origin(get_origin(annotation)):
        return [choice for member in get_args(annotation) for choice in _choices(member)]
    return []


def _holds_secret(annotation: Any, seen: frozenset[int] = frozenset()) -> bool:
    """Whether a value of this type is or contains a secret, since an error on a container echoes all of it."""
    if id(annotation) in seen:
        # a recursive type: the outer call checks all that it holds
        return False
    seen |= {id(annotation)}
    annotation = _bare(annotation)
    if typing_objects.is_literal(get_origin(annotation)):
        # the arguments are values, and a string value is not a forward reference
        return False
    if isinstance(annotation, str | ForwardRef) or typing_objects.is_typealiastype(annotation):
        # the walk cannot evaluate this forward reference, and it can name a secret
        return True
    if isinstance(annotation, type) and issubclass(annotation, SecretStr | SecretBytes | Secret):
        return True
    if get_origin(annotation) is Secret:
        return True
    if (fields := _fields(annotation)) is not None:
        return any(_holds_secret(field, seen) for field in fields.values())
    return any(_holds_secret(arg, seen) for arg in get_args(annotation))


def _looks_like_flag(token: str) -> bool:
    """Whether a token is a flag. "-1" and "-.5" are numbers, "-" means stdin and "--" ends the flags."""
    return token.startswith("-") and token not in ("-", "--") and not _NEGATIVE_NUMBER.match(token)


def _leftover_errors(tokens: list[str], valid_flags: list[str]) -> list[FieldError]:
    """
    Field errors for the tokens argparse could not place.

    A non-flag token right after an unknown flag is taken as that flag's value and not reported again.
    """
    errors: list[FieldError] = []
    previous_was_bare_flag = False
    for token in tokens:
        if _looks_like_flag(token):
            flag, has_value, _ = token.partition("=")
            errors.append(
                FieldError(
                    path=flag.lstrip("-").replace("-", "_"),
                    code="unknown_flag",
                    message=f"unknown flag {flag}",
                    received=flag,
                    allowed=valid_flags,
                    source="flag",
                )
            )
            previous_was_bare_flag = not has_value
            continue
        if not previous_was_bare_flag:
            errors.append(
                FieldError(
                    code="unexpected_argument",
                    message=f"unexpected argument {token}",
                    received=token,
                    source="positional",
                )
            )
        previous_was_bare_flag = False
    return errors


def _placement_hint(unknown: list[str], command_flags: Collection[str], global_flags: Collection[str]) -> str | None:
    """
    Where to put the unknown flags that belong to another parser, or None when there are none.

    argparse leaves a flag over only when the parser that knows it does not see it: the root parser reads its flags
    before the command, and the command reads its flags after it. So a leftover global flag came after the command,
    and a leftover command flag came before it.
    """
    places = [
        (", ".join(misplaced), place)
        for known, place in ((global_flags, "before"), (command_flags, "after"))
        if (misplaced := [flag for flag in unknown if flag in known])
    ]
    return "; ".join(f"put {names} {place} the command" for names, place in places) or None


_MAX_SUGGESTIONS = 3


def _suggestion_hint(unknown: list[str], valid_flags: Collection[str]) -> str | None:
    """
    The valid flags close to each unknown flag, or a pointer to `--help` when none is close.

    The last dotted part comes first, since a nested flag such as `--optim.lr` is too far from `--lr` as a string.
    """
    if not unknown:
        return None
    found = [(flag, matches) for flag in unknown if (matches := _closest_flags(flag, valid_flags))]
    if not found:
        return "run the command with --help to list its flags"
    if len(unknown) == 1:
        return f"did you mean {_either(found[0][1])}?"
    return "; ".join(f"for {flag}, did you mean {_either(matches)}?" for flag, matches in found)


def _closest_flags(flag: str, valid_flags: Collection[str]) -> list[str]:
    """The valid flags with the same last dotted part as `flag`, else its close matches. `_` counts as `-`."""
    flag = flag.replace("_", "-")
    same_last = [valid for valid in valid_flags if _last_part(valid) == _last_part(flag)]
    return (same_last or difflib.get_close_matches(flag, valid_flags))[:_MAX_SUGGESTIONS]


def _last_part(flag: str) -> str:
    return flag.lstrip("-").rsplit(".", 1)[-1]


def _either(flags: list[str]) -> str:
    """`--a`, `--a or --b`, `--a, --b or --c`."""
    return flags[0] if len(flags) == 1 else f"{', '.join(flags[:-1])} or {flags[-1]}"


def report_for(error: Exception) -> ErrorReport:
    """
    The error report for `error`.

    `InputRejected` and `CommandError` carry their own report. Anything else is UNKNOWN, and its traceback goes to
    stderr when ARGD_DEBUG is on.
    """
    match error:
        case InputRejected() | CommandError():
            return error.report
        case _:
            if _debug_enabled():
                traceback.print_exception(error, file=sys.stderr)
            message = str(error).strip() or type(error).__name__
            return ErrorReport(code="UNKNOWN", message=message, exit_code=ExitCode.FAILED)


def _debug_enabled() -> bool:
    """Whether ARGD_DEBUG is on. A value that does not parse as a bool counts as off."""
    try:
        return TypeAdapter(bool).validate_python(os.environ.get("ARGD_DEBUG", ""))
    except ValidationError:
        return False
