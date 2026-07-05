# Executive Agent & Workflow Engine Specification

This document specifies the design and implementation of the Executive Agent and Workflow Engine in the Buddy AI Assistant.

---

## 1. Executive Agent Architecture

The `ExecutiveAgent` coordinates goal planning, sequential task decomposition, execution threads, and interactive failure recovery.

```mermaid
sequenceDiagram
    autonumber
    actor Reddy as Developer
    participant CM as ConversationManager
    participant EA as ExecutiveAgent
    participant LLM as AI Gateway / LLM
    participant WE as WorkflowEngine
    participant SW as SpeechWorker

    Reddy->>CM: "Open VS Code and then search Python on YouTube"
    CM->>EA: set_goal(goal_text)
    Note over EA: State = PLANNING
    EA->>LLM: _plan_goal (Query decomposition prompt)
    LLM-->>EA: Return JSON (tasks list + reasoning)
    
    alt Pending Question (Continuation)
        Note over EA: State = PAUSED (Wait user yes/no)
    else Normal Execution
        EA->>SW: speak(reasoning_summary)
        Note over EA: State = RUNNING
        EA->>EA: Spawn ExecutiveAgentExecutionThread
        
        loop Every Task in Queue
            EA->>SW: speak(6-word status update generated via LLM)
            EA->>WE: execute_workflow(task)
            WE-->>EA: Returns step summary (success/failure)
            
            alt Step Success
                EA->>EA: Append completed_tasks & update last_task
            else Step Failure
                EA->>LLM: _replan_on_failure(task, summary)
                LLM-->>EA: Returns recovery JSON (recoverable true/false)
                
                alt Recoverable
                    EA->>EA: Prepend new_tasks to queue & resume loop
                else Fatal / Unrecoverable
                    Note over EA: State = FAILED
                    EA->>SW: speak("Goal failed")
                    Note over EA: Terminate loop thread
                end
            end
        end
        Note over EA: State = COMPLETED
        EA->>SW: speak("Done")
    end
```

### Executive Control Methods

#### 1. `set_goal(goal_text)`
* Sets state variables to `PLANNING`, clears queues, and calls `_plan_goal()`.
* Formulates a planning query to the LLM Gateway.
* If a `question` key is returned (e.g. asking to clarify a continuation step), the state transitions to `PAUSED` and wait for voice confirmations.
* Otherwise, speaks the generated `reasoning_summary` and calls `_start_execution_thread()`.

#### 2. `_execute_loop()` (Running in `ExecutiveAgentExecutionThread`)
* Runs in a daemonic background thread.
* Iterates while `self.goal_status == "RUNNING"` and tasks remain in `self.task_queue`.
* Pops the first task from `self.task_queue`.
* Calculates `estimated_progress`:
  $$\text{Progress} = \frac{\text{len(completed\_tasks)}}{\text{len(completed\_tasks)} + \text{len(task\_queue)} + 1} \times 100.0$$
* Emits a `GOAL_UPDATED` WebSocket state payload.
* Queries the LLM with a 6-word formatting rule to generate a status statement (e.g. *"I'm opening VS Code"*), plays it via TTS, and calls the `WorkflowEngine` sequentially.

#### 3. Execution Control Flags
* **`pause_goal()`**: Updates status to `PAUSED` and speaks a pause status check.
* **`resume_goal()`**: Updates status to `RUNNING` and restarts the execution thread loop.
* **`cancel_goal()`**: Updates status to `CANCELLED`, flushes the remaining queues, and speaks cancellation confirmation.
* **`repeat_last_task()`**: If `self.last_task` pointer is populated, prepends it back to the queue, resets status to `RUNNING`, and starts the loop.

---

## 2. Workflow Planner & Sequential Engine

Compound commands (e.g. *"Open chrome and then search YouTube for Python tutorials"*) are parsed by `WorkflowPlanner` and executed by `WorkflowEngine`.

### 1. Workflow Compilation (Deterministic)
The `WorkflowPlanner.build_workflow()` compiles steps using static rules with **zero LLM overhead**:
* **Splitting**: Segments text using regex connectors (`and then`, `followed by`, `then`, `and`, `,`).
* **Step Resolution**: Resolves each segment through `IntentRouter` (direct matches) or `RuleEngine` (regex matches). If neither matches, it is marked as `GEMINI_FALLBACK` to be resolved at execution time.
* **Static Dependencies**: Browser dependent steps (`BROWSER_SEARCH`, `BROWSER_OPEN`) are configured to depend on the preceding `OPEN_APP:chrome` step ID.
* **Context Channels (Output Keys)**: Assigns channels to carry outcomes between steps (e.g. `OPEN_APP` sets `output_key = "app_<name>"`, `BROWSER_SEARCH` sets `output_key = "search_result"`).

### 2. Workflow Execution Loop
The `WorkflowEngine.execute_workflow()` processes enqueued steps:
* **Dependency Resolution**: Checks if preceding step IDs completed. If a dependency step has status `FAILED` or `SKIPPED`, the current step is set to `SKIPPED`.
* **Execution with Retry**: Dispatches step execution to `ActionExecutor`. If it returns `"failure"`, it retries exactly once after a `1.0 second` delay.
* **App Launch Delay**: If a step launches an application (`OPEN_APP`), the engine blocks for `2.0 seconds` to allow Windows OS to create process handles before launching subsequent dependent commands.
* **Diagnostics Logger**: Writes telemetry logs to `logs/buddy_metrics.json` (capped at the last 100 entries).
