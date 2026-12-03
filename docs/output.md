# Output formats

Each run prints in one output format. `human`, the default, is readable text for a person at a terminal. `json` is structured output that a program, such as a script or an AI agent, can parse. The command returns the same value in both, and argdantic decides how to print it.

## Choosing the format

argdantic takes the first valid value from this list:

1. `--format human` or `--format json`. `--json` is short for `--format json`. If the flags appear more than once, the last one wins.
2. The `ARGD_FORMAT` environment variable. An empty value counts as unset.
3. `human`.

`--format` and `--json` belong to the CLI, not to a command, so they go before the command name. The examples use `notes.py` from [Getting started](getting-started.md):

```console
$ python notes.py --json add --title milk --priority 2
{"title": "milk", "priority": 2}
$ ARGD_FORMAT=json python notes.py add --title milk --priority 2
{"title": "milk", "priority": 2}
```

After the command name, `--json` is an unknown flag of that command, and the error has a hint to put it before the command. A command can have its own `format`, `json` or `version` parameter, and its flag goes after the command name.

argdantic does not switch to `json` when stdout is a pipe or when an AI agent runs the command. A script that pipes the human output into `grep` would get JSON instead, and no environment variable is set by every agent. A program passes `--json`, or sets `ARGD_FORMAT=json` once for all its calls.

## Version

`App(version=)` adds a `--version` flag. It goes before the command name, as `--format` does. It prints the program name and the version, exits with code 0 and does not run a command. With `app = App("notes", version="1.2.3")` in `notes.py`:

```console
$ python notes.py --version
notes 1.2.3
$ python notes.py --json --version
{"name": "notes", "version": "1.2.3"}
```

Without `version`, the CLI has no `--version` flag. To print the version of your package, read it from the package metadata:

```python
from importlib.metadata import version

app = App("notes", version=version("notes"))
```

Only the root App has `--version`. A mounted App ignores its `version`.

## Results

In `json`, the result is one line of JSON on stdout. In `human`, a string prints as it is, and any other result prints as JSON indented by two spaces:

```console
$ python notes.py add --title milk --priority 2
{
  "title": "milk",
  "priority": 2
}
```

A command that returns `None` prints nothing in either format.

## Errors

In `json`, the error is one JSON document on stdout. [Errors and exit codes](errors.md) lists its keys. In `human`, the error goes to stderr and stdout stays empty. The text has a line with the code and the message, one line for each field error, and the hint when there is one:

```console
$ python notes.py add --title milk --priority high
Error (VALIDATION_ERROR): invalid input
  priority: Input should be a valid integer, unable to parse string as an integer (got "high", from flag)
```

A field line shows the path, the message, the value received and where it came from. It leaves out each part that the error does not have. The exit code is the same in both formats.

An invalid format is rejected input. It gives `VALIDATION_ERROR` with exit code 2, and the command does not run. The error prints in the format of the next valid rule, so a program that sets `ARGD_FORMAT=json` still gets JSON when one call has a bad `--format`:

```console
$ ARGD_FORMAT=json python notes.py --format xml add --title milk
{"code": "VALIDATION_ERROR", "message": "unknown output format 'xml'", "retryable": false, "field_errors": [{"path": "format", "code": "enum", "message": "Input should be 'human' or 'json'", "received": "xml", "allowed": ["human", "json"], "source": "flag"}]}
```

## Color

With the `rich` extra installed, `human` output is in color:

```bash
uv add "argdantic[rich] @ git+https://github.com/edornd/argdantic@v2"
```

rich adds color. In error text it also expands tabs and drops control characters such as `\r`, and it changes nothing else. It follows `NO_COLOR`, `FORCE_COLOR`, `TERM=dumb` and `TTY_COMPATIBLE`. These variables never change the format, and `json` output has no color.
