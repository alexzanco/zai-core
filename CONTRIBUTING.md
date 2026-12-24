# Contributing

Pull requests and issues are welcome. zai-core is pre-1.0, so the API can still
change; for a larger change, open an issue first.

## Setup

You need Python 3.12 or newer and [uv](https://docs.astral.sh/uv/).

```bash
git clone https://github.com/alexzanco/zai-core.git
cd zai-core
uv sync --all-extras   # the tests need the `fetch` extra
```

## Checks

Run these before you open a pull request:

```bash
uv run ruff check .
uv run pytest -q
uv build
```

The tests that start a real jail need Linux with bubblewrap, passt and
nftables (see the host requirements in [docs/quickstart.md](docs/quickstart.md))
and are skipped on hosts without them. Everything else runs anywhere Python
does. No test calls a model.

## Commits and pull requests

Use conventional commits, as in `git log`: `feat(sandbox): ...`,
`fix(state): ...`, `docs: ...`, `test: ...`, `chore: ...`. Keep one change per
pull request, and add or update tests with the code.

If you change a contract in `contracts/`, update the matching docs and
[CHANGELOG.md](CHANGELOG.md) in the same pull request.

## Security

Do not report vulnerabilities in issues. See [SECURITY.md](SECURITY.md).

## License

By contributing you agree that your contribution is licensed under the MIT
License, the same as the project.
