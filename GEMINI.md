# Agent Guidelines & Repository Rules

This document defines the execution guidelines for all AI agents working on **Internal Portal Travel Management Backend** (FastAPI/PostgreSQL backend).
Architectural standards are in `.agents/rules/` and loaded only when relevant:

- `.agents/rules/backend_architecture.md` - Backend Architecture Rules
- `.agents/rules/project-guidelines.md` - Apply when modifying backend code: stack, routers/services/models layout, DB conventions, real-time/SSE rules and checks for this project.

---

## 0. MANDATORY ORIENTATION GATE (READ BEFORE ANY FILE ACCESS)

Every AI agent working in this repository MUST follow this sequence before touching or reading code:
1. **Never scan, glob, or read arbitrary source files or directories.**
2. **First step for orientation:** Read `.agents/project-index.md` to identify the relevant module and directory layout.
3. **Second step for symbols & functions:** Grep `.agents/code-map/` (one small file per source folder, listed in `.agents/code-map.md`) for the exact function, class, or route name. Never read a map file whole.
4. **Third step for reading code:** Read ONLY the line range the map gives (each symbol shows its start line, `L<n>`; read to the next symbol's line). Never read entire files >400 lines.
5. **After adding, moving, or renaming functions:** Regenerate the map immediately via `node .agents/gen_code_map.mjs`.

Violating this order wastes context budget and violates repository execution rules.

---

## 0.1 AI Agent Efficiency & Execution Budget

These rules apply to every AI coding agent working in this repository.

### 0.1.1 Minimize Context Consumption

- **Automatic Task Isolation & Context Pruning**:
  - Evaluate if each new user request relates directly to the immediate prior task.
  - If a new request is not directly related to what was just being done (e.g., Task 1 and 2 were related, but Task 3 starts a different topic or bug), start a completely clean train of thought without closing the session.
  - Discard and ignore earlier conversational turns, past terminal traces, previous git diffs, and unrelated file inspections.
  - Execute solely against the symbols and files required for the current assignment using `.agents/code-map/`.
  - When a major task is complete or roughly 15-20 turns have accumulated, proactively recommend `/compact` to purge raw logs and keep latency minimal.

- Do not scan the entire repository for individual assignments.
- Use the existing Project Structure documentation to locate relevant files.
- Read only files necessary to complete the requested task.
- Do not repeatedly read files already inspected.
- Do not load large documentation files unless directly relevant.
- Prefer targeted searches over broad searches.
- Before opening a source file, grep `.agents/code-map/` for the file or function name (do not read map files whole) and read only the line range it gives (`L<n>`).
- For orientation (directory layout, what each area does), read `.agents/project-index.md` first; it is a short overview. Use `.agents/code-map/` only for symbol-level lookups.
- Do not read files over 400 lines in full, and do not re-read a line range already read in the same task.
- After adding, moving or renaming functions, regenerate the map: `node .agents/gen_code_map.mjs`.
- Do not summarize or re-analyze the entire codebase unnecessarily.

### 0.2 Planning Restrictions

- Use a short implementation plan.
- Identify the specific files requiring changes.
- Do not perform extensive architectural analysis for routine changes.
- Do not propose unrelated improvements.
- Do not create multiple alternative implementation plans unless requested.

### 0.3 Agent and Subagent Restrictions

- Do not spawn subagents by default.
- Do not use parallel agents for routine assignments.
- Only use subagents when explicitly authorized.
- Do not delegate simple code changes or file inspections.

### 0.4 Tool Execution Restrictions

- Avoid repeated tool calls that retrieve identical information.
- Do not repeatedly execute the same failed command without changing the underlying cause.
- Do not run the entire test suite for small changes.
- Do not repeatedly inspect unchanged files.
- Do not perform unnecessary browser research.
- Do not automatically expand the scope of an assignment.

### 0.4.1 Search and Read With Built-in Tools, Not the Shell

- Gemini CLI: search code with **`search_file_content`**, read with **`read_file`** (with `offset`/`limit` set to the range the code map gives), find files with **`glob`** or **`list_directory`**.
- Antigravity (also reads this file): search with **`grep_search`**, read with **`view_file`** and a start/end line, find files with **`find_by_name`** or **`list_dir`**.
- Never search or read through the shell (`run_shell_command` / `run_command` with `Select-String`, `grep`, `rg`, `findstr`, `Get-Content`, `cat`).
- Use the shell only for work that needs it: tests, builds, type checks, running servers, installs and git.
- Why: built-in tools run without an approval prompt and return trimmed results; shell searches can wait for approval and flood the context.

### 0.5 Implementation Scope

- Modify only files necessary for the assignment.
- Preserve existing architecture and coding conventions.
- Do not refactor unrelated services.
- Do not rename or reorganize existing modules without authorization.
- Do not introduce additional dependencies without justification.
- Ask before performing destructive database or infrastructure operations.

### 0.5.1 Organize Code by Functionality

Structure code by what it does. The size limits at the end are only the safety net.

- **One feature or responsibility per module.** A new feature gets its own module (a file, or a folder named after the feature holding its parts) next to the code it belongs with. Never append it to an unrelated or already large file.
- **Keep the layers apart.** Backend: routers only read the request and call a service; logic lives in services (one per feature area); SQL in the service or a repository module; request/response shapes in models. Frontend: pages only lay out sections; data fetching and state live in hooks (`useXxx`); API calls in services; shared types in `types/`.
- **Follow the existing layout** (`.agents/rules/project-structure.md` when present, and the folders already there). Never create a parallel structure.
- **When a file or function does several jobs, split it along those jobs,** and keep the original exports working (re-export) so imports elsewhere don't break.

**Frontend: keep each component's `return` short** (80 lines at most; aim for under 40):

- The `return` should read like an outline: `<PageHeader />`, `<Filters />`, `<ResultsTable />`, `<EditDialog />`. Each visual section (header, toolbar, filters, table, list item, form section, dialog, empty/loading/error state) becomes its own component in the feature's folder.
- Handle loading, error and empty states with early returns before the main `return`.
- No logic inside JSX: compute values, handlers and filtered lists above the `return` or in a hook. Replace long inline `cond ? (...) : (...)` branches and `.map(...)` bodies with a named component (e.g. `<SubmissionRow item={s} />`).
- Repeated markup becomes a component; long `className` strings become a variant or a named constant.

**Backend: keep each function under 120 lines;** move steps into helper functions or their own module.

**Safety net (checked by `node .agents/check_file_sizes.mjs`, the pre-commit hook and CI):** files at most 500 lines, JSX returns at most 80, Python functions at most 120. What was already over a limit is listed in `.agents/file_size_baseline.json` and may only shrink: never raise a ceiling or add an entry; split the code instead, then run `node .agents/check_file_sizes.mjs --update`. Run the check before finishing.

### 0.5.2 Trace Affected Section & Callbacks End-to-End When Fixing Issues

When investigating or fixing a bug, crash, or broken behavior:
- **Inspect the full affected section:** Read the entire flow of the section where the issue occurs (not just the single line throwing an error), using `.agents/project-index.md` and `.agents/code-map/` to locate all related components, hooks, services, routes, and config.
- **Trace the full callback and data-flow chain:** Follow every callback, event handler, API call, and response/error path end-to-end (UI -> callback/handler -> hook/service -> API/backend -> state/render) to confirm where the failure actually originates and ensure the fix is applied at the root cause rather than a partial symptom.
- **Verify the fix end-to-end:** Confirm the callback/flow succeeds after the edit (including build, typecheck, and targeted runtime/API verification) before concluding.

#### 0.5.3 AI Feature Registration (AI Status & Usage)

Whenever AI (cloud LLM, embeddings, or local ML/vision/OCR/speech) is added for a new feature or item in a project:
- Register the new AI feature and its core engine in the project's **AI Status & Usage** overview/health catalog (e.g., _FEATURE_CATALOG, _CORE_LABELS, and _probe_local_cores in i_overview_service.py, or the project's equivalent).
- Instrument the AI calls with the project's observability/usage tracking (e.g., i_observability.span(...) / i_usage_service) so calls, errors, latency, and health appear automatically in **AI Status & Usage**.

---

## 0.6 Verification

- Run targeted checks for modified endpoints.
- Run `py_compile` for touched backend files.
- Run git diff --check.
- Do not repeat successful verification commands.
- Report pre-existing failures separately from new failures.

### 0.7 Completion Rules

Stop when:
1. The requested implementation is complete.
2. Relevant verification has been performed.
3. Outstanding failures have been documented.

Do not continue exploring, optimizing, refactoring or improving the application without authorization.

### 0.8 Final Response

Provide a concise report containing:
- Files modified.
- Changes implemented.
- Tests executed.
- Test results.
- Outstanding issues.

Do not produce lengthy explanations unless requested.

## Modular Architecture (Single-Responsibility Design)
- Design by **cohesive domain responsibility**, not arbitrary line counts: each module owns one clear job (e.g., transport/event capture vs. configuration/registry vs. business logic/handlers vs. persistence/queries vs. UI presentation).
- Never pile unrelated sub-features into one "god" module (e.g., an input/Auth/AI module should separate config, provider client, domain handlers, and storage rather than bundling every capability into one file).
- Keep entrypoints, routers, and page components as **thin orchestrators** that compose focused feature modules and expose clean barrel/re-export interfaces so callers stay decoupled.
- When extending an existing module with a distinct capability, create a dedicated submodule alongside it instead of appending to an already multi-purpose file.
- Before finishing or pushing, run `node .agents/check_file_sizes.mjs` (if present); if any file fails, refactor along true single-responsibility boundaries with clean re-exports (never add to `file_size_baseline.json`), regenerate `.agents/code-map` via `node .agents/gen_code_map.mjs`, and re-run `node .agents/check_file_sizes.mjs` until it passes.

## No Hardcoded Lookups, Scores, or Static Lists (Link Live Features Automatically)
- **Link existing live features automatically across the entire codebase:** Before writing any hardcoded list, lookup map, tier table, status/category set, threshold, setting, or static fallback, check `.agents/project-index.md` for an existing live table, registry, config, or service anywhere in the project and connect to it as the single source of truth. Never hardcode data that already belongs to a live feature or admin-managed UI.
- **Compute all scores, metrics, and derived values dynamically:** Never hardcode placeholder numbers, static sub-scores, or constant defaults that ignore real database state or diverge from the displayed formula.
- **Prefer existing AI/ML structured outputs over brittle keyword regexes:** When a workflow already calls an LLM or ML model, add structured fields to that existing call instead of piling on hardcoded keyword/phrase regexes; keep regexes only for exact literal codes/identifiers or offline fallback.
- **Re-verify after rebase/merge:** Always run `node .agents/check_file_sizes.mjs` after any `git pull --rebase` or merge before pushing.
