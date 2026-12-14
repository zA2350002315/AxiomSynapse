# AxiomSynapse Slim Power-Agent Implementation Plan

> **For agentic workers:** Executing directly in-session per user approval (`直接执行`), milestone by milestone with automated test verification and frequent commits.

**Goal:** Reduce total codebase (`app/` + `synapse_agent/` + `frontend/src/`) by ≥50% (87,974 → ≤42,000 lines) while dramatically upgrading single-user agent intelligence via ~12 orthogonal core primitives, per-session on-demand MCP discovery, direct native reasoning, concurrent read-only tool execution, post-edit syntax verification, and isolated lightweight subagent delegation.

**Architecture:** Incremental 4-milestone execution (M1 Backend Slimming → M2 Frontend & CSS Slimming → M3 Core Primitives & On-Demand MCP → M4 Direct Reasoning Loop, Parallel Execution & E2E Verification) keeping all existing SQLite data (`memory.db`, `checkpoint.db`), config files (`models.json`, `runtime_settings.json`, `mcp_servers.json`), and `programs/*.json` compatible.

**Tech Stack:** Python 3.12 (FastAPI, Pydantic v2, asyncio, SQLite, pytest), TypeScript / React 19 / Vite 7 / Zustand / node:test.

**Spec:** `docs/superpowers/specs/2026-12-14-slim-power-agent-design.md`

## Global Constraints
- Total product source lines (`app/` + `synapse_agent/` + `frontend/src/`) ≤ 42,000 (≥50% reduction from 87,974).
- Preserve existing light/dark frontend visual aesthetic and all user data (`data/`, `models.json`, `runtime_settings.json`, `mcp_servers.json`, `programs/*.json`).
- Zero-config fully automatic program reuse preserved; `daily_token_limit = 0` default; `/api/health` whitelisted from rate limiting.
- Default tools exposed per turn ≤ 15; zero-MCP offline startup succeeds cleanly.
- Every milestone ends with green tests (`pytest`, `tsc --noEmit`, `vite build`, `node --test`).

## Review Focus
1. Legacy `programs/*.json` calling old tool names (`read_file_lines`, `grep_code`, `glob_files`, `powershell`, `code_exec`) or removed tools (`automation_create`) -> alias execution succeeds or returns clear deprecation error.
2. Relative paths in `read_file`/`edit_file`/`write_file`/`grep`/`glob`/`shell` -> always resolve against `sandbox._workdir()`, never `app/`, and never exclude `workspace/`.
3. `edit_file` atomic multi-edit failure on 2nd edit or syntax error -> rollback/reject cleanly on mismatch; report exact line number on syntax error.
4. `activate_tools(group)` in session A -> must not leak MCP schemas into session B (`thread_id`-scoped).
5. `subagent(mode="write")` in `default` HITL -> gated once at parent call; `readonly` runs concurrently without approval; `write` batch runs serially.

---

### Milestone 1 (M1): Backend Bulk Removal & Import Canonicalization
- [ ] **Step 1.1**: Rescue `tavily_search` + lightweight `web_fetch` helper from `app/tools_extra/web_tools.py` into `app/tools_builtin/web.py` before deletion.
- [ ] **Step 1.2**: Rewrite all imports of the 81 root `app/*.py` shims across `app/` and `tests/` to canonical package paths (`app.services.*`, `app.infra.*`, `app.api.*`, `app.mcp.*`, `app.memory.*`, `app.models.*`, `app.config.*`), then delete the 81 shim files.
- [ ] **Step 1.3**: Delete redundant backend modules & their APIs/services/tests: `collaboration_v2`, `orchestration`, `a2a`, `workers_mgr`/`agent_worker`, `durable_execution`/`tasks`, `automation_store`/`scheduler`, `rag`, `eval`, `performance`, `plugins`/`plugin_lib`/`market_lib`, `tools_extra`, `local_llm`, multi-tenant `security/` (retain lightweight ~80-line localhost auth/rate-limit helper in `app/infra/http_utils.py`), `infra/{metrics,tracing,structured_logging,graceful_shutdown}.py`, `services/{integration,graph_export,builtin_tools}.py`, and `workflow_nodes` RAG/code handlers.
- [ ] **Step 1.4**: Clean `app/bootstrap.py`, `app/fastapi_server.py`, `app/config/base.py`, `app/agent_engine/`, `app/graph_runtime/`, and `app/api/observability.py` to remove all references to deleted modules.
- [ ] **Step 1.5**: Run surviving core `pytest` suite and verify FastAPI app imports & starts cleanly; commit M1.

### Milestone 2 (M2): Frontend Slimming & CSS Diet
- [ ] **Step 2.1**: Delete removed frontend modules (`components/collab-v2/`, `hooks/useCollabV2.ts`, `lib/collab*`, `store/collab.ts`, `TaskChatBridge.tsx`, `Task*.tsx`, `TasksPane.tsx`, `AutomationPane.tsx`, `lib/task*.ts`, `styles/task-*.css`, `{A2a,Orchestration,Workers,Rag,Eval,Replays,Plugins,ApiKeys,LocalLlm}Pane.tsx`, `skillsPresets.ts`, `WorkerModal.tsx`, `A2aDelegationBlock.tsx`, `types/a2a.ts`) and their obsolete tests (`collab-*.test.mjs`, `task-*.test.mjs`).
- [ ] **Step 2.2**: Collapse `SettingsModal.tsx` to 4 clean tabs (`模型`, `MCP 与技能`, `记忆`, `系统与日志`), strip `skillsPresets` from `SkillsPane.tsx`, update `App.tsx`, `Sidebar.tsx`, `ChatArea.tsx`, `InputArea.tsx`, `EmptyState.tsx`, `CommandPalette.tsx`, `MessageBubble.tsx`, `store/ui.ts`, and `lib/api/`.
- [ ] **Step 2.3**: Prune dead CSS selectors for deleted modules from `extra.css`, `style.css`, and `ui-polish.css` (target total CSS ≤ 2,500 lines) while keeping current visual look intact.
- [ ] **Step 2.4**: Run `npm.cmd run typecheck`, `npm.cmd run build`, and surviving `node --test` suite; commit M2.

### Milestone 3 (M3): 12 Core Agent Primitives & Session-Scoped On-Demand MCP
- [ ] **Step 3.1**: Fix `app/tools_builtin/code.py` relative path resolution (`sandbox._workdir()`), remove `--glob !workspace/**`, unify `read_file` (optional `start_line`/`end_line`), upgrade `edit_file` (atomic single/multi `edits` + unified diff + `.py`/`.json` syntax check), add syntax check to `write_file`, upgrade `grep` (`context_lines`, `files_only`) and `glob`.
- [ ] **Step 3.2**: Create unified `app/tools_builtin/shell.py` (`shell` replacing `powershell`+`code_exec` split: `cwd=sandbox._workdir()`, `exit_code`/`stdout`/`stderr`/`duration_ms`, auto-offload >8KB to disk with `read_file` line-range hint) and `app/tools_builtin/subagent.py` (isolated-context single/parallel `subagent` with parent-gate HITL for `mode="write"`, concurrent `readonly`, serial `write`).
- [ ] **Step 3.3**: Refactor `app/tools_builtin/web.py`, `memory`, `activate_tools` (per-thread activation covering MCP groups + local `image` & `skills_extra` groups), stop auto-mounting duplicate `filesystem` & `tavily` MCP servers, remove zero-MCP fatal startup check in `run_mixin.py`, and keep thin execution aliases for legacy tool names (`read_file_lines`, `grep_code`, `glob_files`, `powershell`, `code_exec`).
- [ ] **Step 3.4**: Add unit tests for all new primitives, syntax verification, per-thread `activate_tools`, legacy tool aliases, and `subagent` concurrency/approval; run `pytest` and commit M3.

### Milestone 4 (M4): Direct Reasoning Loop, Parallel Execution & E2E Verification
- [ ] **Step 4.1**: Remove `planner_node`, `fan_node`, `PLANNER_PROMPT`, `PlannerOutput`, and `enable_planning` dual paths; clean `graph_runtime` giant `deps` dict into direct typed `NodeContext` access; verify inline `recovery_feedback` and `verify_node` / program `start/llm_call/branch/answer` compatibility.
- [ ] **Step 4.2**: Ensure concurrent read-only tool batch execution via `asyncio.gather` with serialized write/approval barriers, and upgrade context compaction to preserve active workdir + touched file paths + user constraints.
- [ ] **Step 4.3**: Run full backend `pytest`, frontend `typecheck` + `build` + `node --test`, restart live FastAPI server, verify live UI in browser, measure final total source lines (target ≤ 42,000, ≥50% reduction), commit and push.
