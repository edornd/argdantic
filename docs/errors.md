# Errors and exit codes

With `--json` or `ARGD_FORMAT=json`, a run prints at most one JSON document on stdout: the result when it succeeds, an error when it fails. A command that returns `None` prints nothing. The exit code tells the two apart. In the default `human` format, the error goes to stderr as text. [Output formats](output.md) describes both formats, and the examples on this page use `--json`.

| Exit code | Meaning |
| --- | --- |
| 0 | The command ran and printed its result. |
| 1 | The command failed while running. |
| 2 | argdantic rejected the input, and the command did not run. |

## The error object

| Key | Type | Meaning |
| --- | --- | --- |
| `code` | string | A stable SCREAMING_CASE name that programs match on. |
| `message` | string | One line for the reader. The wording may change; do not match on it. |
| `retryable` | bool | Whether the same call may succeed if tried again. |
| `hint` | string, optional | What the caller can do about it. |
| `field_errors` | list, optional | One entry per problem with an input value or a command name. |

Each field error has these keys:

| Key | Type | Meaning |
| --- | --- | --- |
| `path` | string, optional | The dotted name of the input, such as `priority`, or `command` for a command name. Omitted for an `unexpected_argument`, because no parameter takes that value. |
| `code` | string | The error type: pydantic's own (`missing`, `int_parsing`, `literal_error`), or `unknown_flag`, `unexpected_argument`, `missing_value` and `unknown_command`. |
| `message` | string | One line for the reader. |
| `expected` | string, optional | What the input should look like. |
| `received` | any, optional | The value given. Omitted when the value is or holds a secret, see [Secrets](#secrets). |
| `allowed` | list, optional | The accepted values: the choices of a `Literal` or an enum, the valid flags for an unknown flag, or the commands and groups for a command name. |
| `source` | string, optional | Where the value came from: `flag`, `positional`, or `env` for `ARGD_FORMAT`. A command name and an unexpected argument are `positional`. Omitted for a missing parameter or command name. |

## Rejected input

Invalid input gives `VALIDATION_ERROR` and exit code 2, with every problem listed at once. An unknown flag lists the flags the command accepts in `allowed`. The hint names the closest of them:

```console
$ python notes.py --json add --title milk --prio 2
{"code": "VALIDATION_ERROR", "message": "invalid input", "retryable": false, "hint": "did you mean --priority?", "field_errors": [{"path": "prio", "code": "unknown_flag", "message": "unknown flag --prio", "received": "--prio", "allowed": ["--title", "--priority"], "source": "flag"}]}
```

The hint names the flags with the same last dotted part, so `--lr` finds `--optim.lr`, and `_` counts as `-`. If no flag has it, the hint names the flags with a similar spelling, at most three. With several unknown flags, the hint has one part for each flag. With no close flag, the hint points to `--help`:

```console
$ python notes.py --json add --title milk --colour red
{"code": "VALIDATION_ERROR", "message": "invalid input", "retryable": false, "hint": "run the command with --help to list its flags", "field_errors": [{"path": "colour", "code": "unknown_flag", "message": "unknown flag --colour", "received": "--colour", "allowed": ["--title", "--priority"], "source": "flag"}]}
```

A flag in the wrong place is an unknown flag too, and the error has a hint. A global flag, such as `--json`, goes before the command name. A command flag goes after it:

```console
$ python notes.py --json --priority=2 add --title milk
{"code": "VALIDATION_ERROR", "message": "invalid input", "retryable": false, "hint": "put --priority after the command", "field_errors": [{"path": "priority", "code": "unknown_flag", "message": "unknown flag --priority", "received": "--priority", "allowed": ["--title", "--priority"], "source": "flag"}]}
```

A value outside a `Literal` lists the accepted values:

```console
$ python notes.py --json remove --title milk --scope everyone
{"code": "VALIDATION_ERROR", "message": "invalid input", "retryable": false, "field_errors": [{"path": "scope", "code": "literal_error", "message": "Input should be 'mine' or 'all'", "expected": "'mine' or 'all'", "received": "everyone", "allowed": ["mine", "all"], "source": "flag"}]}
```

A flag given without its value gives `missing_value`. Parsing stops there, so this error is the only one reported:

```console
$ python notes.py --json add --title
{"code": "VALIDATION_ERROR", "message": "--title needs a value", "retryable": false, "field_errors": [{"path": "title", "code": "missing_value", "message": "a value is required", "received": "--title", "source": "flag"}]}
```

## Unknown commands

A command name that does not exist gives `COMMAND_NOT_FOUND` and exit code 2. The field error lists the commands and groups at that level of the CLI in `allowed`:

```console
$ python cli.py --json notes ad
{"code": "COMMAND_NOT_FOUND", "message": "unknown command 'ad' in 'cli notes'", "retryable": false, "field_errors": [{"path": "command", "code": "unknown_command", "message": "unknown command ad", "received": "ad", "allowed": ["add"], "source": "positional"}]}
```

A missing command name gives the same error, with the field error code `missing` and no `received` or `source`. The `cli.py` above is the example in [Groups](commands.md#groups).

argdantic finds the command before it checks the flags, so this error reports only the command name. A command's flags go after the command name. In `python cli.py notes --title milk`, argdantic reads `milk` as the command name and reports it as unknown.

## Secrets

A field error has no `received` when the rejected value is or holds a `SecretStr`, `SecretBytes` or `Secret`, subclasses included. A model with a password field whose own validator fails has no `received`, because it would echo the password.

argdantic also omits `received` when it can't trace the rejected value to a type, such as a field inside a discriminated union.

A custom type that validates as a secret through `__get_pydantic_core_schema__` is not detected. Subclass `SecretStr` or `Secret` instead.

## Failures in a command

A command reports an expected failure by raising `CommandError` with its own code:

```python
from argdantic import CommandError


@app.command
def remove(title: str) -> None:
    """Remove notes by title."""
    raise CommandError("NOTE_NOT_FOUND", f"no note titled {title!r}", hint="list notes to see the titles")
```

```console
$ python notes.py --json remove --title milk
{"code": "NOTE_NOT_FOUND", "message": "no note titled 'milk'", "retryable": false, "hint": "list notes to see the titles"}
```

The code must be SCREAMING_CASE. The exit code defaults to 1 and can be set with `exit_code=`, except to 0 or 2, which are reserved for success and rejected input.

Any other exception gives `UNKNOWN` with exit code 1. Set `ARGD_DEBUG=1` to also print its traceback on stderr.
