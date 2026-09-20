# AxiomSynapse API 接口文档

**Base URL**: `http://127.0.0.1:8765`

---

## `GET` `/.well-known/agent-card.json`

**Handle Agent Card**

---

## `GET` `/.well-known/agent.json`

**Handle Agent Card**

---

## `GET` `/a2a`

**Handle A2A Method Not Allowed**

---

## `POST` `/a2a`

**Handle A2A Rpc**

---

## `DELETE` `/api/a2a`

**Handle A2A Delete**

---

## `GET` `/api/a2a`

**Handle A2A Directory Get**

---

## `POST` `/api/a2a`

**Handle A2A Directory Post**

---

## `GET` `/api/a2a/inbox`

**Handle A2A Inbox Get**

---

## `DELETE` `/api/a2a/inbox/{iid}`

**Handle A2A Inbox Delete**

---

## `POST` `/api/a2a/inbox/{iid}/read`

**Handle A2A Inbox Read**

---

## `GET` `/api/artifacts`

**Handle List**

---

## `GET` `/api/artifacts/categories`

**Handle Categories**

---

## `GET` `/api/artifacts/file/{aid}`

**Handle File**

---

## `DELETE` `/api/artifacts/{aid}`

**Handle Delete**

---

## `POST` `/api/auth/login`

**Login**

---

## `GET` `/api/auth/me`

**Get Me**

---

## `POST` `/api/auth/refresh`

**Refresh Token**

---

## `POST` `/api/auth/register`

**Register**

---

## `DELETE` `/api/automations`

**Handle Automations Delete**

---

## `GET` `/api/automations`

**Handle Automations**

---

## `POST` `/api/automations`

**Handle Automations Post**

---

## `GET` `/api/browse`

**Handle Browse**

---

## `POST` `/api/browse`

**Handle Browse Post**

---

## `POST` `/api/chat`

**Handle Chat**

---

## `POST` `/api/client-log`

**Handle Client Log**

---

## `GET` `/api/collab/v2/history`

**List History**

---

## `GET` `/api/collab/v2/history/{session_id}`

**Get History**

---

## `GET` `/api/collab/v2/sessions`

**List Sessions**

---

## `POST` `/api/collab/v2/sessions`

**Create Session**

---

## `DELETE` `/api/collab/v2/sessions/{session_id}`

**Delete Session**

---

## `GET` `/api/collab/v2/sessions/{session_id}`

**Get Session**

---

## `GET` `/api/collab/v2/sessions/{session_id}/agents`

**Get Agents**

---

## `GET` `/api/collab/v2/sessions/{session_id}/agents/{agent_id}`

**Get Agent**

---

## `POST` `/api/collab/v2/sessions/{session_id}/interrupt`

**Interrupt Session**

---

## `GET` `/api/collab/v2/sessions/{session_id}/messages`

**Get Messages**

---

## `POST` `/api/collab/v2/sessions/{session_id}/messages`

**Send Message**

---

## `POST` `/api/collab/v2/sessions/{session_id}/pause`

**Pause Session**

---

## `POST` `/api/collab/v2/sessions/{session_id}/resume`

**Resume Session**

---

## `POST` `/api/collab/v2/sessions/{session_id}/stop`

**Stop Session**

---

## `GET` `/api/context/stats`

**Handle Context Stats**

---

## `POST` `/api/durable/recover`

**Durable Recover**

---

## `GET` `/api/durable/tasks`

**Durable List Tasks**

---

## `POST` `/api/durable/tasks`

**Durable Create Task**

---

## `DELETE` `/api/durable/tasks/{tail}`

**Durable Task Route**

---

## `GET` `/api/durable/tasks/{tail}`

**Durable Task Route**

---

## `POST` `/api/durable/tasks/{tail}`

**Durable Task Route**

---

## `GET` `/api/errors/categories`

**Handle Error Categories**

---

## `POST` `/api/errors/classify`

**Handle Error Classify**

---

## `GET` `/api/errors/codes`

**Handle Error Codes**

---

## `GET` `/api/eval/datasets`

**Handle Eval Datasets**

---

## `POST` `/api/eval/datasets`

**Handle Eval Dataset Create**

---

## `DELETE` `/api/eval/datasets/{dataset_name}`

**Handle Eval Dataset Delete**

---

## `GET` `/api/eval/reports`

**Handle Eval Reports**

---

## `DELETE` `/api/eval/reports/{report_name}`

**Handle Eval Report Delete**

---

## `GET` `/api/eval/reports/{report_name}`

**Handle Eval Report Detail**

---

## `POST` `/api/eval/run`

**Handle Eval Run**

---

## `GET` `/api/feedback`

**Handle Feedback Get**

---

## `POST` `/api/feedback`

**Handle Feedback Post**

---

## `POST` `/api/golden/draft`

**Handle Golden Draft**

---

## `POST` `/api/golden/draft-action`

**Handle Golden Draft Action**

---

## `POST` `/api/gpu/install`

** Gpu Install**

---

## `GET` `/api/gpu/status`

** Gpu Status**

---

## `POST` `/api/groups`

**Handle Groups**

---

## `GET` `/api/health`

**Handle Health Stats**

---

## `GET` `/api/health/detailed`

**Detailed**

---

## `GET` `/api/health/live`

**Liveness**

---

## `GET` `/api/health/ready`

**Readiness**

---

## `DELETE` `/api/image-config`

**Handle Image Config Delete**

---

## `GET` `/api/image-config`

**Handle Image Config Get**

---

## `POST` `/api/image-config`

**Handle Image Config Post**

---

## `POST` `/api/local-llm/auto-start`

**Local Llm Set Auto Start**

---

## `POST` `/api/local-llm/download`

**Local Llm Download**

---

## `GET` `/api/local-llm/download-progress`

**Local Llm Download Progress**

---

## `GET` `/api/local-llm/ensure-started`

**Local Llm Ensure Started**

---

## `GET` `/api/local-llm/models`

**Local Llm Models**

---

## `POST` `/api/local-llm/models/add`

**Local Llm Add Model**

---

## `DELETE` `/api/local-llm/models/{model_id}`

**Local Llm Remove Model**

---

## `POST` `/api/local-llm/start`

**Local Llm Start**

---

## `GET` `/api/local-llm/status`

**Local Llm Status**

---

## `POST` `/api/local-llm/stop`

**Local Llm Stop**

---

## `GET` `/api/logs`

**Handle Runtime Logs**

---

## `DELETE` `/api/market`

**Handle Market Delete**

---

## `GET` `/api/market`

**Handle Market List**

---

## `POST` `/api/market/install`

**Handle Market Install**

---

## `DELETE` `/api/mcp`

**Handle Mcp Delete**

---

## `GET` `/api/mcp`

**Handle Mcp List**

---

## `POST` `/api/mcp`

**Handle Mcp Add**

---

## `POST` `/api/mcp/toggle`

**Handle Mcp Toggle**

---

## `DELETE` `/api/memories`

**Handle Memories Delete**

---

## `GET` `/api/memories`

**Handle Memories Get**

---

## `POST` `/api/memories`

**Handle Memories Post**

---

## `GET` `/api/memory/brief`

**Handle Memory Brief**

---

## `POST` `/api/memory/brief`

**Handle Memory Brief Post**

---

## `POST` `/api/memory/brief/regen`

**Handle Memory Brief Regen**

---

## `POST` `/api/memory/link`

**Handle Memory Link**

---

## `GET` `/api/memory/links`

**Handle Memory Links Get**

---

## `POST` `/api/memory/rebuild-links`

**Handle Memory Rebuild Links**

---

## `POST` `/api/memory/reinstate`

**Handle Memory Reinstate**

---

## `POST` `/api/memory/retract`

**Handle Memory Retract**

---

## `GET` `/api/memory/scenes`

**Handle Memory Scenes**

---

## `POST` `/api/memory/synthesize`

**Handle Synthesize Post**

---

## `GET` `/api/models`

**Handle Models**

---

## `DELETE` `/api/models-config`

**Handle Models Config Delete**

---

## `GET` `/api/models-config`

**Handle Models Config Get**

---

## `POST` `/api/models-config`

**Handle Models Config Post**

---

## `POST` `/api/models/discover`

**Handle Models Discover**

---

## `POST` `/api/models/test`

**Handle Models Test**

---

## `GET` `/api/orchestration/agents`

**Handle Orchestration Agents**

---

## `GET` `/api/orchestration/history`

**Handle Orchestration History List**

---

## `DELETE` `/api/orchestration/history/{record_id}`

**Handle Orchestration History Delete**

---

## `GET` `/api/orchestration/history/{record_id}`

**Handle Orchestration History Detail**

---

## `GET` `/api/orchestration/modes`

**Handle Orchestration Modes**

---

## `POST` `/api/orchestration/run`

**Handle Orchestration Run**

---

## `GET` `/api/performance`

**Handle Performance Status**

---

## `DELETE` `/api/plugins`

**Handle Plugin Delete**

---

## `GET` `/api/plugins`

**Handle Plugins List**

---

## `POST` `/api/plugins`

**Handle Plugin Import**

---

## `GET` `/api/plugins/manager`

**Handle Plugin Manager List**

---

## `POST` `/api/plugins/manager/disable`

**Handle Plugin Manager Disable**

---

## `POST` `/api/plugins/manager/enable`

**Handle Plugin Manager Enable**

---

## `POST` `/api/plugins/manager/install`

**Handle Plugin Manager Install**

---

## `POST` `/api/plugins/manager/uninstall`

**Handle Plugin Manager Uninstall**

---

## `POST` `/api/plugins/manager/update`

**Handle Plugin Manager Update**

---

## `GET` `/api/program`

**Handle Program**

---

## `POST` `/api/program`

**Handle Program Post**

---

## `GET` `/api/rag/documents`

**Handle Rag Documents**

---

## `POST` `/api/rag/documents`

**Handle Rag Add**

---

## `DELETE` `/api/rag/documents/{doc_id}`

**Handle Rag Delete Document**

---

## `GET` `/api/rag/documents/{doc_id}`

**Handle Rag Document Detail**

---

## `POST` `/api/rag/documents/{doc_id}/reindex`

**Handle Rag Reindex**

---

## `POST` `/api/rag/documents/{doc_id}/update`

**Handle Rag Document Update**

---

## `GET` `/api/rag/search`

**Handle Rag Search**

---

## `POST` `/api/rag/upload`

**Handle Rag Upload**

---

## `GET` `/api/replays`

**Handle Replays**

---

## `DELETE` `/api/replays/{thread_id}`

**Handle Replay Delete**

---

## `GET` `/api/replays/{thread_id}`

**Handle Replay Detail**

---

## `POST` `/api/resume`

**Handle Resume**

---

## `POST` `/api/rollback`

**Handle Rollback**

---

## `POST` `/api/schema/typescript`

**Handle Schema Typescript**

---

## `POST` `/api/schema/validate`

**Handle Schema Validate**

---

## `GET` `/api/search`

**Handle Search**

---

## `GET` `/api/security/api-keys`

**Handle Security Api Keys**

---

## `POST` `/api/security/api-keys`

**Handle Security Api Key Create**

---

## `DELETE` `/api/security/api-keys/{key_id}`

**Handle Security Api Key Delete**

---

## `POST` `/api/security/api-keys/{key_id}/rotate`

**Handle Security Api Key Rotate**

---

## `POST` `/api/security/api-keys/{key_id}/update`

**Handle Security Api Key Update**

---

## `GET` `/api/security/audit`

**Handle Security Audit**

---

## `POST` `/api/security/audit/cleanup`

**Handle Security Audit Cleanup**

---

## `GET` `/api/security/rbac`

**Handle Security Rbac**

---

## `GET` `/api/sessions`

**Handle Sessions List**

---

## `POST` `/api/sessions`

**Handle Session Save**

---

## `DELETE` `/api/sessions/{name}`

**Handle Session Delete**

---

## `GET` `/api/settings`

**Handle Settings Get**

---

## `POST` `/api/settings`

**Handle Settings Post**

---

## `GET` `/api/skills`

**Handle Skills List**

---

## `POST` `/api/skills`

**Handle Skill Create**

---

## `POST` `/api/skills/import`

**Handle Skill Import**

---

## `DELETE` `/api/skills/{name}`

**Handle Skill Delete**

---

## `GET` `/api/skills/{name}`

**Handle Skill Detail**

---

## `POST` `/api/skills/{name}`

**Handle Skill Update**

---

## `GET` `/api/snapshots`

**Handle Snapshots List**

---

## `POST` `/api/snapshots/restore`

**Handle Snapshot Restore**

---

## `POST` `/api/stop`

**Handle Stop**

---

## `DELETE` `/api/tasks`

**Handle Tasks Delete**

---

## `GET` `/api/tasks`

**Handle Tasks**

---

## `GET` `/api/tool-locks`

**Handle Tool Locks**

---

## `GET` `/api/tools`

**Handle Tools**

---

## `GET` `/api/trace`

**Handle Trace**

---

## `POST` `/api/upload`

**Handle Upload**

---

## `GET` `/api/workers`

**Handle Workers Get**

---

## `POST` `/api/workers`

**Handle Worker Save**

---

## `GET` `/artifacts/{rest}`

**Handle Artifacts Static**

---

## `GET` `/{path}`

**Serve Static**

---

## `POST` `/{path}`

**Post Fallback**

---
