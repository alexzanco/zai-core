# Skill contract (zai-skill.v1)

Binding for every prompt-skill in every module. A skill is the exploratory
form and the *authoring half* of a gated stage; the same file is the Archon
node's prompt (playbook: never fork the prompt). Structure follows the open
Agent Skills standard (`<name>/SKILL.md`, frontmatter `name`/`description`)
plus the zai-core extensions below.

## Versioning

`zai-skill.v1` covers this document and the frontmatter shape. Breaking
changes (renaming/removing a required key, changing mode semantics) bump the
major version; additive optional keys do not. Modules pin the version their
skills were written against.

## Location and discovery

- Canonical location: **`workflows/prompts/<name>/SKILL.md`** in the module
  repo, next to the workflow YAML that wires it. Stage skills are workflow
  contract files first; discovery is opt-in, not the default.
- A skill with genuine interactive use gets a symlink
  `.agents/skills/<name>` → `../../workflows/prompts/<name>` (Antigravity's
  discovery path); `.claude/skills` remains a symlink to `.agents/skills`.
  Discovery costs one name+description line of context per listed skill, so
  only interactively-used skills pay it.
- Workflow nodes, the stage runner, and engine adapters reference the
  SKILL.md path **explicitly** (`prompt_path`); execution never depends on
  discovery. One file, every consumer.

**Superseding note (2026-07-22):** installed Archon-driven modules use
**`.archon/commands/<name>/SKILL.md`** as their canonical prompt location,
because the Archon workflow engine discovers commands there.
This supersedes the older `workflows/prompts/` location above without
rewriting it.

## Frontmatter

```yaml
---
name: draft-provider            # open standard: kebab-case, = directory name
description: One line — what it authors and how it validates.
stage: draft                    # zai-core: the gated stage this skill authors
artifact: work/providers/<externalId>/draft.md   # zai-core: what it produces
---
```

`stage:` and `artifact:` are required for stage skills from the first skill
written — they are the data a future drift-checker reads (checker itself is
deferred, rule 9). Utility skills (not tied to a stage) omit them.

## The stage-skill rules

1. **One skill = one stage = one artifact.** A skill that produces two
   artifacts is two skills. Name the skill after what it authors.
2. **Dual-mode, one file, mode by inspection.** The skill's first act is
   `<cli> gate report <stage> --json`. No artifact registered → **author
   mode** (inputs: committed upstream artifacts, via CLI verbs). Artifact +
   verdicts exist → **revise mode** (inputs: the current draft, **all**
   verdict reports so far, committed upstream artifacts). Nobody tells the
   skill which mode it is in; it asks the CLI — so it behaves identically
   in a terminal, a Claude Code session, and an Archon loop iteration.
3. **Declared read-order at the top.** Which committed artifacts, which
   docs, which CLI verbs — listed before instructions. Never another
   stage's `work/`; committed state only, via the CLI.
4. **The last act is the gate — as feedback, not enforcement.** The skill
   runs `gate run <stage>` before ending its turn and revises in-session
   while it can (a red caught here is far cheaper than a burned workflow
   iteration; interactively it is the only gate run there is). This is the
   developer running the tests before pushing — **the authoritative run is
   never the agent's**: in a workflow, `until_bash` executes `gate run`
   after every session regardless of what the agent did or claims, and the
   commit verb re-verifies the green hash-matching verdict in its own
   transaction. Agent-invoked gate runs are safe because verdicts bind to
   the artifact's content hash — editing after green changes the hash and
   voids the verdict; the agent can invoke a gate but can never launder
   one. Completion is judged by the gate, not claimed by the agent: a
   session that ends early or does nothing simply yields a red, and the
   next iteration finds the verdicts via `gate report` and enters
   revise mode automatically. The skill **never commits** — commit verbs
   belong to the workflow's deterministic nodes, and the CLI refuses
   without a green verdict anyway.
5. **Procedure lives in the skill; facts live in the store and docs.**
   Point (`docs/taxonomy-manifest.json`, `agent-contract.md`), don't paste.
   Pasted facts are the fastest-rotting form of drift.
6. **Revision discipline.** In revise mode: address every reason code from
   every verdict, newest first; do not undo previously-passing aspects
   (the full history is provided exactly so A stays fixed while B gets
   fixed). Reason codes, not prose, are the work list.

## Style (extracted from `blog-brief`, the house's best skill)

- **Tagged sections** structure the body: `<what-to-do>` first, then named
  discipline sections (`<scope-discipline>`, `<splitting-rules>`, …).
  Instructions in imperative voice.
- **Interview the operator only for missing decisions.** Everything
  derivable from files, the store, or the CLI is looked up, not asked.
- **Reference sibling skills instead of duplicating their content**
  ("personas come from `blog-profile`; do not restate voice fields").
- **Soft cap ~150 lines.** Beyond it, move depth into `references/` inside
  the skill directory (progressive disclosure — loaded only when needed).
- **Show the validation command verbatim** (the exact `uv run <cli> …`
  invocation), and state the success condition (`accepted: true`, exit 0).

## Promotion (skill → workflow stage)

A skill starts life interactive, where the domain shape gets discovered.
When it stabilizes — same sequence every time, gate defined, "would run at
3am on 50 inputs" — the workflow stage points at the *same file* and adds
the loop node (`until_bash` = the gate command, a chosen `context` for the
author node, bounded iterations; see the
[playbook](../PLAYBOOK.md#fresh-session-or-context-same)). Nothing is rewritten; the mode-by-inspection rule (2)
is what makes this promotion a wiring change instead of a port.
