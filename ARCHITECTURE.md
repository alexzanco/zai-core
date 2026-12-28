# zai-core architecture

This file describes the library as it is built. The supported import surface is
in [PUBLIC-API.md](PUBLIC-API.md). The terms used here are in
[CONTEXT.md](CONTEXT.md).

## The parts around the library

```text
workflow engine (Archon) + archon-jailed-providers plugin
        |  bash nodes call your CLI; an agent node starts your supervisor
        v
consumer project: database, domain writes, checks, rubrics, broker factory
        |
        v
zai-core: state, gate, judge, sandbox, cli, fetch, site
        |
        v
pydantic, httpx, standard library; zcap-python for the CLI extra;
bwrap, pasta, nft on the host
```

Archon and the plugin are not part of this repository. The library does not
import them and runs without them.

## Who owns what

The consumer owns its SQLite database, domain tables, source semantics and
domain writes. zai-core owns the `zai_*` tables in that database, their
migrations, evaluation identity, gate execution, the guarded commit
transaction and the jail. A consumer does not query `zai_*` tables.

A file under `work/` only carries bytes between steps. A file under `out/` is a
view that can be made again. Neither is canonical state. This is a convention
for consumers; see [PLAYBOOK.md](PLAYBOOK.md).

## One stage, end to end

1. Consumer code writes the input packet and a supervisor policy file.
2. The consumer's supervisor executable calls
   `zai_core.sandbox.run_supervised` with its broker factory. The plugin starts
   that executable as `<executable> run --policy FILE --capture-root DIR ...
   -- <agent command>`. See
   [examples/hello-note/supervisor.py](examples/hello-note/supervisor.py).
3. The supervisor checks the policy and the packet, prepares the capture root,
   starts the broker (and the relay or host proxy, when the policy needs them)
   and runs the author in the jail.
4. `StageRuntime.evaluate` runs the gate on the bytes the author wrote and
   records the verdict.
5. `StageRuntime.commit` checks for a green verdict on those bytes and runs the
   consumer's domain write in the same transaction.

The supervisor reports how a run ended as a JSON status and an exit code: 0 for
success, and the reserved codes 120 to 125 for its failures. The policy file and its keys are described
in
[contracts/agent-execution-policy.md](contracts/agent-execution-policy.md).

The capture root is a private folder that the caller creates and removes. The
supervisor owns `author-home/` below it, which is the author's HOME. The whole
root is bound into the jail read-write, so the caller can read the CLI's logs
there. Treat everything in it as written by the author.

## Trust zones

- **Trusted host code**: the consumer CLI and zai-core. They validate inputs,
  run gates and commit.
- **Broker**: trusted host code that the author can call. It offers named,
  typed capabilities with budgets.
- **Author**: untrusted. It runs in the jail, reads staged inputs and writes one
  output directory. It cannot advance state.
- **Judge**: a fresh engine process that gets the rubric, the artifact and the
  sources as inline data. The `claude` adapter runs it without tools. agy has no
  switch for that, so an `antigravity` rubric must opt in with
  `allowUnsafeJudge: true`. A judge's output is data that the gate validates.

The jail has four network classes: `none`, `egress`, `allowlist` and `host`.
[SECURITY.md](SECURITY.md) says what each one protects.

## Module map

"Public" means PUBLIC-API.md lists the module as a supported import. "Internal"
paths can change in any release. A test
(`tests/test_architecture_doc.py`) keeps this table complete.

### Package root

| Module | Kind | What it is for |
|---|---|---|
| `zai_core` | public | Re-exports the errors, adapters, rubric loader and judge check builders. |
| `zai_core.errors` | public | Typed errors and their codes. |
| `zai_core.atomic` | public | Atomic file writes. |
| `zai_core.adapters` | public | Engine adapters for `claude` and `agy`, and the `ADAPTERS` registry. |
| `zai_core.light` | public | `run` and `check`: the draft loop, draft store and resume. Experimental. |
| `zai_core.targets` | public | Where a passed draft is saved: file, store database or callback. Experimental. |
| `zai_core.checks` | public | Ready-made checks: schema, quotes, links, numbers. Experimental. |
| `zai_core.producers` | public | `command`: run a program as a producer, in a `Jail` if given. Experimental. |
| `zai_core.netguard` | public | Resolves a host and accepts it only if every address is public. |
| `zai_core.provenance` | public | Collects experiment provenance for an evaluation. |
| `zai_core.rubric` | public | Loads and validates a rubric file. |
| `zai_core.gate` | public | `NamedCheck`, judge checks and the gate runner that records a verdict. |
| `zai_core.gate_governance` | public | Validates the provenance fields of a check registry. |
| `zai_core.judge` | public | The judge runner: prompt, jail, retries, samples and merge. |
| `zai_core.claude_auth` | internal | Where the host keeps the Claude credential, and which one is relayed. |
| `zai_core.setup_cli` | internal | The `zai-core setup` command. |
| `zai_core.token_accounting` | public | Reads token counts from an agy conversation database. Experimental. |
| `zai_core._claude_judge` | private | `claude_judge`: the `run` and `check` judge on the user's own `claude`. |
| `zai_core._agy` | private | The only owner of agy's file formats. |
| `zai_core._extras` | private | The error for a missing optional extra. |
| `zai_core._tunnel` | private | Loopback proxy plumbing shared by the browser proxy and the host proxy. |

### State

| Module | Kind | What it is for |
|---|---|---|
| `zai_core.state` | public | `StageRuntime`, its request and result types, `ensure_state_schema`. |
| `zai_core.state.runtime` | internal | `StageRuntime`: attempts, evaluation, commit, reports, run status. |
| `zai_core.state._ledger` | private | The SQL on the `zai_*` tables and the commit guard. |
| `zai_core.state.fingerprint` | internal | Hashes of the gate definition and the semantic inputs. |
| `zai_core.state.migrations` | internal | Creates and upgrades the `zai_*` tables. |

### Sandbox

| Module | Kind | What it is for |
|---|---|---|
| `zai_core.sandbox` | public | The names a consumer's supervisor imports. |
| `zai_core.sandbox.jail` | internal | `AgentExecutionPolicy`, the `bwrap` command line, network setup, limits and teardown. |
| `zai_core.sandbox.supervisor` | internal | Policy file, capture root and the lifecycle of one jailed author; `zai-core-sandbox`. |
| `zai_core.sandbox.broker` | internal | `CapabilityBroker`: scope, argument checks and budgets. |
| `zai_core.sandbox.broker_results` | internal | Closed result models. Nothing else reaches the author from a handler. |
| `zai_core.sandbox.broker_server` | internal | The Unix socket that carries broker calls. |
| `zai_core.sandbox.client` | internal | The `stage` command the author runs inside the jail; standard library only. |
| `zai_core.sandbox.relay` | internal | The credential relay: the real model credential stays on the host. |
| `zai_core.sandbox.host_proxy` | internal | The only way out of an `allowlist` jail: a tunnel to the listed hosts. |
| `zai_core.sandbox.turn_probe` | internal | Sees in agy's transcript that the turn is over, so a stalled process can be ended. |
| `zai_core.sandbox._capture` | private | Bounded capture of the author's stdout and stderr. |
| `zai_core.sandbox._producer` | private | The jail behind `command(jail=)`: a policy with no broker, one new writable folder a run. |
| `zai_core.sandbox._janitor` | private | Removes the staged copies of a run whose supervisor was killed. |
| `zai_core.sandbox._reaper` | private | A small process above a pasta-wrapped jail, so that no jail process outlives the run. |
| `zai_core.sandbox._seeds` | private | Copies seeded logins into the author's HOME for one run and removes them. |

### Module CLI

| Module | Kind | What it is for |
|---|---|---|
| `zai_core.cli` | public | `ModuleCapability`, `StageAdapter`, `StageBinding`. |
| `zai_core.cli.module` | internal | The `gate run` and `gate report` operations on top of `zcap.Capability`. |

zcap owns the output envelope, capability declarations and introspection.
`zai_core.cli` adds only the stage gate operations.

### Fetch (needs the `fetch` extra)

| Module | Kind | What it is for |
|---|---|---|
| `zai_core.fetch` | public | Fetch, render, extract, probe. Stores nothing. |
| `zai_core.fetch.core` | internal | `fetch_url` and `render_url`: the pipeline. |
| `zai_core.fetch.http` | internal | The HTTP transport. |
| `zai_core.fetch.reader` | internal | Bounded redirect following and decompression. |
| `zai_core.fetch.public_transport` | internal | Connects only to public addresses it checked itself. |
| `zai_core.fetch.deadline` | internal | Total time limits for a fetch and a browser run. |
| `zai_core.fetch.probe` | internal | Asks whether a URL answers. |
| `zai_core.fetch.playwright_provider` | internal | Headless Chromium rendering. |
| `zai_core.fetch.headed` | internal | Opt-in retry in headed Chrome for named hosts. |
| `zai_core.fetch.browser_proxy` | internal | Keeps all browser traffic on public hosts. |
| `zai_core.fetch.extract` | internal | HTML to text. |
| `zai_core.fetch.nesting` | internal | Limits element depth before parsing. |
| `zai_core.fetch.metadata` | internal | Typed page metadata. |
| `zai_core.fetch.pdf` | internal | PDF text by section. |
| `zai_core.fetch.convert_child` | internal | Converts binary documents in a child process with memory and time limits. |
| `zai_core.fetch.quality` | internal | Block, thin and binary classification. |
| `zai_core.fetch.rawstore` | internal | Content-addressed paths for raw snapshots. |

### Site inventory (needs the `fetch` extra)

| Module | Kind | What it is for |
|---|---|---|
| `zai_core.site` | public | Deterministic site inventory and signals. |
| `zai_core.site.inspect` | internal | The `inspect_site` and `discover_site` entry points. |
| `zai_core.site.transport` | internal | Injectable text and XML fetchers. |
| `zai_core.site._xml` | private | Parses sitemap and feed XML, and refuses a document that would expand in memory. |
| `zai_core.site.pacing` | internal | Per-host concurrency and delay. |
| `zai_core.site.robots` | internal | Reads robots.txt as a signal; does not enforce it. |
| `zai_core.site.sitemap` | internal | Bounded sitemap walk and shallow link discovery. |
| `zai_core.site.feeds` | internal | Feed discovery. |
| `zai_core.site.links` | internal | Link candidates from HTML. |
| `zai_core.site.clusters` | internal | URL clusters and hot paths. |
| `zai_core.site.select` | internal | A selection helper the consumer calls explicitly. |
| `zai_core.site.health` | internal | Sitemap health. |
| `zai_core.site.url` | internal | URL normalisation and filtering. |
| `zai_core.site.models` | internal | Data types. |

### `zfetch` command (needs the `fetch` extra)

| Module | Kind | What it is for |
|---|---|---|
| `zai_core.zfetch` | internal | A standalone consumer of fetch and site with its own store. |
| `zai_core.zfetch.capability` | internal | The `zfetch` command. |
| `zai_core.zfetch.config` | internal | Its configuration. |
| `zai_core.zfetch.store` | internal | Its SQLite store. |

## Direction of imports

"A -> B" means A imports B.

```text
cli    -> state
zfetch -> site -> fetch
                  fetch -> netguard, _tunnel, errors

light         -> gate, state, targets
targets       -> state
checks        -> light, netguard
_claude_judge -> light, judge, rubric, adapters
state.runtime -> state._ledger, state.fingerprint
state._ledger -> state.migrations
gate          -> state._ledger, state.fingerprint
judge         -> gate, rubric, adapters, sandbox.jail, sandbox.relay,
                 state._ledger, _agy
adapters      -> claude_auth, sandbox.jail, sandbox.relay, sandbox._capture, _agy
claude_auth   -> sandbox.jail, sandbox.relay
setup_cli     -> claude_auth, sandbox.jail
gate_governance -> rubric
sandbox       -> netguard, _tunnel, _agy
sandbox._producer -> producers, errors
```

`zai_core.errors` is below everything and is left out of most lines.

Three imports go against this order. They are made inside functions, so that no
module is loaded half-way:

- `state.runtime` -> `gate`: `StageRuntime.evaluate` runs the gate.
- `state.runtime` -> `judge`: `provenance_report` adds up token counts.
- `gate` -> `adapters`, `judge` and `rubric`: building and running a judge
  check. `judge`
  imports `gate` at the top, so the other direction has to wait. At the top of
  `gate` they are imported for type checking only.

`producers.command` imports `sandbox._producer` inside the function, only when it
is given a jail.

So state, gate and judge depend on each other. They are one unit, not layers.

Rules that hold:

- Nothing outside `fetch`, `site` and `zfetch` imports them, so the core
  installs without the `fetch` extra.
- `netguard` and `_tunnel` are shared by the fetch side and the jail.
- `sandbox.jail` is below `sandbox.broker`: the jail cannot import the broker,
  and a test keeps their two capability lists equal.
- The layering is about source dependencies, not loading.
- `import zai_core` loads neither zcap, the jail, the judge nor an adapter.
  `gate` imports `adapters` and `judge` inside the functions that build a judge
  check, and `zai_core` loads them as attributes on first use.
- `fetch.http`, `fetch.probe` and `site.transport` import some fetch modules
  inside functions, to load `httpx` and Playwright only when they are used.
  `fetch.convert_child` does the same with `fetch.pdf`, which only the child
  process needs.

## Gate provenance

A check declaration carries a revision, a tier, the logged miss that earned it
and a fixture. These fields are part of the gate definition fingerprint, so a
changed check is evaluated again. `validate_inventory` checks the references
mechanically when a consumer calls it. This is traceability, not approval.

With one maintainer, the human signature on gate code is the maintainer's own
commit. Outside contributions arrive as pull requests. They need green CI and a
review by the owner named in [.github/CODEOWNERS](.github/CODEOWNERS).
