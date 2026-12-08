"""
Deterministic command latency and canonical scheduling validation tests.
"""

import time
from unittest.mock import patch

from orchestration.orchestrator import get_orchestrator
from orchestration.scheduling.scheduler import DeterministicScheduler
from orchestration.task_graph.task import Task
from orchestration.task_graph.task_graph import TaskGraph
from orchestration.fast_path.rule_engine import RuleEngine


class TestDeterministicLatency:
    """Verify simple deterministic commands classify and schedule without LLM reasoning."""

    def test_spotify_compound_play_fast_path_latency(self):
        """
        Trace 'open spotify and play songs':
        - Canonical RuleEngine / Orchestrator recognition (< 20ms warm)
        - Zero LLM invocation
        """
        text = "open spotify and play songs"
        orch = get_orchestrator()
        rules = RuleEngine()

        with patch("providers.llm.gateway.generate_chat"):
            orch.is_new_command(text)

        t0 = time.perf_counter()
        with patch("providers.llm.gateway.generate_chat") as mock_llm:
            matched = rules.match(text)
            is_cmd, reason, info = orch.is_new_command(text)
            elapsed_ms = (time.perf_counter() - t0) * 1000
            mock_llm.assert_not_called()

        assert is_cmd is True
        assert reason
        assert matched is not None or "spotify" in info.get("intent_type", "")
        assert elapsed_ms < 50.0

    def test_deterministic_scheduler_enqueues_pre_planned_without_llm(self):
        """Verify DeterministicScheduler accepts pre-planned TaskGraph directly with zero LLM calls."""
        scheduler = DeterministicScheduler(max_workers=1)
        try:
            graph = TaskGraph(graph_id="graph_det_latency")
            graph.add_task(Task(task_id="step_1", goal="open spotify", tool_name="desktop.open_app"))
            graph.add_task(Task(task_id="step_2", goal="play songs", tool_name="spotify.play"))
            with patch("providers.llm.gateway.generate_chat") as mock_llm:
                scheduler.submit_graph(graph)
                mock_llm.assert_not_called()
            assert "graph_det_latency" in scheduler._graphs
        finally:
            scheduler.shutdown(wait=False)
