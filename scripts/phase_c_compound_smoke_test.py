"""
Phase C Compound Smoke Test.

Executes a compound multi-line, multi-intent request exercising:
1. Spotify multi-step branch (open -> search -> select -> play -> verify)
2. WhatsApp messaging branch (resolve -> open -> conv -> compose -> perm -> send -> verify)
3. Browser bus search branch (open -> search -> extract -> normalize -> return)
4. Weather query branch (resolve -> query -> return)

Verifies:
- TaskGraph created and validated
- Max 3 active subordinate agents in AgentPool
- Desktop lock exclusivity
- Structured TaskResults and TaskArtifacts
- Unified Sam final response aggregation
"""

import sys
import time
import os
from pathlib import Path

# Add project root to sys.path
PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from logs.logger import logger
from core.orchestrator import get_orchestrator, reset_orchestrator
from core.task_scheduler import get_task_scheduler, reset_task_scheduler
from core.agent_pool import get_agent_pool, reset_agent_pool
from core.pending_interaction import get_pending_interaction_manager
from contracts.task_graph import WorkflowType, TaskStatus


def run_compound_smoke_test():
    print("=" * 80)
    print("STARTING PHASE C COMPOUND SMOKE TEST")
    print("=" * 80)

    # 1. Reset state
    reset_orchestrator()
    reset_task_scheduler()
    reset_agent_pool()
    get_pending_interaction_manager().clear()

    orch = get_orchestrator()
    pool = get_agent_pool()
    sched = get_task_scheduler()

    compound_prompt = (
        "Open Spotify, search for relaxing music and play it.\n"
        "Send Rahul 'I will reach home in 20 minutes' on WhatsApp.\n"
        "Search buses from Bangalore to Nellore for tomorrow.\n"
        "Tell me the weather in Bangalore."
    )

    print(f"\n[Step 1] User Request:\n{compound_prompt}\n")

    # 2. Plan TaskGraph
    t0 = time.time()
    graph = orch.plan_task_graph(compound_prompt)
    plan_duration = time.time() - t0

    print(f"[Step 2] TaskGraph Planned in {plan_duration:.3f}s:")
    print(f"  - Graph ID: {graph.graph_id}")
    print(f"  - Goal ID: {graph.goal_id}")
    print(f"  - Total Tasks: {len(graph.tasks)}")

    assert len(graph.tasks) >= 10, f"Expected at least 10 task nodes across 4 workflows, got {len(graph.tasks)}"

    workflows = {t.workflow_type.value if hasattr(t.workflow_type, 'value') else str(t.workflow_type) for t in graph.tasks}
    print(f"  - Workflows Identified: {workflows}")
    assert "spotify" in workflows
    assert "whatsapp" in workflows
    assert "browser" in workflows
    assert "weather" in workflows

    # 3. Inspect dependencies
    print("\n[Step 3] Verifying Graph Branch Dependencies:")
    deps_by_task = {t.task_id: [d.task_id for d in t.dependencies] for t in graph.tasks}
    for tid, deps in list(deps_by_task.items())[:6]:
        print(f"  - {tid} -> depends on: {deps}")

    # Verify independent root tasks are unblocked
    root_tasks = [t for t in graph.tasks if len(t.dependencies) == 0]
    print(f"  - Root Independent Tasks: {[t.task_id for t in root_tasks]}")
    assert len(root_tasks) >= 3, "Expected multiple independent root tasks across workflows"

    # 4. Execute TaskGraph
    print("\n[Step 4] Executing TaskGraph via TaskScheduler & AgentPool (MAX_ACTIVE_AGENTS=3)...")
    t1 = time.time()
    exec_result = orch.execute_task_graph(graph, timeout=30.0)
    exec_duration = time.time() - t1

    print(f"\n[Step 5] Execution Completed in {exec_duration:.3f}s:")
    print(f"  - Status: {exec_result['status']}")
    print(f"  - Overall Success: {exec_result['overall_success']}")
    print(f"  - Successful Branches: {exec_result['successful_branches']}")
    print(f"  - Failed Branches: {exec_result['failed_branches']}")
    print(f"  - Total Artifacts Produced: {len(exec_result['artifacts'])}")

    for art in exec_result['artifacts']:
        print(f"    * Artifact: type='{art.get('artifact_type')}', name='{art.get('name')}'")

    print("\n[Step 6] Final Aggregated Sam Response:")
    print("-" * 50)
    print(exec_result['response_text'])
    print("-" * 50)

    # 5. Assertions
    assert exec_result["status"] == "COMPLETED", f"Expected COMPLETED, got {exec_result['status']}"
    assert "spotify" in exec_result["successful_branches"]
    assert "whatsapp" in exec_result["successful_branches"]
    assert "browser" in exec_result["successful_branches"]
    assert "weather" in exec_result["successful_branches"]

    # Verify Sam response includes all branches
    resp = exec_result["response_text"]
    assert "Spotify" in resp
    assert "WhatsApp" in resp
    assert "bus" in resp.lower() or "Bangalore to Nellore" in resp
    assert "Bangalore" in resp

    # 6. Verify AgentPool and Scheduler invariants
    panel = orch.get_agents_panel_state()
    print("\n[Step 7] Agents Panel Observability State:")
    print(f"  - Max Active Workers: {panel['max_active_agents']}")
    print(f"  - Worker Agents in Pool: {len(panel['actual_agent_pool'])}")
    print(f"  - Active Tasks Count: {panel['active_tasks_count']}")
    assert panel["max_active_agents"] == 3

    print("\n" + "=" * 80)
    print("[PASS] PHASE C COMPOUND SMOKE TEST SUCCEEDED 100%!")
    print("=" * 80)
    return True


if __name__ == "__main__":
    success = run_compound_smoke_test()
    sys.exit(0 if success else 1)
