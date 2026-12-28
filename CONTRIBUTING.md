# Contributing

Pull requests and issues are welcome. For a larger change, open an
issue first: what [PUBLIC-API.md](PUBLIC-API.md) lists as stable cannot break before 2.0.

## Setup

You need git, [uv](https://docs.astral.sh/uv/) and Python 3.12 or newer (uv can
install Python). On Linux, also install the jail tools and set up user
namespaces as in step 1 of [docs/quickstart.md](docs/quickstart.md):

```bash
sudo apt install bubblewrap passt nftables
```

Then:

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

The tests build the wheels they need. They need network access to the package
index. No test calls a model.

Some tests are skipped when the host lacks something:

- Tests that start a real jail need Linux with bubblewrap, passt, nftables and
  user namespaces.
- Browser tests need Chromium: `uv run playwright install chromium`. On Ubuntu
  23.10 or later, also allow its sandbox
  ([README](README.md#browser-sandbox)).

Keep the clone outside `/tmp` and `$XDG_RUNTIME_DIR`: some jail tests check that
paths outside those folders are refused.

CI also runs the tests with every direct dependency at its lower bound
(`uv sync --all-extras --resolution lowest-direct`) and runs the quickstart from
the built wheel (`scripts/quickstart_ci.sh`). When you raise or add a
dependency, give it a lower bound.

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
