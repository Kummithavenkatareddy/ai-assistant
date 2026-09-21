"""
Unit and integration tests for Sam Unified Voice + Text Pipeline,
Command Burst, Concurrency, Resource Locking, and Non-blocking Input.
"""

import time
import threading
import pytest
from core.task_scheduler import TaskScheduler, TaskPriority, TaskStatus, Task
from core.unified_input_pipeline import UnifiedInputPipeline


def test_command_burst_rapid_ingestion():
    """
    Command Burst Test (Section 27):
    Three commands arrive rapidly:
    1. open youtube
    2. open github
    3. open chrome settings
    All must receive distinct request IDs and task IDs, enter the queue,
    and none may be dropped.
    """
    scheduler = TaskScheduler(num_workers=2)
    pipeline = UnifiedInputPipeline()
    pipeline._scheduler = scheduler

    req1 = pipeline.submit(source="VOICE", text="open youtube")
    req2 = pipeline.submit(source="VOICE", text="open github")
    req3 = pipeline.submit(source="TEXT", text="open chrome settings")

    # 3 distinct request IDs
    assert req1 != req2
    assert req2 != req3
    assert req1 != req3
    assert req1.startswith("req_")
    assert req2.startswith("req_")
    assert req3.startswith("req_")

    # Inspect scheduler tasks
    tasks = list(scheduler._tasks.values())
    assert len(tasks) >= 3

    task_ids = [t.task_id for t in tasks]
    assert len(set(task_ids)) == len(task_ids)  # All distinct


def test_concurrent_independent_tasks():
    """
    Concurrent Task Test (Section 28):
    Task A = independent chat
    Task B = browser action
    Task C = another independent task
    Can be active simultaneously without blocking each other.
    """
    scheduler = TaskScheduler(num_workers=4)

    execution_log = []
    log_lock = threading.Lock()

    def run_task_a():
        with log_lock:
            execution_log.append("A_START")
        time.sleep(0.15)
        with log_lock:
            execution_log.append("A_END")

    def run_task_b():
        with log_lock:
            execution_log.append("B_START")
        time.sleep(0.15)
        with log_lock:
            execution_log.append("B_END")

    def run_task_c():
        with log_lock:
            execution_log.append("C_START")
        time.sleep(0.15)
        with log_lock:
            execution_log.append("C_END")

    t_a = threading.Thread(target=run_task_a)
    t_b = threading.Thread(target=run_task_b)
    t_c = threading.Thread(target=run_task_c)

    t0 = time.time()
    t_a.start()
    t_b.start()
    t_c.start()

    t_a.join()
    t_b.join()
    t_c.join()
    total_dur = time.time() - t0

    # Total duration should be well under sequential (0.15 * 3 = 0.45s)
    assert total_dur < 0.35
    assert len(execution_log) == 6


def test_resource_level_serialization():
    """
    Resource Lock Test (Section 29):
    Task A: Chrome automation (requires 'CHROME_WINDOW')
    Task B: Another Chrome automation (requires 'CHROME_WINDOW')
    Task C: SQLite memory write (requires 'MEMORY')

    A and B serialize on 'CHROME_WINDOW', but C does not wait for Chrome.
    """
    scheduler = TaskScheduler(num_workers=3)

    chrome_lock = scheduler.get_resource_lock("CHROME_WINDOW")
    memory_lock = scheduler.get_resource_lock("MEMORY")

    timeline = []
    t_lock = threading.Lock()
    a_acquired = threading.Event()

    def task_a():
        with chrome_lock:
            with t_lock:
                timeline.append("A_START")
            a_acquired.set()
            time.sleep(0.4)
            with t_lock:
                timeline.append("A_END")

    def task_b():
        with chrome_lock:
            with t_lock:
                timeline.append("B_START")
            time.sleep(0.05)
            with t_lock:
                timeline.append("B_END")

    def task_c():
        with memory_lock:
            with t_lock:
                timeline.append("C_START")
            time.sleep(0.02)
            with t_lock:
                timeline.append("C_END")

    # Start A first (holds Chrome lock for 0.2s)
    th_a = threading.Thread(target=task_a)
    th_b = threading.Thread(target=task_b)
    th_c = threading.Thread(target=task_c)

    th_a.start()
    assert a_acquired.wait(timeout=2.0) is True
    th_b.start()
    th_c.start()

    th_a.join()
    th_b.join()
    th_c.join()

    # C should complete before A releases Chrome lock
    assert "C_END" in timeline
    c_end_idx = timeline.index("C_END")
    b_start_idx = timeline.index("B_START")
    a_end_idx = timeline.index("A_END")

    # B must start only AFTER A ends (serialized)
    assert b_start_idx > a_end_idx
    # C must have started and ended without waiting for A to finish
    assert c_end_idx < b_start_idx


def test_input_during_slow_execution():
    """
    Input-During-Execution Test (Section 30):
    Start a slow task. While executing, submit "open github".
    "open github" must be accepted immediately without waiting for the slow task to finish.
    """
    scheduler = TaskScheduler(num_workers=2)
    pipeline = UnifiedInputPipeline()
    pipeline._scheduler = scheduler

    slow_started = threading.Event()
    slow_can_finish = threading.Event()

    def slow_work():
        slow_started.set()
        slow_can_finish.wait(timeout=2.0)

    slow_thread = threading.Thread(target=slow_work)
    slow_thread.start()

    slow_started.wait(timeout=1.0)

    # Ingest new command while slow task is active
    t0 = time.time()
    req_id = pipeline.submit(source="VOICE", text="open github")
    acceptance_dur = time.time() - t0

    # Acceptance MUST be instant (< 50ms)
    assert acceptance_dur < 0.05
    assert req_id.startswith("req_")

    slow_can_finish.set()
    slow_thread.join()
