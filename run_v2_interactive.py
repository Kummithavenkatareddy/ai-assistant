"""
Interactive V2 Runtime Command Runner for Sam AI Assistant.

Allows live command injection and behavioral inspection without touching
the production voice/UI main.py paths.

Usage:
    python run_v2_interactive.py
    python run_v2_interactive.py --command "Open my project folder"
    python run_v2_interactive.py --command "Inspect project and check status"
"""

import sys
import os
import argparse
import time

from core.integration.runtime import V2IntegrationRuntime
from core.coordinator.router import RoutingDecision
from models.resource_manager.requests import ModelRole


def print_banner():
    print("=" * 70)
    print("  SAM V2 INTEGRATION RUNTIME — LIVE BEHAVIORAL INSPECTOR")
    print("  Connected: Coordinator + FastRouter + Planner + Scheduler + TCL")
    print("=" * 70)


def run_command(runtime: V2IntegrationRuntime, session_id: str, command: str):
    print(f"\n[INJECTED USER INPUT]: \"{command}\"")
    print("-" * 70)

    start_ts = time.time()
    result = runtime.submit_user_input(
        user_input=command,
        session_id=session_id,
        wait_for_completion=True,
    )
    duration_ms = (time.time() - start_ts) * 1000.0

    print(f"[STATUS]:          {result.status}")
    print(f"[SESSION ID]:      {result.session_id}")
    print(f"[TURN ID]:         {result.turn_id}")
    if result.graph_id:
        print(f"[GRAPH ID]:        {result.graph_id}")
    print(f"[LATENCY]:         {duration_ms:.2f} ms")

    # If confirmation is required, handle interactively
    if result.requires_confirmation:
        print("\n" + "!" * 70)
        print(f"[CONFIRMATION REQUIRED]: {result.response_text}")
        print("!" * 70)
        user_choice = input("\nDo you want to confirm this action? [y/N]: ").strip().lower()
        approved = user_choice in ("y", "yes", "true")
        print(f"Submitting confirmation decision: approved={approved}...")

        conf_res = runtime.confirm(approved=approved, session_id=session_id)
        print(f"\n[POST-CONFIRM STATUS]:   {conf_res.status}")
        print(f"[POST-CONFIRM RESPONSE]: {conf_res.response_text}")
        if conf_res.task_results:
            print("\n[PER-TASK RESULTS]:")
            for tid, a_res in conf_res.task_results.items():
                print(f"  * Task: {tid} ({a_res.action})")
                print(f"    - Success: {a_res.is_success}")
                print(f"    - Output:  {a_res.output or a_res.message}")
        return

    # Print Task Results
    if result.task_results:
        print("\n[PER-TASK RESULTS]:")
        for tid, a_res in result.task_results.items():
            print(f"  * Task: {tid} ({a_res.action or a_res.tool_name})")
            print(f"    - Outcome:      {'SUCCESS' if a_res.is_success else 'FAILED'}")
            print(f"    - Verification: {a_res.verification_status}")
            print(f"    - Output:       {a_res.output or a_res.message}")
            if a_res.failure_reason:
                print(f"    - Error:        {a_res.failure_reason}")

    print("\n[FINAL SYNTHESIZED RESPONSE]:")
    print(f"  {result.response_text}")

    print("-" * 70)


def main():
    parser = argparse.ArgumentParser(description="SAM V2 Live Command Runner")
    parser.add_argument("--command", type=str, help="Single command to run and exit", default=None)
    args = parser.parse_args()

    print_banner()
    runtime = V2IntegrationRuntime(max_workers=4)
    session = runtime.create_session("live_interactive_session")
    session_id = session.session_id

    try:
        if args.command:
            run_command(runtime, session_id, args.command)
            return

        print("\nEnter commands below to inject into SAM V2 (or type 'exit' to quit):")
        while True:
            try:
                cmd = input("\nsam-v2> ").strip()
                if not cmd:
                    continue
                if cmd.lower() in ("exit", "quit", "q"):
                    print("Exiting live runner.")
                    break
                run_command(runtime, session_id, cmd)
            except KeyboardInterrupt:
                print("\nInterrupted by user. Exiting.")
                break
    finally:
        runtime.shutdown()


if __name__ == "__main__":
    main()
