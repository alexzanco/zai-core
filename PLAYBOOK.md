# zai-core Playbook

Date: 2026-07-15. This playbook is the binding rule set for building gated
agentic workflows across consumer modules built on `zai-core`. It was earned
across five system builds; every rule traces to a logged failure or a locked
decision. The repo also holds the
v1 contract schemas (`contracts/`) and, from consumer milestone 1 onward, the
importable Python library (`zai-core`) that implements them.

The stack this assumes: **Archon** orchestrates (loop groups, resume, UI),
**agent CLIs** execute all intelligent work (Claude Code / Codex /
Antigravity, headless; model access is an API key by default, and relaying a
subscription is opt-in, see [README](README.md#credentials)), and each **module CLI**
(`prov`, `kb`, …) owns its canonical SQLite store and all guarantees.

## The one sentence

**The agent is an untrusted contractor: it authors documents; it never
advances state.** Everything below is that sentence, applied.

**2026-07-22 decision — threat model: workflow-untrusted.** Fresh processes
and documentary read lists do not make an agent session a security boundary;
they are not enforced read authority. The rework program makes those
boundaries real where required.

## Principles (binding on humans and agents)

1. **Guarantees live in the CLI, never in the orchestrator.** A workflow
   YAML mis-wiring may waste iterations; it must never be able to commit an
   unverified artifact. State-advancing verbs refuse without a green,
   hash-matching verdict. (Lesson: an unverified plan
   became canonical because ordering lived only in graph wiring.)
2. **One canonical store per module.** Structured state lives in the module
   SQLite, nowhere else. `work/` is disposable transport. `out/` is a
   regenerated view — never edited, never read back as state.
3. **DB-canonical, always.** Every artifact is authored as a file in
   `work/<run>/<stage>/`, judged there, and on green the commit verb ingests
   the judged bytes into the store. Downstream stages read upstream
   artifacts only via a CLI verb that serves committed artifacts — never
   another stage's `work/` files.
4. **The hash chain closes every gap.** Verdicts are keyed to the artifact's
   content hash. Commit verifies the hash matches the verdict, in the same
   transaction as the write. Nothing can be edited between judgment and
   commit; nothing unjudged can land.
5. **Clean sessions at every trust boundary.** Authoring, judging, and each
   revision attempt run in fresh sessions. A judge never runs in the
   author's context; a reviser never inherits the session that produced the
   flaw.
6. **Verdicts are artifacts.** Gate output is a structured report (full
   reason list), stored in the state tables and passed as data. No
   conversational state is ever load-bearing.
7. **The judge-runner is the single sanctioned LLM call site in repo code.**
   It shells out to headless agent CLIs, never to a model API itself. All
   other repo code stays deterministic.
8. **Rubrics are module domain knowledge, earned one logged miss at a
   time.** The backbone defines the rubric format and runner; which rubrics
   a module runs is that module's decision, made when a human catches a
   real miss (module rule 9).
   8a. **Deterministic checks pay the same price.** No check ships without
   a logged miss naming the concrete artifact the existing gate wrongly
   passed, plus a fixture test built from that real artifact. Speculative
   hardening is deleted on sight. (2026-07-19 decision.)
   8b. **Decidability bounds the deterministic tier.** Deterministic checks
   verify only mechanically decidable properties: schema, referential
   integrity, verbatim evidence, taxonomy membership, budgets, caps, dedup.
   Anything needing "good", "relevant", or "covered" is judgment — it
   steers from the prompt and enforces only as an earned rubric. Gate the
   product, never the process. (2026-07-19 decision.)
   8c. **Gate code requires a human signature.** Agents draft checks and
   rubrics; a human reviews every line that can turn a verdict green or
   refuse a commit before it lands. Prompts stay freely agent-editable.
   (2026-07-19 decision.)
9. **The orchestrator is swappable because contracts live in repos.**
   Prompts, skills, rubrics, checks, workflow specs are files in the module
   repo. Archon wires them; anything that can run a command could replace
   it.
10. **The backbone never advances alone.** Every library milestone ships
    inside a consumer milestone with a real produced artifact. The library
    v1 API freezes only after two independent consumers run on it.

## The unit: the gated stage

Every workflow is built from one repeating unit:

```
AUTHOR   agent, fresh session, skill/prompt file from the module repo
         reads:  committed upstream artifacts (via module CLI verb)
         writes: ONE artifact into work/<run>/<stage>/          (draft space)

GATE     one deterministic command:  <cli> gate run <stage> [--json]
         1. deterministic checks   (schema, evidence, structure, taxonomy…)
         2. LLM-judge checks       (fresh session per rubric, cross-family
                                    per explicit module policy, may read committed upstream
                                    artifacts)
         → one verdict, keyed to the artifact's content hash, written to
           the zai_* state tables; full reason list in one report

COMMIT   deterministic verb, runs only on green verdict + matching hash;
         verifies and ingests IN ONE TRANSACTION — the single write into
         canonical space
```

### Composition forms (the whole vocabulary)

- **Sequence** — stage N's author reads stages 1..N-1's committed
  artifacts. (plan → research → write)
- **Fan-out / join** — one stage instance per item (e.g. per plan section,
  per candidate), each independently gated; a join gate runs aggregate
  checks over the committed set. (coverage, dedup)
- **Transform** — deterministic-only stage (fetch, render, emit): checks
  but no judge, no authoring session.

Transform stages still produce artifacts — they are not side effects. A
fetch's artifact is the fetched content itself: raw bytes at
`raw/<hash><suffix>`, extracted text, metadata, all content-hashed and
committed like any other artifact. What a transform lacks is an authoring
session and a judge; its gate is deterministic checks only (e.g. the fetch
quality classification). The judgment — deciding *what* to fetch — lives in
a skill, and that skill's artifact is the decision document, never the
fetched bytes.

**Erratum (2026-07-22):** the fetch transform-artifact lifecycle above is
not yet implemented. It is an intended contract, pending
implementation.

If a workflow can't be expressed in these three forms, that is a design
signal to stop and write a decision paragraph, not to invent a fourth form.

**Coarse middle, hard edges.** Keep the trust boundaries granular (bounded
discovery, refusing commit) and the middle coarse: prefer one
evidence-gathering stage where the agent selects, fetches, and curates by
its own judgment under deterministic budgets (max fetches, max bytes) over
separate gated stages that force judgment at the point of minimum
information. A stage boundary that can only be gated by policing process is
a boundary that should not exist. (2026-07-19 decision.)

## The revision loop

An Archon `loop_group` provides the mechanics (`max_iterations`,
`on_exhausted`, `fresh_context: true`, `until_bash`). Its body is the author as
a command or prompt node, which carries the `sandbox:` jail settings, followed
by a bash node that runs the gate; `until_bash` reads that node's verdict.
[examples/hello-note](examples/hello-note/.archon/workflows/hello-note.yaml) is
a working instance of this wiring, although it continues the author's session
(`context: same`) instead of starting a fresh one. Do not use a `loop:` node for a jailed author: Archon
ignores `sandbox` on `loop:` nodes. The contract is:

- The gate is one command. All gate logic lives in the CLI. (No Python heredocs in workflow YAML — that is logic trapped in the
  engine.)
- On red, the next iteration is a **fresh session running the same author
  skill in revise mode**: inputs = current draft + **all** verdict reports
  so far + committed upstream artifacts. Same domain knowledge, zero
  contaminated context; the full verdict history prevents fixing B by
  re-breaking A.
- The judge **always re-runs the full gate from scratch** on the revised
  artifact (new hash → new verdict). Never a "did you address my feedback?"
  follow-up inside any prior session.
- Iterations are bounded (3–5). On exhaustion the stage exits with a typed
  failure and the item lands in `needs_review` for a human. Never
  auto-accept, never infinite. An engine's bound starts again with every
  run; `max_item_attempts` on the evaluation request bounds an item across
  runs.
- Not chosen, deliberately: same-session revision (anchored on its own
  flawed reasoning; degrades with length) and dedicated rewriter agents
  (optimize for the verdict's literal wording — rubric-hacking by
  architecture).

## Judges

- Executed **inside** `gate run`, never as workflow nodes. Three reasons:
  the gate must be complete as one command anywhere it runs; a judge-as-node
  runs only if the workflow author remembered to wire it; and the verdict
  write must go through the module CLI, the store's only writer.
- The runner shells out to a headless agent CLI via the engine adapter
  (`contracts/engine-adapter.md`), demands verdict JSON conforming to
  `contracts/verdict.schema.json` (per-check shape), validates, retries
  once on malformed output, then typed-fails. A transient engine error is
  retried once and a per-minute quota error waited out up to three times,
  with the same engine and model, each recorded in the judge metadata
  (`contracts/engine-adapter.md` rule 2). An infrastructure failure that
  persists is `error`, never `fail` — loud halts, no heuristic stand-ins.
- **Engine policy:** the provider is explicit module policy: `run_judge()`
  receives no authoring provider from which to infer a cross-family default.
  Each rubric sets `provider`, `model`, and `effort` in frontmatter;
  deep-reading rubrics get high effort and mechanical rubrics get small fast
  models. Deterministic checks always run first; judges fire only on
  deterministic-green.
- **Judge authentication:** judges authenticate from a file, never from the
  session bus. The jailed `antigravity` judge gets a copy of the host's
  `~/.gemini/antigravity-cli/antigravity-oauth-token`, or of AGY 1.6's
  `antigravity-oauth-token-unified` when that file is missing, in its private
  HOME (log into AGY on the host first); the rest of `~/.gemini` is not mounted. The
  `claude` judge reads a `claude setup-token` token from
  `~/.config/claude/oauth-token`, or `CLAUDE_OAUTH_TOKEN_FILE` /
  `CLAUDE_CODE_OAUTH_TOKEN` when set. After `zai-core setup` it uses the stored
  credential through the relay instead, an API key by default.

## Rubrics

One file per rubric in the module repo (`rubrics/<id>.md`): YAML
frontmatter per `contracts/rubric.schema.json` (id, description, provider,
model, effort), then the rubric body — what the judge reads, what it must
verify, what counts as a failure, with domain examples. Adding judge N+1
costs one rubric file and one registry entry. Write a rubric only after a
human catches a real miss; log the miss in the module's DECISIONS.md first.

## Workflows vs skills

**A skill is the exploratory form; a workflow is the production form of the
same logic.** The path depends on what you find → skill. The sequence is
known, stages have gates, and it must run unattended on many inputs →
workflow. Litmus: *"would I run this exact sequence at 3am on 50 inputs
with nobody watching?"*

Promotion is cheap by convention: **an Archon AI node and a skill point at
the same prompt file.** Domain shape gets discovered interactively in
skills; once stable, wrap the same file as a workflow stage and add its
gate. Never fork the prompt.

## Checklist: building a new workflow

1. Name the artifacts. For each stage: what file does the author produce,
   what table does commit ingest it into?
2. Write the stage skills as `workflows/prompts/<name>/SKILL.md` per
   `contracts/skill-contract.md` (author + revise mode in one file,
   `stage:`/`artifact:` frontmatter, mode switch via `gate report`).
3. Write the deterministic checks as `NamedCheck`s; wire stage → checks in
   the module's registry. Rubrics only for logged misses.
4. Implement the commit verbs with verdict-refusal (library helper).
5. Wire the Archon YAML: thin nodes only — a prompt-file reference or a
   one-line command. Revision loop: a `loop_group` with the jailed author and
   the gate as its body, `fresh_context: true`, bounded iterations.
6. Run one item end-to-end by hand (skill form) before running the
   workflow. Then run the workflow on one item. Then batch.
7. Anything surprising → one paragraph in the module's DECISIONS.md.

## Amendments to module constitutions

When a module migrates onto the backbone, append two decision paragraphs:

- **LLM call site.** "No LLM calls in repo code" is amended: the zai-core
  judge-runner, invoked inside `gate run`, is the single sanctioned LLM
  call site. It uses headless agent CLIs only, with an API key by default;
  relaying a subscription is opt-in.
- **Import over copy-trim, for the backbone only.** Copy-trim remains the
  rule for pattern-source repos. The zai-core library is imported (uv path
  dependency while v1 is soft; git tag pin after the freeze). Shared
  load-bearing guarantee code must not diverge silently.

## Library v1 scope (frozen list; amended 2026-07-18)

Verdict store schema + migrations (`zai_*` tables), gate runner
(check accumulator), judge runner, rubric loader, engine adapters
(antigravity and claude; the 2026-07-18 list named claude-code and codex,
removed in judge-01), commit-refusal helper, **`zai_core.cli`**
(declarative registry + `--json` envelope + generated `agent-context` +
exit-code taxonomy + import-time vocabulary lint — see
`contracts/cli-contract.md`), and **`zai_core.fetch` + the thin `zfetch` CLI**
(the extracted evidence substrate; see the 2026-07-16 resequencing decision),
and **`zai_core.site`** (site inventory + signals + explicit selection helper;
see the 2026-07-18 decision). Milestone order: **CM0** fetch extraction →
**CM1** zai_core.site + zfetch site verbs (this repo) → **CM1.5** the first
consumer's rework → **CM2** the second-consumer port and the v1 freeze. Anything else needs a
consumer milestone that demands it and a decision paragraph here.
