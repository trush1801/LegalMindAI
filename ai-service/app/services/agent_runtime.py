"""Request-local tool limits and provider counters, shared by graph workers."""

from contextvars import ContextVar
from dataclasses import dataclass, field
from threading import Lock
from time import monotonic


@dataclass
class AgentRuntime:
    deadline: float
    max_tools: int
    _lock: Lock = field(default_factory=Lock)
    _counts: dict[str, int] = field(default_factory=dict)

    def tool(self, name: str):
        with self._lock:
            count = self._counts.get("tool_calls", 0)
            if monotonic() >= self.deadline or count >= self.max_tools:
                raise TimeoutError("Document evidence budget exhausted.")
            self._counts["tool_calls"] = count + 1
            self._counts[name] = self._counts.get(name, 0) + 1

    def add(self, **counts):
        with self._lock:
            for metric, value in counts.items():
                if type(value) is int:
                    self._counts[metric] = self._counts.get(metric, 0) + value

    def snapshot(self):
        with self._lock:
            return self._counts.copy()


current_runtime: ContextVar[AgentRuntime | None] = ContextVar("document_agent_runtime", default=None)


current_agent_deadline: ContextVar[float | None] = ContextVar("document_agent_deadline", default=None)


def count_tool(name: str):
    deadline = current_agent_deadline.get()
    if deadline is not None and monotonic() >= deadline:
        raise TimeoutError("The selected analysis source exceeded its execution budget.")
    if runtime := current_runtime.get():
        runtime.tool(name)


def provider_usage(**counts):
    if runtime := current_runtime.get():
        runtime.add(**counts)
