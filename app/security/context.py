"""Execution identity follows async tasks and worker threads, never the shared agent."""
from contextvars import ContextVar

execution_role = ContextVar("execution_role", default="admin")
execution_owner = ContextVar("execution_owner", default="local")
