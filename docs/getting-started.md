# Getting started

A CLI is an `App` with one or more commands. Save this as `notes.py`:

```python
from pydantic import BaseModel

from argdantic import App

app = App("notes")


class Note(BaseModel):
    title: str
    priority: int


@app.command
def add(title: str, priority: int = 1) -> Note:
    """Add a note.

    Args:
        title: what the note says.
        priority: higher comes first.
    """
    return Note(title=title, priority=priority)


if __name__ == "__main__":
    app()
```

Run the command by name. The result is the function's return value, printed on stdout. A string prints as it is, and any other value prints as indented JSON:

```console
$ python notes.py add --title milk --priority 2
{
  "title": "milk",
  "priority": 2
}
```

A program passes `--json` before the command name and gets one line of JSON:

```console
$ python notes.py --json add --title milk --priority 2
{"title": "milk", "priority": 2}
```

The docstring becomes the help text:

```console
$ python notes.py add --help
usage: notes add [-h] [--title str] [--priority int]

Add a note.

options:
  -h, --help      show this help message and exit
  --title str     what the note says. (required)
  --priority int  higher comes first. (default: 1)
```

A wrong value prints an error on stderr instead of a result, and exits with code 2:

```console
$ python notes.py add --title milk --priority high
Error (VALIDATION_ERROR): invalid input
  priority: Input should be a valid integer, unable to parse string as an integer (got "high", from flag)
```

With `--json`, the error is a JSON document on stdout. [Output formats](output.md) describes both formats.

`app()` reads `sys.argv`. To run it on a fixed list, pass it in: `app(["add", "--title", "milk"])`. Either way, `app()` exits the process with the run's exit code.
