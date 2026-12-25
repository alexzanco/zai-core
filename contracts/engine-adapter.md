# Engine adapter contract (zai-adapter.v1)

The adapter is the single seam between zai-core and any LLM execution. It is
used by the judge-runner (inside `gate run`) and available to nothing else
in module repo code (playbook principle 7). Every execution is a fresh
process — a clean session by construction. Adapters shell out to headless
agent CLIs, never to a model API from repo code. The CLI's model access is an
API key by default; relaying a subscription is opt-in (see the README).

## Interface

```python
class EngineAdapter(Protocol):
    id: str          # 'antigravity' | 'claude'
    supports_schema: bool
    supports_effort: bool

    def prerequisites(self) -> AdapterPrereqs: ...
    def is_auth_failure(self, engine_meta: Mapping[str, object]) -> bool: ...
    def execute(self, req: EngineRequest) -> EngineResult: ...
```

### EngineRequest

| field         | type            | meaning                                             |
|---------------|-----------------|-----------------------------------------------------|
| `prompt_path` | path            | prompt containing the rubric and immutable inline judge data |
| `input_paths` | list[path]      | empty for judge execution; not a judge input channel |
| `workdir`     | path            | private capture directory; not an artifact/source input channel |
| `model`       | str             | engine-specific model id                            |
| `effort`      | low/medium/high | mapped to the engine's reasoning-effort flag        |
| `output_schema` | JSON schema \| None | when set, the session must emit exactly one JSON object |
| `timeout_s`   | int             | hard kill after this; result status `error`         |
| `no_tools`    | bool            | required `True` for a judge; adapter disables tools |

For a judge, zai-core reads the artifact and declared upstream documents itself,
serializes them with the rubric into the prompt, and labels that fenced payload
immutable data rather than instructions. The adapter receives no file paths to
inspect, runs in a fresh temporary execution directory, and must invoke the
engine with tools disabled. This is a pure classification seam, not an author
filesystem policy.

### EngineResult

| field             | type                      | meaning                                  |
|-------------------|---------------------------|------------------------------------------|
| `status`          | `ok` \| `malformed` \| `error` | `malformed` = ran fine, output failed schema validation; `error` = process/transport/quota failure |
| `output_json`     | object \| None            | parsed, schema-valid output (iff `ok`)   |
| `raw_output_path` | path                      | full raw output, always written (capture for audit/replay) |
| `duration_ms`     | int                       |                                          |
| `engine_meta`     | object                    | adapter-specific (model actually used, tokens if reported) |

## Rules

1. **Fresh session per execute.** No session reuse, no conversation state.
   Persisted-session features of any engine are out of contract here.
2. **The adapter does not retry.** Retries are the judge runner's job, and
   each is recorded in the verdict's judge metadata. The runner asks again
   once after `malformed` output (`judge.retried`, `retryReason`); once after
   a transient `error` (`engineRetries`, `engineRetryReason`; never after an
   authentication failure); and up to three times after a per-minute quota
   error the adapter reports with `quota_retry_after` (`quotaWaits`; a quota
   that resets later than that fails at once with `JUDGE_QUOTA_EXHAUSTED`).
   Every retry uses the same engine, model and effort. An `error` that
   persists is a loud halt: the check's status is `error`, never `fail`
   (playbook: no fallbacks, no heuristic stand-ins).
3. **The adapter does not interpret.** It never inspects `output_json`
   beyond schema validation, never rewrites, never fills defaults. Transport-envelope
   unwrapping of `structured_output` is permitted; it is not interpretation of judge
   content.
4. **Raw output is always captured** to `raw_output_path`, ok or not —
   verdicts must be auditable and replayable.
5. **Determinism of dispatch.** Model, effort, and provider come from the
   rubric frontmatter (or the caller); the adapter must not fall back to a
   different model silently. Unavailable model = `error`.
6. **Capabilities are declared.** Every adapter explicitly declares whether it
   supports schemas and effort dispatch. The judge refuses a
   required capability gap before invoking the engine.

## v1 adapters

| id           | invocation shape (indicative)                                  |
|--------------|----------------------------------------------------------------|
| `antigravity`| `agy --print <prompt> --model <model> --effort <effort> --output-format json --json-schema <path>` |
| `claude`     | `claude -p < prompt --model <model> --effort <effort> --output-format json --tools "" --no-session-persistence --json-schema <schema>` |

Exact flags are implementation detail, pinned by adapter tests when the
library lands (consumer milestone 1). The contract above is what freezes.

## Erratum — 2026-07-29 judge-01-antigravity-only-engine-seam

The former multi-adapter table is superseded: `antigravity` is the sole v1
adapter. The `claude-code` and `codex` templates were removed under playbook
8a; retaining unproven alternatives would be speculative hardening.

## Erratum — 2026-07-29 judge-06-engine-seam-collapse

The former `supports_tool_disable = false` sentence is superseded. Judge-02's
jail, with `tool_names=frozenset()` and `max_broker_calls=0`, is the enforcement
of record for tool freedom. Host prerequisites and vendor authentication-failure
classification are adapter-owned through `prerequisites()` and
`is_auth_failure()`.

## Erratum — 2026-11-22 claude judge adapter

The "sole v1 adapter" sentence above is superseded. `ClaudeCliAdapter`
(`id = "claude"`) runs the unmodified `claude -p` binary inside the same judge
jail, with tools switched off and a `claude setup-token` token as its only
credential (`zai_core.claude_auth`). It was added for a consumer whose rubrics have
named `provider: claude` since 2026-11-22. Both adapters are registered in
`zai_core.adapters.ADAPTERS`.

## Erratum — 2026-12-10 judge authentication

The Antigravity judge no longer receives the D-Bus session bus.
`prerequisites()` checks the host AGY token file (channel `token-file`), and the
judge runtime seeds a copy into the jail's private HOME.

## Erratum — 2026-12-21 unsafe judge engines (REV-P1-017)

"The adapter ... must invoke the engine with tools disabled" is not true of
`antigravity`: agy has no switch that turns tools off, runs headless only with
`--dangerously-skip-permissions`, and the judge jail gave it host network and
a copy of the AGY OAuth token. Tool use is detected only after the run, from
the captured transcript. A prompt-injected artifact can therefore make the
judge act and send the token anywhere.

Adapters now declare `safe_for_untrusted_input`. `AntigravityAdapter` declares
`False`, `ClaudeCliAdapter` `True` (`--tools ""` removes every tool before the
model reads the prompt). The judge refuses an unsafe engine with
`JUDGE_ENGINE_UNSAFE` before any engine call unless the rubric sets
`allowUnsafeJudge: true`; an allowed run records `unsafeJudgeAllowed: true` in
its judge metadata. Use `provider: claude` for artifacts an untrusted author
wrote.

## Erratum — 2026-12-21 judge network class (REV-P1-009)

Judge jails no longer share the host network namespace. `judge_check` builds
every judge policy with `network_class: egress` (`judge.JUDGE_NETWORK_CLASS`):
pasta gives the jail its own namespace with outbound NAT, and an nftables
table rejects loopback, private, link-local and host-owned destinations (see
`agent-execution-policy.md`). Both engines keep working: `claude` needs only
DNS and HTTPS to `api.anthropic.com`; agy reads its seeded token file and
reaches Google's public endpoints, the posture agy authors already run in, so
no engine keeps `host`, not even an `antigravity` rubric with
`allowUnsafeJudge: true`. Missing pasta or nft makes the jail raise
`PolicyError` before launch; the judge reports it as `JUDGE_EXECUTION_ERROR`
at once, without the engine retry, and never falls back to the host network.
The run records `networkClass` in its judge metadata.

This closes host and LAN reach, not exfiltration: a judge can still connect to
any public host. An agy judge that obeys an injected artifact can send its
token anywhere public, which is why `antigravity` stays
`safe_for_untrusted_input = False`. Only a vendor allowlist (an egress proxy
in front of the model API, with the credential injected outside the jail)
would confine that.
