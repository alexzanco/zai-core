# Supported Python interface

This document defines the supported interface of `zai-core` 0.15.

## Stability

**Stable.** Before 1.0 these change incompatibly only in a new minor version
(0.x), and the changelog lists each change with its replacement. From 1.0 on they
change incompatibly only in a new major version:

- the names listed under [Names](#names), except in experimental modules, and
  the behaviour this document describes for them;
- the `zai-core` and `stage` commands and the
  [exit codes](#exit-codes);
- the sandbox policy file and the other formats in [contracts/](contracts/);
- the state store: a newer library upgrades an older store in place.

A minor release may add names, optional parameters, fields and error codes. A
stable name is deprecated with a `DeprecationWarning` before a later version
removes it, from 1.0 on only a major one.

Two changes may come in a minor release, and the changelog says so: a security
fix may refuse something that was accepted before, and a change to how the judge
reaches a verdict makes each open item be judged again once.

**Experimental.** May change in a minor release: see
[Experimental](#experimental).

**Private.** Everything else: a name or module that starts with `_`, a module
that is not listed under Names, a name that is not listed under its module, and
the framework's SQL. Private things may change in any release.

## Install and extras

`pip install zai-core-python` installs only the light core: `httpx` and
`pydantic`. `import zai_core`, `zai_core.sandbox`, `zai_core.state`,
`zai_core.gate`, `zai_core.judge` and `zai_core.netguard` need nothing else.
`import zai_core` itself loads neither zcap, the jail nor a model adapter.

| Extra | Needed by | Installs |
|---|---|---|
| `cli` | `zai_core.cli`, the `zfetch` script | `zcap-python` (`>=0.7,<2`) |
| `fetch` | `zai_core.fetch`, `zai_core.site`, `zai_core.zfetch`, the `zfetch` script | `playwright`, `playwright-stealth`, `markitdown`, `pdfminer.six`, `pdfplumber`, `readability-lxml`, `selectolax`, `py3langid` |
| `sandbox` | `zai_core.sandbox` | nothing: the jail needs only the standard library plus the system tools `bwrap`, `passt` and `nft`. The extra is declared empty so `zai-core-python[fetch,sandbox]` is a stable spec. |

Importing `zai_core.fetch` or `zai_core.site` without the `fetch` extra, or
`zai_core.cli` without the `cli` extra, raises `ImportError` that names the
`pip install` command.

## Names

Import these from the module in the heading. A module gives exactly its listed
names.

### `zai_core`

`ADAPTERS`, `Attempt`, `CallbackTarget`, `Draft`, `FetchQualityError`,
`FileTarget`, `IoError`, `Jail`, `Reason`, `Result`, `SqliteTarget`, `ValidationError`,
`Verdict`, `ZaiCoreError`, `approve`, `check`, `claude_judge`, `command`,
`human`, `judge_check`, `judge_named_check`, `load_rubric`, `reject`, `run`

### `zai_core.adapters`

`ADAPTERS`, `AdapterPrereqs`, `AntigravityAdapter`, `ClaudeCliAdapter`,
`EngineAdapter`, `EngineRequest`, `EngineResult`

### `zai_core.atomic`

`write_bytes_atomic`, `write_text_atomic`

### `zai_core.checks` (experimental)

`links_reachable`, `numbers_in`, `quotes_in`, `schema`

### `zai_core.cli`

`ModuleCapability`, `StageAdapter`, `StageBinding`

### `zai_core.errors`

`FetchQualityError`, `GateRefusedError`, `IoError`, `ResourceLimitError`,
`ValidationError`, `ZaiCoreError`

### `zai_core.fetch`

`BINARY_SUFFIXES`, `ExtractionResult`, `FetchResult`, `FetchedResponse`,
`HeadedFetch`, `PDF_MAX_BYTES`, `PageMetadata`, `ProbeAnswer`,
`ProbeUnanswered`, `UA`, `binary_error_kind`, `binary_kind`,
`decode_html_bytes`, `extract_html`, `extract_page_metadata`,
`extract_via_markitdown`, `fetch_url`, `html_blocked`, `html_error_kind`,
`html_read_in_full`, `http_get`, `medium_from_content_type`, `probe_url`,
`raw_file`, `relative_raw_path`, `render_url`, `text_hash`

### `zai_core.fetch.pdf`

`PdfSection`, `extract_pdf_sections`

### `zai_core.gate`

`CheckOutcome`, `NamedCheck`, `judge_check`, `judge_named_check`

### `zai_core.gate_governance` (experimental)

`EARNED_BY_PATTERN`, `GovernanceFinding`, `inventory_findings`,
`validate_inventory`

### `zai_core.judge`

`JudgeOutcome`, `JudgeSourceDoc`, `artifact_headings`, `merge_samples`,
`quoted_phrases`

### `zai_core.light` (experimental)

`Attempt`, `Draft`, `Reason`, `Result`, `Verdict`, `approve`, `check`, `human`,
`reject`, `run`

### `zai_core.netguard`

`NonPublicHostError`, `is_public_address`, `public_addresses`

### `zai_core.producers` (experimental)

`Jail`, `command`

### `zai_core.provenance`

`DEFAULT_RUN_ID_ENV`, `collect`, `file_sha256`, `git_state`

### `zai_core.rubric`

`EARNED_BY_PATTERN`, `Rubric`, `load_rubric`

### `zai_core.sandbox`

`BROKER_CLIENT_TIMEOUT_S`, `CAPABILITY_ARGUMENTS`, `CAPABILITY_COMMANDS`,
`AgentExecutionPolicy`, `Arg`, `BrokerContext`, `BrokerDenied`,
`BrokerResult`, `BrokerServer`, `CapabilityBroker`, `CapabilitySpec`,
`CredentialSpec`, `FailingCheck`, `GateFeedback`, `GateReason`,
`GateReportFeedback`, `JailRunner`, `LineageEntry`, `PolicyError`,
`SourceFetchResult`, `SourceSlice`, `SupervisorError`, `SupervisorPolicy`,
`SupervisorResult`, `gate_feedback`, `report_feedback`, `run_supervised`,
`supervisor_exit_code`, `supervisor_main`

### `zai_core.site`

`ClusterSummary`, `DiscoveredUrl`, `HotPath`, `LinkCandidate`, `RobotsResult`,
`SITE_USER_AGENT`, `SiteDiscovery`, `SiteInspection`, `SitemapHealth`,
`canonical_site_key`, `cluster_balanced_urls`, `discover_site`,
`extract_link_candidates`, `inspect_site`

### `zai_core.state`

`RestrictedWriter`, `SINGLETON_ITEM_KEY`, `StageCommitRequest`,
`StageEvaluationRequest`, `StageEvaluationResult`, `StageReport`,
`StageRuntime`, `VerdictRecord`, `ensure_state_schema`

### `zai_core.targets` (experimental)

`CallbackTarget`, `FileTarget`, `SqliteTarget`

### `zai_core.token_accounting` (experimental)

`collect`, `workflow_metrics`

## Experimental

These may change in a minor release:

- Run, check and save: `zai_core.light`, `zai_core.checks`,
  `zai_core.producers`, `zai_core.targets`, and the names `zai_core` re-exports
  from them.
- `zai_core.claude_judge`.
- `zai_core.zfetch` and the `zfetch` command. It has no Python names: the
  command is the interface.
- Token accounting: `zai_core.token_accounting`.
- Gate governance: `zai_core.gate_governance` and the `zai-core-gate-inventory`
  command.

## Exit codes

| Code | Module CLIs and `zfetch` (zcap envelope) | Supervisor executables (`supervisor_main`) | `stage` client inside the jail |
|---|---|---|---|
| 0 | `ok` | `ok` | the broker served the request |
| 1 | `red`: a gate refused | the supervisor itself crashed (traceback) | the broker refused the request |
| 2 | `invalid_input` | command-line usage error only | usage error, or no broker socket |
| 3 | `not_found` | | the broker is unavailable |
| 4 | `confirmation_required` | | |
| 5, 6, 8 | an approval is pending, denied or unavailable (zcap 1.0, only with a rules file) | | |
| 7 | `vendor_unavailable` | | |
| 9 | `vendor_error` | | |
| 10 | `internal_error` | | |
| 11 | `fetch_quality` (`zfetch`, and modules that declare it) | | |
| 120 | | `SANDBOX_FAIL_CLOSED` | |
| 121 | | `BROKER_FAILED` | |
| 122 | | `AUTHOR_EXIT_NONZERO` | |
| 123 | | any other failure status | |
| 124 | | `BUDGET_ABORT` | |
| 125 | | `AUTHOR_TURN_EXIT_STALLED` | |

The supervisor also prints one JSON object with the typed `status`,
`returncode`, `stdout`, `stderr` and `refused_hosts`. Read `status` first; the
exit code is a summary of it. A supervisor executable of your own gets the same
codes from `zai_core.sandbox.supervisor_exit_code(result)`.

The `exit_code` attribute of `ZaiCoreError` classes is not a process exit code.
`ModuleCapability` maps it to an outcome, as described under
[`zai_core.cli`](#module-notes). `zai-core setup` exits 0, 1 (a check failed or
you declined), 2 (it cannot run as asked) or 130 (cancelled).

## Module notes

- `zai_core.fetch` (needs the `fetch` extra): `FetchResult`, `FetchedResponse`, extraction and page-metadata
  value types/functions, fetch quality vocabulary, HTTP fetch, and
  content-addressed raw-path helpers used by consumers. `html_blocked` detects
  block pages; `"blocked"` is an HTML `error_kind` alongside `parse_empty` and
  `parse_thin` (a compatible 0.1.x addition). The `error_kind` values are listed
  under "Fetch outcomes" below. `ProbeAnswer`, `ProbeUnanswered`,
  and `probe_url` provide a reachability probe: HEAD followed by a ranged GET
  when needed, on the fetch transport. `ProbeUnanswered` chains the root cause.
  `HeadedFetch` (a compatible 0.3.x addition) is the opt-in for retrying a
  bot-walled render in headed Chrome: `fetch_url` and `render_url` take it as
  `headed=` and use it only for the hosts it names. Without it nothing changes
  but the render fallback's trigger, which is now HTTP 403, 405 or 503.
  Since 0.11.0 the named hosts also bound the headed window: a redirect or
  script that leads elsewhere is refused before the request is sent
  (`headed-redirect-not-allowed`; `fetch_url` then keeps the headless answer),
  and popups load nothing. A named host covers its subdomains, and a `www.`
  host also covers the bare domain (`www.example.org` covers `example.org`, not
  `other.example.org`). The headed profile is never expired or cleared by the
  library: delete its directory to drop its cookies.
  Hiding browser automation is on by default: the browser drops
  `navigator.webdriver` and the "Headless" label in its User-Agent and brands
  (`sec-ch-ua`, `navigator.userAgentData`), and
  `playwright-stealth` adds the plugins and `window.chrome` a headless Chromium
  lacks. Everything else it says about itself is its own. Set
  `ZAI_CORE_FETCH_HIDE_AUTOMATION=off` to turn all of this off (0.11.0).
  Responsible use: a bot wall says the site does not want automated traffic.
  Opt in only for pages you are allowed to fetch (check the site's terms and the
  law that applies to you), keep the request rate low, and stop if asked.
  Every fetch path (`fetch_url`, `http_get`, `render_url`, `probe_url` and the
  `zai_core.site` fetchers) reaches only public hosts (0.5.0 security fix, a
  behavior change): each connection, redirect hops included, is checked with
  `zai_core.netguard` and made to the address that passed, and environment
  proxies are not used. For the browser this holds since 0.10.1: all its traffic,
  WebSockets included, goes through a local proxy that makes the check, and
  WebRTC cannot use UDP. Before 0.10.1 a render followed redirects to private
  hosts. A refused `http_get`/`fetch_url` raises `IoError` with code
  `fetch-non-public-host`; a refused render fails with `playwright-render-failed`
  and names the refused host.
  The browser runs in Chromium's own sandbox and does not inherit the host's
  environment (0.10.1, a behavior change). Where the sandbox cannot start, a
  render raises `IoError` with code `browser-sandbox-unavailable`; see "Browser
  sandbox" in the README for the fix and the `ZAI_CORE_FETCH_CHROMIUM_SANDBOX=off`
  opt-out.
  Byte limits apply to the decoded body and hold in memory (0.10.1): bodies are
  decompressed incrementally, redirect bodies are never read, and one
  `Content-Encoding` (`gzip` or `deflate`) is accepted. Anything else, or a
  truncated or corrupt stream, fails: `fetch-failed` from `http_get`/`fetch_url`,
  status 0 from the site fetcher.
  Every request and render has a total time limit (0.11.0), apart from the
  per-read `timeout`. Keyword `total_timeout`, in seconds: `http_get` (default
  120, or `timeout` when longer), `probe_url` (default twice `timeout`),
  `zai_core.site.transport.default_fetch_text` (60) and
  `default_resolve_base_url` (30). `total_timeout_ms` on the headless, XML and
  headed renders (default: the navigation timeout plus 30, 30 and 45 seconds;
  headed adds the challenge and captcha waits). At the deadline sockets are shut
  down or the browser and its child processes are killed. `http_get`,
  `fetch_url` and the renders raise `ResourceLimitError` with code
  `fetch-deadline-exceeded`; `probe_url` raises `ProbeUnanswered` with it as the
  cause; `default_fetch_text` returns status 0 and `default_resolve_base_url`
  the URL it was given. `fetch_url` has no limit of its own: each request and
  render inside it has one.
  Size and memory limits (0.11.0). A limit reached raises `ResourceLimitError`;
  nothing is cut off silently. `render_url`, the headed render and
  `playwright_provider.render` limit the document and the rendered DOM
  (`max_bytes`, now 50 MiB when not given), `fetch_xml` the document
  (`max_bytes`, default 20 MB); one browser receives at most 200 MB:
  `fetch-byte-limit-exceeded`. The default site XML fetcher reports these and the
  deadline as status 0 with a warning. PDF, docx, epub and zip conversion
  (`fetch_url`, `extract_via_markitdown`, `zai_core.fetch.pdf.extract_pdf_sections`)
  runs in a child process without the host's environment, limited to 350 MB of
  resident memory (`conversion-memory-limit-exceeded`) and 300 seconds
  (`conversion-time-limit-exceeded`); markitdown's own budgets give
  `conversion-text-limit-exceeded` and `conversion-archive-limit-exceeded`.
  `extract_pdf_sections` takes `max_pages` (2000, `pdf-page-limit-exceeded`) and
  `max_chars` (10,000,000, `conversion-text-limit-exceeded`). The child limits
  resources; it is not a sandbox. `extract_html` and `extract_page_metadata`
  stop nesting elements deeper than 256 and keep their text.
  0.9.0 compatible additions: `FetchResult` has `final_url` (the URL after
  redirects; the request URL when the transport reports none), `rendered`
  (`True` only when the kept bytes came from a Playwright render, never when the
  render was unavailable and `fetch_url` fell back to HTTP) and `content_type`
  (the response media type without parameters, or `None`). `FetchedResponse`
  has `final_url`. The `IoError` that `fetch_url` raises for a non-2xx status
  (`fetch-non-2xx`) now carries `payload={"status_code": ..., "url": ...}`.
- `zai_core.light`, `checks`, `producers` and `targets` (experimental): see
  [Run, check and save](#run-check-and-save-experimental).
- `zai_core.netguard`: `public_addresses(host, port=None)` resolves a host and
  returns its addresses only if every one is globally reachable, raising
  `NonPublicHostError` otherwise (`OSError` if it does not resolve);
  `is_public_address` classifies one address. The broker's URL check and every
  fetch path share it. A consumer handler that fetches with its own client
  should check with it and connect to the returned addresses.
- `zai_core.site`: site discovery/inspection models and functions,
  `cluster_balanced_urls`, `canonical_site_key`, and `SITE_USER_AGENT`.
  0.11.0: `FetchedText` has `final_url` (default `None`), and relative links
  resolve against it. `inspect_site`, `discover_site` and `discover_feed_urls`
  take `per_host_limit` (default 1 request at a time per host) and
  `request_delay` (seconds between request starts, default 0). A sitemap walk
  makes at most 100 requests, failed ones included, and at most 20 advertised
  feeds are probed. `same_site` ignores a trailing dot, a default port and the
  spelling (Unicode or punycode) of an international name. `canonical_site_key`
  ignores a trailing dot but keeps that spelling, because consumers store the
  key. An unusable URL raises `ValidationError` (`site-url-invalid`, also a
  `ValueError`).
  `zfetch fetch` fetches a stored URL again when the stored result has an
  `error_kind`, or with `--refresh`; the row keeps its id.
- `zai_core.state`: `StageRuntime` and its request/result/report types,
  `VerdictRecord`, `SINGLETON_ITEM_KEY`, `RestrictedWriter`, and
  `ensure_state_schema`. `StageRuntime.verdict_history` returns raw per-verdict
  reports, newest first and optionally since a timestamp, for loop control
  that must count repetitions `report()`'s lineage deduplicates. "Newest" is
  the order of recording, not of the clock, and that order also decides which
  verdict a commit obeys. `since` must carry a UTC offset (0.10.0).
  `StageEvaluationRequest`, `StageCommitRequest` and the CLI `StageBinding`
  require `semantic_inputs` (0.5.0, incompatible): a digest for every input
  outside the artifact bytes the checks read, or `{}` to declare there are
  none; leaving it out is refused (`semantic-inputs-required`) because an
  undeclared input lets a changed upstream fact reuse an old green.
  State store version (0.12.0): a store older than the library is upgraded in
  place on first use; a store newer than the library is refused before anything
  is written to it (`ValidationError` `state-schema-newer`, naming both
  versions). `ensure_state_schema` takes the write lock before it decides what
  to apply, so processes may open one store at once. It leaves the connection's
  `foreign_keys` and `busy_timeout` settings as they were (incompatible: it
  used to turn `foreign_keys` on and leave it on). A module whose own tables
  rely on foreign keys sets `PRAGMA foreign_keys = ON` itself.
  `StageRuntime.evaluate` (0.12.0) waits up to 120 seconds for another writer
  before recording a result. If it still can't, it raises the
  `sqlite3.OperationalError` and the result is lost. An attempt left `running`
  is marked `error` (`recovered-stranded-attempt`) when the next attempt of the
  same stage instance is allocated; one that was still alive gets its own
  status back when it finishes.
  `StageEvaluationRequest.max_item_attempts` (0.12.0, optional, default no
  limit) limits authoritative attempts per module, stage and item key, counted
  across runs since that item's last commit. Attempts that reused a verdict are
  not counted, attempts that ended in an error are. Over the limit, `evaluate`
  raises `GateRefusedError` `item-attempt-limit` (details `used`, `limit`) and
  records nothing, unless the request would only reuse a verdict of this run;
  the module decides what happens to the item, for example `needs_review`.
  Feedback attempts are neither counted nor refused. A value below 1 is
  `invalid-max-item-attempts`. Keys that are shared by every run, such as
  `SINGLETON_ITEM_KEY`, share one count.
  `StageRuntime.finish_run(run_id, module=..., status=...)` (0.12.0) closes one
  run of the module with status `complete`, `needs_review` or `failed`
  (`run-not-found`, `run-identity-mismatch`). Inside a transaction the caller
  already holds, it joins it and the caller commits.
  `StageRuntime.finish_running_runs(..., idle_for=timedelta)` (0.12.0,
  optional) closes only runs that were created, and last started or finished an
  attempt, at least that long ago; without it every running run of the module
  is closed. A check in progress writes nothing, so choose more than the
  longest evaluation.
  In `domain_write` (0.12.0), `RestrictedWriter` also refuses `END` and
  transaction statements behind comments or semicolons, and runs no statement
  once the guard's transaction is gone. A transaction that ended inside
  `domain_write` is reported as `ValidationError` `guard-transaction-ended`;
  what was written before that may already be committed.
  `StageRuntime.commit` is idempotent per stage instance and artifact bytes
  (0.5.0): a repeated commit of already-committed bytes does not run the domain
  write again and returns the first commit's result as decoded JSON (tuples
  come back as lists); if that result was not JSON it is refused
  (`already-committed`). State
  connections must set `conn.row_factory = sqlite3.Row`; custom row factories
  are not supported.
  Experiment provenance (0.7.0, compatible): `StageEvaluationRequest` and the
  CLI `StageBinding` take an optional `provenance: Mapping[str, str]`, stored as
  JSON on the attempt (`zai_stage_attempts.provenance_json`, migration 004;
  at most 64 keys, values at most 1024 characters, anything else is refused with
  `invalid-provenance`). Conventional keys: `orchestratorRunId` (the Archon run
  id), `authorProvider`, `authorModel`, `authorPromptSha256`, `codeSha`,
  `codeDirty`, `zaiCoreCodeSha`, `zaiCoreCodeDirty`, `zaiCoreVersion`. The consumer
  may add any other key, for example `operatorMinutes` (zai-core has no timer; the
  consumer records the figure it measures) or author token counts.
  `StageRuntime.provenance_report(run_id=..., module=None)` returns one entry
  per committed artifact of the run: `stage`, `itemKey`, `artifactPath`,
  `artifactHash`, `committedAt`, `provenance` (from the attempt that produced
  the artifact; `{}` for older attempts), `attempts` (`total`, `authoritative`,
  `feedback`), `judges` (per llm check of the admitting verdict: `checkId`,
  `provider`, `requestedModel`, `reportedModels`, `tokenUsage`, `engineCalls`,
  `usageReportedCalls`, `samples`), `judgeTokens`, `judgeTokensAllVerdicts`
  (every original judge evaluation of the stage instance, rejected drafts
  included) and `tokenCoverage`. A feedback attempt runs deterministic checks
  only, so it spends no judge tokens.
- `zai_core.provenance` (0.7.0): `collect(repo=, files=, author_provider=,
  author_model=, orchestrator_run_id=, run_id_env="WORKFLOW_ID", extra=)`
  returns a provenance mapping filled from what the machine knows: zai-core's
  version and git SHA/dirty flag, the consumer repo's `codeSha`/`codeDirty`,
  `<name>Sha256` for each file in `files`, and the orchestrator run id (the
  argument, else the environment variable `run_id_env`; Archon substitutes
  `$WORKFLOW_ID` in bash nodes but a workflow must export it or pass it as
  an argument). `git_state` and `file_sha256` are its parts.
- `zai_core.gate`: the checks a stage runs.

  The function of a deterministic check is `fn(artifact_bytes, context)`:

  ```python
  def has_title(artifact_bytes: bytes, context: dict[str, object]) -> list[dict[str, str]]:
      if artifact_bytes.startswith(b"# "):
          return []
      return [{"code": "NO_TITLE", "message": "Start with a title line."}]


  check = NamedCheck("has-title", "deterministic", has_title)
  ```

  - It returns a list of reasons. An empty list passes. Each reason is a dict with
    `code` (UPPER_SNAKE_CASE), `message` (not empty) and an optional `path` (a
    string). Other keys are not allowed.
  - An exception, or a result of the wrong shape, makes the verdict `error`, with
    the reason `CHECK_EXECUTION_ERROR`.
  - `artifact_bytes` are the bytes the verdict hash covers. They are empty when
    the artifact file does not exist.
  - `context` holds the request's `context` plus `artifact_bytes`,
    `artifact_exists` (bool), `artifact_path` (`Path`), `gate_artifact_path` and
    `stage`. The names zai-core adds replace request keys of the same name.
  - A verdict is reused without calling the function again. Change the check's
    `revision` when the function's behaviour changes.

  An `llm` check returns a judge outcome instead; build it with `judge_check`.

  `judge_check(rubric, upstream_docs_fn=None)` takes a rubric path or a loaded
  `Rubric` (0.12.0), for example one with `model` replaced. The function it
  returns carries the rubric's hash, provider, model, effort and samples, and
  `NamedCheck` takes them over, so the check reuses a verdict only while all of
  them are unchanged. A wrapper function around it carries nothing: give the
  `NamedCheck` your own `revision` for what the wrapper adds (incompatible in
  0.12.0: the judge function's identity wins over values passed to
  `NamedCheck`). Every llm check is also bound to zai-core's judge runtime
  revision: when the judge's prompt, schema, merge or engine call changes a
  verdict, a release bumps it, says so in the changelog, and each open item is
  judged again once (0.12.0 does). Judge work folders older than 7 days are
  removed by a later judge call (0.12.0).
  Every check receives the artifact bytes the verdict hash covers as
  `ctx["artifact_bytes"]` (0.4.0, incompatible): the gate reads the artifact
  once, refusing symlinks and non-regular files, and checks must not re-read
  `ctx["artifact_path"]`. A wrapper that hands a judge a transformed view sets
  `ctx["artifact_bytes"]`; pointing the judge at a different `artifact_path`
  is refused (`judge-artifact-path-overridden`). The judge writes its prompt
  and raw outputs to a private directory recorded as `judgeMeta.judgeDir`.
  `contracts/verdict.schema.json` lists every judge-meta key the framework
  writes and is closed: a module that annotates a judge result (or returns
  its own `JudgeOutcome` from an llm check) puts its keys under
  `judge.extensions`, never beside the framework's.
  `StageRuntime` runs the checks and stores the verdict.
- `zai_core.judge`: the judge's result types and the helpers that read them. A
  judge runs through `zai_core.gate.judge_check`. `artifact_headings(text)`
  returns a Markdown text's headings, lower-cased with single spaces.
  `quoted_phrases(reason, headings=frozenset())` returns the phrases one
  finding's message quotes, lower-cased, without those `headings` and without
  phrases under 3 characters. `merge_samples(outcomes, rubric, artifact_text="")`
  merges samples by the rubric's `sampleRule`, as the judge does. It raises
  `ValueError` without an outcome, or when one is not `pass` or `fail`: an
  `error` sample is not a verdict.
  It returns a new `JudgeOutcome` whose `judge_meta` has only `sampleRule`,
  `sampleReasonCounts` and, when every sample failed without a shared blocking
  finding, `sampleDisagreement`. Judge meta (0.7.0) records `reportedModels` (what the engine says it
  ran; `claude` names it, `antigravity` exposes none) next to the requested
  `model`, and `tokenUsage` summed over every engine call of the check, retries
  and every sample included, with `engineCalls`, `usageReportedCalls` and, for
  multi-sample rubrics, `sampleTokenUsage`. `modelMismatch` (0.12.0,
  `{"requested", "reported"}`) is present when an engine call reported none of
  the requested model; family aliases (`sonnet`, `opus`, `haiku`, `fable`,
  `opusplan`), `[1m]` and date stamps are resolved, `default` and `best` are not
  compared. It does not change the status, and a flagged verdict is reused like
  any other. `antigravity` reports no model, so it is never flagged. A rate limit
  or quota that outlasts the waits is `JUDGE_QUOTA_EXHAUSTED` (0.12.0). Every judge jail, whatever its engine, runs in
  `network_class="egress"` (it was `host`): the engine reaches public internet
  hosts, its model API included, but no host-loopback service, host-owned
  address, LAN host or host abstract unix socket. Judging therefore needs pasta
  and nft like any egress jail; without them the outcome is an error with code
  `JUDGE_EXECUTION_ERROR` naming the `PolicyError`, never a run on the host
  network. `judgeMeta.networkClass` records the class.
- `zai_core.rubric`: `Rubric` and `load_rubric`. `allowUnsafeJudge: true` in
  rubric frontmatter (`Rubric.allow_unsafe_judge`) is the opt-in for a judge
  engine whose adapter declares `safe_for_untrusted_input = False`; without it
  the judge returns an error outcome with code `JUDGE_ENGINE_UNSAFE` before
  the engine runs. A rubric with an empty body is refused (0.12.0,
  `invalid-rubric`). `EARNED_BY_PATTERN` is the shape of `earnedBy`.
- `zai_core.cli`: `ModuleCapability`, `StageAdapter`, and `StageBinding` are the
  complete module-CLI surface. `ModuleCapability` declares the framework
  `red` (1) exit code; `not_found` (3) is reserved by zcap and is not
  redeclared. A `ZaiCoreError` raised inside a gate operation is translated by
  its `exit_code` attribute, which is not the process exit code:
  `GateRefusedError` (1) maps to a `red` outcome (process exit 1); 3 maps to a
  `not_found` `ZcapError` (exit 3); 4 (`IoError`, `ResourceLimitError`) maps to
  `VendorError` (`vendor_error`, process exit 9, as does an `error` verdict);
  any other undeclared code maps to `ConfigError` (`invalid_input`, exit 2).
  Domain outcomes such
  as `FetchQualityError` (11) map to their matching outcome status but must be
  declared by the consumer with `exit_codes` (for example,
  `{"fetch_quality": 11}`). The former `Registry`, `flag`, `positional`,
  `EXIT_CODES`, and standard JSON/no-spill/compact flag exports were removed
  after the `prov` migration; module CLIs declare operations through zcap.
- `zai_core.sandbox`: broker, jail, policy, supervisor, and `run_supervised`
  primitives.
  `CAPABILITY_ARGUMENTS` (each built-in capability's arguments) and
  `CAPABILITY_COMMANDS` (its verb in the `stage` client, where it differs) are
  for reading, for example in a consumer's tests. `BROKER_CLIENT_TIMEOUT_S` is
  how long that client waits for one answer, in seconds.
  The broker budget is `max_broker_calls`, in the policy file and on
  `AgentExecutionPolicy`. It counts the author's calls to the broker only. The
  `budget: max_tool_calls` of an Archon workflow node is a different setting: the
  provider plugin reads it and counts the tool calls of the author's own CLI. A
  run usually sets both. `Arg` and `CapabilitySpec` let consumers
  provide typed capability contracts through `CapabilityBroker(declarations=...)`;
  this was a compatible 0.1.x addition. The built-in broker capabilities are
  `source.fetch`, `source.get-slice`, `gate.run-deterministic`, `gate.run`, and
  `gate.report`. In 0.2.0, provider-only broker names moved to consumer
  declarations. In 0.3.0 (incompatible), every brokered result is validated
  against a closed model before it reaches the author: `CapabilitySpec` requires
  a keyword `result` model, the built-ins use `SourceFetchResult`, `SourceSlice`,
  `GateFeedback` and `GateReportFeedback`, and `gate_feedback` /
  `report_feedback` project verdict and stage reports onto the gate models.
  `BrokerResult` is a closed base class for consumer models. From 0.12.0
  (incompatible) `gate_feedback` and `report_feedback` replace the text of
  internal errors (`CHECK_EXECUTION_ERROR`, `JUDGE_EXECUTION_ERROR`,
  `JUDGE_ENGINE_UNAUTHENTICATED`, `JUDGE_UNSAFE_WORKDIR`) with the check id and
  error type, and the broker's byte budgets count the UTF-8 it sends, no longer
  `\uXXXX` escapes.
  `CapabilityBroker(call_log=...)` (0.12.0, optional) is called once per
  dispatched request, after it was served or refused, with a mapping of `at`,
  `runId`, `externalId`, `capability`, `arguments`, `ok` and, for a failure,
  `error`. Arguments are the author's own, unredacted. An exception from the
  log is a `RuntimeWarning` and does not change the call's result. For AGY `--print` with a
  private capture root, `run_supervised` watches a completed final transcript response and allows
  `turn_exit_grace_s` (default 20 seconds) for normal exit. A stalled process is
  reaped and returns `SupervisorResult.status == "AUTHOR_TURN_EXIT_STALLED"` with
  a short reason. Probe failures return `SANDBOX_FAIL_CLOSED`. Broker failure and
  external abort retain precedence.
  `JailRunner.argv` no longer carries the jail environment (no `--clearenv` or
  `--setenv`); run it with `env=JailRunner.env(policy)`, as `JailRunner.run`
  does. `network_class="egress"` requires pasta and
  nft and rejects private and host-owned destinations
  (`contracts/agent-execution-policy.md`). `network_class="allowlist"` (0.12.0, a
  policy file's `"net": {"allow": [...]}`) limits the author to
  `AgentExecutionPolicy.allowed_hosts` on port 443 through a proxy that
  `run_supervised` starts; `SupervisorResult.refused_hosts` names what it refused.
- `zai_core.adapters`, `zai_core.atomic`, and `zai_core.errors`: the `ADAPTERS`
  registry with its two judge engine adapters, `AntigravityAdapter`
  (`antigravity`) and `ClaudeCliAdapter` (`claude`, a compatible 0.2.x
  addition), plus `EngineAdapter`, `EngineRequest`, `EngineResult` and
  `AdapterPrereqs`; atomic file writes; and the public error taxonomy
  demonstrated by consumers. A rubric selects its engine by its `provider`
  frontmatter key. `EngineAdapter.safe_for_untrusted_input` says whether the
  engine runs with tools and network off; `AntigravityAdapter` declares
  `False` (agy has no tools-off switch and runs with
  `--dangerously-skip-permissions`), `ClaudeCliAdapter` declares `True`
  (`--tools ""`). An adapter without the attribute is treated as safe.
  From 0.12.0 (incompatible) `ClaudeCliAdapter.argv` holds no prompt: the CLI
  reads it on stdin, from the file `stdin_path(req)` names. `AntigravityAdapter`
  returns `None` there and keeps the prompt on argv. A subclass that replaces
  `argv` inherits this.

The console commands are `zfetch`, `stage`, `zai-core` and
`zai-core-gate-inventory`. `zai-core setup` is the
guided setup (host checks, credential, Archon plugin config; `--non-interactive`
for scripts).

`zai_core.sandbox.supervisor_main(broker_factory, *, snapshot=None, argv=None,
prog=None)` is the command line of your supervisor executable: every flag the
Archon plugin passes, the signals, the JSON result line and the exit code.
`broker_factory(policy, execution_policy)` returns the broker for one run.
`snapshot(policy)` may return the function that `run_supervised` takes as
`snapshot`. An executable that parses the flags itself and calls `run_supervised`
keeps working. It must accept `--credential KIND:PATH`, which the plugin passes
when `auth: subscription-relay` (`CredentialSpec.parse_flag`), and `--stdin-file`.

The supervisor policy file has an optional `credential` key for the host-side
credential relay in `contracts/agent-execution-policy.md`. `AdapterPrereqs`
gained an optional `credential` field; `AgentExecutionPolicy` an optional
`relay_port`.

`run --stdin-file PATH` (0.11.0) gives a host file to the jailed
command as standard input; without it stdin is `/dev/null`. `run_supervised` and
`JailRunner.run` take the same as `stdin_path=None`. The path must be a regular
file and is opened without following a symlink; anything else is a refused run
(`SANDBOX_FAIL_CLOSED`). The jail gets a private read-only copy, never a
descriptor of the host file. A consumer's own supervisor executable that wants to
serve long prompts must accept the flag and pass it on as `stdin_path`.

Since 0.12.0 (**incompatible** where marked):

- **Incompatible:** `SupervisorPolicy.from_file` and `run_supervised` refuse a
  `run_id`, `stage` or `item_key` that is not one path segment, and an
  `rw_output` that is not below `output_root` (default: the packet's folder).
- **Incompatible:** `AgentExecutionPolicy.validate` refuses a broad
  `output_path`, and `network_class="host"` without `allow_host_network=True`.
- `SupervisorPolicy` has optional `output_root` and `engine` fields. `engine:
  agy` turns on turn-stall detection for `--print` runs. A command named `agy`
  is refused (`SupervisorError`) when the policy has no `engine`.
- `SupervisorPolicy.from_file` and `run_supervised` raise `SupervisorError` for a
  refused policy or capture root. `supervisor_main` reports it as
  `SANDBOX_FAIL_CLOSED`, exit 120; an executable without it should do the same.
- Seeded files are removed after each run. A run with `reuse_capture_root` copies
  them in again from the same host files.
- **Incompatible:** `claude_auth.relay_credential` returns `None` only when there
  is no `config.json`; `token_accounting.collect` raises `ValueError` for a
  database whose usage rows it cannot read.

## Run, check and save (experimental)

`zc.run(producer, key=, store=, inputs=, checks=, judge=, save_to=,
max_rounds=3)` asks the producer for a draft, checks it, and repeats with the
reasons until a draft passes. `zc.check(data, ...)` is one round on bytes you
already have, for a caller that owns the loop. Examples:
[extract-price](examples/extract-price/extract.py) and
[quoted-summary](examples/quoted-summary/summary.py). From a workflow engine:
[docs/engines.md](docs/engines.md).

**Result.** `status`, `reasons`, `hash`, `data`, `text`, `round`, `max_rounds`,
`saved`, `store`, `job`. `print(result)` says it in words.

| `status` | Meaning | Saved |
|---|---|---|
| `passed` | the stored bytes passed every check and the judge | yes, if there is a `save_to` |
| `rejected` | a check, the judge or a person said no | no |
| `error` | something could not run or be read. The draft is kept | no, except as below |
| `waiting` | the judge returned None: someone decides later | no |
| `conflict` | the destination is not what the job first saw | no |

An `error` with code `SAVE_FAILED` means the save was not recorded. The file may
already hold the passed bytes, or the callback may already have run. Run again.

**Job and resume.** A job is named by `key` and the content of `inputs`. A
changed input is a new job. Every draft is stored before anything looks at it,
and rounds are counted across processes. Running again checks the stored draft
again, so the checks may run many times; the producer is not asked while a draft
can still pass, and a judge that gave a verdict is not asked again about that draft under the same
`identity`; one that returned None is asked on every run until a person decides. A job that
has saved is finished: its checks do not run again and it is not written again.
One process works on a key at a time; another gets `error` with code `BUSY`.
A producer or judge call that is interrupted before it returns is paid again.

**Checks** are functions `(draft) -> list[str | Reason]`. An empty list passes;
an exception, or any other return value, is `error`. `draft` has `data`, `text`
and `inputs`. A check that keeps raising for one draft keeps the job in `error`.

**Judge.** A function `(draft) -> Verdict | None` with a non-empty `identity`
string. `Verdict(True)` passes; `Verdict(False, reasons)` rejects. It runs only
when every check passed. `judge=zc.human` waits for `zc.approve(store, key,
hash)` or `zc.reject(store, key, hash, reasons)`; any judge that returns None waits
for the same two calls. If the same draft waits under one key for different
inputs, both also need `job=result.job`. A person's rejection holds for that draft
even if the script changes its judge; an approval does not overrule a judge that
said no. The library does not check who
calls these.

**Claude judge.** `zc.claude_judge(rubric, model=, inputs=(), effort=None,
timeout=480)` is a judge that runs your installed `claude` program once per
draft, with the login it has (subscription or API key). The library does not
read, copy or pass on a credential.

```python
result = zc.run(
    write_summary,
    key="summary-42",
    store="gate.db",
    inputs={"source": source},
    judge=zc.claude_judge(
        "Fail a summary that states anything the source does not.",
        model="claude-haiku-5-5",
        inputs=["source"],
    ),
    save_to="summary.md",
)
```

- `rubric` is the rubric text, or the path of a file. A string that names a file
  is read. A one-word string that looks like a path and names no file is refused.
  A plain text rubric rejects with the code `RUBRIC_NOT_MET`. A file in the
  [`zai-rubric.v1`](contracts/rubric.schema.json) format also gives the codes,
  advisory codes, scope and effort. Its `model` is not used. It needs `provider:
  claude`, one sample and no upstream stages. A draft with only advisory findings
  passes, and they are not kept.
- `model` is required. It is what `claude --model` takes: a full name, or a family
  name such as `haiku`. `default`, `best` and `opusplan` are refused.
- `inputs` names the job's inputs the judge sees. **By default it sees none**,
  only the draft: what it sees leaves your machine.
- `effort` is `low`, `medium`, `high`, `xhigh` or `max`. Without it, `claude`
  decides. A model without effort levels ignores it.
- `identity` changes with the rubric text, scope and codes, `model`, `effort`,
  `inputs`, and with the prompt or schema of this library. It holds no path and no
  rubric text. It does not change when the `claude` program changes, or when a
  family name such as `haiku` starts to mean a newer model.
- Only a well-formed verdict from the requested model passes or rejects.
  Everything else raises a `ZaiCoreError`, so the job is `error`, the draft is
  kept and the next run asks the judge again. There is no retry inside one call.
  Codes: `judge-not-found`, `judge-not-started`, `judge-timeout`, `judge-failed`,
  `judge-unauthenticated`, `judge-malformed`, `judge-wrong-model`,
  `judge-isolation`, `judge-tool-use`, `judge-output-limit`,
  `judge-input-too-large`, `judge-input-not-text`. Nothing is cut off: the draft,
  the rubric and the named inputs must fit in 124 KiB together.

**What the judge's `claude` can reach.** It runs in an empty temporary folder
with no tools and no MCP servers, and without your settings files, hooks,
`CLAUDE.md`, memory, skills and plugins. No `@path` in a draft or an input
attaches a file. The judge refuses a verdict (`judge-isolation`) unless `claude`
reports no tools, no MCP servers and no plugins but its built-in ones. A draft
can still try to talk the judge into passing it.

Of your `CLAUDE*` environment variables (`CLAUDECODE` included) only these reach
`claude`: `CLAUDE_CONFIG_DIR`, `CLAUDE_CODE_OAUTH_TOKEN`,
`CLAUDE_CODE_USE_{ANTHROPIC_AWS,ANTHROPIC_GOOGLE_CLOUD,BEDROCK,FOUNDRY,MANTLE,VERTEX}`,
the matching `CLAUDE_CODE_SKIP_*_AUTH`, `CLAUDE_CODE_DISABLE_EXPERIMENTAL_BETAS`,
`CLAUDE_CODE_CERT_STORE`, `CLAUDE_CODE_CLIENT_{CERT,KEY,KEY_PASSPHRASE}` and
`CLAUDE_CODE_PROXY_RESOLVES_HOSTS`. So a script started from inside Claude Code
does not hand its session or its plugins to the judge.

This is **not a jail**. `claude` is a normal process of your user. It gets all
your other environment variables, and the judge sets a few of its own. Some of
yours, such as `MAX_THINKING_TOKENS` or `ANTHROPIC_DEFAULT_HAIKU_MODEL`, can
change a verdict without changing `identity`. Managed (policy) settings still
apply. A plugin that managed settings force cannot be told from any other in
what `claude` reports, so on such a machine every verdict is refused. Settings
files are not read, so a login or a provider that only a settings file configures (such as
`apiKeyHelper`) does not work: use `claude`'s own login or environment variables.

It needs `claude` 2.1.169 or newer, the version that added `--safe-mode`. Tested
with 2.1.358. A `claude` that does not know a flag ends in `judge-failed`.

**Saving.** Only the stored bytes that were judged are written.

| `save_to` | Guarantee |
|---|---|
| a path or `FileTarget(path)` | atomic replace, finished by a rerun after a crash: effectively once |
| `SqliteTarget(store, write)` | `write(writer, data)` and the receipt are one transaction: exactly once. The database is the store |
| `CallbackTarget(write)` | `write(data, sha256)` is called at least once. It must be idempotent on the hash and do its own compare-and-swap |

Both callback targets are told apart by the function's name. Give `identity=` for a
lambda or a `partial`, and when one function or method serves several destinations.

A file target records the destination before the producer runs and refuses
symlinks and non-files. The lock binds writers that use this library: an editor
that writes between the comparison and the rename can still be overwritten. On a
file system without hard links a new file is created by rename, with the same
limit. A replaced file keeps its permission bits, not its owner, ACL or hard
links. The store is locked for writing while a save runs, so keep callbacks
short.

**Command producer.** `zc.command(argv, output=None, cwd=None, timeout=600,
max_bytes=10 MiB, jail=None)` returns `ask(prompt) -> bytes`. No shell. The
prompt goes to stdin, or replaces `{prompt}` in an argument. A failed run is
`error` and uses no round.

**Jailed command (Linux).** With `jail=zc.Jail(...)` the command runs in the
bubblewrap jail of `zai_core.sandbox`:

```python
ask = zc.command(
    ["/usr/bin/python3", "/workspace/inputs/write.py"],
    output="note.md",
    jail=zc.Jail(inputs=["write.py", "source.txt"]),
)
result = zc.run(
    lambda attempt: ask(attempt.feedback),
    key="note",
    checks=checks,
    store="gate.db",
    save_to="note.md",
)
```

| Inside the jail | |
|---|---|
| Files | `/usr`, read-only. The `inputs`, as read-only copies in `/workspace/inputs/<file name>` (of a link, the name of the file it points to). The program `argv[0]`, if it is a file outside `/usr`, and that one file only. Nothing else of your files: not the home folder, not the store |
| Writable | the folder the command starts in: new and empty for each run, removed afterwards. `output` is a file name in it. `/tmp` and `/dev/shm` are private and in memory |
| Network | none. `hosts=[...]` allows those names on port 443 through `HTTPS_PROXY`; no name resolves inside. Needs `passt` and `nft` |
| Environment | `PATH=/workspace/bin:/usr/bin:/bin`, `HOME=/tmp` and your `env`. Nothing of yours |
| Credential | `credential=zc.sandbox.CredentialSpec(kind, path)` stays on the host. The command gets `ANTHROPIC_BASE_URL` of the relay and a per-run secret. Needs `passt` and `nft` |

A model CLI that is one executable file works as `argv[0]`:

```python
from pathlib import Path
from zai_core.sandbox import CredentialSpec

key = Path("~/.config/zai-core/anthropic-api-key").expanduser()
ask = zc.command(
    ["claude", "-p"],
    jail=zc.Jail(credential=CredentialSpec("anthropic-api-key", key)),
)
```

A program that needs more of its own files outside `/usr` (a virtual
environment or a package tree in your home folder) does not start. A system
name that links through `/etc/alternatives` (`awk` on Debian) works as
`argv[0]`, but a program inside the jail does not find it by that name.

`cwd` is refused with a jail, as is an `output` that is absolute or holds `..`:
there is no way to name another writable folder, so the store and the
`save_to` file cannot be written from inside. A wrong `Jail` raises
`ValidationError` `invalid-jail`. A jail that cannot start (no `bwrap`, user
namespaces blocked, a missing tool, input or credential file) raises `IoError`
`jail-not-started`; inside `zc.run` it is a `PRODUCER_ERROR`. The command never
runs outside the jail instead. No process of the run is left when it returns,
times out or the caller is killed.

What the jail does not do:

- It has no limit on memory, processor time, processes or disk space. `max_bytes`
  bounds stdout, stderr and the `output` file, not the other files the command
  writes.
- It has no system call filter. The protection is that of the kernel's
  namespaces.
- All of `/usr` is readable, `/usr/local` included.
- With a network (`hosts` or `credential`), the command can see the name,
  addresses and routes of the host's outward network interface, a public IPv6
  address included: `passt` copies them.
- An allowed host can be sent anything the command can read, the prompt and the
  inputs included. The content of the connection is not inspected. While it
  runs, the command can spend the relayed credential.
- Nothing checks `env`, the inputs or `argv` for secrets beyond the usual
  credential variable names and the `credential` file itself. Arguments, a
  `{prompt}` among them, are visible in the host's process list.
- The answer is still untrusted: checks and a judge must not execute it.

**Ready-made checks**, in `zc.checks`: `schema(Model)`, `quotes_in(name)`,
`links_reachable(max_links=20, timeout=10)` and `numbers_in(name, words=None)`. They show
less than they may seem to: a number or a quote occurs in the input, not that it
is the right one or who said it. `numbers_in` checks the draft's digits; in the
input it also reads German and English words for 2 to 99, and those you add:
`words={"trois": 3, "mille": 1000}`. `quotes_in` reads double quotes only.
In a JSON draft they read field names too, except `numbers_in`.
`links_reachable` lets whoever writes the draft make your machine request any
public URL.

**The store** is a SQLite file, with a folder `<store>.locks` next to it. It
holds every draft, so it may hold personal data. Nothing expires: delete it when
you no longer need to resume. A new store is readable by its owner only. Use a
local disk, on Linux or macOS. Older zai-core versions refuse a store this one
has used (state schema 6).

**Without a jail.** A producer with a shell can edit the store, the checks or the
destination. Keep `store` and `save_to` outside the folder it can write. Even
then this protects against mistakes, not against a hostile agent.

## Fetch outcomes

`FetchResult.error_kind` is `None` or one of this closed set:

| `error_kind` | Medium | Meaning |
|---|---|---|
| `blocked` | html | A block or challenge page, not the document asked for. |
| `parse_empty` | html, docx, epub, zip | No text came out: an empty page, or a file that could not be converted. |
| `parse_thin` | html | Too few words to trust as the whole page. |
| `pdf_scanned` | pdf | Almost no text layer. |
| `pdf_too_large` | pdf | The file is over `PDF_MAX_BYTES`. |
| `conversion_limit` | pdf, docx, epub, zip | Converting the file ran past a resource limit; its text is not returned (added in 0.11.0). |

- Extraction keeps what a form contains, but not its fields, option lists, labels
  or buttons. A form that is a cookie banner or dialog is left out whole: it is
  marked `cookie`, `consent`, `gdpr` or `dsgvo` (id, class or aria-label, on it
  or an ancestor below `body`), sits in a dialog, or has inputs named for
  cookies. A marked form that holds most of the page and is laid out as one (an
  `h1`, `main`, `article`, `nav`, or 15 link targets) is kept.
- A binary content type decides how a response is read. The URL suffix (`.pdf`,
  `.epub`, `.zip`, `.docx`) counts only when the content type is missing or
  generic (such as `application/octet-stream`), or when the body starts with that
  format's signature. `binary_kind` takes the body as `content=` for the last rule.
- `extract_via_markitdown` returns empty markdown for a payload it cannot convert
  and raises `ResourceLimitError` for one over a resource limit.
- The `fetch` extra reads Word documents (`.docx`) since 0.11.0.
- A render that `fetch_url` tries on its own (a thin page, or HTTP 403, 405 or
  503) and that fails to load keeps the HTTP answer: the page is classified as
  above, or the HTTP status raises `fetch-non-2xx`. `render=True` still raises.
- `zfetch fetch` (experimental) answers a block page with status `fetch_quality`
  (exit 11). The bytes are kept under `raw_path`; no source row is written.

## Compatibility and internal paths

Consumer code imports the package modules above, not implementation paths such
as `zai_core.fetch.extract`, `zai_core.fetch.http`, `zai_core.fetch.rawstore`,
`zai_core.site.models`, `zai_core.site.url`, or `zai_core.sandbox.supervisor`.
`zai_core.state.migrations`, `zai_core.state._ledger`, and framework SQL are internal.

Raw ledger functions are private. `StageRuntime` covers them: `evaluate`,
`commit`, `report`, `finish_run` and `finish_running_runs`.

zcap 0.7 to 1.x (distribution `zcap-python`; the import package stays `zcap`) is the
implementation of record for capability declarations, introspection, process
envelopes, exit-code mapping, and bounded JSON output.
zai-core module CLIs subclass its capability facade rather than maintaining a
parallel registry.

## Migrating from zanco 0.7

zai-core 0.8.0 is the library formerly named `zanco`. Data already stored keeps
working. Everything a person or a program writes uses the new names.

Changed names:

- Distribution `zanco` is now `zai-core`; import package `zanco` is now
  `zai_core` (`from zai_core.state import StageRuntime`). There is no `zanco`
  alias package.
- Console scripts: `zanco` is `zai-core`, `zanco-sandbox` is gone,
  `zanco-gate-inventory` is `zai-core-gate-inventory`. `stage` and `zfetch` keep
  their names. A consumer's `supervisorBin` must point at its own supervisor
  executable. See
  [examples/hello-note/supervisor.py](examples/hello-note/supervisor.py).
- `ZancoError` is `ZaiCoreError`.
- Provenance keys written by `zai_core.provenance.collect` are `zaiCoreVersion`,
  `zaiCoreCodeSha` and `zaiCoreCodeDirty` (were `zanco*`).
- The framework tables are `zai_*` (see migration 005). Consumer SQL that reads
  `zanco_runs`, `zanco_verdicts` and the other framework tables must use the new
  names.
- The jail's runtime paths are `/run/zai-core` and `<runtime dir>/zai-core`.

- Environment variables are `ZAI_CORE_*`. A `ZANCO_*` variable is not read.
- The config folder is `~/.config/zai-core/` and the headed-Chrome profile is
  `$XDG_STATE_HOME/zai-core/chrome-profile`. The old `zanco` folders are not
  read, moved or copied. While the new one does not exist and the old one does,
  zai-core says what to move: in `zai-core setup`, in the judge's "no
  credential" error and, for the profile, in a headed render
  (`headed-profile-moved`). A relay selection (`config.json`) that is only in the
  old folder is refused, also when the new folder exists, so the host token never stands in for it.
- A rubric's `contractVersion` is `zai-rubric.v1`. `zanco-rubric.v1` is refused.
  Editing the line changes the rubric's hash, so open items of its gate are
  judged again once.

Stored data:

- `verdict.schema.json` accepts `zai-verdict.v1` and `zanco-verdict.v1`, so
  stored verdict JSON still validates.
- Gate-definition fingerprints are unchanged: the internal revision tags
  `zanco-verdict.v1` and `zanco-gate.v2` are still hashed, so verdicts already
  stored are still reused instead of being re-judged.
- Migration 005 renames every `zanco_*` table and index to `zai_*` (tables
  `schema_version`, `runs`, `stage_instances`, `stage_attempts`, `artifacts`,
  `verdicts`; the four indexes), in one transaction. `ensure_state_schema` reads
  the schema version from `zai_schema_version`, or from `zanco_schema_version`
  when the store has not been migrated yet, so a store at any version 1 to 4
  upgrades in place on first use and a store at 5 is left alone. A failure
  leaves the old schema untouched. Migrations 001 to 004 still create the old
  names; a fresh store runs all five. Back up a production store before the
  first run: once migrated, zanco 0.7 can no longer open it.
