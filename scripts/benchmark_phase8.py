"""Isolated SQLite claim benchmark; does not start adapters or use user data.

Run from repository root: python scripts/benchmark_phase8.py
This is a component benchmark, not a desktop soak test.
"""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import grpc  # Avoid native import-order failure observed under this Python runtime.
import json
import os
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
import psutil

from persistence.task_state_store import TaskStateStore


def main():
    process = psutil.Process()
    def sample():
        return {'rss_bytes': process.memory_info().rss,
                'threads': process.num_threads(),
                'cpu_seconds': sum(process.cpu_times()[:2])}
    with tempfile.TemporaryDirectory(prefix='sam-phase8-') as directory:
        path = os.path.join(directory, 'benchmark.db')
        start = time.perf_counter()
        stores = [TaskStateStore(path) for _ in range(4)]
        bootstrap_ms = (time.perf_counter() - start) * 1000
        before = sample()
        latencies = []
        lock = threading.Lock()
        def claim(i):
            began = time.perf_counter()
            result = stores[i % 4].claim_dispatch(f'task-{i}', 'step', f'attempt-{i}', 'benchmark')
            elapsed = (time.perf_counter() - began) * 1000
            assert result is not None
            assert stores[i % 4].finalize_claim(result['claim_id'], generation=result['generation'])
            with lock:
                latencies.append(elapsed)
        began = time.perf_counter()
        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(claim, range(100)))
            loaded = sample()
        after = sample()
        ordered = sorted(latencies)
        print(json.dumps({'scope': '100 independent SQLite claims, 4 workers; no providers/adapters',
                          'python': sys.version, 'logical_cpus': os.cpu_count(),
                          'machine_ram_bytes': psutil.virtual_memory().total,
                          'bootstrap_four_stores_ms': bootstrap_ms,
                          'wall_seconds': time.perf_counter() - began,
                          'claim_p50_ms': ordered[49], 'claim_p95_ms': ordered[94],
                          'before': before, 'workers_active': loaded, 'after_shutdown': after,
                          'remaining_active_claims': len(stores[0].get_active_claims())}, indent=2))


if __name__ == '__main__':
    main()
