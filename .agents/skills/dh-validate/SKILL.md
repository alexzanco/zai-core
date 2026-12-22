---
name: dh-validate
description: Use in a third, fresh session after implementation to validate the diff against the plan's acceptance criteria.
---

# dh-validate: Check Implementation Against Plan

## CONTEXT RESET — You are in a fresh session on purpose.

Read ONLY:
1. The plan file: `$ARGUMENTS`
2. The git diff since the plan was written: `git diff HEAD~1` or `git diff <base-sha>`

Do NOT read conversation history, prior session notes, or any files not referenced in the plan.

## Validation Process

### 1. Load the Plan

Read the full plan at `$ARGUMENTS`. Extract:
- Acceptance criteria (the checklist)
- Validation commands listed in the plan
- Files that should have been created or modified

### 2. Run Validation Commands

Execute every validation command from the plan's "VALIDATION COMMANDS" section in order.

```bash
# Run each command exactly as specified in plan
```

If a command fails, note it — do NOT fix it in this session. That is the implementer's job.

### 3. Check Acceptance Criteria

For each acceptance criterion in the plan, verify it is met:
- [ ] Feature implements all specified functionality
- [ ] Validation commands pass
- [ ] Tests exist and pass
- [ ] No regressions

### 4. Check Evaluator Impact

If the plan flags evaluator impact (wiki-write or content-write path changes), verify the evaluator touchpoint was implemented.

## Output

Produce one of three verdicts:

### PASS
All acceptance criteria met. All validation commands passed. Ready for `dh-commit`.

### NEEDS-REVISION
List specific items that failed:
- Criterion: <what was expected>
- Actual: <what was found>
- Command that failed: `<command>` → exit code N

Do NOT proceed to commit. Return the list to the implementer.

### FAIL
Critical issue (data corruption risk, broken existing functionality, security regression). Describe precisely. Block commit until resolved.

---

**Validator must not fix code — only report. The PIV contract requires a clean session boundary.**