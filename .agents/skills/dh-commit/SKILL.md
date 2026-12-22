---
name: dh-commit
description: Use when the user asks to commit. Produces a Conventional Commit — type(scope) summary, a why-body, and optional issue/co-author trailers. Final step of the PIV pipeline (prime → plan → implement → validate → commit).
---

# dh-commit: Create Structured Commit

## Prerequisite

`dh-validate` must have returned PASS (acceptance criteria met **and** its quick code review clean) before running this skill. If it returned NEEDS-REVISION or FAIL, fix first, re-validate, then commit.

## Process

### 1. Inspect Changes

```bash
git status
git diff HEAD
```

Determine:
- **type**: `feat` / `fix` / `refactor` / `perf` / `test` / `docs` / `chore` / `build` / `ci` / `style`
- **scope**: the primary area affected — e.g. `web`, `ui`, `api`, `auth`, `db`, `crm`, `automation`, `agent`, `deploy`, or a package/module name in a monorepo
- **summary**: ≤72 chars, imperative mood, no trailing period
- **why**: one or two sentences of motivation (the diff already shows *what*)
- **breaking change?**: if a public API, schema, or contract changed incompatibly, note it
- **issue ref**: tracker key if the plan/branch has one (`RH-5`, `LIN-42`, `#123`)

### 2. Stage Files

Stage only files relevant to this change. Never stage:
- `.env`, secrets, credentials, tokens, keys
- Unrelated uncommitted work
- Build output, `node_modules`, large binaries/media unless intentional

```bash
git add <specific files>
```

Scan the staged diff once more for accidentally included secrets before committing.

### 3. Commit (Conventional Commits)

```bash
git commit -m "$(cat <<'EOF'
<type>(<scope>): <summary>

<why — one or two sentences of motivation>

Refs: <issue-key or #number>          # omit if none
Co-Authored-By: <Agent Name> <email>  # omit if not applicable
EOF
)"
```

For a **breaking change**, add a `!` after the scope and a `BREAKING CHANGE:` footer:

```
feat(api)!: change provider search to cursor pagination

BREAKING CHANGE: /api/providers now returns { items, nextCursor } instead of a bare array.
```

**Examples:**

```
feat(web): add saved-filters to the provider directory

Lets returning users re-run a prior search in one click, cutting repeat friction on the
highest-traffic page.

Refs: RH-14
```

```
fix(crm): stop double-firing the lead-created webhook on retry

Retries were re-emitting the webhook because the idempotency key was scoped per-request
instead of per-lead.

Refs: LIN-88
```

```
feat(automation): add follow-up email step to the onboarding agent flow

Sends a templated nudge 24h after signup when no workspace has been created yet.
```

### 4. Confirm

```bash
git log -1
```

Print the full commit message and confirm the type/scope/summary and any footers are correct.

## Notes

- Keep one logical change per commit. If the diff spans unrelated concerns, split into multiple commits.
- Prefer the project's documented convention if `AGENTS.md`/`CLAUDE.md`/`CONTRIBUTING.md` defines one — it overrides the defaults here.
