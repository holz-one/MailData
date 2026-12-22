# Agent Configuration & Maintenance Guide

This document explains how MailData's Antigravity AI coding configuration (`GEMINI.md`, `.agents/skills/`, and local overrides) is layered, maintained, and migrated across codebase evolutions or AI coding tools.

---

## 1. How the Context Layers Work

MailData uses a two-tier context model to balance always-present architectural guardrails with low context-window overhead:

| Layer | File(s) | Loading Behavior | Purpose |
| :--- | :--- | :--- | :--- |
| **Always-On Project Rules** | `GEMINI.md` (and optional local overrides in `GEMINI.local.md` / `.agents/rules/*.local.md`) | Loaded at the start of every session | High-signal facts that apply universally: Python runtime, setup/test commands, directory layout, DuckDB single-writer safety, zero-trust rendering, protected secrets, and workflow gates. |
| **On-Demand Workflow Skills** | `.agents/skills/<skill-name>/SKILL.md` | Discovered via YAML `name`/`description`; full instructions read only when triggered by a matching task | Detailed step-by-step checklists and exact file references for repeatable workflows (`add-flask-feature`, `extend-ai-agent`, `ducklake-schema-change`). |

**Why this split matters:** Keeping `GEMINI.md` strictly under 150 lines preserves token budget and prevents rule drift, while `.agents/skills/` holds procedural playbooks without cluttering unrelated conversations.

---

## 2. Updating Rules & Skills

### When to Edit `GEMINI.md`
Update `GEMINI.md` only when a change affects **every** task in the repository:
- Runtime versions, package manager commands, or CI checks change in `pyproject.toml` / `.github/workflows/`.
- Top-level directories, blueprints (`maildata/__init__.py`), or primary databases change.
- Cross-cutting architectural invariants change (e.g., locking strategy, security gates, protected files).

**Rule of thumb to keep `GEMINI.md` lean (<150 lines):**
- Prefer links to files (`maildata/db.py`) over pasting schemas or code blocks.
- Keep bullet points to 1–2 lines describing *what invariant to uphold* and *where it lives*.
- Move multi-step instructions ("how to add X") out of `GEMINI.md` and into `.agents/skills/`.

### When to Create or Update a `SKILL.md`
Create a new `.agents/skills/<skill-name>/SKILL.md` whenever you notice a repeatable 3+ step task (for example: adding an OAuth2 provider in `maildata/oauth.py`, adding a CLI subcommand to `maildata/cli.py`, or adding a batch cleanup script under `scripts/`):
1. Write a clear YAML frontmatter block with `name` (kebab-case) and `description` specifying exact trigger keywords, file paths, and scenarios.
2. Keep instructions concrete: list exact modules, conventions, edge cases, and the exact verification commands (`pytest`, `ruff`, smoke checks) required before completion.
3. Audit skills quarterly to remove references to renamed functions, templates, or deprecated flags.

---

## 3. Migration Checklist

Use this checklist whenever MailData undergoes structural changes or when adopting additional AI coding assistants.

### A. Framework or Dependency Upgrades
- [ ] Update runtime/dependency versions in `pyproject.toml`, `requirements.txt`, `run_web.py` (PEP 723 block), and `install.sh`.
- [ ] Update Section 1 (**Tech Stack & Environment**) and Section 2 (**Essential Commands**) in `GEMINI.md`.
- [ ] If linting or type-checking tools (e.g., `[tool.ruff]` or `mypy`) are added to `pyproject.toml` or `.github/workflows/ci.yml`, replace placeholder notes in `GEMINI.md` and each `SKILL.md` verification block with the exact CI command.

### B. Directory Restructures or Blueprint/Agent Splits
- [ ] Update the ASCII directory map in `GEMINI.md` Section 3 to reflect moved paths.
- [ ] Grep `.agents/skills/*/SKILL.md` for stale file paths and symbol names (e.g., `rg "maildata/" .agents/skills/`).
- [ ] Re-verify every command documented in `GEMINI.md` and `SKILL.md` files against the actual repository state.

### C. Splitting into a Monorepo (Frontend/API/Workers)
- [ ] Keep repo-wide tooling, CI commands, and secret protection rules in root `GEMINI.md`.
- [ ] Move service-specific rules into **nested `GEMINI.md`** files inside subpackages (e.g., `services/web/GEMINI.md`, `services/lakehouse/GEMINI.md`) or scoped **`.agents/rules/<domain>.md`** files with path/topic scoping.
- [ ] Keep shared workflow playbooks under root `.agents/skills/` unless a subpackage owns a completely isolated lifecycle.

### D. Porting to Other AI Coding Tools (`AGENTS.md`, Cursor, Claude Code)
- [ ] Ensure `GEMINI.md` remains the single source of truth so rules never diverge across tools.
- [ ] Create tool-expected entry points via symlinks rather than duplicating prose:
  ```bash
  # POSIX / Linux symlink for tools reading AGENTS.md or CLAUDE.md
  ln -s GEMINI.md AGENTS.md
  ```
- [ ] Verify `.gitignore` keeps shared team rules (`GEMINI.md`, `.agents/`, `docs/13-agent-configuration.md`) tracked while ignoring machine-specific overrides (`GEMINI.local.md`, `.agents/rules/*.local.md`).
