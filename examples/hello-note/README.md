# hello-note

The smallest gated workflow on zai-core. A jailed Claude author writes a
three-sentence note about a topic. A deterministic check counts the sentences,
a Claude judge checks the topic, and only a passing note is committed to
`data/hello.sqlite`.

Run it with the steps in [docs/quickstart.md](../../docs/quickstart.md). Every
command below runs from this directory.

## Files

| File | What it is |
|---|---|
| `.archon/workflows/hello-note.yaml` | The Archon workflow: stage, jail, author loop with gate, commit, cleanup. |
| `.archon/commands/hello-author.md` | The author's prompt: read the packet, write `note.md`, run `stage run-gate`. |
| `.archon/config.yaml` | Project config: the `claude-cli` provider with a small model. |
| `hello.py` | The consumer code: `stage`, `promote`, `gate`, `commit`, built on `zai_core.state` and `zai_core.gate`. |
| `supervisor.py` | The jail supervisor. It exposes one broker capability, `gate.run-deterministic`, and accepts `--credential KIND:PATH`. |
| `hello-sandbox` | Shell wrapper that starts `supervisor.py`. Its path is what the workflow passes as `supervisor_bin`, and what your Archon config must trust (`zai-core setup --supervisor`). |
| `jail.py` | Copies the staged policy to where the Archon plugin looks for it, and removes it afterwards. |
| `rubrics/hello-note.md` | The judge's rubric: three failure codes. |
| `DECISIONS.md` | The record the rubric's `earnedBy` field points to. |
| `pyproject.toml` | Depends on `zai-core` from this checkout (`../..`). |

## Stage a run without a model

Staging writes a packet and a jail policy and calls no model:

```bash
uv run python hello.py stage my-test-run
cat work/my-test-run/stage/policy.json
```

`hello.py` also has `promote`, `gate` and `commit`. `gate` and `commit` call
the judge, which is a paid model call.

## Settings

| Variable | Default | Meaning |
|---|---|---|
| `HELLO_NET` | `egress` | Author network class: `none`, `egress` or `host`. The author needs `egress` to reach the model API. |
| `HELLO_TOPIC` | a line about sandboxed authors | The note's topic. |

Set them in the environment of the Archon process (for `archon serve`, the
server's environment).

## Layout assumption

`pyproject.toml` uses the zai-core checkout this example lives in
(`[tool.uv.sources]`). In your own project, depend on `zai-core-python` from PyPI instead.

`data/` and `work/` are created at run time and ignored by git.
