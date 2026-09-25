"""
SAM V2 — Text-Only Production Canary Runner.

A safe standalone execution entry point for testing Sam V2 using TEXT ONLY.
Enforces SAM_RUNTIME_MODE=v2, routes through V2ProductionAdapter,
and outputs complete structured observability data.

Usage:
  python run_v2_production_canary.py "Open my project folder"
  python run_v2_production_canary.py --all
  python run_v2_production_canary.py --interactive
"""

from __future__ import annotations

import sys
import os
import time
import argparse
from typing import List, Dict, Any

# Ensure workspace root is in sys.path
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from core.runtime_mode import RuntimeMode, set_runtime_mode, get_runtime_mode
from core.integration.production_adapter import get_v2_production_adapter, V2ProductionAdapter
from core.integration.runtime import IntegrationTurnResult
from logs.logger import logger


CANARY_COMMANDS = [
    "Open my project folder",
    "Check Antigravity status",
    "List the files in my project directory",
    "Open my project in VS Code",
    "Find Rahul",
    "Open my project folder and check Antigravity status",
    "Inspect the project directory and then check Antigravity status",
]


def print_turn_result(result: IntegrationTurnResult, user_command: str) -> None:
    print("\n" + "=" * 70)
    print(f"CANARY TURN EXECUTION RESULT")
    print("=" * 70)
    print(f"User Input       : {user_command}")
    print(f"Session ID       : {result.session_id}")
    print(f"Turn ID          : {result.turn_id}")
    print(f"Graph ID         : {result.graph_id or 'none'}")
    print(f"Turn Status      : {result.status}")
    print(f"Duration (ms)    : {result.duration_ms:.2f} ms")
    print(f"Tasks Executed   : {len(result.task_results)}")
    print("-" * 70)

    if result.task_results:
        print("TASK BREAKDOWN:")
        for tid, a_res in result.task_results.items():
            status_tag = "SUCCESS" if a_res.is_success else ("CANCELLED" if a_res.is_cancelled else "FAILED")
            print(f"  [{status_tag}] Task: {tid}")
            print(f"         Tool       : {a_res.action or a_res.tool_name}")
            print(f"         Message    : {a_res.output or a_res.message}")
            if a_res.verified:
                print(f"         Verified   : YES ({a_res.verification_status})")
            elif a_res.verification_status:
                print(f"         Verification: {a_res.verification_status}")
            if a_res.data:
                print(f"         Data       : {a_res.data}")
            if a_res.failure_reason:
                print(f"         Error      : {a_res.failure_reason}")
    else:
        print("  (Direct conversational response, no tasks executed)")

    if result.pending_confirmation:
        print(f"PENDING CONFIRMATION: {result.pending_confirmation}")

    print("-" * 70)
    print(f"ASSISTANT RESPONSE:\n{result.response_text}")
    print("=" * 70 + "\n")


def run_single_command(adapter: V2ProductionAdapter, command: str) -> IntegrationTurnResult:
    print(f"\n>>> Submitting: \"{command}\"")
    result = adapter.submit_text(command, wait_for_completion=True)
    print_turn_result(result, command)
    return result


def run_interactive(adapter: V2ProductionAdapter) -> None:
    print("\nStarting Sam V2 Interactive Text Canary. (Type 'exit' or 'quit' to end)")
    print("=" * 70)
    while True:
        try:
            cmd = input("\nUser > ").strip()
            if not cmd:
                continue
            if cmd.lower() in ("exit", "quit"):
                print("Exiting canary session.")
                break
            run_single_command(adapter, cmd)
        except (KeyboardInterrupt, EOFError):
            print("\nExiting canary session.")
            break


def main() -> None:
    parser = argparse.ArgumentParser(description="Sam V2 Text-Only Production Canary")
    parser.add_argument("command", nargs="?", default=None, help="Single command to run")
    parser.add_argument("--all", action="store_true", help="Run the full canary test battery")
    parser.add_argument("--interactive", "-i", action="store_true", help="Run interactive console")
    parser.add_argument("--mode", default="v2", choices=["v2", "legacy", "shadow"], help="Runtime mode to set")
    args = parser.parse_args()

    # Enforce runtime mode
    set_runtime_mode(args.mode)
    print(f"[CANARY] Initializing with SAM_RUNTIME_MODE={get_runtime_mode().value}")

    adapter = get_v2_production_adapter()

    try:
        if args.interactive:
            run_interactive(adapter)
        elif args.all:
            print("\n[CANARY] Running full canary battery (7 test commands)...")
            results = []
            for cmd in CANARY_COMMANDS:
                res = run_single_command(adapter, cmd)
                results.append((cmd, res))
                time.sleep(0.1)

            print("\n" + "=" * 70)
            print("BATTERY SUMMARY:")
            print("=" * 70)
            for cmd, res in results:
                status_icon = "PASS" if res.is_success or res.requires_confirmation else "CHECK"
                print(f"  [{status_icon}] {cmd[:45]:<45} -> {res.status} ({len(res.task_results)} tasks, {res.duration_ms:.1f}ms)")
            print("=" * 70)
        elif args.command:
            run_single_command(adapter, args.command)
        else:
            # Default: run primary canary command
            default_cmd = "Open my project folder"
            print(f"[CANARY] No command specified. Running primary canary command: '{default_cmd}'")
            run_single_command(adapter, default_cmd)
    finally:
        adapter.shutdown()


if __name__ == "__main__":
    main()
