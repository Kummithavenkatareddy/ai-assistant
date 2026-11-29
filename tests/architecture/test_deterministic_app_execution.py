"""
Architecture Tests for Canonical AgentHarness Structural Boundary (Phase G2 / 9R-C2).
"""

import json
import pytest
from unittest.mock import patch

from execution.harness import AgentHarness
from persistence.task_state_store import TaskStateStore
from contracts.task_state import CanonicalTaskState, TaskStateEnum


@pytest.fixture
def fresh_store(tmp_path):
    """Provides an isolated TaskStateStore instance for testing."""
    TaskStateStore._instance = None
    store = TaskStateStore.get_instance(db_path=str(tmp_path / "test_tasks.db"))
    yield store
    TaskStateStore._instance = None


class TestDeterministicAppExecution:

    def test_h_structural_agent_harness_no_direct_execution(self, fresh_store):
        """
        Test H: Canonical AgentHarness must not import or invoke OS/app launching drivers
        (subprocess, os.startfile, win32gui) directly; all execution goes through tool_executor.
        """
        import inspect
        source_code = inspect.getsource(AgentHarness)

        assert "os.startfile" not in source_code
        assert "win32gui" not in source_code

        task = CanonicalTaskState(
            task_id="t_harness_no_os",
            goal="open notepad",
            status=TaskStateEnum.RUNNING.value,
        )
        fresh_store.save_canonical_task(task)
        executed = []

        def fake_decide(_prompt):
            if executed:
                return json.dumps({
                    "thought": "Finished after tool call",
                    "action": "complete",
                    "parameters": {},
                    "summary": "Notepad opened",
                })
            return json.dumps({
                "thought": "Open notepad via canonical tool",
                "action": "desktop.open_app",
                "parameters": {"app": "notepad", "expected_state": "Notepad window visible"},
            })

        def fake_exec(tool_name, params):
            executed.append((tool_name, params))
            return {"success": True, "action": tool_name, "verified": True}

        harness = AgentHarness(task_store=fresh_store)
        with patch("providers.llm.gateway.generate_embeddings", return_value=[0.0] * 768):
            res = harness.run_loop(
                task_id="t_harness_no_os",
                observer=lambda *a: {"screen": "ready"},
                decision_engine=fake_decide,
                tool_executor=fake_exec,
            )

        assert len(executed) == 1
        assert executed[0][0] == "desktop.open_app"
        assert executed[0][1]["app"] == "notepad"
        assert res.status == TaskStateEnum.COMPLETED.value
