import dataclasses
import enum
import json
import sys
import typing
from collections.abc import Sequence
from typing import Annotated, Any, Literal, NamedTuple, Self

import pytest
import typing_extensions
from conftest import Run
from pydantic import AfterValidator, BaseModel, Field, RootModel, Secret, SecretBytes, SecretStr, model_validator
from typing_extensions import TypedDict

from argdantic import App, Flat

NOTES_FLAGS = ["--title", "--priority", "--pinned", "--no-pinned"]


class Color(enum.Enum):
    RED = "red"
    BLUE = "blue"


class Style(BaseModel):
    font: Literal["serif", "mono"] = "serif"


class Credentials(BaseModel):
    api_key: Annotated[SecretBytes, Field(min_length=8)]


class Login(BaseModel):
    token: Annotated[SecretStr, Field(alias="apiToken", min_length=8)]
    retries: Annotated[int, Field(alias="maxRetries")] = 1


class Account(BaseModel):
    user: str
    password: SecretStr

    @model_validator(mode="after")
    def _known_user(self) -> Self:
        raise ValueError("unknown user")


Token = Annotated[SecretStr, Field(min_length=8)]


class Adam(BaseModel):
    kind: Literal["adam"] = "adam"
    lr: float
    key: Token | None = None


class Sgd(BaseModel):
    kind: Literal["sgd"] = "sgd"
    momentum: float


@dataclasses.dataclass
class Db:
    host: str
    password: SecretStr
    port: int = 5432

    def __post_init__(self) -> None:
        if self.host == "bad":
            raise ValueError("unknown host")


class Vault(TypedDict):
    name: str
    secret: SecretStr


class Pair(NamedTuple):
    user: str
    password: SecretStr


def _known(value: Any) -> Any:
    if "bad" in (value["name"] if isinstance(value, dict) else value.user):
        raise ValueError("unknown name")
    return value


class Pin(Secret[int]):
    pass


class Ports(RootModel[list[int]]):
    pass


class Optim(BaseModel):
    lr: float = 0.1


class Train(BaseModel):
    optim: Optim = Optim()


class Steps(BaseModel):
    max_steps: int = 10


class Node(BaseModel):
    name: str
    child: "Node | None" = None


Json = typing_extensions.TypeAliasType("Json", "list[Json] | int")
Wallet = typing_extensions.TypeAliasType("Wallet", "list[SecretStr]")
DEFAULT_STYLE = Style()
DEFAULT_CREDENTIALS = Credentials(api_key=SecretBytes(b"a-long-enough-key"))
DEFAULT_TOKEN = SecretStr("a-long-enough-token")


def test_parameter_without_default_is_a_required_flag(run: Run) -> None:
    app = App("calc")
    calls = []

    @app.command
    def double(value: int) -> int:
        calls.append(value)
        return value * 2

    result = run(app, ["double"])

    assert result.code == 2
    assert result.json()["field_errors"][0]["code"] == "missing"
    assert calls == []


def test_validation_failure_gives_one_field_error_per_pydantic_error(run: Run) -> None:
    app = App("notes")
    calls = []

    @app.command
    def add(title: str, priority: Annotated[int, Field(gt=0)] = 1) -> None:
        calls.append(title)

    result = run(app, ["add", "--priority", "-1"])

    assert result.code == 2
    assert calls == []
    assert result.json() == {
        "code": "VALIDATION_ERROR",
        "message": "invalid input",
        "retryable": False,
        "field_errors": [
            {
                "path": "title",
                "code": "missing",
                "message": "Field required",
            },
            {
                "path": "priority",
                "code": "greater_than",
                "message": "Input should be greater than 0",
                "received": "-1",
                "source": "flag",
            },
        ],
    }


@pytest.mark.parametrize(
    ("argv", "expected"),
    [
        (["--fmt", "html"], {"path": "fmt", "code": "literal_error", "allowed": ["markdown", "text"]}),
        (["--color", "green"], {"path": "color", "code": "enum", "allowed": ["red", "blue"]}),
        (["--size", "xl"], {"path": "size", "code": "literal_error", "allowed": ["s", "m"]}),
        (["--style.font", "sans"], {"path": "style.font", "code": "literal_error", "allowed": ["serif", "mono"]}),
    ],
)
def test_choice_errors_list_the_allowed_values(argv: list[str], expected: dict[str, Any], run: Run) -> None:
    app = App("notes")

    @app.command
    def export(
        fmt: Literal["markdown", "text"] = "markdown",
        color: Color = Color.RED,
        size: Annotated[Literal["s", "m"], Field(description="page size")] | None = None,
        style: Style = DEFAULT_STYLE,
    ) -> None: ...

    result = run(app, ["export", *argv])

    assert result.code == 2
    [field_error] = result.json()["field_errors"]
    assert {key: field_error[key] for key in expected} == expected
    assert field_error["source"] == "flag"
    assert field_error["received"] == argv[1]
    assert field_error["expected"] == " or ".join(repr(choice) for choice in expected["allowed"])


@pytest.mark.parametrize(
    ("argv", "path", "received"),
    [
        (["--titel", "a"], "titel", "--titel"),
        (["--priorty=3"], "priorty", "--priorty"),
        # argparse would expand an unambiguous prefix to --title, argdantic turns that off
        (["--ti", "a"], "ti", "--ti"),
        (["--style.fnt", "mono"], "style.fnt", "--style.fnt"),
    ],
)
def test_unknown_flag_lists_the_valid_flags(
    argv: list[str],
    path: str,
    received: str,
    notes_app: App,
    calls: list[str],
    run: Run,
) -> None:
    result = run(notes_app, ["add", *argv])

    assert result.code == 2
    assert calls == []
    assert result.json()["code"] == "VALIDATION_ERROR"
    assert result.json()["field_errors"] == [
        {
            "path": path,
            "code": "unknown_flag",
            "message": f"unknown flag {received}",
            "received": received,
            "allowed": NOTES_FLAGS,
            "source": "flag",
        }
    ]


def test_stray_token_is_an_unexpected_argument(notes_app: App, calls: list[str], run: Run) -> None:
    result = run(notes_app, ["add", "extra"])

    assert result.code == 2
    assert calls == []
    assert result.json()["field_errors"] == [
        {
            "code": "unexpected_argument",
            "message": "unexpected argument extra",
            "received": "extra",
            "source": "positional",
        }
    ]


@pytest.mark.parametrize(
    ("argv", "tokens"),
    [(["--", "extra"], ["--", "extra"]), (["-.5"], ["-.5"]), (["-1e3"], ["-1e3"]), (["-"], ["-"])],
)
def test_separator_and_negative_numbers_are_not_flags(
    argv: list[str],
    tokens: list[str],
    notes_app: App,
    run: Run,
) -> None:
    result = run(notes_app, ["add", *argv])

    assert result.code == 2
    assert [(item["code"], item["received"]) for item in result.json()["field_errors"]] == [
        ("unexpected_argument", token) for token in tokens
    ]


def test_unknown_flags_come_before_validation_errors(notes_app: App, run: Run) -> None:
    result = run(notes_app, ["add", "--priority", "abc", "--bogus"])

    assert result.code == 2
    assert [(item["path"], item["code"]) for item in result.json()["field_errors"]] == [
        ("bogus", "unknown_flag"),
        ("priority", "int_parsing"),
    ]


def test_argparse_usage_error_is_a_validation_error(notes_app: App, calls: list[str], run: Run) -> None:
    result = run(notes_app, ["add", "--pinned=yes"])

    assert result.code == 2
    assert calls == []
    assert result.err == ""
    assert result.json() == {
        "code": "VALIDATION_ERROR",
        "message": "argument --pinned/--no-pinned: ignored explicit argument 'yes'",
        "retryable": False,
    }


@pytest.mark.parametrize(
    ("argv", "flag", "path"),
    [
        (["--title"], "--title", "title"),
        (["--title", "--verbose"], "--title", "title"),
        (["--tags"], "--tags", "tags"),
        (["--cfg.optim.lr"], "--cfg.optim.lr", "cfg.optim.lr"),
        (["--max-steps"], "--max-steps", "max_steps"),
    ],
)
def test_flag_without_value_is_a_missing_value(argv: list[str], flag: str, path: str, run: Run) -> None:
    app = App("cli")

    @app.command
    def train(
        cfg: Train,
        steps: Flat[Steps],
        title: str = "",
        tags: list[str] | None = None,
        verbose: bool = False,
    ) -> None: ...

    result = run(app, ["train", *argv])

    assert result.code == 2
    assert result.json() == {
        "code": "VALIDATION_ERROR",
        "message": f"{flag} needs a value",
        "retryable": False,
        "field_errors": [
            {
                "path": path,
                "code": "missing_value",
                "message": "a value is required",
                "received": flag,
                "source": "flag",
            }
        ],
    }


@pytest.mark.parametrize(
    ("argv", "field"),
    [(["--tags", "[1,"], "tags"), (["--style", "{bad"], "style"), (["--counts", "{bad"], "counts")],
)
def test_malformed_structured_value_is_a_validation_error(argv: list[str], field: str, run: Run) -> None:
    app = App("notes")
    calls = []

    @app.command
    def add(
        tags: list[str] | None = None,
        style: Style = DEFAULT_STYLE,
        counts: dict[str, int] | None = None,
    ) -> None:
        calls.append(tags)

    result = run(app, ["add", *argv])

    assert result.code == 2
    assert calls == []
    assert result.json()["code"] == "VALIDATION_ERROR"
    assert field in result.json()["message"]
    assert "field_errors" not in result.json()


@pytest.mark.parametrize(
    ("argv", "path"),
    [
        (["--token", "abc"], "token"),
        (["--maybe-token", "abc"], "maybe_token"),
        (["--creds.api-key", "abc"], "creds.api_key"),
    ],
)
def test_secret_fields_never_echo_the_received_value(argv: list[str], path: str, run: Run) -> None:
    app = App("notes")

    @app.command
    def login(
        token: Annotated[SecretStr, Field(min_length=8)] = DEFAULT_TOKEN,
        maybe_token: Annotated[SecretStr, Field(min_length=8)] | None = None,
        creds: Credentials = DEFAULT_CREDENTIALS,
    ) -> None: ...

    result = run(app, ["login", *argv])

    assert result.code == 2
    [field_error] = result.json()["field_errors"]
    assert field_error["path"] == path
    assert "received" not in field_error
    assert "abc" not in json.dumps(result.json())


@pytest.mark.parametrize(
    ("argv", "path", "received"),
    [
        (["--creds.apiToken", "short"], "creds.apiToken", None),
        (["--creds", '{"apiToken": "short"}'], "creds.apiToken", None),
        (["--creds", '{"apiToken": "long-enough", "maxRetries": "x"}'], "creds.maxRetries", "x"),
        (["--pair", '[1, "short"]'], "pair.1", None),
        (["--pair", '["x", "long-enough"]'], "pair.0", "x"),
        (["--tokens", '["long-enough", "short"]'], "tokens.1", None),
        (["--vault", '{"a": "short"}'], "vault.a", None),
        # pydantic names the union member in the path by its class name
        (["--optim", '{"lr": "x"}'], "optim.Adam.lr", "x"),
        (["--optim", '{"lr": 1, "key": "short"}'], "optim.Adam.key", None),
        # a discriminator value names no class: the walk follows every member and one can't resolve `lr`
        (["--tuned", '{"kind": "adam", "lr": "x"}'], "tuned.adam.lr", None),
        # the walk does not expand a type alias whose value is a string
        (["--meta", '"x"'], "meta.int", None),
    ],
)
def test_received_is_hidden_for_secrets_and_unresolved_paths(
    argv: list[str],
    path: str,
    received: str | None,
    run: Run,
) -> None:
    app = App("auth")

    @app.command
    def login(
        creds: Login | None = None,
        pair: tuple[int, Token] | None = None,
        tokens: tuple[Token, ...] = (),
        vault: dict[str, Token] | None = None,
        optim: Adam | Sgd | None = None,
        tuned: Annotated[Adam | Sgd, Field(discriminator="kind")] | None = None,
        meta: Json | None = None,
    ) -> None: ...

    result = run(app, ["login", *argv])

    assert result.code == 2
    [field_error] = [item for item in result.json()["field_errors"] if item["path"] == path]
    assert field_error.get("received") == received


@pytest.mark.parametrize(
    ("argv", "path"),
    [
        (["--account", '{"user": "bob", "password": "hunter22"}'], "account"),
        (["--keys", '["hunter22", "hunter23"]'], "keys"),
        (["--pair", '[1, "hunter22", "extra"]'], "pair"),
        (["--pin", "hunter22"], "pin"),
        (["--pin-code", "hunter22"], "pin_code"),
        (["--db", '{"host": "bad", "password": "hunter22"}'], "db"),
        (["--vault", '{"name": "bad", "secret": "hunter22"}'], "vault"),
        (["--login", '["bad", "hunter22"]'], "login"),
        (["--wallet", '["hunter22", "hunter23"]'], "wallet"),
    ],
)
def test_errors_on_a_value_holding_a_secret_hide_it(argv: list[str], path: str, run: Run) -> None:
    app = App("auth")

    @app.command
    def login(
        account: Account | None = None,
        keys: Annotated[list[SecretStr], Field(max_length=1)] = [],  # noqa: B006
        pair: tuple[int, SecretStr] | None = None,
        pin: Secret[int] | None = None,
        pin_code: Pin | None = None,
        db: Db | None = None,
        vault: Annotated[Vault, AfterValidator(_known)] | None = None,
        login: Annotated[Pair, AfterValidator(_known)] | None = None,
        wallet: Annotated[Wallet, Field(max_length=1)] | None = None,
    ) -> None: ...

    result = run(app, ["login", *argv])

    assert result.code == 2
    [field_error] = [item for item in result.json()["field_errors"] if item["path"] == path]
    assert "received" not in field_error
    assert "hunter22" not in result.out


@pytest.mark.parametrize(
    "alias_type",
    [
        typing_extensions.TypeAliasType,
        pytest.param(
            getattr(typing, "TypeAliasType", None),
            marks=pytest.mark.skipif(sys.version_info < (3, 12), reason="typing.TypeAliasType is new in 3.12"),
        ),
    ],
)
def test_secret_behind_a_type_alias_is_hidden(alias_type: Any, run: Run) -> None:
    token = alias_type("Token", Annotated[SecretStr, Field(min_length=8)])
    app = App("auth")

    @app.command
    def login(token: token | None = None) -> None: ...

    result = run(app, ["login", "--token", "short"])

    assert result.code == 2
    assert "received" not in result.json()["field_errors"][0]


@pytest.mark.parametrize(
    ("argv", "path", "received"),
    [
        (["--db", '{"host": "h", "password": "p", "port": "x"}'], "db.port", "x"),
        (["--vault", '{"name": 1, "secret": "p"}'], "vault.name", 1),
        (["--login", '[1, "p"]'], "login.0", 1),
        (["--login", '{"user": 1, "password": "p"}'], "login.user", 1),
        (["--login", '["u", 1]'], "login.1", None),
        (["--ports", '["x"]'], "ports.0", "x"),
        (["--sizes", '["x"]'], "sizes.0", "x"),
        (["--node", '"x"'], "node", "x"),
    ],
)
def test_structured_values_keep_received_outside_secrets(argv: list[str], path: str, received: Any, run: Run) -> None:
    app = App("auth")

    @app.command
    def login(
        db: Db | None = None,
        vault: Vault | None = None,
        login: Pair | None = None,
        ports: Ports | None = None,
        sizes: Sequence[int] = (),
        node: Node | None = None,
    ) -> None: ...

    result = run(app, ["login", *argv])

    assert result.code == 2
    [field_error] = [item for item in result.json()["field_errors"] if item["path"] == path]
    assert field_error.get("received") == received


@pytest.mark.parametrize(
    ("argv", "level", "token", "allowed"),
    [
        (["nots"], "cli", "nots", ["notes", "sync"]),
        (["notes", "tgas", "rename"], "cli notes", "tgas", ["add", "tags"]),
        (["notes", "tags", "remove", "--old", "a"], "cli notes tags", "remove", ["rename"]),
        # argparse cannot know that an unknown --title takes a value, so x is read as the command
        (["notes", "--title", "x"], "cli notes", "x", ["add", "tags"]),
    ],
)
def test_unknown_command_lists_the_choices_at_its_level(
    argv: list[str],
    level: str,
    token: str,
    allowed: list[str],
    cli_app: App,
    calls: list[str],
    run: Run,
) -> None:
    result = run(cli_app, argv)

    assert result.code == 2
    assert calls == []
    assert result.json() == {
        "code": "COMMAND_NOT_FOUND",
        "message": f"unknown command '{token}' in '{level}'",
        "retryable": False,
        "field_errors": [
            {
                "path": "command",
                "code": "unknown_command",
                "message": f"unknown command {token}",
                "received": token,
                "allowed": allowed,
                "source": "positional",
            }
        ],
    }


@pytest.mark.parametrize(
    ("argv", "level", "allowed"),
    [
        ([], "cli", ["notes", "sync"]),
        (["notes"], "cli notes", ["add", "tags"]),
        (["notes", "tags"], "cli notes tags", ["rename"]),
        (["notes", "--title=x"], "cli notes", ["add", "tags"]),
    ],
)
def test_missing_command_lists_the_choices_at_its_level(
    argv: list[str],
    level: str,
    allowed: list[str],
    cli_app: App,
    calls: list[str],
    run: Run,
) -> None:
    result = run(cli_app, argv)

    assert result.code == 2
    assert calls == []
    assert result.json() == {
        "code": "COMMAND_NOT_FOUND",
        "message": f"a command is required in '{level}'",
        "retryable": False,
        "field_errors": [
            {
                "path": "command",
                "code": "missing",
                "message": "a command is required",
                "allowed": allowed,
            }
        ],
    }


@pytest.mark.parametrize(
    ("argv", "message"),
    [
        (["notes", "nope"], "unknown command 'nope' in 'cli notes'"),
        (["notes"], "a command is required in 'cli notes'"),
    ],
)
def test_level_name_has_no_colour_codes(
    argv: list[str],
    message: str,
    cli_app: App,
    run: Run,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # argparse 3.14.0 colours the prog it builds for a subparser when colour is on
    monkeypatch.setenv("PYTHON_COLORS", "1")

    result = run(cli_app, argv)

    assert result.json()["message"] == message


def test_unknown_flag_before_the_command_is_an_unknown_flag(cli_app: App, calls: list[str], run: Run) -> None:
    result = run(cli_app, ["--colour", "notes", "add", "--title", "milk"])

    assert result.code == 2
    assert calls == []
    assert result.json()["code"] == "VALIDATION_ERROR"
    [field_error] = result.json()["field_errors"]
    assert (field_error["path"], field_error["code"], field_error["received"]) == ("colour", "unknown_flag", "--colour")


@pytest.mark.parametrize(
    ("argv", "received", "hint"),
    [
        (["notes", "add", "--title", "milk", "--json"], ["--json"], "put --json before the command"),
        (["notes", "add", "--title", "milk", "--format=json"], ["--format"], "put --format before the command"),
        (["notes", "add", "--format", "json", "--title", "milk"], ["--format"], "put --format before the command"),
        # a group has no global flags either
        (["notes", "--json", "add", "--title", "milk"], ["--json"], "put --json before the command"),
        (
            ["notes", "add", "--json", "--title", "milk", "--format=json"],
            ["--json", "--format"],
            "put --json, --format before the command",
        ),
        (["--title=milk", "notes", "add"], ["--title"], "put --title after the command"),
        (
            ["--title=milk", "notes", "add", "--json"],
            ["--title", "--json"],
            "put --json before the command; put --title after the command",
        ),
    ],
)
def test_misplaced_global_or_command_flag_gets_a_hint(
    argv: list[str],
    received: list[str],
    hint: str,
    cli_app: App,
    calls: list[str],
    run: Run,
) -> None:
    result = run(cli_app, argv)

    assert result.code == 2
    assert calls == []
    assert result.json()["hint"] == hint
    unknown = [error for error in result.json()["field_errors"] if error["code"] == "unknown_flag"]
    assert [error["received"] for error in unknown] == received


def test_unknown_flag_with_no_close_flag_gets_the_help_hint(cli_app: App, run: Run) -> None:
    result = run(cli_app, ["notes", "add", "--title", "milk", "--colour"])

    assert result.json()["hint"] == "run the command with --help to list its flags"


class Optim(BaseModel):
    name: Literal["adamw", "sgd"] = "adamw"
    lr: float = 0.0003
    weight_decay: float = 0.01


class Trainer(BaseModel):
    precision: Literal["bf16-mixed", "32-true"] = "32-true"


class Launch(BaseModel):
    project: str = "default"
    optim: Optim = Optim()
    trainer: Trainer = Trainer()


@pytest.fixture
def launch_app() -> App:
    """`lab` with one command `launch`, whose dotted flags have the shape of a training config."""
    app = App("lab")

    @app.command
    def launch(config: Flat[Launch], pretrained: bool = True) -> None:
        """Start a run."""

    return app


@pytest.mark.parametrize(
    ("flag", "hint"),
    [
        ("--lr", "did you mean --optim.lr?"),
        ("--weight-decay", "did you mean --optim.weight-decay?"),
        ("--weight_decay", "did you mean --optim.weight-decay?"),
        ("--precision", "did you mean --trainer.precision?"),
        ("--model.lr", "did you mean --optim.lr?"),
        ("--optim.learning-rate", "did you mean --optim.name, --optim.lr or --optim.weight-decay?"),
        ("--optim.learning_rate", "did you mean --optim.name, --optim.lr or --optim.weight-decay?"),
        ("--no-pretrainde", "did you mean --no-pretrained, --pretrained or --trainer?"),
        ("--learning-rate", "run the command with --help to list its flags"),
    ],
)
def test_unknown_flag_gets_a_hint_with_the_closest_flags(flag: str, hint: str, launch_app: App, run: Run) -> None:
    result = run(launch_app, ["launch", flag, "1"])

    assert result.code == 2
    assert result.json()["hint"] == hint


def test_each_unknown_flag_with_a_close_flag_gets_its_own_suggestion(launch_app: App, run: Run) -> None:
    result = run(launch_app, ["launch", "--lr", "1", "--colour", "red", "--precision", "bf16-mixed"])

    assert result.json()["hint"] == (
        "for --lr, did you mean --optim.lr?; for --precision, did you mean --trainer.precision?"
    )


def test_flag_suggestion_does_not_change_allowed(launch_app: App, run: Run) -> None:
    result = run(launch_app, ["launch", "--lr", "1"])

    [field_error] = result.json()["field_errors"]
    assert field_error["allowed"] == [
        "--project",
        "--optim",
        "--optim.name",
        "--optim.lr",
        "--optim.weight-decay",
        "--trainer",
        "--trainer.precision",
        "--pretrained",
        "--no-pretrained",
    ]


def test_misplaced_flag_gets_the_placement_hint_and_a_misspelled_flag_a_suggestion(launch_app: App, run: Run) -> None:
    result = run(launch_app, ["launch", "--lr", "1", "--json"])

    assert result.json()["hint"] == "put --json before the command; did you mean --optim.lr?"


def test_repeated_unknown_flag_gets_one_suggestion(launch_app: App, run: Run) -> None:
    result = run(launch_app, ["launch", "--lr", "1", "--lr=2"])

    assert result.json()["hint"] == "did you mean --optim.lr?"


def test_suggestion_names_at_most_three_flags(run: Run) -> None:
    class Part(BaseModel):
        name: str = "x"

    class Parts(BaseModel):
        a: Part = Part()
        b: Part = Part()
        c: Part = Part()
        d: Part = Part()

    app = App("lab")

    @app.command
    def launch(config: Flat[Parts]) -> None:
        """Start a run."""

    result = run(app, ["launch", "--name", "y"])

    assert result.json()["hint"] == "did you mean --a.name, --b.name or --c.name?"


def test_app_without_commands_has_no_choices(run: Run) -> None:
    result = run(App("empty"), [])

    assert result.code == 2
    assert result.json()["field_errors"][0]["allowed"] == []


def test_argv_defaults_to_sys_argv(cli_app: App, run: Run, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "argv", ["cli", "nots"])

    result = run(cli_app, None)

    assert result.code == 2
    assert result.json()["field_errors"][0]["received"] == "nots"
