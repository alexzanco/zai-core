# zai-core context

The shared language of the library and its consumers.

## Work

- **Consumer**: a project that uses zai-core. It owns its domain data and its
  meaning.
- **Orchestrator**: the workflow engine that runs the steps, for example Archon.
  It never owns a guarantee that advances state.
- **Module**: the consumer's name for its own namespace in the state store (the
  `module` argument). One run belongs to one module.
- **Run**: one workflow execution, identified by a run ID. Its status is
  `running`, `complete`, `needs_review` or `failed`.
- **Stage**: a named step that produces one artifact and is gated.
- **Stage instance**: one stage for one `(run, item key)`. Fan-out items have
  separate instances.
- **Attempt**: one numbered evaluation within a stage instance. An
  *authoritative* attempt stores a verdict. A *feedback* attempt runs the
  deterministic checks only and stores no verdict.
- **Artifact**: the exact bytes that are judged. Committed content lives in the
  consumer's database.
- **Packet**: the one JSON input file staged into a jail for a stage instance.
  It names its type, run and external ID.

## Judging

- **Check**: one named test of an artifact (`NamedCheck`). A *deterministic*
  check is code. An *llm* check is a judge with a rubric.
- **Gate**: all checks of a stage, run on the same bytes. Deterministic checks
  run first; llm checks run only when none of those failed.
- **Rubric**: one Markdown file that says what a judge checks, with its engine,
  model, effort and reason codes.
- **Judge**: a fresh engine process that classifies an artifact by one rubric.
- **Sample**: one independent execution of a judge. A rubric can ask for up to
  five, and `sampleRule` says how their findings merge.
- **Reason**: a finding: a stable code, a message and an optional path.
- **Verdict**: the outcome of a gate: `green` (all checks passed), `red` (a
  check failed) or `error` (a check could not run). A single check's status is
  `pass`, `fail`, `error` or `skipped`.
- **Report**: the stored JSON of a verdict, with every check and its reasons.
  `StageRuntime.report` returns the reports for the current bytes and the
  history of rejections.
- **Evaluation identity**: the artifact hash plus the fingerprints of the gate
  definition and of the semantic inputs.
- **Semantic inputs**: digests of everything outside the artifact that the
  checks read.
- **Commit**: the consumer's domain write, run inside a transaction that first
  finds a green verdict for the same bytes and evaluation identity.

## The jail

- **Author**: the untrusted agent process that writes the artifact.
- **Jail**: the `bwrap` sandbox the author and the judge run in.
- **Network class**: what a jail can reach: `none`, `egress` (public addresses),
  `allowlist` (named hosts) or `host` (the host's network).
- **Execution policy**: what one jail may do: inputs, output directory, network
  class, capabilities and limits (`AgentExecutionPolicy`).
- **Supervisor**: the host process that owns one jailed run from its policy file
  to cleanup. A consumer's supervisor executable adds the broker factory.
- **Capture root**: the private folder of one author session. It holds the
  author's HOME and the CLI's logs, and is bound into the jail.
- **Seed**: a host file, such as a login, copied into the author's HOME for the
  length of a run.
- **Broker**: trusted host code that serves capabilities to the author over a
  Unix socket. It accepts no shell commands or SQL.
- **Capability**: a named, typed operation the broker offers, such as
  `source.fetch`. The policy lists which ones a run may call, and
  `max_broker_calls` limits how often.
- **Tool**: a function of the agent CLI itself, such as reading a file. It is not
  a capability.
- **Credential relay**: a host-side forwarder that adds the real Anthropic
  credential to the jail's requests. The jail holds a per-run secret.

## Code

- **Engine adapter**: the code that runs one agent CLI (`claude` or `agy`) and
  returns its result.
- **Stage adapter**: the consumer's code that gives `ModuleCapability` the
  artifact, checks and inputs of a stage.
- **Seam**: the point where one part hands control or data to another.
- **Receipt**: a stored record that something happened: a verdict, a commit or a
  fetch.

The consumer owns domain state and domain meaning. zai-core owns its framework
state, gate identity, commit authority, CLI conventions and the jail.
