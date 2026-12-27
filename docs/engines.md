# From a workflow engine

`zc.run` and `zc.check` are plain function calls, so any engine can use them.
Which one you need depends on who owns the loop:

| Who repeats the work | Call | Example |
|---|---|---|
| the engine | `zc.check(data, ...)`: one round on a draft you already have | [Archon](#archon-the-engine-owns-the-loop) |
| your script | `zc.run(producer, ...)`: all the rounds | [Kestra](#kestra-the-script-owns-the-loop) |

Both examples use a stub instead of a model, so they cost nothing. The stub's
first draft has a wrong price. It is rejected, and the second draft is saved.
`zc.run` and `zc.check` are [experimental](../PUBLIC-API.md#run-check-and-save-experimental),
and neither example runs in a jail.

## Archon: the engine owns the loop

Tried with Archon 0.20.2 and zai-core 0.14.1. You need
[uv](https://docs.astral.sh/uv/) and `archon` on your `PATH`.

The files are in [examples/archon-check](../examples/archon-check):

| File | What it is |
|---|---|
| [.archon/workflows/checked-note.yaml](../examples/archon-check/.archon/workflows/checked-note.yaml) | the workflow |
| [gate.py](../examples/archon-check/gate.py) | calls `zc.check` on the draft and prints the status and the reasons |
| [notice.txt](../examples/archon-check/notice.txt) | the source the note must agree with |
| [stub_claude.py](../examples/archon-check/stub_claude.py) | stands in for the `claude` program |

The workflow has these steps:

1. `saved` looks for a saved note. If there is one, `gate.py` checks that it is
   the note that passed. Then the model is not asked.
2. `write`, inside a loop, is an agent step. It writes `note.md` to the run's
   artifacts folder.
3. `gate` calls `gate.py` on that file. On `passed` it saves the note and the
   loop ends. On `rejected` the next `write` gets the reasons. Anything else
   stops the run.

Run it with the stub. `CLAUDE_BIN_PATH` tells Archon which program to start
instead of `claude`:

```bash
git clone https://github.com/alexzanco/zai-core.git
cp -r zai-core/examples/archon-check checked-note
cd checked-note
export CLAUDE_BIN_PATH="$PWD/stub_claude.py" STUB_LOG="$PWD/calls.log"
export ANTHROPIC_API_KEY=stub-key NOTE_DATA="$PWD/data"
archon project add --path . --folder --name checked-note
archon workflow run --workflow checked-note --project checked-note \
  --no-worktree --message "first run"
```

`calls.log` then has two lines, `wrote 35` and `wrote 34.50`, and
`data/note.md` holds the second draft. Run the workflow again: the `note` loop
is skipped, `calls.log` does not change and the note is not written again.

For a real model, unset `CLAUDE_BIN_PATH`, `STUB_LOG` and `ANTHROPIC_API_KEY`
and use your own Claude setup. That makes paid calls. The example was not run
with a real model.

Things to know:

- The job is named by the key `heron-note` and the content of `notice.txt`. For
  real work, pass a key for each item to `gate.py`.
- A saved job is finished. If you change the saved note, the next run stops with
  an error before the model is asked. If you delete it, the model is asked once
  and the run then stops with an error. The note is not written in either case.
- Without `NOTE_DATA`, the job and the note are in `~/.local/state/checked-note`.
  That is outside the project folder, but the agent has a shell and your rights.
  It can still change them. This protects against mistakes, not against a
  hostile agent. For a jailed agent, see [jailed-node.md](jailed-node.md).

## Kestra: the script owns the loop

Tried with Kestra 2.1.2 (`kestra/kestra:v2.1.2`, a large image) and zai-core
0.14.1.

The files are in [examples/kestra-run](../examples/kestra-run):

| File | What it is |
|---|---|
| [checked-note.yaml](../examples/kestra-run/checked-note.yaml) | the flow, with the script in it |
| [kestra.yml](../examples/kestra-run/kestra.yml) | settings for a local server |

The script calls `zc.run`. Kestra runs it once and gets the status back. The
script exits 0 only for `passed`, so any other status fails the task.

Two things matter:

- **Keep the store.** `gate.db` and the note must outlive the run, or every run
  asks the model again. The example puts them on a volume at `/app/zai`.
- **Where the script runs.** The `Process` task runner runs it inside the Kestra
  worker, so it sees that volume and needs no Docker socket. A command you call
  with `zc.command` must be installed on the worker.

From the root of the clone, start a local server. The second command gives the
volume to Kestra's user:

```bash
docker volume create zai-data
docker run --rm --user root -v zai-data:/app/zai --entrypoint chown \
  kestra/kestra:v2.1.2 kestra:kestra /app/zai
docker run -d --name kestra --memory 2g -p 127.0.0.1:8080:8080 \
  -v zai-data:/app/zai \
  -e KESTRA_CONFIGURATION="$(cat examples/kestra-run/kestra.yml)" \
  kestra/kestra:v2.1.2 server local
```

When the server is up, add the flow and run it:

```bash
curl -u admin@example.com:Example-Password-1 \
  -H 'Content-Type: application/x-yaml' \
  --data-binary @examples/kestra-run/checked-note.yaml \
  http://127.0.0.1:8080/api/v1/main/flows
curl -u admin@example.com:Example-Password-1 -X POST \
  -H 'Content-Type: multipart/form-data' \
  "http://127.0.0.1:8080/api/v1/main/executions/example.zai/checked-note?wait=true"
```

The first run downloads Python packages, so it needs a network. The log of the
`note` task shows:

```text
asked for round 1: first draft
asked for round 2: NUMBER_NOT_IN_SOURCE: 35 is not in input "notice"
passed in round 2 of 3, saved /app/zai/note.md (sha256:2b81c65b3900534024be57d3b77baef9830e755b1f9fc909e4a5dcbb503be698)
```

Run it again. The log has only the last line: the producer was not asked, and
the note was not written again.

To clean up: `docker rm -f kestra && docker volume rm zai-data`.
