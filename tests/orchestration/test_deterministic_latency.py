"""
Deterministic command latency and routing validation tests.
"""

import time
from unittest.mock import patch

from core.orchestrator import get_orchestrator, OrchestrationDecisionType
from core.fast_router import fast_classify_intent
from core.task_scheduler import get_task_scheduler


class TestDeterministicLatency:
    """Verify simple deterministic commands execute via fast path without LLM reasoning."""

    def test_spotify_compound_play_fast_path_latency(self):
        """
        Trace 'open spotify and play songs':
        - Fast router classification (< 5ms)
        - Orchestrator decision (< 20ms warm)
        - Zero LLM invocation
        """
        text = "open spotify and play songs"

        # Warmup pass
        orch = get_orchestrator()
        with patch("providers.llm.gateway.generate_chat"):
            orch.process_turn(text, source="VOICE")

        # Stage 1: FastRouter classification
        t0 = time.perf_counter()
        intent = fast_classify_intent(text)
        t_fast_router = (time.perf_counter() - t0) * 1000

        assert intent is not None
        assert intent["intent_type"] == "spotify_compound_play"
        assert t_fast_router < 5.0

        # Stage 2: Orchestrator process_turn
        t1 = time.perf_counter()
        with patch("providers.llm.gateway.generate_chat") as mock_llm:
            decision = orch.process_turn(text, source="VOICE")
            t_orch = (time.perf_counter() - t1) * 1000

            # Verify no LLM calls during orchestration of deterministic command
            mock_llm.assert_not_called()

        assert decision.decision_type == OrchestrationDecisionType.NEW_TASK
        assert len(decision.plan) == 3
        assert decision.plan[0]["action"] == "open_app"
        assert decision.plan[1]["action"] == "spotify_search"
        assert decision.plan[2]["action"] == "spotify_play"
        assert t_orch < 20.0

    def test_task_scheduler_enqueues_pre_planned_without_llm(self):
        """Verify TaskScheduler enqueues deterministic plan directly."""
        orch = get_orchestrator()
        with patch("providers.llm.gateway.generate_chat") as mock_llm:
            decision = orch.process_turn("open spotify and play songs", source="TEXT")
            mock_llm.assert_not_called()

        assert decision.plan is not None
        assert len(decision.plan) == 3

        scheduler = get_task_scheduler()
        task = scheduler.create_task(
            command=decision.command,
            source="TEXT",
            request_id=decision.request_id,
        )
        assert task is not None
        assert task.task_id.startswith("task_")
        assert len(task.plan) == 3
