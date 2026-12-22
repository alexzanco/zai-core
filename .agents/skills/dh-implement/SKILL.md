---
name: dh-implement
description: Use when the user passes a plan path and asks to implement it. Must run in a fresh session with the plan as the only input.
---

# dh-implement: Execute from Plan

## CONTEXT RESET — You are in a fresh session on purpose.

You MUST NOT read any conversation history or files beyond the plan path passed in. The plan is the complete context-reset contract — if it's missing something, note the gap in your output report but do not go spelunking for extra context.

## Plan to Execute

Read plan file: `$ARGUMENTS`

## Execution Instructions

### 1. Read and Understand

- Read the ENTIRE plan carefully
- Understand all tasks and their dependencies
- Note the validation commands to run
- Read every file listed in "Files to Read Before Implementing"

### 2. Execute Tasks in Order

For EACH task in "Step-by-Step Tasks":

#### a. Navigate to the task
- Identify the file and action required
- Read existing related files if modifying

#### b. Implement the task
- Follow the detailed specifications exactly
- Maintain consistency with existing code patterns
- No extra features, no scope creep

#### c. Verify as you go
- After each file change, run the task's VALIDATE command
- Fix issues before moving to the next task

### 3. Implement Testing Strategy

After completing implementation tasks:
- Create all test files specified in the plan
- Implement all test cases mentioned
- Ensure tests cover edge cases

### 4. Run All Validation Commands

Execute ALL validation commands from the plan in order. If any command fails:
- Fix the issue
- Re-run the command
- Continue only when it passes

### 5. Final Verification

Before completing:
- ✅ All tasks from plan completed
- ✅ All tests created and passing
- ✅ All validation commands pass
- ✅ Code follows project conventions
- ✅ Evaluator touchpoint implemented (if plan flagged it)

Do NOT invoke `dh-commit` — that requires `dh-validate` first.

## Output Report

### Completed Tasks
- List of all tasks completed
- Files created (with paths)
- Files modified (with paths)

### Tests Added
- Test files created
- Test cases implemented

### Validation Results
```
# Output from each validation command
```

### Ready for Validate
Confirm all changes are complete and all validations pass. Invoke `dh-validate <plan-path>` in a fresh session next.