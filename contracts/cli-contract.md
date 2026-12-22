# Module CLI contract (zai-cli.v1)

Binding for every module CLI (every consumer's own CLI) and for `zfetch`.
Agents are the primary user; humans benefit as a side effect. Source research: the agent-native CLI principles (Chow 2026, drawing on
Cloudflare's Wrangler rebuild and HeyGen's CLI) — this contract is the distilled,
versioned form.

Enforcement: everything `zcap` can make true by construction (uniform envelope,
`agent-context` generation, exit-code taxonomy, effect classification,
vocabulary validation at declaration time, and — because a pydantic argument
model can only produce long options — the options-only rule) is enforced there
— "manually enforcing consistency through reviews is Swiss cheese." The rest is
reviewed against this document. `zai_core.cli` supplies only `ModuleCapability`,
the stage-gate overlay over `zcap.Capability`; it is not a second registry.

## Versioning

`zai-cli.v1` covers this document and the `agent-context` shape. Breaking
changes (removing/renaming a required behavior, changing the envelope or exit
taxonomy) bump the major version. Additive changes (new optional flags, new
`agent-context` fields) do not. This additive round leaves the contract at
`zai-cli.v1`. The independently detectable `agent-context` `schema_version`
is 4 (zcap's `agent_context.SCHEMA_VERSION`), and `contract_version` is `zcap-cli.v1`: module CLIs now report zcap's
contract identity rather than a separate one, and pin the version they were
built against in `agent-context`.

The zcap convergence is complete: `zfetch` and `prov` emit the `zcap.v3`
process envelope, and `agent-context` reports `schema_version` 4 with
`contract_version` `zcap-cli.v1`. Every emitted JSON document, including its
terminating newline, is at most 4096 bytes. An oversized envelope has its
`result` (or its error details) replaced by a private spill receipt carrying
`path`, `hash` and `bytes` only; spill location is framework owned under
`ZCAP_STATE_HOME`, so there is no `data-dir-required` error and no
`--no-spill` flag.

## MUST — table stakes plus vocabulary and introspection

1. **Non-interactive by default.** No command may block on a prompt when
   stdin is not a TTY. Destructive bypass is always `--force` (never
   `--yes`-variants or `--skip-*`). Structured input enters as a validated
   file in `work/`, never interactive menus (module constitutions, rule 3).
2. **Uniform `--json`.** Every data-returning verb supports `--json` — that
   exact flag, no `--format`/`--output` variants. Data on stdout,
   diagnostics on stderr, ANSI suppressed when stdout is not a TTY.
`zcap` asserts the flag unless a command declares
   `returns_data: False`; argparse-level rejections are converted to envelope
   errors, so `--json` has no parser-error exception.
3. **Errors teach, and enumerate.** Validation before side effects. When
   input is rejected against an enum, schema, or resource list, the error
   names the valid set and a working invocation:
   `error: --kind must be one of: OFFICIAL_PROVIDER_SITE, DIRECTORY_LISTING (got: "WEBSITE")`.
   Structured errors carry `code`, `message`, and optional `valid_values`,
   `suggestion`, and `help_command`. Enum rejections populate `valid_values`
   directly from the declared argument model. Errors are the highest-signal
   context an agent gets.
4. **Safe retries, explicit mutation boundaries.** Every declaration names
   its mode — `read`, `mutation`, or `confirmed_mutation` — which
   `agent-context` reports; there is no unclassified command. Creates are
   idempotent by natural key (a retried create returns the existing resource, flagged
   `"existing": true`, not a duplicate). Every mutation response returns the
   identifier. `--dry-run` on every consequential verb. Destructive verbs
   require `--force`. `zcap` derives both requirements from the declared
   mode (`read`/`mutation`/`confirmed_mutation`), never opt-in booleans.
5. **Bounded output, at every layer.** Every list-style verb has `--limit`
   with a documented default; truncation messages teach the agent how to
   narrow (`"truncated": true, "hint": "..."`). See the context-loading
   policy below for the payload rules. `zcap` asserts that
   `paginated=True` commands declare `--limit`.
6. **Fixed vocabulary.** `get` (never `info`), `list` (never `ls`),
   `create` / `update` / `delete`, `check` for validators, `--force`,
   `--limit`, `--json`, `--dry-run`; `inspect` for a read-only signal summary
   of one resource with no enumeration; `discover` for bounded enumeration
   of a resource's inventory, always carrying `--limit`. Genuinely new
   concepts get one name, used identically across all verbs.
   `zcap.vocabulary.validate_command` runs from `Command.__post_init__`: it
   validates leaf verbs against the canonical allowlist and rejects banned
   tokens in paths and flags, so a violation fails the capability's import. A
   new leaf requires a non-empty `noncanonical_reason`; vocabulary is enforced
   mechanically, not by review.
7. **Three-layer introspection.** Layer 1: `--help`, human-shaped, every
   command. Layer 2: `<cli> agent-context --json` — a compact inline discovery
   index; `<cli> agent-context --command '<path>' --json` returns one complete
   declaration — versioned
   (`schema_version: 4`), machine-readable shape of every command, flag, enum,
   declared working `examples`, optional success-payload `returns`, and the
   exit-code taxonomy; derived from the same declarations the parser consumes,
   so it cannot drift from the implementation. `positionals` is always empty —
   every parameter is a long option. Layer 3: the module's skills
   (`workflows/prompts/`, see `skill-contract.md`) — long-form, task-shaped
   composition knowledge.
   **Superseding note (2026-07-22):** installed Archon-driven modules use
   `.archon/commands/<name>/SKILL.md` instead, because the Archon
   workflow engine discovers commands there.
8. **zai-core overlays.**
   - Every module CLI inherits `gate run --stage <stage>` (the entire gate:
     deterministic checks + judges + hash-keyed verdict) and
     `gate report --stage <stage> --json`
     (verdict history for the stage's current artifact; doubles as the
     skills' mode switch).
   - **`gate run` is idempotent by `(stage, artifact_hash)`.** If a verdict
     already exists for the exact current bytes, it is returned, not
     recomputed — so the skill's in-session feedback run and the workflow's
     authoritative `until_bash` run cost one judge execution, not two, and
     re-gating unchanged bytes is free by construction. `--force` re-judges
     (e.g. after a rubric change; the new verdict row supersedes).
   - State-advancing verbs go through the library's commit-refusal helper —
     green, hash-matching verdict verified in the same transaction as the
     write. No exceptions, no reimplementations.
   - Exit codes align with the verdict taxonomy: green = 0; a red verdict is a
     successful operation with `status: "red"` and exit 1; infrastructure
     failure (an `error` verdict, or a `ZaiCoreError` with `exit_code` 4 such as
     `IoError`) is zcap's `vendor_error`, process exit 9. Infrastructure
     failure is never reported as a check failure.
   - One verb serves committed artifacts to downstream stages; nothing reads
     another stage's `work/`.
   - **No MCP.** Agents use the CLI directly: it composes in bash and
     skills, and its introspection surface costs a fraction of an MCP
     tool-description surface.

## Context-loading policy (payloads vs pointers)

The agent controls what it pays tokens for; the CLI never pushes content.

1. **Raw bytes** (HTML, PDF, images): append-only files under `data/raw/`.
   Never on stdout, never in context.
2. **Extracted text**: canonical store only; served only by an explicit verb,
   always bounded (`--limit`, slices, truncation hint).
3. **Verb results**: inline JSON up to **4 KB** (contract constant, enforced
   by the `zcap.v3` envelope). Above it, the envelope's spill writes a
   private file and returns a receipt with `path`, `hash` and `bytes`. A
   handler that bounds its own payload with `zcap.envelope.bound()` gets a
   richer receipt that adds `summary` (type, keys or count) and
   `narrowing_hint`. Measure, spill, and give a working bounded follow-up.
4. **Pointers are never the only read path.** `source fetch` returns metadata
   (id, hash, bytes, quality flags) — never the text. Each potentially large
   result has a bounded query (`offset`/`limit`, `section`, or `cursor`) so an
   agent can continue through the CLI without opening a spill file.

## Current implementation note

The operative state contract is `stage-state.v2.sql`. A guarded commit begins
its own immediate transaction, requires a green verdict for the exact bytes and
the current gate-definition and semantic-input fingerprints, invokes the domain
write through the restricted writer, and marks the artifact committed before it
commits. Evaluation identity therefore includes the artifact hash and both
fingerprints; it is not the legacy `(stage, artifact_hash)` cache key.

## CONDITIONAL — required only when the trigger exists

- **`--wait` + job ledger + `jobs` verbs** — required on any verb that wraps
  genuinely async work (submit/poll/collect). Today no module CLI has one;
  the M3 batch runner is the likely first trigger. When the trigger
  arrives, decide first whether the async state belongs to the CLI's ledger
  or to Archon's run model — do not default into a second run store.

## DEFERRED — explicitly not required (each needs a rule-9 logged need)

- **Profiles** (`profile save/use/list`): our invocations carry their
  identity in the module repo (config, workflow args); no cross-session
  flag burden has been logged.
- **`--deliver` sinks** (file/webhook routing): artifacts land in `work/`
  and the store by design; routing elsewhere has no consumer.
- **`feedback` channel**: single-operator project; friction lands in
  the issue backlog already.

These deferrals are recorded so future sessions do not re-import the source
article wholesale. Reopening one requires a logged need, not a re-reading.
