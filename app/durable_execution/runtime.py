"""Per-task resource accounting shared by concurrent graph branches."""
import threading
import time
from contextvars import ContextVar

task_runtime = ContextVar("task_runtime", default=None)
SAFE_READ_TOOLS = {"read_file","read_file_lines","list_dir","list_directory","grep_code","search_code","find_files","file_info","scan_directory","glob_files","get_file_info"}

def read_tool_allowed(name,registry):
    if name == "enable_tool_group":
        return True
    from synapse_agent import SynapseError
    try:
        spec=registry.get(name)
    except (KeyError,SynapseError):
        return False
    return spec.read_only is True or (not spec.source and name in SAFE_READ_TOOLS and spec.read_only is not False)


class ResourcePool:
    def __init__(self, workspace):
        self.policy = workspace["plan"].get("policy", {})
        self.started = time.monotonic()
        self.elapsed = workspace.get("elapsed_seconds",0)
        self.values = {key:dict(run.get("resources",{})) for key,run in workspace["runs"].items()
                       if run.get("revision") == workspace["revision"]}
        self.lock = threading.Lock()
        self.tool_blocked = False

    def total(self,key):
        return sum(item.get(key,0) for item in self.values.values())

    def elapsed_now(self):
        return self.elapsed+time.monotonic()-self.started

    def reason(self,check_nodes=True,check_tools=False):
        if self.tool_blocked:
            return "resource_limit"
        limit = self.policy.get("boundary_budget_s")
        if limit and self.elapsed_now() >= limit:
            return "budget_limit"
        for setting,key in (("max_graph_nodes","nodes"),("max_tool_requests","tools"),("max_total_tokens","tokens")):
            if key == "nodes" and not check_nodes:
                continue
            if key == "tools" and not check_tools:
                continue
            if self.policy.get(setting) and self.total(key) >= self.policy[setting]:
                return "resource_limit"
        return None

    def meter(self,step_id):
        self.values.setdefault(step_id,{"nodes":0,"tools":0,"tokens":0})
        return ResourceMeter(self,step_id)


class ResourceMeter:
    def __init__(self,pool,step_id):
        self.pool,self.step_id = pool,step_id
        self.seen_tokens = 0
        self.read_only = False

    def bind_checkpoint(self,state,resources):
        if resources:
            self.pool.values[self.step_id] = dict(resources)
        self.seen_tokens = state.total_tokens

    def observe(self,state):
        with self.pool.lock:
            entry = self.pool.values[self.step_id]
            entry["tokens"] = entry.get("tokens",0) + max(0,state.total_tokens-self.seen_tokens)
            self.seen_tokens = state.total_tokens

    def claim(self,key):
        with self.pool.lock:
            reason = self.pool.reason(check_nodes=key == "nodes",check_tools=key == "tools")
            if reason:
                if key == "tools":
                    self.pool.tool_blocked = True
                return reason
            self.pool.values[self.step_id][key] = self.pool.values[self.step_id].get(key,0)+1
            return None

    def resources(self):
        with self.pool.lock:
            return dict(self.pool.values[self.step_id])
