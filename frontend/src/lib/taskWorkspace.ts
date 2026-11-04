import { getJson, postJson } from "./api";

export type TaskStep = { id: string; goal: string; depends_on: string[]; outputs: string[]; instructions?: string; mode?: "ask" | "code" | "inspect" };
export type ExecutionDepth = "auto" | "direct" | "balanced" | "thorough";
export type BudgetLimits = { boundary_budget_s?: number | null; max_graph_nodes?: number | null; max_tool_requests?: number | null; max_total_tokens?: number | null };
export type ExecutionPolicy = BudgetLimits & { requested: ExecutionDepth; selected: Exclude<ExecutionDepth,"auto">; reason: string; delivery_mode?: "code" | "plan_only"; interpretation_source?: string; planning_usage?: Record<string,number> };
export type ComparisonDimension = { id:string;label:string;weight:number };
export type ProposalAssessment = { status:string;summary:string;scores:Record<string,number|null>;reasoning?:Record<string,string>;references:{path:string;step_id:string;sha256:string}[];unverified_references?:string[];risks:string[];provenance:string };
export type ComparisonSpec = { route_ids: string[]; summary_id: string; criteria: string; dimensions?:ComparisonDimension[];parallel?:boolean;selected?: string | null; implementation_id?: string | null };
export type TaskIntent = { id: string; revision: number; note: string; kind: string; status: "pending" | "applied" | "dismissed"; created_at: number; author: string; budget_s?: number | null; applied_revision?: number };
export type ExperimentSpec = { step_id: string; hypothesis: string; scope: string; metric: string; direction: "lower" | "higher"; minimum_improvement: number; evidence_path: string };
export type ExperimentResult = { status: "passed" | "not_improved" | "inconclusive"; metric: string; baseline?: number; candidate?: number; improvement?: number; reason: string; method?: string; observation?: string; evidence_path: string };
export type TaskPlan = { goal: string; steps: TaskStep[]; acceptance: string[]; experiment?: ExperimentSpec | null; policy?: ExecutionPolicy; comparison?: ComparisonSpec | null };
export type IntentInterpretation = { kind: "guidance" | "plan_only" | "implement" | "depth" | "switch_route" | "budget"; depth?: "direct" | "balanced" | "thorough"; budget_s?: number | null; route_id?: string | null; summary?: string };
export type SteeringDraft = RevisionImpact & { plan: TaskPlan; intent_ids?: string[]; interpretation?: string; source?: { source: string; model?: string; reason?: string; cached?: boolean }; requires_clarification?: boolean; question?: string; control_action?: "budget"; limits?: BudgetLimits };
export type StepRun = {
  status: string; revision: number; reply?: string; error?: string;
  artifacts?: Record<string, string>; inputs?: Record<string, string>;
  experiment?: ExperimentResult;
  resources?: { nodes?: number; tools?: number; tokens?: number };
  assessment?: ProposalAssessment;
};
export type DeliveryReview = { id: string; revision: number; status: "accepted" | "changes_requested"; note: string; reviewer: string; step_id: string; path: string; created_at: number; applied_revision?: number };
export type FeedbackDraft = RevisionImpact & { plan: TaskPlan; review: DeliveryReview };
export type WorkspaceTask = {
  task_id: string; name: string; status: string; error?: string; pause_reason?: string;
  progress: number; current_step: number; total_steps: number;
  output?: { reply?: string; review_required?: boolean };
  metadata: { workspace?: {
    revision: number; plan: TaskPlan; workdir: string; pause_requested: boolean;
    runs: Record<string, StepRun>; history: { revision: number; plan: TaskPlan; runs: Record<string, StepRun>; changed_at: number }[];
    reviews?: DeliveryReview[];
    intents?: TaskIntent[]; elapsed_seconds?: number; live_elapsed_seconds?: number; budget_history?: { revision: number; at: number; author: string; after: ExecutionPolicy }[];
  } };
};
export type RevisionImpact = { revision: number; reused: string[]; invalidated: string[]; removed: string[]; reasons?: Record<string, string> };
export type TaskArtifactPreview = { path: string; step_id: string; revision: number; source_revision: number; size: number; sha256: string; kind: "text" | "binary"; text: string; truncated: boolean };
const base = "/api/durable/tasks";
export const listWorkspaceTasks = (threadId?: string) => getJson<{ tasks: WorkspaceTask[]; total: number }>(`${base}?${new URLSearchParams({page_size:"100",...(threadId?{thread_id:threadId}:{})})}`);
export const getWorkspaceTask = (id: string) => getJson<{ task: WorkspaceTask }>(`${base}/${encodeURIComponent(id)}`);
export const createWorkspaceTask = (plan: TaskPlan,thread_id?:string) => postJson<{ task: WorkspaceTask }>(base, {
  name: plan.goal.slice(0, 60), input: { query: plan.goal, workspace_plan: plan },thread_id,
});
export const workspaceAction = (id: string, action: string, body: unknown = {}) => postJson(`${base}/${encodeURIComponent(id)}/${action}`, body);
export const previewRevision = (id: string, plan: TaskPlan) => postJson<RevisionImpact>(`${base}/${encodeURIComponent(id)}/preview-revision`, { plan });
export const inspectTaskArtifact = (id: string, step: string, path: string, signal?: AbortSignal) => getJson<TaskArtifactPreview>(`${base}/${encodeURIComponent(id)}/artifact?${new URLSearchParams({step_id:step,path})}`, signal);
export const submitDeliveryReview = (id: string, body: { revision: number; status: "accepted" | "changes_requested"; note: string; step_id?: string; path?: string }) => postJson<{ review: DeliveryReview }>(`${base}/${encodeURIComponent(id)}/review`, body);
export const previewDeliveryFeedback = (id: string, body: { revision: number; note: string; step_id: string; path?: string }) => postJson<FeedbackDraft>(`${base}/${encodeURIComponent(id)}/preview-feedback`, { ...body, status: "changes_requested" });
export const previewWorkspacePlan = (body: { goal: string; steps: string[]; acceptance: string[]; depth: ExecutionDepth; route_a?: string; route_b?: string; criteria?: string; dimensions?:ComparisonDimension[];smart?: boolean; budget?: BudgetLimits }) => postJson<{ plan: TaskPlan; question?: never } | { question: string; plan?: never }>("/api/durable/plan",body);
export const submitTaskIntent = (id: string, revision: number, note: string) => postJson(`${base}/${encodeURIComponent(id)}/intent`,{revision,note});
export const previewTaskIntents = (id: string, interpretation?: IntentInterpretation) => postJson<SteeringDraft>(`${base}/${encodeURIComponent(id)}/preview-intents`,interpretation ? {interpretation} : {});
export const previewTaskRoute = (id: string, route_id: string) => postJson<SteeringDraft>(`${base}/${encodeURIComponent(id)}/preview-route`,{route_id});
export const refreshTaskRoutes = (id:string) => postJson<SteeringDraft>(`${base}/${encodeURIComponent(id)}/preview-refresh-routes`,{});
export const inspectTaskSource = (id:string,step:string,path:string) => getJson<TaskArtifactPreview>(`${base}/${encodeURIComponent(id)}/source?${new URLSearchParams({step_id:step,path})}`);

export { planFromText } from "./taskPlan";
