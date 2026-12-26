# Operating a workflow

Where to look when a run fails, how to continue it, and what to keep. Paths are
the defaults on Linux.

## Where things are

| What | Where | Kept |
|---|---|---|
| Archon run transcript | `~/.archon/workspaces/<project>/logs/<run-id>.jsonl` | Until you run `archon workflow cleanup`. |
| Archon run artifacts, with `provider-sessions/<session>/`: the agent's transcript and `supervisor.json` | `~/.archon/workspaces/<project>/artifacts/runs/<run-id>/` | The same. |
| Plugin log (JSON lines) | `<sessions root>/<provider>/provider.log`, or `assistants.<provider>.logFile` | Rotated at 10 MiB; one old file is kept. |
| Capture folders: the jailed agent's private home, needed to resume its session | `<sessions root>/<provider>/<session>/` | Removed after 7 days without use. |
| Judge folders: each judge call's prompt and raw output | `$XDG_RUNTIME_DIR/zai-core-judge-*`, else `/tmp/zai-core-judge-*` | Removed after 7 days. |
| Gate state: runs, attempts, verdicts, commits | the `zai_*` tables in your SQLite database | Never deleted by zai-core. |

`<provider>` is `claude-cli` or `agy`. `<sessions root>` is the first of
`$ARCHON_PROVIDER_SESSIONS_DIR`, `$XDG_RUNTIME_DIR/archon-provider-sessions`, and
`/tmp/archon-provider-sessions-<uid>`.

About cleaning:

- Both cleanups run only when something else runs: capture folders at the
  provider's next turn, judge folders at the next judge call. Set
  `ARCHON_PROVIDER_SESSION_RETENTION_MS` to change the first. The judge's seven
  days are fixed.
- `$XDG_RUNTIME_DIR` and often `/tmp` live in memory. A reboot, or logging out
  on a server without lingering, removes them. Copy what you need first. The plugin log is there too:
  set `logFile` to keep it.
- A verdict report names its judge folder in `judge.judgeDir`.
- Judge output, verdicts and transcripts can hold personal data from your
  documents. Set your own retention.

## Inspect a failed run

1. Find the run and the node that failed:

   ```bash
   archon workflow runs
   archon workflow get <run-id>
   archon workflow logs <run-id> --format text
   ```

2. If the agent node failed, read `supervisor.json` under the run's artifacts
   (`archon workflow artifacts <run-id>`) and the plugin log. `status` is one of:

   | `status` | Meaning |
   |---|---|
   | `ok` | The agent ran to its end. |
   | `AUTHOR_EXIT_NONZERO` | The jail held; the agent CLI failed. Read `stderr`. |
   | `BUDGET_ABORT` | A wall-time limit, or the run was cancelled. |
   | `AUTHOR_TURN_EXIT_STALLED` | The agent finished but its process did not exit. |
   | `BROKER_FAILED` | Your supervisor's broker stopped. |
   | `SANDBOX_FAIL_CLOSED` | The jail could not be built or kept, so nothing ran unconfined. |

   A packet or policy that is refused before the start raises `PolicyError` in your
   supervisor. Report it as `SANDBOX_FAIL_CLOSED`, as the example does: `stderr`
   then has the message.

3. If the gate failed, read the verdicts. A `red` verdict is about the document.
   An `error` verdict is about the machinery (judge, login, quota), and the
   reason has a code such as `JUDGE_QUOTA_EXHAUSTED`:

   <!-- test: inspect -->
   ```python
   import sqlite3

   from zai_core.state import StageRuntime

   conn = sqlite3.connect("data/hello.sqlite")
   conn.row_factory = sqlite3.Row
   for record in StageRuntime(conn).verdict_history(run_id=run_id, stage="hello"):
       print(record.created_at, record.verdict, record.report["checks"])
   ```

## Resume a run

Fix the cause, then:

```bash
archon workflow resume --run <run-id>
```

Archon keeps the run id, skips the nodes that completed, and runs the failed one
again. In the hello-note example that means another author turn and another gate.
For the state this is the same run:

- A `green` or `red` verdict is reused for the same document and the same
  declared inputs, so you do not pay the judge twice. An `error` verdict is never
  reused.
- A commit that already happened is not repeated. You get the first result back.
- An attempt left `running` by a crash is closed at the next evaluation.

`archon workflow restart` starts a new run instead.

## End runs

zai-core does not know that a workflow ended. A run stays `running` in
`zai_runs` until your code closes it, also after Archon reports it completed. The
hello-note example does not close its runs. In your own workflow, close them in a
last step:

<!-- test: finish -->
```python
from datetime import timedelta

runtime = StageRuntime(conn)
runtime.finish_run(run_id, module="hello-note", status="complete")
# Runs whose workflow died: close those with no attempt for two hours.
runtime.finish_running_runs(module="hello-note", idle_for=timedelta(hours=2))
```

`status` is `complete`, `needs_review` or `failed` (the default for
`finish_running_runs`). A check in progress writes nothing, so make `idle_for`
longer than your longest evaluation. Without `idle_for` every running run of the
module is closed, including live ones.

## Back up and upgrade the store

The state is in your own database, beside your own tables. Back it up as one
file, while no write is in progress or with SQLite's backup command:

```bash
sqlite3 data/hello.sqlite ".backup 'hello-backup.sqlite'"
```

A newer zai-core upgrades the `zai_*` tables itself, the first time it uses the
store. Each migration is one transaction: if it fails, the old schema stays. There
is no downgrade. An older zai-core refuses a newer store with
`state-schema-newer`. So back up before you upgrade. zai-core does not touch your
tables or `PRAGMA user_version`.

## Quota

A subscription CLI has usage limits, and unattended workflows reach them. API
keys have rate and spend limits too.

**In the judge**, zai-core does this:

- On a rate limit or overload it waits and asks again, up to three times per
  judge call (per sample when a rubric has `samples`). Claude waits are 60 seconds. For Antigravity the wait is the one
  its message names.
- When the limit will not clear in about two minutes (a used-up plan window, a
  daily quota), it stops at once with `JUDGE_QUOTA_EXHAUSTED`.
- Any other engine error, a network error included, is retried once after five
  seconds. A refused login or a jail that cannot start is not retried.
- A reply in the wrong shape is asked for once more.
- When all of this fails, the verdict is `error`, never `green` or `red`. The
  example then stops the run so that no more author turns are paid for.

**In the author turn**, the plugin names the failure (`rate_limited`,
`overloaded`, `transient`, `quota_exhausted`) and Archon decides whether to
retry, wait or fail. See the
[Archon documentation](https://archon.diy/reference/workflow-language/) for its
retry rules.

**What zai-core does not do:** it does not know how much of a plan is left, and it
tracks no cost or spend for subscription plans. It sets no money budget. Verdict
reports record the judge's token counts when the CLI reports them
(`StageRuntime.provenance_report`). Author usage is yours to record. Watch spend
and limits in your provider's console or plan page.
