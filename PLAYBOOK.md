# zai-core Playbook

The rules for building gated agentic workflows on `zai-core`.

The stack this assumes: **Archon** orchestrates (loop groups, resume, UI),
**agent CLIs** do the intelligent work (Claude Code or Antigravity, headless;
model access is an API key by default, and relaying a subscription is opt-in,
see [README](README.md#credentials)), and each **module CLI** owns its
canonical SQLite store.

## How to read the marks

Each rule carries one mark.

- **Enforced**: the library refuses or does it. The mark names the function and a
  test. An enforced rule holds only on the path named: a commit through
  `StageRuntime`, an author run through the supervisor, a judge run by the gate.
- **Convention**: nothing in the library checks it. The workflow author keeps it.

## The one sentence

**The agent is an untrusted contractor: it authors documents; it never
advances state.** Everything below is that sentence, applied.

A fresh process and a list of files to read do not make an agent session a
security boundary. The jail does. **Convention**: run every author through the
supervisor.

## Principles (binding on humans and agents)

1. **Guarantees live in the CLI, never in the orchestrator.** A wrong workflow
   YAML may waste iterations; it must never commit an unverified artifact.
   - A commit refuses without a current green verdict for the exact bytes.
     **Enforced**: `StageRuntime.commit`
     (`tests/test_stage_runtime.py::test_commit_rejects_toctou_replacement_and_rolls_back`).
   - Every state-advancing verb of a module goes through `StageRuntime.commit`.
     **Convention**: the library can't see a write to your tables made any other
     way.
2. **One canonical store per module.** Structured state lives in the module
   SQLite. `work/` is disposable transport. `out/` is a view that is made again,
   never edited and never read back as state. **Convention**.
3. **DB-canonical, always.** An artifact is authored as a file, judged, and on
   green the commit ingests the judged bytes into the store.
   - The domain write receives the bytes the verdict covers, not a path.
     **Enforced**: `StageRuntime.commit`
     (`tests/test_stage_runtime.py::test_public_runtime_interface_owns_evaluate_report_and_commit`).
   - Downstream stages read upstream content only through a CLI verb that serves
     committed data, never another stage's `work/` files. **Convention**: the
     library stores hashes and verdicts, not your content, and serves none of it.
4. **The hash chain closes every gap.** A verdict is keyed to the content hash,
   the gate definition and the declared inputs. Commit checks all of them in the
   same transaction as the write.
   - Changed bytes, checks, rubric or model need a new verdict. **Enforced**: the
     gate runner in `zai_core.gate`
     (`tests/test_gate.py::test_stored_verdict_is_reused_until_the_rubric_or_model_changes`).
   - Inputs outside the artifact must be declared. **Enforced**:
     `StageRuntime.evaluate` and `commit` refuse a missing `semantic_inputs`
     (`tests/test_commit_idempotent.py::test_undeclared_semantic_inputs_are_refused`).
     That the declaration is complete is a **convention**.
   - A repeated commit of the same bytes writes once. **Enforced**:
     `StageRuntime.commit`
     (`tests/test_commit_idempotent.py::test_second_commit_returns_first_result_without_writing`).
5. **Clean context where a judgment is made.**
   - A judge never runs in the author's context. **Enforced**: the judge runner
     in `zai_core.judge` builds its own prompt, folder and jail for every call;
     the `claude` adapter saves no session
     (`tests/test_judge.py::test_every_judge_engine_runs_in_the_egress_network_class`,
     `tests/test_artifact_read_integrity.py::test_judge_workdir_is_not_next_to_the_artifact`,
     `tests/test_claude_cli.py::test_argv_has_no_tools_no_persistence_and_inline_schema`).
   - Whether a reviser keeps its session is the workflow author's choice.
     **Convention**; see [the revision loop](#the-revision-loop).
6. **Verdicts are artifacts.** Gate output is a structured report with every
   reason, stored in the state tables and passed as data.
   - **Enforced**: `StageRuntime.evaluate` stores it
     (`tests/test_stage_runtime.py::test_feedback_is_non_persisting_but_authoritative_persists`).
   - No conversational state is load-bearing. **Convention**.
7. **The judge runner is the only LLM call site in repo code.** It runs headless
   agent CLIs. All other repo code stays deterministic. **Convention**.
8. **Rubrics are domain knowledge, earned one logged miss at a time.**
   - A rubric names the decision that earned it (`earnedBy`). **Enforced**:
     `load_rubric`
     (`tests/test_rubric.py::test_rejects_missing_earned_by`). It checks the form
     of the reference, not that the miss happened: that is a **convention**.
   - **8a. Deterministic checks pay the same price.** No check ships without a
     logged miss that names the artifact the gate wrongly passed, plus a fixture
     test built from it. Speculative hardening is deleted. **Convention**;
     `validate_inventory` checks that the reference and the fixture file exist
     when you call it
     (`tests/test_gate_governance.py::test_rejects_missing_provenance`).
   - **8b. Decidability bounds the deterministic tier.** Deterministic checks
     verify only mechanical properties: schema, references, verbatim evidence,
     taxonomy, budgets, caps, duplicates. "Good", "relevant" or "covered" is
     judgment: steer it from the prompt and enforce it only as an earned rubric.
     Gate the product, never the process. **Convention**.
   - **8c. Gate code needs a human signature.** Agents draft checks and rubrics;
     a human reviews every line that can turn a verdict green or refuse a commit.
     Prompts stay freely agent-editable. **Convention**.
9. **The orchestrator is swappable because contracts live in repos.** Prompts,
   skills, rubrics, checks and workflow specs are files in the module repo.
   **Convention**.
10. **The library never advances alone.** A library change ships with a consumer
    that uses it on a real artifact. **Convention**.

## The unit: the gated stage

Every workflow is built from one repeating unit:

```
AUTHOR   agent in a jail, skill/prompt file from the module repo
         reads:  staged packet with committed upstream content
         writes: ONE artifact into its output directory      (draft space)

GATE     one deterministic command:  <cli> gate run <stage>
         1. deterministic checks
         2. llm checks, one fresh judge per rubric and sample
         -> one verdict, keyed to the artifact's content hash, written to
            the zai_* tables with the full reason list

COMMIT   deterministic verb; needs a green verdict for the same hash;
         verifies and writes IN ONE TRANSACTION
```

| Rule | Mark |
|---|---|
| The author gets the staged inputs and writes one directory | **Enforced**: `run_supervised` (`tests/test_jail.py::test_jail_stages_only_inputs_and_one_output_channel`) |
| One artifact per stage | **Convention** |
| Deterministic checks run first; llm checks only when none failed | **Enforced**: the gate runner (`tests/test_gate.py::test_llm_is_skipped_after_deterministic_failure`) |
| A check that could not run gives `error`, never `fail` | **Enforced**: the gate runner (`tests/test_gate.py::test_exception_is_error_and_force_recomputes`) |
| Commit and receipt are one transaction | **Enforced**: `StageRuntime.commit` (`tests/test_state_honest.py::test_a_domain_write_that_ends_the_transaction_is_reported`) |

### Composition forms (the whole vocabulary)

- **Sequence**: stage N's author reads what stages 1 to N-1 committed.
  **Convention**.
- **Fan-out and join**: one stage instance per item, each gated on its own; a
  join gate runs checks over the committed set. Items are kept apart by
  `item_key`. **Enforced**: `StageRuntime`
  (`tests/test_commit_idempotent.py::test_changed_bytes_and_other_items_still_commit`).
  The join gate is a **convention**.
- **Transform**: a deterministic stage (fetch, render, emit) with checks but no
  judge and no author. Its output is an artifact like any other, not a side
  effect. **Convention**. `zai_core.fetch` stores nothing and records no verdict;
  [the fetch receipt contract](contracts/fetch-receipt.md) is for consumers to
  implement.

If a workflow can't be expressed in these three forms, stop and write a decision
paragraph. Do not invent a fourth form.

**Coarse middle, hard edges.** Keep the trust boundaries fine (bounded
discovery, refusing commit) and the middle coarse: prefer one
evidence-gathering stage where the agent selects, fetches and curates under
budgets over separate gated stages that force judgment when it has the least
information. A stage boundary that can only be gated by policing the process
should not exist. **Convention**.

## The revision loop

An Archon `loop_group` provides the mechanics (`max_iterations`, `on_exhausted`,
`until_bash`). Its body is the author as a command or prompt node, which carries
the `sandbox:` jail settings, followed by a bash node that runs the gate;
`until_bash` reads that node's verdict.
[examples/hello-note](examples/hello-note/.archon/workflows/hello-note.yaml) is a
working instance. Do not use a `loop:` node for a jailed author: Archon ignores
`sandbox` on `loop:` nodes.

| Rule | Mark |
|---|---|
| The gate is one command. All gate logic lives in the CLI, none in the workflow YAML | **Convention** |
| The full gate runs again on a revised artifact | **Enforced**: a verdict is reused only for the same bytes, checks and inputs (`tests/test_gate.py::test_changed_semantic_input_or_definition_does_not_reuse`) |
| The reviser gets the current draft, the gate's reasons and the committed upstream content | **Convention** |
| Iterations are bounded (3 to 5) | **Convention**: the bound is the engine's `max_iterations`, and it starts again with every run |
| An item is bounded across runs | **Enforced when you set it**: `max_item_attempts` on `StageEvaluationRequest` (`tests/test_state_honest.py::test_the_attempt_limit_counts_across_runs`) |
| An exhausted loop ends for a human as `needs_review` | **Convention**: nothing sets it. Your workflow calls `StageRuntime.finish_run` with `needs_review`; `on_exhausted: fail` alone only fails the Archon run |
| Never accept without a green verdict | **Enforced**: `StageRuntime.commit` |
| No rewriter agent that optimises for the verdict's wording | **Convention** |

### Fresh session or `context: same`

The author node can start a new session in each round, or continue its own.
Both are valid. The judge is fresh either way.

| | `context: fresh` | `context: same` |
|---|---|---|
| What the reviser knows | only what the round gives it | everything from its earlier rounds |
| Cost per round | reads the inputs and draft again | no re-read; the context grows every round |
| Gate reasons | must be passed explicitly (for example `$LOOP_PREV.<gate node>.output`, or the broker's `gate.report`) | should still be passed: it does not see the authoritative gate by itself |
| Risk | loses why it made a choice, and can re-break what was fixed | carries its earlier reasoning along, including a wrong turn or injected text it read |

Choose `context: same` when the rounds are few, the fixes are local, and reading
the inputs again is the main cost. Choose `context: fresh` when earlier rounds
read untrusted or large content, when the draft needs a new approach, or when
the reviser keeps defending what the gate rejects. In both cases pass all
reasons that still matter, so that fixing one finding does not re-break another.

In Archon, `context: same` continues the node's own session from the previous
round, even when the loop sets `fresh_context: true`. In a later run on the same
item it forks that session, and starts fresh if the provider can't fork. The
provider must support session resume. The example uses `context: same`.

## Judges

- A judge runs **inside** the gate, never as a workflow node: the gate must be
  complete as one command, a judge node runs only if someone wired it, and the
  verdict must be written by the store's only writer. **Convention**: build llm
  checks with `judge_check` or `judge_named_check`.
- The runner asks for verdict JSON in the shape of
  [the verdict contract](contracts/verdict.schema.json), validates it, and asks
  once more when it is malformed. A transient engine error is retried once and a
  per-minute quota error waited out up to three times, with the same engine and
  model. What persists is `error`, never `fail`. **Enforced**: the judge runner
  (`tests/test_judge.py::test_empty_fail_and_second_malformed_become_error`,
  `tests/test_judge.py::test_plain_engine_error_is_retried_once`); see
  [the engine adapter contract](contracts/engine-adapter.md).
- Each rubric sets `provider`, `model` and `effort`. There is no default and no
  silent fallback. **Enforced**: `load_rubric`
  (`tests/test_rubric.py::test_loads_frontmatter_body_and_exact_file_hash`).
  Deep reading gets high effort and mechanical rubrics a small fast model, and a
  judge from another model family than the author is your choice:
  **convention**.
- Upstream content a rubric declares must be supplied. **Enforced**: the judge
  runner
  (`tests/test_judge.py::test_upstream_stage_mismatch_refuses_before_engine_execution`).
- **Authentication**: judges authenticate from a file, never from the session
  bus. The `antigravity` judge gets a copy of the host's agy token file in a
  private HOME (log into agy on the host first); the rest of `~/.gemini` is not
  mounted. The `claude` judge reads a `claude setup-token` token from
  `~/.config/claude/oauth-token`, or `CLAUDE_OAUTH_TOKEN_FILE` or
  `CLAUDE_CODE_OAUTH_TOKEN`. After `zai-core setup` it uses the stored credential
  through the relay instead. **Enforced**: the adapters
  (`tests/test_adapters.py::test_antigravity_prerequisites_never_pass_the_session_bus`,
  `tests/test_claude_cli.py::test_relayed_prerequisites_carry_no_credential_in_env`).

## Rubrics

One file per rubric in the module repo (`rubrics/<id>.md`): YAML frontmatter per
[the rubric schema](contracts/rubric.schema.json), then the body: what the judge
reads, what it must verify, what counts as a failure, with domain examples.
`load_rubric` refuses a file that does not match, whose id is not the file name,
or whose body is empty (**enforced**,
`tests/test_rubric.py::test_rejects_filename_mismatch_and_invalid_effort`). Write
a rubric only after a human catches a real miss, and log the miss in the
module's `DECISIONS.md` first (**convention**).

## Workflows and skills

**A skill is the exploratory form; a workflow is the production form of the same
logic.** When the path depends on what you find, write a skill. When the
sequence is known, stages have gates and it must run unattended on many inputs,
write a workflow. Ask: would I run this exact sequence at 3am on 50 inputs with
nobody watching?

An Archon AI node and a skill point at the same prompt file. Never fork the
prompt. **Convention**, as is all of this section; see
[the skill contract](contracts/skill-contract.md).

## Checklist: building a new workflow

All **convention**.

1. Name the artifacts. For each stage: what file does the author produce, and
   what table does commit write it to?
2. Write the stage prompt as `.archon/commands/<name>.md` per the skill contract
   (author and revise mode in one file, `stage:` and `artifact:` frontmatter).
3. Write the deterministic checks as `NamedCheck`s and wire stage to checks in
   the module's registry. Rubrics only for logged misses.
4. Commit through `StageRuntime.commit`.
5. Wire the workflow: thin nodes only, a prompt file reference or a one-line
   command. Revision loop: a `loop_group` with the jailed author and the gate as
   its body, a chosen `context`, and bounded iterations. Decide what happens on
   exhaustion.
6. Run one item by hand (skill form), then the workflow on one item, then a
   batch.
7. Anything surprising: one paragraph in the module's `DECISIONS.md`.

## When a module adopts zai-core

Record two decisions in the module. **Convention**.

- **LLM call site.** A rule such as "no LLM calls in repo code" gets one
  exception: the zai-core judge runner, inside the gate. It uses headless agent
  CLIs only, with an API key by default.
- **Import, not copy.** zai-core is a pinned dependency. Shared guarantee code
  must not diverge silently.

## Library scope

zai-core owns the state tables and migrations, the gate and judge runners,
rubrics, engine adapters, the guarded commit, the jail, `zai_core.cli`, fetch and
site inventory. [ARCHITECTURE.md](ARCHITECTURE.md) maps the modules. A new area
needs a consumer that demands it. **Convention**.
