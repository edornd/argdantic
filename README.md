# argdantic

Typed Python CLIs that print human-readable text or structured JSON for agents, from one signature.

> Pre-alpha: nothing usable yet.

## Benchmark

[edornd/argdantic-bench](https://github.com/edornd/argdantic-bench) measures how well LLM agents use a CLI built with
argdantic, compared with Typer and pydantic-settings' `CliApp`. Its hypotheses and tasks were fixed before the first
measurement.

## Development

```bash
uv sync
uv run pre-commit install
uv run ruff check . && uv run ruff format --check .
uv run pytest
```
