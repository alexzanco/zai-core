# Changelog

What changed in `zai-core` (named `zanco` before 0.8.0) and when it was proven. Release notes summarise the
incompatible changes; [PUBLIC-API.md](PUBLIC-API.md) has the full interface
text.

## 1.0.0 — 2026-12-28

- The same code as 0.16.0. From now on, what [PUBLIC-API.md](PUBLIC-API.md) lists
  as stable changes incompatibly only in a new major version.
- Still experimental, so a minor release may change them: `zc.run`, `zc.check`,
  their checks, targets and producers, `zc.claude_judge`, `zfetch`, token
  accounting and gate governance.
- To upgrade from 0.16, change only the version. From an older release, read the
  entries below first.

## 0.16.0 — 2026-12-28

- New: `zai_core.sandbox.supervisor_main(broker_factory)` is the whole command
  line of a supervisor executable. Your code keeps only the broker. An executable
  that calls `run_supervised` itself keeps working.
- **Incompatible:** the `zai-core-sandbox` command is gone. It had no broker, so
  it refused every run. If an Archon config names it as `supervisorBin`, name your
  own supervisor there, or remove the line where `supervisorPaths` covers yours.
- **Incompatible:** a rubric with `samples` above 1 must set `sampleRule`.
  Without it, `all` applied unnoticed: a problem that only one sample found did not
  block when another sample passed. To keep that, add `sampleRule: all`. To block
  on any sample's finding, add `sampleRule: any`. Either line changes the rubric's
  hash, so its open items are judged once more. Rubrics with one sample are not
  affected.

## 0.15.0 — 2026-12-28

- New, experimental: `zc.claude_judge(rubric, model=...)` is a ready-made judge
  for `zc.run` and `zc.check`. It runs your installed `claude` with its own
  login, without tools, MCP servers, settings files, hooks or memory. It is not a
  jail. See [PUBLIC-API.md](PUBLIC-API.md#run-check-and-save-experimental).
- New, experimental: `zc.command(..., jail=zc.Jail(...))` runs a producer in the
  bubblewrap jail (Linux): no network unless hosts are named, only the named
  input files readable, one new writable folder a run, and a credential only
  through the relay. It never falls back to running without the jail. See
  [PUBLIC-API.md](PUBLIC-API.md#run-check-and-save-experimental).
- **Incompatible:** `NamedCheck.cacheable` is gone. It did nothing: a verdict is
  reused when the artifact, the gate definition and the semantic inputs are the
  same. Remove the argument. Code that passes the fields after `fixture_ref` by
  position must pass them by name.
- **Incompatible:** `AgentExecutionPolicy.tool_names` is now `capability_names`,
  and `declared_tool_names` is now `declared_capability_names`. They name broker
  capabilities, not a model's tools. The policy file is unchanged.
- Security: sitemap and feed discovery refuses an XML document that declares an
  entity or an attribute default. Such a file grew about 100 times or more in
  memory. It is treated like an unparseable one. A DOCTYPE without these
  declarations, as in RSS 0.91, still works.
- Security: the credential relay serves at most 64 requests at once and holds at
  most 256 MiB of request bodies. Beyond that it answers 503
  (`overloaded_error`), which the CLI retries. A body is dropped once it has
  been sent upstream.
- Security: `ClaudeCliAdapter`, and so every `claude` judge, no longer attaches
  the file or folder listing behind an `@path` in its prompt, such as one in the
  judged text or a source. Without a jail that was any file your user can read;
  in the judge's jail, only what the jail holds. The path now arrives as plain
  text. The fix uses switches of `claude` itself: 2.1.299 or later knows them. The
  prompt is unchanged.
- **Every jail** (`JailRunner`, the supervisor, judge jails and the new command
  jail) now drops all Linux capabilities (`bwrap --cap-drop ALL`). Before, the
  program in an `egress` or `allowlist` jail held all of them inside its user
  namespace.
- Rubric frontmatter is closed only by an unindented `---`. An indented one
  used to end it early, so later keys such as `sampleRule` were ignored and went
  to the judge as instructions. It is now refused
  (`invalid-rubric-frontmatter`).
- A list given for a single-value rubric key raises `ValidationError`, not a
  bare `TypeError`.
- `write_text_atomic` and `write_bytes_atomic` keep the permission bits of a
  file they replace. They used to set it to 0600. A new file is still 0600.
- `zai-core setup` keeps a symlinked Archon `config.yaml` as a link and writes
  the file it points to. It used to replace the link with a regular file.
- `StageRuntime.commit` on a store whose schema was never created, or was
  written by zanco 0.7 and not upgraded yet, raises `ValidationError`
  `state-schema-missing`. It used to raise a raw `sqlite3.OperationalError`.
- A `TypeError` raised inside a broker handler is no longer reported to the
  author as `unsupported capability argument`. The author gets
  `internal broker error`, as for any other host error; the call log keeps the
  cause. Code that calls `CapabilityBroker.dispatch` itself now gets the
  `TypeError`, not `BrokerDenied`.
- A supervised author no longer sees pasta's false
  `Couldn't get any nameserver address` on stderr on hosts whose resolver is on
  loopback.
- A judge engine run without a jail reads its output as UTF-8 under any locale.
  Under a C locale a non-ASCII character made the call an error.
- `JailRunner.argv` takes `chdir=`, the folder the command starts in.
- Docs: PUBLIC-API.md describes the check function. ARCHITECTURE.md lists
  `zai_core.token_accounting` as public and experimental, as PUBLIC-API.md does.

## 0.14.1 — 2026-12-27

- `extract_html` no longer loads the file-type model of markitdown for every
  page. On a 32-core machine that cost about one second of processor time a page,
  on every core. The extracted text is the same: compared on 555 stored web pages.

## 0.14.0 — 2026-12-26

- **Incompatible:** `fetch_quality` ends with exit code 11, not 5, in `zfetch`
  and in `FetchQualityError.exit_code`. zcap 1.0 uses 5, 6 and 8 for approvals.
  A module that declares it changes `exit_codes={"fetch_quality": 5}` to 11; a
  script or handler that tests for 5 changes too.
- The `cli` extra allows zcap-python 1.x. zcap 1.0 reserves the argument names
  `batch`, `config`, `confirmation_id`, `deliver`, `dry_run` and `json`: a module
  command that uses one renames it before moving to zcap 1.x.

## 0.13.0 — 2026-12-26

The public interface is smaller and written down: [PUBLIC-API.md](PUBLIC-API.md)
lists every supported name, what is stable and one table of exit codes. The
names from before 0.8 (`zanco`), which were announced to go at 1.0, go now.

### New and changed

- New, experimental: `zc.run` and `zc.check` run a producer, check its drafts and
  save only the exact bytes that passed. With them: `zc.checks`, `zc.command`,
  `zc.human` with `zc.approve` and `zc.reject`, and `FileTarget`, `SqliteTarget`
  and `CallbackTarget`. See
  [PUBLIC-API.md](PUBLIC-API.md#run-check-and-save-experimental).
- **Incompatible:** `zcap-python` is no longer installed by default. Ask for
  `zai-core-python[cli]` to use `zai_core.cli` or `zfetch`.
- `import zai_core` no longer loads the jail, the judge or the engine adapters.
  They load when first used.
- **Incompatible:** state schema 6 adds three tables. A store is upgraded on
  first use; older versions then refuse it. Back up a production store first.
- `StageEvaluationRequest` and `StageCommitRequest` take optional
  `artifact_bytes`: bytes to judge and commit instead of the file.
- The jail's `/`, `/etc`, `/dev`, `/workspace` and other folders that bwrap
  makes are read-only. A step could create files in them, though never on the
  host. Scratch files go in HOME, `/tmp` or `/dev/shm`. A caller of
  `JailRunner` that sets no HOME can no longer write below `/`.
- A supervisor killed with SIGKILL no longer leaves the staged inputs in
  `/tmp/zai-core-jail-*`. A janitor process removes the folder. See
  [the contract](contracts/agent-execution-policy.md#run-limits-and-teardown)
  for the cases where it stays.

### Interface

- New in `zai_core.judge`: `merge_samples`, `quoted_phrases`, `artifact_headings`.
- New in `zai_core.sandbox`: `supervisor_exit_code`, `CAPABILITY_ARGUMENTS`,
  `CAPABILITY_COMMANDS`, `BROKER_CLIENT_TIMEOUT_S`.
- New in `zai_core.rubric`: `EARNED_BY_PATTERN`.
- The `cli` extra needs zcap-python 0.7 or 0.8. zcap 1.0 reserves exit code 5,
  which `fetch_quality` uses. The zcap tools are separate installs and may be 1.x.
- zfetch, token accounting and gate governance are experimental: they may change
  in a minor release.

### Upgrading to 0.13.0

Besides the changes marked **Incompatible** above, every break is in this table. State stores and stored verdicts keep working: every
store version still migrates, and stored verdicts are read and reused.

| Old | New |
|---|---|
| `zai_core.state.open_run` | `StageRuntime(conn).evaluate(StageEvaluationRequest(...))` opens the run. |
| `zai_core.state.finish_run(conn, run_id, status)` | `StageRuntime(conn).finish_run(run_id, module=..., status=...)` |
| `zai_core.state.commit_guard` | `StageRuntime(conn).commit(StageCommitRequest(...))` |
| `zai_core.state.stage_instance_id` | No replacement. Name a stage instance by `run_id`, `stage` and `item_key`. |
| `zai_core.state.start_attempt`, `finish_attempt`, `record_artifact`, `record_verdict` | `StageRuntime.evaluate` |
| `zai_core.state.latest_verdict` | `StageRuntime.report` or `StageRuntime.verdict_history` |
| `zai_core.state.recover_interrupted_attempts` | `StageRuntime.finish_running_runs`; `evaluate` also closes a stranded attempt. |
| `zai_core.gate.run_gate` | `StageRuntime.evaluate` |
| `zai_core.judge.run_judge`, `zai_core.run_judge` | `zai_core.gate.judge_check(rubric)`, used as the function of an `llm` `NamedCheck`. `rubric` is a path or a loaded `Rubric`. |
| `zai_core.judge.judge_output_schema`, `zai_core.judge_output_schema` | No replacement. The judge builds the schema itself. |
| `zai_core.gate._judge_check(rubric, fn)` (private) | `zai_core.gate.judge_check(rubric, fn)` |
| `zai_core.judge._agreed_samples(outcomes, rubric, meta, text)` (private) | `zai_core.judge.merge_samples(outcomes, rubric, text)`. The merge's keys are on the result's `judge_meta`; no `meta` argument is changed. It raises `ValueError` without an outcome, or for a sample that is not `pass` or `fail`. |
| `zai_core.judge._quoted_phrases(reason, headings)` (private) | `zai_core.judge.quoted_phrases(reason, headings)` |
| `zai_core.judge._artifact_headings(text)` (private) | `zai_core.judge.artifact_headings(text)` |
| Sandbox policy key `max_tool_calls` | `max_broker_calls`. The old key is refused. |
| `AgentExecutionPolicy(max_tool_calls=...)` | `AgentExecutionPolicy(max_broker_calls=...)` |
| `budget: max_tool_calls` in an Archon workflow node | No change. It counts the tool calls of the author's CLI, not broker calls. |
| `zai-core-sandbox` exit 2 for `SANDBOX_FAIL_CLOSED` | 120 |
| `zai-core-sandbox` exit 3 for `BROKER_FAILED` | 121 |
| `zai-core-sandbox` exit 2 for `AUTHOR_EXIT_NONZERO` | 122 |
| `zai-core-sandbox` exit 2 for any other failure | 123 |
| Exit 2 for a command-line usage error; 0, 124 and 125 | No change. |
| A supervisor executable with its own exit-code mapping | Return `zai_core.sandbox.supervisor_exit_code(result)`; report a `PolicyError` as `SANDBOX_FAIL_CLOSED`. |
| `ZANCO_*` environment variables | `ZAI_CORE_*`. The old names are not read. |
| `~/.config/zanco/` | `~/.config/zai-core/`. Move it yourself: `mv ~/.config/zanco ~/.config/zai-core`, or move its files if the new folder exists. Then change paths under the old folder in your Archon config. |
| `$XDG_STATE_HOME/zanco/chrome-profile` (default `~/.local/state/...`) | `$XDG_STATE_HOME/zai-core/chrome-profile`. Move it yourself, or delete it to start empty. A headed render refuses until then. |
| Rubric `contractVersion: zanco-rubric.v1` | `zai-rubric.v1`. The edit changes the rubric's hash, so open items are judged again once. |
| Policy without `engine` for a command named `agy` | Add `"engine": "agy"`. The run is refused without it. |

### Documentation

- ARCHITECTURE.md maps every module and the direction of imports.
- CONTEXT.md defines the terms the code uses.
- PLAYBOOK.md marks each rule as enforced by the library or as a convention, and
  describes `context: same` next to a fresh session, with the trade-off.
- SECURITY.md matches the code. A commit checks a stored verdict against the
  artifact's hash; it does not run the checks again.
- Tests check the module map, the tests the playbook cites, and every relative
  Markdown link and anchor.

### First run and operations

- `zai-core setup --supervisor PATH` writes your supervisor as `supervisorBin`.
  The Archon plugin runs only a supervisor its config trusts, and setup's output
  now says so.
- The quickstart runs as written. It names the supervisor trust step, runs from
  the example's folder, and CI runs its commands from the built wheel with a stub
  model.
- New [docs/jailed-node.md](docs/jailed-node.md) (packet, supervisor, workflow)
  and [docs/operations.md](docs/operations.md) (logs, failed runs, resume,
  backups, quota).
- Every direct dependency has a lower bound, tested in CI with
  `uv sync --resolution lowest-direct`.
- `uv run pytest` works in a fresh clone without `uv build` first.

## 0.12.0 — 2026-12-25

### Gate, judge and broker

**The first run of each open item after the upgrade pays for its judge again.**
Every stored verdict of a gate with an llm check is void, once: the gate
fingerprint now carries a judge runtime revision. A green that was evaluated but
not yet committed has to be evaluated again before `commit`. After that, an
unchanged rubric, model and runtime reuse a verdict as before. Gates with only
deterministic checks keep their verdicts.

- A check built as `NamedCheck(..., judge_check(rubric))` did not carry the
  rubric into the fingerprint, so an edited rubric reused the old green.
  `judge_check` also takes a loaded `Rubric` now.
- A verdict whose engine reports another model than the requested one gets
  `judge.modelMismatch`. Its status does not change.
- Exception text, host paths included, reached the author through gate feedback.
- A rubric with an empty body loaded and was sent with no instructions.
- Judge work folders were never removed. The gate removes those older than 7
  days.
- Jailed judges failed on every call with `TMPDIR` outside `/tmp` and the
  runtime dir.
- A rate limit or quota that outlasted the waits ended as
  `JUDGE_EXECUTION_ERROR`.
- The claude judge's prompt, artifact and sources included, was on its command
  line, readable by every local user; it is on stdin now. `agy` still takes it
  as an argument.
- The broker counted and sent non-ASCII text as `\uXXXX` escapes and refused
  results well under the budget.
- A refused verdict was always retried as "unknown code"; three messages and
  docstrings were wrong.
- Removed an unused tool-call watcher that could block forever on timeout.

Breaking changes:

- Gate feedback and stage reports for the author
  (`sandbox.broker_results.gate_feedback`, `report_feedback`) replace the text of
  `CHECK_EXECUTION_ERROR`, `JUDGE_EXECUTION_ERROR`,
  `JUDGE_ENGINE_UNAUTHENTICATED` and `JUDGE_UNSAFE_WORKDIR` with the check id and
  error type. The stored report keeps the full text.
- `JUDGE_QUOTA_EXHAUSTED` also covers a short rate limit that did not clear.
- `ClaudeCliAdapter.argv` no longer contains the prompt. A subclass or a stand-in
  for `claude` must read it from stdin (`EngineAdapter` subclasses name the file
  in `stdin_path`).
- `load_rubric` refuses an empty body (`invalid-rubric`).
- `NamedCheck` takes rubric hash, provider, model, effort and samples from a
  judge function, over values passed to it.
- With `no_tools=True` and no execution policy, `agy` is no longer killed at its
  first tool call; the call is reported as `toolCallBlocked` after it ends.
- Broker results with non-ASCII text are smaller, so some that were refused now
  pass, and the client prints UTF-8.

### State

Run records and verdicts survive locks, crashes and parallel starts. No schema
change.

- Processes that opened a fresh or old store at the same time crashed with
  errors such as `no such table`. They now take turns.
- A store written by a newer zai-core was used as if it were current. It is now
  refused with `state-schema-newer`.
- A lock held while a verdict was recorded lost the judge's result and left the
  attempt `running`. `evaluate` now waits up to 120 seconds, and a stranded
  attempt is closed by the next one.
- `END`, or a `COMMIT` behind a comment, got through `RestrictedWriter`, so a
  failing `domain_write` could leave its rows committed.
- New: `StageRuntime.finish_run`, `finish_running_runs(idle_for=...)`,
  `StageEvaluationRequest.max_item_attempts` and
  `CapabilityBroker(call_log=...)`.

Breaking or changed behaviour:

- `ensure_state_schema` and `StageRuntime` no longer leave `PRAGMA foreign_keys`
  on. A module that relied on that must set it on its own connections.
- `domain_write` that ends the guard's transaction now raises
  `guard-transaction-ended` instead of returning.

### Network allowlist

- A step can be limited to named hosts: `"net": {"allow": ["api.example.com",
  "*.example.com"]}` in the policy file, `network_class="allowlist"` in Python.
  The jail has no route and no DNS. Its only way out is a proxy in the
  supervisor that tunnels to the listed hosts on port 443. With a credential
  relay the list may be empty, and the step then reaches the model API and
  nothing else. `net: true` is unchanged.
- `SupervisorResult.refused_hosts`, also in the JSON that `zai-core-sandbox` prints,
  names the destinations such a run was refused.

### Sandbox and setup

Breaking changes:

- **Breaking:** `run_id`, `stage` and `item_key` of a sandbox policy must be plain
  path segments (no slash, backslash or control character, not `.` or `..`).
- **Breaking:** `rw_output` must lie strictly below the packet's folder, or below
  the new policy key `output_root`.
- **Breaking:** an author's output path may not be `/`, a system folder, the home
  folder or one above it, a login or settings folder in the home, or the root of
  a git work tree.
- **Breaking:** `host` networking needs `allow_host_network`, in the policy file
  and on `AgentExecutionPolicy`, besides the class name.
- **Breaking:** a `config.json` of the credential setup that exists but cannot be
  read or names no `auth` is a `PolicyError`. Before, it silently turned the relay
  off and the real token entered the jail.
- **Breaking:** an agy transcript or token database in an unrecognised format is
  an error. Before, stall detection stayed silent and token totals were zero.

Fixes:

- The jail dies when pasta dies alone, when the supervisor is killed, or when a
  SIGTERM reaches the process group; before, the author kept running without any
  limit.
- A networked jail gets its own `/etc/hosts`; it no longer reads the host's.
- Seeded login files are removed after every run, agy's renamed copies included,
  and copied in again when the capture root is reused.
- A run that fails during setup leaves no runtime folder behind.
- `zai-core-sandbox` answers a bad policy or capture root with
  `SANDBOX_FAIL_CLOSED` and exit code 2, not a traceback.
- A policy can name its `engine` (`agy`, `claude`, `other`); agy stall detection
  no longer depends on the executable's name when it does.
- `zai-core setup` uses the config file's own indentation (with 4 spaces it
  nested the other assistants under `claude-cli`), leaves a layout it cannot be
  sure of unchanged, gives its backup the original file's mode, and no longer
  writes `supervisorBin: zai-core-sandbox`, which refuses every run.
- `provenance.collect` records `zaiCoreCodeSha` only when git tracks the module,
  not the commit of a project that holds it in `.venv`, and ignores `GIT_DIR`.

## 0.11.1 — 2026-12-25

- The `fetch` extra stays below `readability-lxml` 0.9, which drops contact details,
  lists and prices from many pages. A fresh install of 0.11.0 or earlier could get it.

## 0.11.0 — 2026-12-25

Fetching keeps a page's content or names what went wrong.

- A page wrapped in one `<form>` (ASP.NET WebForms) lost almost all its text
  without an error. Forms are now unwrapped; fields, option lists, field labels
  and buttons are still left out, and a form that is a cookie banner or dialog
  is left out whole.
- On a page under 100 words, the main-content step could drop the email or postal
  address. The full-page text is now kept in that case.
- A PDF over the converter's text limits was reported as `pdf_scanned`.
- A broken or cut-off docx, epub or zip came back as successful text made of its
  raw bytes.
- An HTML block or consent page at a URL ending `.pdf`, `.zip`, `.docx` or
  `.epub` skipped the block and thin checks.
- A charset naming a codec such as `base64` or `rot13` crashed extraction and
  site discovery.
- A failed render fallback discarded the successful HTTP fetch.
- `zfetch fetch` stored a block page as a source and exited 0.

Behaviour changes, for code that matches on these values (the full set is in
[PUBLIC-API.md](PUBLIC-API.md), "Fetch outcomes"):

- New `error_kind` value `conversion_limit`.
- `parse_empty` now also applies to docx, epub and zip files.
- The `fetch` extra installs `markitdown[docx]`, so Word documents are read; before,
  they were empty text with no error.
- `extract_via_markitdown` raises `ResourceLimitError` over a resource limit
  instead of returning empty markdown.
- `zfetch fetch` exits 5 (`fetch_quality`) for a block page and writes no source.

Malformed input and site discovery:

- One malformed link, feed or sitemap address is skipped instead of ending link
  extraction, metadata, BFS discovery or the sitemap walk. Unusable URLs and
  redirect targets give the documented errors, not a raw `ValueError`,
  `UnicodeError` or `httpx.InvalidURL`. An impossible sitemap date is ignored.
- Feeds with a byte order mark and `.gz` sitemaps sent with
  `Content-Encoding: gzip` are read; all members of a gzip file are.
- Relative links resolve against the URL the page was served from.
- A sitemap walk counts requests, not successes, against its limit of 100, and
  at most 20 advertised feeds are probed.
- Discovery asks one host one thing at a time (`per_host_limit`,
  `request_delay`). Behavior change: feed probing was 4 in parallel.
- A trailing dot no longer splits a site; an explicit default port is the same
  site.
- `zfetch fetch` fetches a stored result with an `error_kind` again, and has
  `--refresh`. Parallel first use of a workspace no longer fails with "database
  is locked".

Browser:

- Headed Chrome stays on the hosts its permission names, redirects and scripts
  included, and popups load nothing. A permission for a `www.` host also covers
  the bare domain.
- `playwright-stealth` is now applied to the page; the earlier call did nothing.
  It uses the browser's real platform and leaves languages and WebGL as they are.
- The "Headless" brand is gone from `sec-ch-ua` and `navigator.userAgentData`.
- `ZAI_CORE_FETCH_HIDE_AUTOMATION=off` turns off the hiding of automation, which
  stays on by default.

Limits and long prompts:

- `zai-core-sandbox run --stdin-file PATH` gives the jailed command a host file as
  stdin, for prompts too long for one argument. `run_supervised` and
  `JailRunner.run` take `stdin_path=None`.
- Every request and render now has a total time limit; a server that sent a byte
  now and then, or a page that never left its main thread, held a call for ever.
  New `total_timeout` / `total_timeout_ms` keywords, error code
  `fetch-deadline-exceeded`.
- Counting the words of a rendered page is linear; a page full of unclosed
  `<script` strings stalled every render.
- `fetch_xml` had no byte limit and `render` applied its limit only after the
  whole DOM was in Python. Both now stop at the limit; `render` without
  `max_bytes` is limited to 50 MiB, and one browser to 200 MB received.
- PDF, docx, epub and zip conversion runs in a child process with memory and
  time limits. `extract_pdf_sections` releases each page and takes `max_pages`
  and `max_chars`. Behaviour change: a limit, markitdown's own included, raises
  `ResourceLimitError`; before, `extract_via_markitdown` returned empty text for
  a PDF over markitdown's character budget.
- A jail stopped while it was starting could, rarely, leave a process running and
  took five seconds longer to stop. The wrapper is now held before its children.
- Deeply nested HTML no longer costs the square of its depth.

## 0.10.2 — 2026-12-25

- Antigravity judges work with AGY 1.6, which keeps its login in
  `antigravity-oauth-token-unified` and removes the old file. Until now every such
  judge was refused with `JUDGE_ENGINE_UNAUTHENTICATED`. The old file is still used
  first when it exists.

## 0.10.1 — 2026-12-25

Security fixes. Upgrade if you fetch URLs you do not control.

- The browser render followed redirects into private hosts and returned the page:
  `render_url`, `fetch_url` (also its automatic fallback) and the site XML
  fallback. It also resolved names a second time, so a changing DNS answer had the
  same effect. All browser traffic now goes through a local proxy that checks
  every connection; WebRTC cannot go around it.
- Chromium and headed Chrome run in Chromium's own sandbox, and the headless one no
  longer inherits the host's environment.
- `http_get`, `fetch_url`, `probe_url` and the site fetchers hold their byte limits
  in memory: a small compressed body or a redirect body could use gigabytes.
- A jailed `agy` author could outlast its wall-clock limit and abort, by swapping
  its transcript for a named pipe or writing one crafted line.
- The contact check on thin pages is linear; one long word could hang a fetch.

Behaviour changes:

- **Where Chromium's sandbox cannot start, a render now fails** with
  `browser-sandbox-unavailable`. This is the default on Ubuntu 23.10 and later and
  in most containers. "Browser sandbox" in the README has the fix and the
  `ZAI_CORE_FETCH_CHROMIUM_SANDBOX=off` opt-out.
- A truncated or corrupt compressed body is an error instead of a partial document.
  More than one `Content-Encoding`, or one other than gzip or deflate, is refused.
- `http_get` follows only 301, 302, 303, 307 and 308; another 3xx is returned.

## 0.10.0 — 2026-12-25

Security and correctness fixes. A minor release because some verdicts and
refusals change.

Behaviour changes:

- A judge status other than `pass`, `fail` or `error` is recorded as `error`;
  `PASS`, `skipped` or an empty status used to go green.
- `sampleRule: all`: when every sample fails and no blocking finding is shared,
  the result is `fail` with every sample's blocking findings (it was `pass`), so
  expect more red verdicts. A shared finding that any sample filed as blocking
  now blocks whatever the sample order. One passing sample still clears a lone
  finding.
- A symlinked output path (`rw_output`, `output_path`) is refused. So is a
  runtime folder that is not a private directory of this user; without a user
  runtime directory it is now `/tmp/zai-core-<uid>`.
- The author's stdout and stderr are bounded: the last 32 MiB of each is kept and
  a cut stream says so on its first line. A jailed judge whose output was cut is
  an error. Output that is not UTF-8 is replaced rather than raising.
- A networked jail gets a generated `resolv.conf` without `search` or `domain`.
- `verdict_history(since=...)` requires a UTC offset. Verdicts are ordered by
  recording order, not by clock time, including for commit.

Fixes:

- Stopping an `egress` run (wall-clock budget, abort, turn stall, probe failure)
  now kills the author; before, only pasta stopped and the jail kept running.
- AGY token accounting no longer skips steps whose usage message is 128 bytes or
  longer.

Project:

- Python 3.14 is tested. 3.15 does not work yet with `[fetch]`.
- Locked dependencies upgraded past their advisories; CI runs pip-audit, actions
  are pinned to commits.
- Docs corrected on model credentials, revision loops, the supervisor command and
  the credential relay; a short personal-data section.
- Real site names removed from examples and tests.

## 0.9.1 — 2026-12-25

First PyPI release of the 0.9 line (0.9.0 was tagged but never published).

- The `fetch` extra bounds `selectolax>=0.4,<1`: selectolax 1.0 dropped the `selectolax.parser`
  backend that `zai_core.fetch` and `zai_core.site` import, so a fresh install of 0.9.0 failed on
  `import zai_core.fetch`.

## 0.9.0 — 2026-12-22

Breaking install change (pre-1.0, so a minor bump): the heavy packages move to
extras. Compatible API additions otherwise.

- `pip install zai-core-python` is now light: `httpx`, `pydantic`, `zcap-python`.
  `playwright`, `playwright-stealth`, `markitdown`, `pdfminer.six`,
  `pdfplumber`, `readability-lxml`, `selectolax` and `py3langid` are the
  `fetch` extra. `zai_core.fetch`, `zai_core.site`, `zai_core.zfetch` and the
  `zfetch` script need it. `sandbox` is declared as an empty extra.
  **Migration:** depend on `zai-core-python[fetch]` (and `[sandbox]` for the jail). Use
  `zai-core-python[fetch,sandbox]` for the old behaviour.
- Without the `fetch` extra, `import zai_core.fetch` (and `zai_core.site`)
  raises `ImportError` naming `zai-core-python[fetch]`; `import zai_core` and
  `zai_core.sandbox` never import a fetch package
  (`tests/test_light_install.py` proves it in a fresh venv).
- `FetchResult.final_url`, `.rendered` and `.content_type`; `FetchedResponse.final_url`.
  `rendered` is `True` only when a Playwright render supplied the content.
- `fetch_url`'s `fetch-non-2xx` `IoError` carries `payload={"status_code", "url"}`.
- CI installs with `--all-extras`.

## 0.8.0 — 2026-12-22

Breaking: the library `zanco` is renamed `zai-core` before its first public
release. Migration steps and the compatibility shims are in
[PUBLIC-API.md](PUBLIC-API.md#migrating-from-zanco-07).

- Distribution `zai-core`, import package `zai_core`, scripts `zai-core`,
  `zai-core-sandbox`, `zai-core-gate-inventory` (`stage` and `zfetch`
  unchanged). `ZancoError` is `ZaiCoreError`; provenance keys are
  `zaiCoreVersion`, `zaiCoreCodeSha`, `zaiCoreCodeDirty`.
- Environment variables `ZANCO_*` are `ZAI_CORE_*`; the old names are still read
  as a fallback. Config dir `~/.config/zai-core/`; an existing
  `~/.config/zanco/` is still used while the new one is absent.
- Contract ids `zanco-*.vN` are `zai-*.vN`; rubrics and verdict schemas accept
  the old ids on read. Gate-definition fingerprints are unchanged.
- Migration 005 renames the `zanco_*` tables and indexes to `zai_*` in one
  transaction; `contracts/stage-state.v2.sql` is regenerated (schema version 5).
  Back up stores before upgrading; zanco 0.7 cannot open a migrated store.
- Every fallback above is deprecated and removed at 1.0.

## 0.7.1 — 2026-12-21

- `zanco.sandbox.CredentialSpec` is public. A consumer's own supervisor
  executable must accept `--credential KIND:PATH` (sent by the Archon plugin
  under `auth: subscription-relay`) and pass
  `CredentialSpec.parse_flag(...)` to `run_supervised(credential=...)`;
  without the flag such a supervisor exits 2 on every relayed step.

## 0.7.0 — 2026-12-21

Compatible additions for the workflow-versus-single-prompt experiment. Migration
004 adds the nullable column `zanco_stage_attempts.provenance_json`; no data is
rewritten.

- `StageEvaluationRequest.provenance` and `StageBinding.provenance`: optional
  string mapping stored per attempt (orchestrator run id, author model, author
  prompt hash, code SHAs; `operatorMinutes` or any other consumer figure).
- `zanco.provenance.collect(...)` fills git SHA and dirty flag of a repo and of
  zanco, zanco's version, file sha256 values and the orchestrator run id
  (`WORKFLOW_ID` by default).
- Judge meta adds `reportedModels`, `tokenUsage` (summed over retries and every
  sample), `engineCalls`, `usageReportedCalls` and `sampleTokenUsage`; before,
  multi-sample checks dropped each sample's usage. The `claude` adapter reports
  the model from `modelUsage` and `totalCostUsd` in its engine meta.
- `StageRuntime.provenance_report(run_id=...)`: per committed artifact,
  provenance, requested and reported judge models, judge tokens and attempt
  counts.
- Credential relay: a jailed Claude step (plugin-launched or a `claude` judge)
  no longer needs to hold a model credential. The supervisor starts a host-side
  relay per run (`zanco.sandbox.relay`); the jail gets `ANTHROPIC_BASE_URL` and
  a per-run secret, pasta forwards that one TCP port, and the relay forwards
  only the Anthropic API paths with the real credential injected. New policy key
  `credential` and `zanco-sandbox run --credential KIND:PATH`; `net: none|host`
  with a credential is refused, as is passing a real credential next to it.
- `zanco setup`: guided host checks, credential storage (0600, under
  `~/.config/zanco/`) and Archon plugin config. API key is the default;
  `claude-setup-token` through the relay is opt-in and flagged (terms unsettled).
- Without `zanco setup` nothing changes: the setup token still enters the jail.

## 0.6.0 — 2026-12-21

Incompatible: judges need pasta and nftables; sandbox policy files with
unknown keys are refused.

- Judge jails run in the `egress` network class instead of `host`: public hosts
  only, never the host or its networks. Missing pasta or nft fails the judge
  with `JUDGE_EXECUTION_ERROR`, without a fallback. Judge meta records
  `networkClass`.
- Contracts describe the code: `verdict.schema.json` lists every judge-meta
  key the judge writes and adds `judge.extensions` for module annotations
  (modules that put keys such as `advisory` or `lateRound` beside the
  framework's must move them there to validate); `rubric.schema.json` accepts
  `advisoryCodes`, the `earnedBy` pattern and the `antigravity`/`claude`
  provider enum; `stage-state.v2.sql` is generated from the migrations
  (`scripts/dump_state_contract.py`). Tests validate real output against each.
- `zanco-sandbox` policy files with unknown keys or boolean budgets are
  refused before launch (a misspelt budget used to fall back to its default).
- Docs: host requirements in the README; engine retries, broker built-ins,
  agent-context schema 4, spill receipts and exit codes match the code.

## 0.5.1 — 2026-12-21

- Depends on `zcap-python==0.6.0` (zcap's distribution was renamed; the import
  package is still `zcap`).

## 0.5.0 — 2026-12-21 (incompatible)

Fixes from the 2026-12 pre-release review.

- Stages must declare `semantic_inputs` (`{}` for none); a repeated commit of
  committed bytes returns the first commit's result instead of writing again
  (state migration 003).
- Every fetch path reaches only public hosts, each connection pinned to the
  address that passed the check.
- Jail environment values, credentials included, reach bwrap and pasta as
  their process environment, never as world-readable `--setenv` argv.
- `egress` jails install an nftables table that rejects private, shared,
  link-local, loopback and host-owned destinations; `egress` now needs `nft`.
- The `antigravity` judge is refused (`JUDGE_ENGINE_UNSAFE`) unless the rubric
  sets `allowUnsafeJudge: true`.
- The sdist ships an allowlist instead of the working tree.

## 0.4.0 — 2026-12-21 (incompatible)

- The gate reads the artifact once, refusing symlinks and non-regular files,
  and hands checks those bytes as `ctx["artifact_bytes"]`; a judge pointed at
  a different path is refused.

## 0.3.1 — 2026-12-14

- Opt-in headed-Chrome retry for bot-walled renders (`HeadedFetch`); short
  contact pages read in full.

## 0.3.0 — 2026-12-10 (incompatible)

- Built on zcap 0.5.0 (agent-context schema 4).
- Every brokered result is validated against a closed model before the author
  sees it; `CapabilitySpec` requires a `result` model.
- The judge authenticates from a token file seeded into its private HOME; no
  D-Bus session bus reaches any jail. A `claude` judge adapter
  (`ClaudeCliAdapter`, tools off) joins `antigravity`.
- Branch protection for a sole maintainer on `main` in all four repositories.
  Validation that day: backbone 404 passed, a consumer suite 692, zcap 506.

## 0.2.0 — 2026-09-30 (incompatible)

- The five provider-only broker capabilities moved to consumer
  declarations (`CapabilitySpec`); five generic built-ins remain.

## Milestones before tagged releases

- **2026-11-22** — A consumer's judges and authors move to jailed Claude.
- **2026-09-30** — A content-pipeline consumer passed acceptance on `zanco`
  (operator-accepted): it is consumer-proven.
- **2026-08-06** — A simplified-pipeline token rehearsal for a consumer
  (Archon run `2f95a54b`) did not produce a comparable measurement: the judge
  took two turns and the gate correctly returned a vendor error, and the event
  log recorded an attempted author traversal of the consumer tree. The
  52.2M-input-token curate baseline remains unmeasured against it.
- **2026-07-29 to 2026-08-06** — Judge hardening (judge-01..07): one engine
  seam, the judge inside the bwrap jail, bounded inputs, one verdict
  validator, a headless auth preflight; probe-verified live (jailed verdict
  in 6.5 s, typed unauthenticated refusal, severed network, two-call
  malformed retry).
- **2026-07-25** — Post-convergence Gate B rerun `ef36f67a` passed 4/4 nodes
  against the zcap-based CLI, following a spill receipt: CLI convergence is
  integration-proven. The first attempt failed only because its check
  unwrapped the spill file twice.
- **2026-07-24** — Gate B rerun `3aa9305a` passed 4/4 nodes (jailed agy
  author, no-tools judge, guarded commit): the first consumer is proven.
  It predates the CLI convergence.
- **2026-07-22 to 2026-07-25** — Module CLIs converge on `zcap.Capability`;
  the parallel `zanco.cli` registry is deleted.
