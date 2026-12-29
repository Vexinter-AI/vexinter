from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field, PrivateAttr

from ..models.budget import Budget
from .tools import CallContext, Observation


class TaskRun(BaseModel):
    """State of a supervised task during its execution."""
    task_id: str
    execution_id: str
    agent_id: str
    objective: str
    condition: dict
    instance_id: str | None = None
    credential_id: str | None = None
    input: dict = Field(default_factory=dict)
    pre_snapshot: dict[str, Observation] = Field(default_factory=dict)
    # Queries declared "must not change" by the task creator: the
    # verifier re-reads them post-execution and diffs against
    # pre_snapshot, failing the verdict on undeclared side effects.
    # Entries: {"system": str, "query": dict, "ignore": [str]?}.
    untouched: list[dict] = Field(default_factory=list)
    collaborators: list[str] = Field(default_factory=list)
    # Provenance of `condition`, snapshotted at task creation: whether
    # the operator supplied it free-form or the task referenced a
    # condition template, and the template's lifecycle status at that
    # moment. The verifier uses it for condition-governance policies
    # (e.g. sensitive operations requiring an approved template).
    condition_source: str = ""
    condition_template_id: str | None = None
    condition_template_status: str | None = None
    # Delegation governance: when this task was created to execute a
    # delegated sub-task, `delegated_from_subtask` links back to it and
    # `delegation_chain` records every ancestor hop (task/subtask ref,
    # agent, objective) for audit. `condition_policy_inherited` is the
    # monotone-tightened policy the ancestors imposed; it constrains
    # any further delegation this task performs.
    delegated_from_subtask: str | None = None
    delegation_chain: list[dict] = Field(default_factory=list)
    condition_policy_inherited: dict = Field(default_factory=dict)
    budget: Budget | None = None
    completed: bool = False
    _intermediary: Any = PrivateAttr(default=None)

    @property
    def stream(self) -> str:
        return f"task:{self.task_id}"

    def call_context(self) -> CallContext:
        return CallContext(agent_id=self.agent_id, task_id=self.task_id,
                           execution_id=self.execution_id, stream=self.stream,
                           instance_id=self.instance_id,
                           credential_id=self.credential_id,
                           budget=self.budget)