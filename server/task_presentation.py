"""Public operational projection adapter for REST/WebSocket schemas."""

from events.projections.tasks import project_task_summary
from server.schemas import TaskSummaryItem


def task_summary(task, plan=None) -> TaskSummaryItem:
    """Adapt neutral TaskActivityProjection into Pydantic TaskSummaryItem."""
    proj = project_task_summary(task, plan=plan)
    return TaskSummaryItem(**proj.to_dict())
