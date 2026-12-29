"""
Commands: registration, the argparse tree and the run.

`App.command` turns a function signature into a `CommandSpec`. `App.__call__` builds the argparse tree, parses argv
with pydantic-settings, validates the input with pydantic, calls the command and prints its result or error. Output
formats belong to `output`, and error reports to `errors`.
"""

import argparse
import functools
import inspect
import os
import re
import types
from collections.abc import Callable, Collection, Generator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from enum import Enum
from typing import Annotated, Any, NoReturn, TypeVar, Union, get_args, get_origin, overload

from pydantic import AliasChoices, AliasPath, BaseModel, Field, TypeAdapter, ValidationError, create_model
from pydantic.fields import FieldInfo
from pydantic_core import PydanticUndefined
from pydantic_settings import (
    BaseSettings,
    CliPositionalArg,
    CliSettingsSource,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
    SettingsError,
)

from argdantic.docstrings import parse_docstring
from argdantic.errors import ExitCode, InputRejected, report_for
from argdantic.output import HumanPrinter, JsonPrinter, OutputFormat, check_format, printer_for

F = TypeVar("F", bound=Callable[..., Any])
T = TypeVar("T")


class FlatMarker:
    """Marks a model parameter whose fields become top-level flags."""


Flat = Annotated[T, FlatMarker()]
Arg = CliPositionalArg
_POSITIONAL = CliPositionalArg.__metadata__[0]
# flag names the framework has or will have on every command, after kebab case
_RESERVED = frozenset({"config", "dry-run", "yes", "filter-output", "help", "h", "schema", "all"})
# the help text pydantic-settings writes for a model parameter whose default is None
_UNDEFINED_DEFAULT = re.compile(r"\A(default: \S+) \(undefined\)$", re.MULTILINE)
_IFDEF_REQUIRED = "(ifdef: required)"


class InputModel(BaseSettings):
    """Base for the input model argdantic builds from a command's signature."""

    model_config = SettingsConfigDict(
        cli_kebab_case=True,
        cli_implicit_flags=True,
        cli_avoid_json=True,
        cli_hide_none_type=True,
        cli_enforce_required=True,
    )

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        """Read only flags and defaults, never the environment."""
        return (init_settings,)


@dataclass(frozen=True)
class SafetyHints:
    """MCP-style tool annotations. Stored, not acted on yet."""

    read_only: bool = False
    destructive: bool = False
    idempotent: bool = False
    open_world: bool = False


@dataclass(frozen=True)
class ModelParam:
    """
    A parameter annotated with a pydantic model.

    Attributes:
        empty_when_unset: validate from `{}` when no flag is given, so errors keep their full path.
        declared: the field as declared, with the default the flags update.
    """

    empty_when_unset: bool
    declared: FieldInfo

    @property
    def instance(self) -> BaseModel | None:
        """The default instance, without calling a factory."""
        default = self.declared.default
        return default if isinstance(default, BaseModel) else None

    def base(self) -> BaseModel | None:
        """
        The default the flags update: the instance, or a new one from the factory.

        None when the factory takes the validated data, because it can run only during validation.
        """
        if self.declared.default_factory_takes_validated_data:
            return None
        default = self.declared.get_default(call_default_factory=True)
        return default if isinstance(default, BaseModel) else None


@dataclass(frozen=True)
class CommandSpec:
    """
    Everything argdantic knows about one command, built once at registration.

    Attributes:
        flag_model: the model that builds the parser, with Flat fields in place of their parameter.
        flat: each Flat parameter, with the raw keys of its fields.
        positionals: the raw keys of the positionals, in signature order.
        positional_only: the positional-only parameters, passed by place.
        var_positional: the `*args` parameter, passed unpacked.
    """

    name: str
    fn: Callable[..., Any]
    model: type[InputModel]
    output: TypeAdapter[Any]
    hints: SafetyHints
    summary: str
    model_params: dict[str, ModelParam]
    flag_model: type[InputModel]
    flat: dict[str, frozenset[str]]
    positionals: tuple[str, ...]
    positional_only: tuple[str, ...]
    var_positional: str | None


def _kebab_case(name: str) -> str:
    return name.replace("_", "-")


def _pascal_case(name: str) -> str:
    return name.title().replace("_", "")


def _without_none(annotation: Any) -> Any:
    """`X` for `X | None`, any other annotation as it is."""
    if get_origin(annotation) in (Union, types.UnionType):
        members = [member for member in get_args(annotation) if member is not type(None)]
        return members[0] if len(members) == 1 else annotation
    return annotation


def _model_class(annotation: Any, *, optional: bool = False) -> type[BaseModel] | None:
    """The pydantic model class an annotation names, through `Annotated` and, if `optional`, `X | None`, or None."""
    if get_origin(annotation) is Annotated:
        annotation = get_args(annotation)[0]
    if optional:
        annotation = _without_none(annotation)
    return annotation if isinstance(annotation, type) and issubclass(annotation, BaseModel) else None


def _is_variadic(annotation: Any) -> bool:
    """
    Whether pydantic-settings gives a positional of this type many values.

    It does so when a list, set, dict, Sequence or Mapping appears anywhere in the type, unions included.
    """
    if get_origin(annotation) in (list, set, dict, Sequence, Mapping):
        return True
    return any(_is_variadic(arg) for arg in get_args(annotation))


def _is_collection(annotation: Any) -> bool:
    """Whether a value of this type holds many values, `X | None` included. `str`, `bytes` and enums do not count."""
    annotation = _without_none(annotation)
    origin = get_origin(annotation) or annotation
    return isinstance(origin, type) and issubclass(origin, Collection) and not issubclass(origin, str | bytes | Enum)


def _deep_merge(base: Mapping[str, Any] | BaseModel, update: Mapping[str, Any]) -> dict[str, Any]:
    """A new dict: a mapping in `update` merges into a mapping or model in `base`, any other value replaces."""
    if isinstance(base, BaseModel):
        # read attributes, not model_dump, so serialization settings do not change the values
        base = {_raw_key(info, name): getattr(base, name) for name, info in type(base).model_fields.items()}
    merged = dict(base)
    for key, value in update.items():
        nested = isinstance(value, Mapping) and isinstance(merged.get(key), Mapping | BaseModel)
        merged[key] = _deep_merge(merged[key], value) if nested else value
    return merged


def _format_flag(parsed_args: argparse.Namespace) -> str | None:
    """The value of --format or --json, or None when the root parser did not get that far."""
    return getattr(parsed_args, "_format", None)


def _version_flag(parsed_args: argparse.Namespace) -> str | None:
    """The version when --version is set, else None. The root parser has the flag only when the App has a version."""
    return getattr(parsed_args, "_version", None)


def _printer(parsed_args: argparse.Namespace) -> JsonPrinter | HumanPrinter:
    return printer_for(_format_flag(parsed_args), os.environ)


def _raw_key(info: FieldInfo, name: str) -> str:
    """The key pydantic-settings gives a field's value in the raw dict, and the base of its flag."""
    alias = info.validation_alias
    return alias if isinstance(alias, str) else info.alias or name


def _flag_names(info: FieldInfo, name: str) -> list[str]:
    """
    Every name pydantic-settings makes a flag from: each string alias, or else the first step of the first alias
    path, or else the field name.
    """
    aliases = [info.alias, info.validation_alias]
    choices = [c for a in aliases for c in (a.choices if isinstance(a, AliasChoices) else [a]) if c is not None]
    strings = [c for c in choices if isinstance(c, str)]
    paths = [str(c.path[0]) for c in choices if isinstance(c, AliasPath)]
    return list(dict.fromkeys(strings or paths[:1] or [name]))


def _is_flat(annotation: Any) -> bool:
    return get_origin(annotation) is Annotated and any(isinstance(m, FlatMarker) for m in annotation.__metadata__)


def _flat_fields(param_name: str, model_class: type[BaseModel], param: ModelParam) -> dict[str, Any]:
    """
    The flag model's fields for a Flat parameter, keyed `<param>__<field>`, with the defaults the run uses.

    A parameter with a default factory gives each field that factory, as pydantic-settings does for a nested model.
    The flag model only builds the parser, so the factory never runs here, and no field shows as required.
    """
    instance = param.instance
    factory = param.declared.default_factory
    fields = {}
    for name, info in model_class.model_fields.items():
        key = _raw_key(info, name)
        if instance is not None:
            default, default_factory = getattr(instance, name), None
        elif factory is not None:
            default, default_factory = PydanticUndefined, factory
        else:
            default, default_factory = info.default, info.default_factory
        field = FieldInfo.from_field(
            default,
            default_factory=default_factory,
            alias=key,
            validation_alias=key,
            description=info.description,
        )
        fields[f"{param_name}__{name}"] = (info.annotation, field)
    return fields


def _annotation(param: inspect.Parameter) -> Any:
    """The parameter's annotation, with a positional-only parameter as `Arg[T]` and `*args: T` as `Arg[list[T]]`."""
    if param.kind is param.POSITIONAL_ONLY:
        return Arg[param.annotation]
    if param.kind is param.VAR_POSITIONAL:
        return Arg[list[param.annotation]]
    return param.annotation


def _check_type(param: inspect.Parameter) -> None:
    """
    Raise when the parameter is `**kwargs`, has no type, or has `Any` or `Any | None`.

    `Any` and `Any | None` always get a str from the CLI.
    """
    if param.kind is param.VAR_KEYWORD:
        raise TypeError(
            f"parameter '**{param.name}' is not supported; use a parameter typed with a dict, "
            f"such as `{param.name}: dict[str, str]`, or a pydantic model"
        )
    if param.annotation is param.empty:
        raise TypeError(f"parameter '{param.name}' needs a type, such as `{param.name}: str`")
    written = get_args(param.annotation)[0] if get_origin(param.annotation) is Annotated else param.annotation
    if _without_none(written) is Any:
        raise TypeError(
            f"parameter '{param.name}' has the type `Any`, but the command line gives only strings; "
            "use a concrete type, such as `str`"
        )


def _check_names(owners: list[tuple[str, str, bool]]) -> None:
    """
    Raise when two parameters or Flat fields use the same top-level name, or a flag uses a reserved name.

    Each owner is (name, owner text, whether the name is a flag). A positional makes no flag, so it may use a
    reserved name.
    """
    seen: dict[str, str] = {}
    for name, owner, is_flag in owners:
        if is_flag and name in _RESERVED:
            flag = f"-{name}" if len(name) == 1 else f"--{name}"
            raise ValueError(f"{owner} uses the flag `{flag}`, which argdantic reserves; pick another name")
        if name in seen:
            raise ValueError(f"{seen[name]} and {owner} both use the name `{name}`")
        seen[name] = owner


def _check_positional(param_name: str, annotation: Any, declared: FieldInfo, variadic: str | None) -> None:
    """Reject a model, a positional after the list positional `variadic`, or many values outside a list, set or dict."""
    if _model_class(annotation, optional=True) is not None:
        raise TypeError(f"a positional cannot be a pydantic model, got parameter '{param_name}'")
    if variadic is not None:
        raise ValueError(
            f"positional '{param_name}' follows the list positional '{variadic}', which must be the last one"
        )
    if not _is_variadic(declared.annotation) and _is_collection(declared.annotation):
        # pydantic-settings gives it one value, so every run would fail
        raise TypeError(
            f"a positional with many values must be a typed list, set or dict, such as `list[str]`, "
            f"got parameter '{param_name}'"
        )


def _build_spec(fn: Callable[..., Any], hints: SafetyHints) -> CommandSpec:
    fn_name = getattr(fn, "__name__", None)
    if fn_name is None:
        raise TypeError(f"a command must be a named function, got {fn!r}")
    signature = inspect.signature(fn, eval_str=True)
    summary, descriptions = parse_docstring(inspect.getdoc(fn) or "")

    fields: dict[str, Any] = {}
    flag_fields: dict[str, Any] = {}
    flat: dict[str, frozenset[str]] = {}
    model_params: dict[str, ModelParam] = {}
    owners: list[tuple[str, str, bool]] = []
    positionals: list[str] = []
    variadic: str | None = None
    for param_name, param in signature.parameters.items():
        _check_type(param)
        annotation = _annotation(param)
        model_class = _model_class(annotation)
        is_flat = _is_flat(annotation)
        if is_flat and model_class is None:
            raise TypeError(
                f"Flat needs a pydantic model, got {get_args(annotation)[0]!r} for parameter '{param_name}'"
            )

        default = ... if param.default is param.empty else param.default
        field = default if isinstance(default, FieldInfo) else FieldInfo.from_field(default)
        declared = FieldInfo.from_annotated_attribute(annotation, field)
        positional = _POSITIONAL in declared.metadata
        if positional:
            _check_positional(param_name, annotation, declared, variadic)
            variadic = param_name if _is_variadic(declared.annotation) else None
            # pydantic's error loc names the alias
            positionals.append(_raw_key(declared, param_name))
        if _model_class(annotation, optional=True) is not None:
            model_params[param_name] = ModelParam(
                empty_when_unset=model_class is not None and declared.is_required(),
                declared=declared,
            )

        described = FieldInfo.from_annotation(annotation).description or field.description
        if not described and param_name in descriptions:
            annotation = Annotated[annotation, Field(description=descriptions[param_name])]
        fields[param_name] = (annotation, field)

        if model_class is None or not is_flat:
            flag_fields[param_name] = fields[param_name]
            owner = f"positional `{param_name}`" if positional else f"`{param_name}`"
            owners.extend((_kebab_case(name), owner, not positional) for name in _flag_names(declared, param_name))
            continue
        flag_fields.update(_flat_fields(param_name, model_class, model_params[param_name]))
        keys = [_raw_key(info, name) for name, info in model_class.model_fields.items()]
        owners.extend((_kebab_case(key), f"`{param_name}: Flat[{model_class.__name__}]`", True) for key in keys)
        flat[param_name] = frozenset(keys)
    _check_names(owners)

    model = create_model(
        _pascal_case(fn_name),
        __base__=InputModel,
        __doc__=summary,
        **fields,
    )
    flag_model = model
    if flat:
        flag_model = create_model(
            _pascal_case(fn_name),
            __base__=InputModel,
            __doc__=summary,
            **flag_fields,
        )
    returns = Any if signature.return_annotation is signature.empty else signature.return_annotation
    return CommandSpec(
        name=_kebab_case(fn_name),
        fn=fn,
        model=model,
        output=TypeAdapter(returns),
        hints=hints,
        summary=summary,
        model_params=model_params,
        flag_model=flag_model,
        flat=flat,
        positionals=tuple(positionals),
        positional_only=tuple(name for name, p in signature.parameters.items() if p.kind is p.POSITIONAL_ONLY),
        var_positional=next((name for name, p in signature.parameters.items() if p.kind is p.VAR_POSITIONAL), None),
    )


class Parser(argparse.ArgumentParser):
    """
    An ArgumentParser that raises its errors instead of printing usage and exiting.

    It keeps the paragraphs of a description, which argparse joins into one by default. After `defer_required`,
    nothing is required while parsing, but help still shows the required flags and groups as required.
    """

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        kwargs.setdefault("formatter_class", argparse.RawDescriptionHelpFormatter)
        super().__init__(*args, **kwargs)
        self._required_shown_items: list[argparse.Action | argparse._MutuallyExclusiveGroup] = []

    def defer_required(self) -> None:
        """
        Let pydantic report a missing flag or positional as a `missing` field error, so one error lists all of them.

        argparse rejects missing required values as text, before pydantic checks the other values. So no action or
        mutually exclusive group stays required while parsing: argparse leaves the value unset, and pydantic reports
        it. Help still shows the required flags and groups as required. The usage of a positional comes from
        `nargs`, so it stays correct. argparse has no public way to list the actions and groups of a parser, so
        this reads its private `_actions` and `_mutually_exclusive_groups`.
        """
        flags = [action for action in self._actions if action.required and action.option_strings]
        groups = [group for group in self._mutually_exclusive_groups if group.required]
        self._required_shown_items.extend([*flags, *groups])
        for item in [*self._actions, *self._mutually_exclusive_groups]:
            item.required = False

    def format_usage(self) -> str:
        with self._required_shown():
            return super().format_usage()

    def format_help(self) -> str:
        with self._required_shown():
            return super().format_help()

    @contextmanager
    def _required_shown(self) -> Generator[None]:
        """Mark the required flags and groups as required while help is written, so usage has no brackets for them."""
        for item in self._required_shown_items:
            item.required = True
        try:
            yield
        finally:
            for item in self._required_shown_items:
                item.required = False

    def error(self, message: str) -> NoReturn:
        raise InputRejected(message)

    def _check_value(self, action: argparse.Action, value: Any) -> None:
        """
        Raise COMMAND_NOT_FOUND for an unknown command.

        argparse calls this hook for each value it checks against choices. On its own it reports an unknown command
        only as text.
        """
        if isinstance(action, argparse._SubParsersAction) and value not in action.choices:
            raise InputRejected.command_not_found(self.prog, list(action.choices), value)
        super()._check_value(action, value)

    def _match_argument(self, action: argparse.Action, arg_strings_pattern: str) -> int:
        """
        Raise `missing_value` for a flag given without its value.

        argparse calls this hook while parsing, once for each flag, to count its values. On its own it reports a
        missing value only as text. A value flag has a single spelling, so `option_strings[0]` is the flag as typed.
        A framework dest starts with `_`, which a pydantic field name can't, so the path drops it: `_format` is
        reported as `format`.
        """
        try:
            return super()._match_argument(action, arg_strings_pattern)
        except argparse.ArgumentError:
            raise InputRejected.missing_value(action.dest.removeprefix("_"), action.option_strings[0]) from None


def _flags(parser: argparse.ArgumentParser) -> list[str]:
    """
    Every flag spelling a parser accepts, except help.

    argparse has no public way to list the flags of a parser, so this reads its private `_actions`.
    """
    return [
        option
        for action in parser._actions
        if not isinstance(action, argparse._HelpAction)
        for option in action.option_strings
    ]


def _tidy_help(parser: argparse.ArgumentParser) -> None:
    """
    Reword the help text that pydantic-settings writes for a model parameter whose default is `None`.

    The help section of the model's flags starts with `default: None (undefined)`, which loses `(undefined)`. A
    required field of the model says that it is required only when a flag of the model is given, not
    `(ifdef: required)`. pydantic-settings has no option for these texts, and argparse has no public way to list the
    argument groups and actions of a parser, so this reads its private `_action_groups` and `_actions`.
    """
    for group in parser._action_groups:
        if group.description:
            group.description = _UNDEFINED_DEFAULT.sub(r"\1", group.description)
    for action in parser._actions:
        if action.help and _IFDEF_REQUIRED in action.help:
            prefix = action.option_strings[0].rpartition(".")[0]
            action.help = action.help.replace(_IFDEF_REQUIRED, f"(required if any {prefix}.* flag is given)")


@dataclass(frozen=True)
class Leaf:
    """What a run needs from the subparser argparse picked."""

    spec: CommandSpec
    source: CliSettingsSource[Any]
    flags: list[str]


class App:
    """
    A CLI: a named tree of commands that runs from an argv list.

    Args:
        name: the program name in usage lines and errors. For a mounted App, also the token that selects it on the
            command line.
        description: the help text, printed as written after the common indentation is removed. Its first line is
            the summary in the parent's `--help`.
        version: what `--version` prints. Without it, there is no `--version`. A mounted App ignores it.
    """

    def __init__(self, name: str, *, description: str | None = None, version: str | None = None) -> None:
        self.name = name
        self.description = inspect.cleandoc(description) if description else None
        self.version = version
        self._children: dict[str, CommandSpec | App] = {}

    @overload
    def command(self, fn: F) -> F: ...

    @overload
    def command(
        self,
        *,
        read_only: bool = False,
        destructive: bool = False,
        idempotent: bool = False,
        open_world: bool = False,
    ) -> Callable[[F], F]: ...

    def command(
        self,
        fn: F | None = None,
        *,
        read_only: bool = False,
        destructive: bool = False,
        idempotent: bool = False,
        open_world: bool = False,
    ) -> F | Callable[[F], F]:
        """Register a function as a command, used bare (`@app.command`) or called (`@app.command(...)`)."""
        hints = SafetyHints(
            read_only=read_only,
            destructive=destructive,
            idempotent=idempotent,
            open_world=open_world,
        )

        def register(fn: F) -> F:
            spec = _build_spec(fn, hints)
            self._register(spec.name, spec)
            return fn

        return register if fn is None else register(fn)

    def add(self, app: "App") -> None:
        """Mount another App as a group, selected on the command line by its name."""
        if not isinstance(app, App):
            raise TypeError(f"add takes an App, got {app!r}; register a function with @app.command")
        if app._reaches(self):
            raise ValueError(f"mounting '{app.name}' on '{self.name}' makes a cycle")
        self._register(app.name, app)

    def _register(self, name: str, child: "CommandSpec | App") -> None:
        if name in self._children:
            raise ValueError(f"'{self.name}' already has a command or group named '{name}'")
        self._children[name] = child

    def _reaches(self, app: "App") -> bool:
        """Whether `app` is this App or is mounted anywhere below it."""
        return app is self or any(isinstance(child, App) and child._reaches(app) for child in self._children.values())

    @property
    def _summary(self) -> str:
        return parse_docstring(self.description or "")[0]

    def _parser(self) -> argparse.ArgumentParser:
        # stop argparse from expanding a prefix such as --ti to --title
        parser = Parser(prog=self.name, description=self.description, allow_abbrev=False)
        # no choices: argparse would reject a bad value before storing it, and the error output needs the flag
        formats = ",".join(OutputFormat)
        parser.add_argument("--format", dest="_format", metavar=f"{{{formats}}}", help="the output format")
        parser.add_argument(
            "--json", dest="_format", action="store_const", const=OutputFormat.JSON.value, help="same as --format json"
        )
        if self.version is not None:
            parser.add_argument(
                "--version",
                dest="_version",
                action="store_const",
                const=self.version,
                help="print the version and exit",
            )
        self._add_children(parser)
        return parser

    def _add_children(self, parser: Parser) -> None:
        """
        Add a subparser for each child, recursively for groups.

        Each group on the path overwrites `_level` and `_choices`, so a missing command is reported at the deepest
        group. `_choices` is a tuple, because pydantic-settings parses every list in argparse's result as input. The
        subparsers are not `required=True`, or argparse would reject a missing command with its own text.
        """
        parser.set_defaults(_level=parser.prog, _choices=tuple(self._children))
        subparsers = parser.add_subparsers(dest="_command_name")
        for name, child in self._children.items():
            # argparse 3.14.0 puts colour codes in a default prog, and error messages show the prog
            prog = f"{parser.prog} {name}"
            # argparse applies % formatting to help text, so double each literal %
            summary = (child._summary if isinstance(child, App) else child.summary).replace("%", "%%")
            if isinstance(child, App):
                subparser = subparsers.add_parser(
                    name,
                    prog=prog,
                    help=summary,
                    description=child.description,
                    allow_abbrev=False,
                )
                child._add_children(subparser)
                continue
            subparser = subparsers.add_parser(
                name,
                prog=prog,
                help=summary,
                description=child.summary,
                allow_abbrev=False,
            )
            source = CliSettingsSource(child.flag_model, root_parser=subparser)
            subparser.defer_required()
            _tidy_help(subparser)
            subparser.set_defaults(_leaf=Leaf(child, source, _flags(subparser)))

    def __call__(self, argv: Sequence[str] | None = None) -> NoReturn:
        """Run the command named in argv (default `sys.argv[1:]`), print its result or error and exit."""
        # the namespace outlives a parse error, so the error prints in the format the root parser already read
        parsed_args = argparse.Namespace()
        try:
            data = self._run(argv, parsed_args)
        except Exception as error:
            report = report_for(error)
            _printer(parsed_args).error(report)
            raise SystemExit(report.exit_code) from None
        printer = _printer(parsed_args)
        if (version := _version_flag(parsed_args)) is not None:
            printer.version(self.name, version)
        elif data is not None:
            printer.result(data)
        raise SystemExit(ExitCode.OK)

    @staticmethod
    def _inputs(leaf: Leaf, parsed_args: argparse.Namespace) -> dict[str, Any]:
        """The raw values from the flags, with the model parameter defaults applied."""
        raw = leaf.source(parsed_args=parsed_args)()
        fields = leaf.spec.model.model_fields
        # pop all groups first, because a Flat parameter can have the name of a field in another Flat model
        groups = {name: {key: raw.pop(key) for key in keys if key in raw} for name, keys in leaf.spec.flat.items()}
        raw.update({_raw_key(fields[name], name): group for name, group in groups.items() if group})
        for name, param in leaf.spec.model_params.items():
            key = _raw_key(fields[name], name)
            if key not in raw:
                if param.empty_when_unset:
                    raw[key] = {}
            elif isinstance(raw[key], Mapping) and (base := param.base()) is not None:
                raw[key] = _deep_merge(base, raw[key])
        return raw

    def _run(self, argv: Sequence[str] | None, parsed_args: argparse.Namespace) -> Any:
        """The result dumped to JSON-compatible data, or None when there is nothing to print or --version is set."""
        parser = self._parser()
        parsed_args, leftovers = parser.parse_known_args(argv, parsed_args)
        check_format(_format_flag(parsed_args), os.environ)
        if _version_flag(parsed_args) is not None:
            return None
        if not hasattr(parsed_args, "_leaf"):
            raise InputRejected.command_not_found(parsed_args._level, list(parsed_args._choices))
        leaf: Leaf = parsed_args._leaf
        spec = leaf.spec
        reject = functools.partial(
            InputRejected.from_parse,
            spec.model,
            leftovers,
            leaf.flags,
            flat=frozenset(spec.flat),
            positionals=frozenset(spec.positionals),
            global_flags=_flags(parser),
        )
        try:
            command_inputs = spec.model(**self._inputs(leaf, parsed_args))
        except (ValidationError, SettingsError) as error:
            raise reject(error) from None
        if leftovers:
            raise reject()
        by_keyword = dict(command_inputs)
        by_place = [by_keyword.pop(name) for name in spec.positional_only]
        unpacked = by_keyword.pop(spec.var_positional) if spec.var_positional else []
        result = spec.fn(*by_place, *unpacked, **by_keyword)
        if result is None:
            return None
        return spec.output.dump_python(result, mode="json")
