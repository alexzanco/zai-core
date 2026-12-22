---
name: dh-plan
description: Use when the user asks to plan a feature, design an implementation, or create a plan document. Produces `.agents/plans/<slug>.md` — a complete context-reset contract a separate session can implement in one pass. Second step of the PIV pipeline (prime → plan → implement → validate → commit).
---

# dh-plan: Create Feature Plan

## Feature: $ARGUMENTS

## Mission

Transform a feature request into a **comprehensive implementation plan** through systematic codebase analysis and strategic planning.

**Core Principle**: Do NOT write code in this phase. Create a context-reset contract — written here, read by a different agent in a fresh session for `dh-implement`.

**Key Philosophy**: Context is King. The plan must contain ALL information needed for implementation so the execution agent succeeds on the first attempt.

This is stack-agnostic — it plans work for websites, web apps, CRMs, platforms, and AI/agent automations. Ground every decision in the actual codebase, not assumptions.

## Before You Plan

- **Is the idea sharp enough?** If the feature is still fuzzy or under-specified, stop and run `/grill-with-docs` first — a relentless interview that sharpens the idea and records what it learns in `CONTEXT.md`/ADRs. Plan from the sharpened understanding, not your first phrasing.
- **Unknowns about a library, API, or integration?** Send them to `/research` (a background agent that answers from primary sources) before locking them into the plan.
- **A design question that needs a runnable answer** (a state model, a UI you have to see)? Detour through `/prototype`, then fold the validated decision into the plan.
- **Speak the domain.** Use the vocabulary in `CONTEXT.md` and respect ADRs in the area. For module/interface/seam decisions, use the `/codebase-design` vocabulary (module, interface, depth, seam, adapter, leverage, locality).

## Planning Process

### Phase 1: Feature Understanding

- Extract the core problem being solved
- Determine feature type: New Capability / Enhancement / Refactor / Bug Fix / Integration / Automation-or-Agent-Flow
- Assess complexity: Low / Medium / High
- Map affected surfaces (UI, API/server actions, data model, background jobs, automation/agent flows, third-party integrations)

**User Story:**
```
As a <type of user>
I want to <action/goal>
So that <benefit/value>
```

**Risk check**: Does this touch auth, payments, personal data, destructive operations, or an external-facing integration? If yes, call it out and require explicit handling + a test in the plan below.

### Phase 2: Codebase Intelligence Gathering

1. Project structure — languages, frameworks, directory patterns, monorepo layout
2. Pattern recognition — naming conventions, error handling, data-fetching, state, logging
3. Dependency analysis — relevant libraries and how they're integrated
4. Testing patterns — framework, structure, where tests live, coverage expectations
5. Integration points — exact files to modify, files to create, boundaries crossed
6. Seams — where the feature should be tested from (prefer existing seams; use the highest one)

Clarify ambiguities before proceeding to Phase 3.

### Phase 3: Deep Strategic Thinking

- How does this feature fit the existing architecture?
- What could go wrong? (Edge cases, race conditions, error states, empty/loading states, partial failure)
- How will this be tested — unit, integration, and end-to-end?
- Security, privacy, and performance implications?

### Phase 4: Plan Structure Generation

Output a plan to `.agents/plans/<kebab-case-name>.md` using this structure:

```markdown
# Feature: <feature-name>

Validate documentation and codebase patterns before implementing. Pay special attention to
import paths, naming (use CONTEXT.md domain terms), and existing utilities/helpers.

## Feature Description
<Detailed description>

## User Story
As a <user> / I want to <goal> / So that <benefit>

## Risk & Sensitivity
[ ] No sensitive surface touched
[ ] Touches auth / payments / personal data / destructive op / external integration — describe: <what> and how it's guarded + tested

## Feature Metadata
**Type**: [New Capability/Enhancement/Refactor/Bug Fix/Integration/Automation-or-Agent-Flow]
**Complexity**: [Low/Medium/High]
**Surfaces Affected**: [UI / API / data model / jobs / automation / integrations]
**Issue Ref**: [tracker key if available, e.g. RH-5 / LIN-42 / #123, else N/A]

---

## CONTEXT REFERENCES

### Files to Read Before Implementing
- `path/to/file.ts` (lines X-Y) — Why: <reason>

### New Files to Create
- `path/to/new_file.ts` — <purpose>

### Patterns to Follow
<Actual code snippets from this project, each with `// SOURCE: path:lines`>

### Test Seams
<The seam(s) this feature is tested at — prefer existing, use the highest possible>

---

## STEP-BY-STEP TASKS

Execute every task in order. Each task is atomic and independently verifiable.

### {ACTION} {target_file}
- **IMPLEMENT**: <specific detail>
- **PATTERN**: <file:line reference to mirror>
- **GOTCHA**: <constraint>
- **VALIDATE**: `<executable command>`

---

## VALIDATION COMMANDS

Use the project's real commands (from dh-prime / package.json / README).

### Level 1: Syntax, Types & Style
<e.g. pnpm typecheck && pnpm lint>

### Level 2: Unit Tests
<e.g. pnpm test>

### Level 3: Integration Tests
<API/route/data-layer/integration tests>

### Level 4: End-to-End / Manual
<For web & apps: build, then drive the actual flow (browser or route) and verify the result.
For automations/agents: trigger the flow and verify the observed outcome.
List concrete steps and expected results.>

---

## ACCEPTANCE CRITERIA

- [ ] Feature implements all specified functionality
- [ ] All validation commands pass
- [ ] Tests written and passing (incl. edge / error / empty states)
- [ ] End-to-end flow verified
- [ ] No regressions
- [ ] Sensitive surfaces guarded and tested (if flagged above)
```

## Quality Gates

Before saving the plan, verify:
- [ ] All patterns identified with real file:line references
- [ ] Every task has an executable validation command
- [ ] Another agent could implement this with no additional context
- [ ] Tasks ordered by dependency (top-to-bottom executable)
- [ ] Test seams named
- [ ] An end-to-end verification is specified, not just static checks
