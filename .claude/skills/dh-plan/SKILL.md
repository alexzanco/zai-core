---
name: dh-plan
description: Use when the user asks to plan a feature, design an implementation, or create a plan document. Produces `.agents/plans/<slug>.md` with full context for a separate implementation session.
---

# dh-plan: Create Feature Plan

## Feature: $ARGUMENTS

## Mission

Transform a feature request into a **comprehensive implementation plan** through systematic codebase analysis and strategic planning.

**Core Principle**: Do NOT write code in this phase. Create a context-reset contract — written here, read by a different agent in a fresh session for `dh-implement`.

**Key Philosophy**: Context is King. The plan must contain ALL information needed for implementation so the execution agent succeeds on the first attempt.

## Planning Process

### Phase 1: Feature Understanding

- Extract the core problem being solved
- Determine feature type: New Capability / Enhancement / Refactor / Bug Fix
- Assess complexity: Low / Medium / High
- Map affected systems and components

**User Story:**
```
As a <type of user>
I want to <action/goal>
So that <benefit/value>
```

**Evaluator impact check**: Does this feature change wiki-write or content-write paths? If yes, require an evaluator touchpoint in the plan below.

### Phase 2: Codebase Intelligence Gathering

1. Project structure — detect languages, frameworks, directory patterns
2. Pattern recognition — naming conventions, error handling, logging
3. Dependency analysis — relevant libraries and their integration
4. Testing patterns — framework, structure, coverage standards
5. Integration points — files to modify, files to create

Clarify ambiguities before proceeding to Phase 3.

### Phase 3: Deep Strategic Thinking

- How does this feature fit into the existing architecture?
- What could go wrong? (Edge cases, race conditions, errors)
- How will this be tested?
- Are there security or performance implications?

### Phase 4: Plan Structure Generation

Output a plan to `.agents/plans/<kebab-case-name>.md` using this structure:

```markdown
# Feature: <feature-name>

Validate documentation and codebase patterns before implementing. Pay special attention to
import paths, naming, and existing utils.

## Feature Description
<Detailed description>

## User Story
As a <user> / I want to <goal> / So that <benefit>

## Evaluator Impact
[ ] No evaluator impact
[ ] Requires evaluator touchpoint — describe: <what>

## Feature Metadata
**Type**: [New Capability/Enhancement/Refactor/Bug Fix]
**Complexity**: [Low/Medium/High]
**Systems Affected**: [list]

---

## CONTEXT REFERENCES

### Files to Read Before Implementing
- `path/to/file.py` (lines X-Y) — Why: <reason>

### New Files to Create
- `path/to/new_file.py` — <purpose>

### Patterns to Follow
<Actual code examples from the project>

---

## STEP-BY-STEP TASKS

Execute every task in order. Each task is atomic and independently testable.

### {ACTION} {target_file}
- **IMPLEMENT**: <specific detail>
- **PATTERN**: <file:line reference>
- **GOTCHA**: <constraint>
- **VALIDATE**: `<executable command>`

---

## VALIDATION COMMANDS

### Level 1: Syntax & Style
<linting commands>

### Level 2: Unit Tests
<test commands>

### Level 3: Integration Tests
<integration commands>

### Level 4: Manual Validation
<manual steps>

---

## ACCEPTANCE CRITERIA

- [ ] Feature implements all specified functionality
- [ ] All validation commands pass
- [ ] Tests written and passing
- [ ] No regressions
- [ ] Evaluator touchpoint implemented (if flagged above)
```

## Quality Gates

Before saving the plan, verify:
- [ ] All patterns identified with file:line references
- [ ] Every task has an executable validation command
- [ ] Another agent could implement this with no additional context
- [ ] Tasks ordered by dependency (top-to-bottom executable)