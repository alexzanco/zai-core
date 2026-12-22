# zai-core context

This is the current ubiquitous language for the backbone and its consumers.

- **Run**: one consumer-owned workflow execution, identified by a run ID.
- **Stage**: a named unit of authoring, transformation, evaluation, or commit.
- **Stage instance**: one stage for one `(run, item key)`; fan-out items have
  separate instances.
- **Attempt**: one numbered execution within a stage instance. An authoritative
  attempt can persist an evaluation; feedback is non-persisting.
- **Artifact**: exact bytes produced for an attempt. Work files transport those
  bytes; committed bytes belong in the consumer's canonical SQLite store.
- **Verdict**: the persisted green, red, or error outcome bound to an artifact.
- **Evaluation identity**: artifact hash plus gate-definition and semantic-input
  fingerprints. It identifies what was evaluated, independently of lineage.
- **Author**: the untrusted workflow process that may write its declared output.
- **Judge**: the fresh, no-tools LLM classifier invoked only by the gate runner.
- **Broker**: trusted host-side code exposing bounded consumer capabilities to a
  confined author; it accepts neither shell commands nor SQL.
- **Module**: a cohesive owner of a guarantee, such as `zai_core.state` or a
  consumer's provider domain.
- **Interface**: the small supported surface a module exposes to another module.
- **Seam**: the point where one module hands control or data to another.
- **Adapter**: an implementation of a seam for a concrete engine, CLI, or
  consumer. It translates without taking ownership of the underlying guarantee.

The consumer owns domain state and domain semantics. zai-core owns its framework
state, gate identity, guarded commit authority, CLI conventions, and sandbox
mechanics. Archon coordinates commands but never owns a state-advancing
guarantee.
