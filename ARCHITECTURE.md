# zai-core architecture

## Direction and ownership

```text
consumer project (your CLI)
        |
        v
zai-core public modules (state, gate, judge, sandbox, cli, fetch, site)
        |
        v
zcap envelope primitives and standard-library/third-party dependencies
```

Consumers own their canonical SQLite database, domain tables, source semantics,
and domain writes. zai-core owns only the `zai_*` framework tables, migrations,
evaluation identity, guarded-commit transaction, gate execution, and sandbox
mechanics. `work/` is transport and `out/` is regenerated presentation, not
canonical state.

## Trust zones

- **Trusted consumer CLI and zai-core** validate inputs, execute gates, and perform
  guarded commits.
- **Trusted broker** mediates named, bounded source and deterministic-gate
  capabilities outside the author jail.
- **Untrusted author** receives staged inputs and writes only its declared
  output; it does not advance state.
- **Judge** is a fresh no-tools process receiving immutable inline data. Its
  output is data that the gate validates and persists.

`network_class: none` is strict: staged inputs and output only, no project,
database, home, `.gemini`, D-Bus, Secret Service, or outbound network.
`network_class: egress` (what `net: true` means) adds outbound network to
public addresses only: private, loopback, link-local and host-owned
destinations are rejected inside the jail's network namespace. The author can
still reach any public host with whatever credential it holds.
`network_class: host` gives each author invocation a private, disposable AGY
HOME/XDG state directory. Project trees, other repositories and slots, host
`.gemini` brain/history/scratch/memory/worktrees, and host keyring files are
forbidden mounts, and no D-Bus session bus or `XDG_RUNTIME_DIR` is bound. The
agent CLI authenticates from credentials the caller seeds into the capture root
(`--seed-file`) or passes by name from an allowlist (`--pass-env`, e.g.
`CLAUDE_CODE_OAUTH_TOKEN`). Outbound network and those seeded credentials remain
deliberate weaker-posture capabilities; this is not credential confinement or an
adversarial network boundary.

## Public module map

Current implementation modules are `zai_core.fetch`, `zai_core.site`,
`zai_core.state`, `zai_core.gate`, `zai_core.judge`, `zai_core.cli`, and `zai_core.sandbox`.
Their current behavior is documented by the contracts and tests; the public API
is not frozen until both consumers prove it through real workflows.
The supported pre-v1 symbols, compatibility exports, and deprecation policy are
defined in [PUBLIC-API.md](PUBLIC-API.md) and exercised from a built wheel.

zcap (distribution `zcap-python`) owns bounded JSON receipt semantics and its
native capability declarations/introspection. zai-core calls that envelope implementation directly;
`zai_core.cli` remains a narrow adapter because its exit taxonomy and vocabulary
are zai-core domain policy rather than a copy of the zcap capability contract.

Gate declarations carry explicit revision, tier, earned-miss, and fixture
provenance. These fields participate in evaluation fingerprints, while the
inventory validator verifies references mechanically. Metadata is traceability,
not approval. With one maintainer the human signature is the maintainer's own
commit; outside contributions arrive as pull requests that need green CI and the
CODEOWNERS owner's review. Required Code Owner review is not enabled, because a
sole maintainer cannot approve their own pull request.

## Stage-runtime and sandbox seams

`zai_core.state.StageRuntime` owns framework lifecycle, evaluation identity,
attempt allocation, receipts, reports, and guarded commits. Consumers supply
checks, semantic inputs, artifact locations, and domain writes; they neither
query `zai_*` tables nor assemble framework transactions.

`zai_core.sandbox.supervisor` owns policy validation, bwrap, broker transport,
budgets, and cleanup. A consumer configures one explicit executable (a
project-specific sandbox CLI) which supplies its broker factory. Policy files
never select Python import paths. The deprecated raw lifecycle helpers remain
only for compatibility through the second-consumer migration.
