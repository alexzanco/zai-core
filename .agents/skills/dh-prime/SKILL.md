---
name: dh-prime
description: Use at the start of a fresh agent session to load project docs, the domain model, the stack and its dev/build/test commands, git state, and any plan files, then state the current task. First step of the PIV pipeline (prime → plan → implement → validate → commit).
---

# dh-prime: Load Project Context

## Objective

Build an accurate, current understanding of the project — what it is, its domain language, how it's built, how to run and validate it — then state the next practical task. Everything downstream (`dh-plan`, `dh-implement`, `dh-validate`) relies on this being grounded in files that actually exist.

This pipeline is stack-agnostic. It's used across websites, web apps, CRMs, platforms, and AI/agent automations. Detect what the project is rather than assuming.

## Process

### 1. Map the Project Structure

Run:

```bash
git ls-files | head -200
```

If more detail helps, also run (ignore if `tree` isn't installed):

```bash
tree -L 3 -I 'node_modules|.next|dist|build|.git|__pycache__|.venv|coverage'
```

### 2. Read Core Documentation

Read whichever of these exist (don't error on missing ones):

- `AGENTS.md` — cross-agent rules (autonomy, conventions, commit format)
- `CLAUDE.md` — project-specific commands and conventions
- `README.md` — setup, scripts, and layout
- Any `docs/` PRD, spec, or architecture file the README points to

### 3. Load the Domain Model

If the project keeps a domain model, load it — it's the vocabulary every later step must use:

- `CONTEXT.md` (or `CONTEXT-MAP.md` + per-context `CONTEXT.md` files in a monorepo) — the glossary of domain terms
- `docs/adr/` (and any `src/*/docs/adr/`) — architectural decisions that later steps must not re-litigate

If none exist, note it — `dh-plan` may want to run `/grill-with-docs` to start one.

### 4. Detect the Stack and Its Commands

Identify what kind of project this is and how to run/validate it. Look for:

- **JS/TS web & apps** — `package.json` (scripts: `dev`, `build`, `typecheck`/`tsc`, `lint`, `test`), framework (Next.js, React, Vue, Astro, etc.), package manager (`pnpm-lock.yaml` → pnpm, `bun.lockb` → bun, `package-lock.json` → npm, `yarn.lock` → yarn).
- **Monorepo** — `pnpm-workspace.yaml`, `turbo.json`, `nx.json`, workspaces; note the app/package layout and how to target one (`pnpm --filter <pkg>`).
- **Data layer** — `prisma/schema.prisma`, Drizzle config, SQL migrations, `.env`/`.env.example` DB URLs.
- **Python / AI automations & agents** — `pyproject.toml`, `requirements.txt`, `uv.lock`; entrypoints for automation or agent flows; how a run/flow is triggered and observed.
- **Infra/deploy** — Dockerfile, `vercel.json`, CI workflows, deploy scripts.

Record the concrete commands for **dev**, **build**, **typecheck**, **lint**, and **test** — downstream skills validate with these exact commands.

### 5. Load On-Demand References (if present)

If the repo has `.agents/references/`, list it and load only the ones relevant to the likely next task. Do not assume specific reference files exist.

### 6. Read Plans and Current Focus

If the project uses phased plans, list them:

```bash
ls -1 .agents/plans/ 2>/dev/null | sort
```

Determine the current phase/focus from `AGENTS.md`, the README, or the newest plan file. Note which plans look implemented vs pending.

### 7. Check Git State

```bash
git branch --show-current
git status --short
git log -10 --oneline
```

Note whether the worktree is dirty. Do not revert unrelated local changes.

## Output Report

Keep it scannable — headers and bullets.

### Project Overview
- One-sentence purpose and project type (website / web app / CRM / platform / AI automation).
- Current phase or focus, if the project tracks one.

### Domain Model
- Whether `CONTEXT.md` / ADRs exist; a few core domain terms if so.

### Stack
- Frontend / app framework
- Backend / data layer
- Automation / agent runtime (if any)
- Package manager, monorepo tooling

### Commands
- **dev**, **build**, **typecheck**, **lint**, **test** — the exact command for each (with `--filter`/workspace target if a monorepo).

### Architecture
- Key directories and what they own.

### Current State
- Branch and worktree status (clean/dirty)
- Recent commits / development focus
- Open plans in `.agents/plans/` (count + newest)

### Next Task
- The single most practical next step, specific enough to act on (e.g. "invoke `dh-plan` for the provider-search filter feature").
