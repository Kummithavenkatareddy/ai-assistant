"""
Scheduler abstract interface contract for Sam V2.
Separates planning from deterministic execution dispatch.
"""

from abc import ABC, abstractmethod
from typing import Optional, List

from orchestration.task_graph.task import Task
from orchestration.task_graph.task_graph import TaskGraph
from orchestration.scheduling.models import ScheduleRequest, ScheduleResult, WorkerStatus


class IScheduler(ABC):
    """
    Interface for the canonical Deterministic Scheduler.
    Pure execution dispatch — contains NO LLM reasoning or UI manipulation.
    """

    @abstractmethod
    def submit_task(self, task: Task) -> str:
        """Submits a single independent task for scheduling."""
        pass

    @abstractmethod
    def submit_graph(self, graph: TaskGraph, request_id: Optional[str] = None) -> str:
        """Submits a TaskGraph (DAG) for concurrent dependency-aware execution."""
        pass

    @abstractmethod
    def cancel_task(self, task_id: str, reason: str = "Cancelled by user") -> bool:
        """Requests cancellation of a specific task."""
        pass

    @abstractmethod
    def cancel_graph(self, graph_id: str, reason: str = "Cancelled by user") -> bool:
        """Requests cancellation of an entire task graph."""
        pass

    @abstractmethod
    def inspect_task(self, task_id: str) -> Optional[Task]:
        """Queries the current status of a scheduled task."""
        pass

    @abstractmethod
    def inspect_graph(self, graph_id: str) -> Optional[TaskGraph]:
        """Queries the current status of a scheduled task graph."""
        pass

    @abstractmethod
    def get_active_tasks(self) -> List[Task]:
        """Returns all currently queued or executing tasks."""
        pass

    @abstractmethod
    def get_worker_statuses(self) -> List[WorkerStatus]:
        """Returns telemetry status for all worker threads."""
        pass

    @abstractmethod
    def shutdown(self, wait: bool = True) -> None:
        """Stops the scheduler and shuts down worker pools cleanly."""
        pass
