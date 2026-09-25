Absolutely. The next step should be to **freeze the Sam v2 architecture before touching the implementation**.

Below is the architecture specification I recommend we use as the foundation for the next development phase. It is intentionally implementation-oriented so we can turn it into Antigravity prompts afterward without repeatedly redesigning the system.

# Sam v2 — Multi-Agent Architecture Specification

**Status:** Architecture Design / Pre-Implementation
**Target:** Windows desktop AI assistant
**Primary goals:** low latency, parallel task execution, continuous conversation, deterministic automation, tool calling, safe autonomy, efficient use of local models.

---

# 1. Core Architectural Principle

Sam should **not** become a collection of independent always-running AI agents.

Instead, Sam should be an:

> **Event-driven multi-agent orchestration system with dynamic task workers.**

There is one persistent conversational session and one central coordinator.

Agents/workers are created or assigned **per task**, based on what the task requires.

```text
                         ┌─────────────────────┐
                         │       USER          │
                         │ Voice / Text / UI   │
                         └──────────┬──────────┘
                                    │
                                    ▼
                         ┌─────────────────────┐
                         │ Continuous Session  │
                         │     Manager         │
                         └──────────┬──────────┘
                                    │
                                    ▼
                         ┌─────────────────────┐
                         │    Fast Router      │
                         │   Qwen3 1.7B       │
                         └──────────┬──────────┘
                                    │
                          simple    │    complex
                           ┌────────┴────────┐
                           ▼                 ▼
                    Fast Execution      Coordinator
                       Path              Agent
                                         │
                                         ▼
                                ┌──────────────────┐
                                │    Task Graph    │
                                │      / DAG       │
                                └────────┬─────────┘
                                         │
                              ┌──────────┼──────────┐
                              ▼          ▼          ▼
                           Task A     Task B     Task C
                              │          │          │
                              ▼          ▼          ▼
                          Executor    Executor    Executor
                              │          │          │
                              └──────────┼──────────┘
                                         ▼
                               Tool Calling Layer
                                         │
                                         ▼
                               Tool Registry
                                         │
                       ┌─────────────────┼─────────────────┐
                       ▼                 ▼                 ▼
                   WhatsApp           Browser           Spotify
                       │                 │                 │
                       ▼                 ▼                 ▼
                    Files            VS Code         Terminal
                       │                 │                 │
                       ▼                 ▼                 ▼
                 Verification / Events / Results
                                         │
                                         ▼
                                  Coordinator
                                         │
                                         ▼
                                Response Stream
                                         │
                                         ▼
                                      User
```

---

# 2. Agent Model

Sam should have **four logical agent roles**.

They are roles, not necessarily four permanently running model instances.

## 2.1 Coordinator Agent

The Coordinator is the brain of the orchestration system.

Responsibilities:

* understand the user's overall request
* maintain task-level orchestration
* decompose complex requests
* construct Task DAGs
* determine dependencies
* determine which tasks can run concurrently
* assign execution roles
* handle ambiguity
* handle interruptions
* receive task results
* decide whether recovery/replanning is required
* maintain conversational continuity
* produce the final response structure

The Coordinator should **not directly click buttons or execute shell commands**.

It produces structured plans.

Example:

User:

> "Open Spotify and play some relaxing music, while opening my VS Code project and run the tests."

Coordinator:

```text
TASK_GRAPH

T1: Open Spotify
T2: Find relaxing music
T3: Play selected music

T4: Open VS Code
T5: Open project
T6: Run tests

Dependencies:

T1 → T2 → T3

T4 → T5 → T6

Parallel groups:

[T1, T4]
[T2, T5]
[T3, T6]
```

The scheduler handles actual concurrency.

---

# 3. Planner Agent

The Planner uses the heavy model.

### Model

```text
Qwen2.5-VL-7B-int4
```

Primary purpose:

* complex reasoning
* task decomposition
* visual reasoning
* difficult tool selection
* recovery planning
* ambiguity resolution
* multi-step workflows
* interpreting screenshots when necessary

The Planner should **not be invoked for every command**.

Example:

> "Open calculator."

No heavy planner required.

Example:

> "Find the latest project report in my Downloads, summarize it, then create a concise message and send it to Rahul on WhatsApp."

Heavy planning is appropriate.

---

# 4. Fast Execution Agent

### Model

```text
Qwen3-1.7B-int4-ov
```

Purpose:

* fast intent classification
* tool argument extraction
* simple routing
* lightweight decisions
* command normalization
* streaming conversational responses
* interpreting simple execution results
* simple follow-up handling

Example:

```text
User:
"Open Spotify"

Fast Agent:
{
    "intent": "spotify.open"
}
```

No 7B reasoning cycle should be required.

---

# 5. Observer / Verifier

This should initially be **mostly deterministic**, not another LLM.

Verification hierarchy:

```text
1. Native API/state
2. Application state
3. UI Automation state
4. File/process state
5. Vision
6. Heavy model interpretation
```

Example:

After:

```text
browser.open(url)
```

verify:

```text
browser.active_url == normalized_url
```

Do not ask the 7B model:

> "Did the browser open?"

if the browser can tell us directly.

---

# 6. Task Graph

This is one of the most important changes.

Do **not** use a simple FIFO task queue as Sam's primary execution architecture.

Use a **DAG**.

```text
TaskGraph
│
├── Task A
│
├── Task B
│   └── Task C
│
└── Task D
    └── Task E
```

A task should contain approximately:

```python
Task:
    task_id
    parent_task_id
    goal
    type
    status
    priority

    dependencies
    dependents

    assigned_agent
    tool
    arguments

    context_id
    permission_level

    timeout
    deadline
    retry_policy

    cancellation_token

    resource_requirements

    result
    verification

    created_at
    started_at
    completed_at
```

---

# 7. Parallel Execution

The scheduler should automatically determine whether tasks are independent.

Example:

```text
User:
"Open Spotify and open my backend project in VS Code."
```

Graph:

```text
       ┌── Spotify ── Play/Open
USER ──┤
       └── VS Code ── Project
```

These can run concurrently.

The user should not experience:

```text
Spotify
  ↓
wait
  ↓
VS Code
  ↓
wait
```

Instead:

```text
Spotify ────────────────┐
                        ├── completed
VS Code ────────────────┘
```

---

# 8. But Parallel Does NOT Mean Everything Runs Simultaneously

This distinction is critical.

Sam needs a **Resource Manager**.

For example:

```text
WhatsApp
    LOCK: whatsapp_session

VS Code
    LOCK: vscode_instance

Terminal
    LOCK: terminal_session

Spotify
    LOCK: spotify_controller

Browser
    LOCK: browser_instance

Files
    LOCK: filesystem_path
```

Suppose the user says:

> "Send Rahul hello and then send Rahul I'm leaving."

Those tasks are related to the same WhatsApp conversation.

They should **not race**.

```text
WhatsApp lock

T1 ────────> T2
```

But:

```text
WhatsApp ──────┐
               │
Spotify ───────┼── parallel
               │
VS Code ───────┘
```

can execute concurrently.

---

# 9. Resource Locking Model

Each tool declares resources it requires.

Example:

```python
whatsapp.send_message(
    resource="whatsapp.session",
    lock="exclusive"
)
```

Spotify:

```python
spotify.play(
    resource="spotify.controller",
    lock="exclusive"
)
```

Browser:

```python
browser.open(
    resource="browser",
    lock="shared"
)
```

Filesystem:

```python
file.read(
    resource="file:/project/data.json",
    lock="shared"
)
```

```python
file.write(
    resource="file:/project/data.json",
    lock="exclusive"
)
```

This prevents concurrent agents from corrupting state.

---

# 10. Batch Requests

Your requirement for:

> "When two commands are inserted at once, execute both and give separate responses."

should be implemented as **multi-intent batching**.

Example:

```text
User:
"Open Spotify and check my Downloads folder."
```

Fast Router produces:

```json
{
  "batch": true,
  "tasks": [
    {
      "intent": "spotify.open"
    },
    {
      "intent": "files.list",
      "arguments": {
        "path": "Downloads"
      }
    }
  ]
}
```

Coordinator creates:

```text
BATCH-001

Task A → Spotify
Task B → Files
```

Scheduler executes both.

Results:

```text
Task A:
Spotify opened successfully.

Task B:
Downloads contains 14 files.
```

Final response:

> **Done.**
>
> • Spotify opened.
> • Downloads contains 14 files.

---

# 11. Batch Model Inference

There is another meaning of batching that should be distinguished.

Do not automatically run:

```text
Qwen
Qwen
Qwen
Qwen
```

for four tasks if one inference call can classify/prepare them together.

For example:

```text
Input:
Open Spotify and open VS Code and check Downloads.
```

Fast model can produce all three structured intents in one inference.

```text
Fast Model
     │
     ▼
┌────┴────┬──────────┐
│         │          │
Spotify   VS Code    Files
```

Then execution happens concurrently where safe.

---

# 12. Model Resource Arbitration

This is essential because Sam has limited local compute.

We should **not** allow five agents to independently invoke Qwen2.5-VL simultaneously.

Use:

```text
ModelResourceManager
```

Example:

```text
Qwen 1.7B
├── fast routing
├── lightweight tool args
└── streaming

Qwen 7B
├── complex planning
├── visual reasoning
└── recovery
```

The manager controls:

* concurrency
* priority
* queueing
* cancellation
* inference ownership
* memory pressure
* GPU/NPU/CPU selection
* model availability

Priority:

```text
USER_INTERACTION
      ↓
USER_ACTION
      ↓
ACTIVE_TASK
      ↓
RECOVERY
      ↓
BACKGROUND
      ↓
MEMORY
```

---

# 13. Continuous Conversation

This is another major architectural requirement.

The conversation must **not stop because a task is executing**.

Example:

```text
User:
"Open VS Code and run my backend tests."

Sam:
"Sure."

                ↓

Task A: Open VS Code
Task B: Run tests

                ↓

User:
"Actually use the tests from yesterday's configuration."

                ↓

NEW USER EVENT
                ↓
Coordinator
                ↓
Update active task context
```

The execution system continues independently.

---

# 14. Three Context Layers

Sam should not maintain one giant context.

## Global Conversation Context

Contains:

```text
conversation
recent user messages
recent assistant messages
active entities
current topic
user's immediate references
```

## Task Context

Each task gets:

```text
task goal
relevant conversation messages
tool results
previous actions
task-specific entities
task state
```

## Agent Reasoning Context

Temporary context given to the model:

```text
system instructions
task goal
relevant context
available tools
current state
recent result
```

This prevents context explosion.

---

# 15. Follow-Up Resolution

Suppose:

> "Open Spotify."

Then:

> "Play that."

Sam should understand:

```text
"that" → most recent relevant Spotify entity
```

This comes from:

```text
SessionContext
+
TaskContext
+
RecentEntityRegistry
```

not from dumping the entire conversation into the model.

---

# 16. Interruption System

User should be able to interrupt Sam.

Example:

```text
Sam:
"I'm checking your files..."

User:
"Stop."

```

This produces:

```text
CANCEL_CURRENT_TASK
```

Scheduler:

```text
Task state:
EXECUTING
       ↓
CANCELLING
       ↓
CANCELLED
```

Cancellation must propagate:

```text
Coordinator
    ↓
Task
    ↓
Executor
    ↓
Tool
```

Where possible, tools should support cancellation.

---

# 17. Confirmation System

Keep the existing permission architecture.

```text
SAFE
CONFIRMATION_REQUIRED
DANGEROUS
```

Example:

### Safe

```text
open browser
search web
read file
open VS Code
play Spotify
```

### Confirmation

```text
send WhatsApp message
delete file
move important files
execute potentially destructive command
```

### Dangerous

Potentially destructive operations requiring stronger controls.

The important architectural point:

**Permission belongs between planning and tool execution.**

```text
Agent
 ↓
Tool Call
 ↓
Permission Engine
 ↓
Approved?
 ├── YES → Execute
 └── NO → Confirmation
```

The LLM must never bypass this.

---

# 18. Tool Calling Layer

This should be a **hard architectural boundary**.

```text
Agent
  ↓
ToolCall
  ↓
ToolCallingLayer
  ↓
ToolRegistry
  ↓
Capability
  ↓
OS / Application
```

Agents should never directly do:

```python
pyautogui.click(...)
```

or:

```python
subprocess.run(...)
```

inside reasoning code.

Instead:

```json
{
  "tool": "browser.open",
  "arguments": {
    "url": "https://..."
  }
}
```

---

# 19. Tool Contract

Every tool should have:

```text
name
description
schema
permission
resources
timeout
cancellable
verification
implementation
```

Example:

```text
spotify.play
```

```text
Permission: SAFE

Resources:
spotify.controller

Input:
{
    "query": string
}

Output:
{
    "success": bool,
    "track": ...,
    "verified": bool
}
```

---

# 20. Tool Registry

Suggested logical registry:

```text
ToolRegistry
│
├── whatsapp
│   ├── search_contact
│   ├── open_chat
│   ├── send_message
│   └── read_messages
│
├── browser
│   ├── open
│   ├── search
│   ├── navigate
│   ├── get_page
│   └── close
│
├── spotify
│   ├── open
│   ├── search
│   ├── play
│   ├── pause
│   ├── next
│   └── volume
│
├── files
│   ├── list
│   ├── search
│   ├── read
│   ├── copy
│   ├── move
│   └── delete
│
├── vscode
│   ├── open
│   ├── open_project
│   ├── open_file
│   ├── run_task
│   └── get_state
│
├── antigravity
│   ├── open
│   ├── manage_workspace
│   └── ...
│
└── terminal
    ├── execute
    ├── get_process
    └── terminate
```

The exact Antigravity capabilities should be determined from the actual environment rather than assuming an API exists.

---

# 21. Automation Layer

Each capability keeps the deterministic hierarchy we've already established:

```text
1. Native API
2. Application protocol
3. Windows UI Automation
4. Application-specific automation
5. Vision
6. Coordinates — last resort
```

Example:

```text
WhatsApp.send_message
       │
       ├── native/direct mechanism
       ├── Windows UI Automation
       ├── application-specific fallback
       └── vision fallback
```

The agent should never care which implementation was selected.

---

# 22. Capability Interface

Conceptually:

```python
class Capability:
    name
    supported_actions

    async def execute(
        action,
        arguments,
        context
    ) -> ActionResult:
        ...
```

Then:

```text
WhatsAppCapability
BrowserCapability
SpotifyCapability
FileCapability
VSCodeCapability
AntigravityCapability
TerminalCapability
```

The existing `ActionResult` contract should remain the standard execution result.

---

# 23. Verification

Every important action should have an explicit verification policy.

Example:

```text
whatsapp.send_message

Execute
   ↓
Verify chat
   ↓
Verify message appears
   ↓
ActionResult(verified=True)
```

But verification failure should be distinguished from execution failure.

```text
EXECUTION_SUCCESS
VERIFICATION_UNAVAILABLE
```

is not the same as:

```text
EXECUTION_FAILED
```

This preserves the rule established earlier:

> Don't re-execute an action merely because verification is unavailable.

---

# 24. Recovery

The Coordinator should replan only when useful.

Example:

```text
Task:
Open VS Code

Result:
FAILED
reason:
VS Code process unavailable
```

Coordinator may create:

```text
Task:
Launch VS Code
```

and retry.

But:

```text
Verification unavailable
```

should not automatically cause:

```text
execute again
```

because that could duplicate side effects.

---

# 25. Duplicate-Action Protection

This becomes particularly important with multi-agent execution.

Each tool call gets:

```text
execution_id
idempotency_key
```

Example:

```text
whatsapp.send_message

idempotency_key:
task_123_whatsapp_send_001
```

If the system accidentally retries the same request, the tool layer can determine whether it already executed.

This is especially important for:

* WhatsApp messages
* file deletion
* file moves
* terminal commands
* purchases/actions with external side effects

---

# 26. Event Bus

Everything should communicate through events rather than tightly coupled direct calls.

Example:

```text
USER_INPUT_RECEIVED
INTENT_CLASSIFIED
TASK_GRAPH_CREATED
TASK_READY
TASK_STARTED
TOOL_CALL_REQUESTED
PERMISSION_REQUIRED
PERMISSION_GRANTED
TOOL_EXECUTING
TOOL_RESULT
TASK_VERIFIED
TASK_FAILED
TASK_CANCELLED
TASK_COMPLETED
RESPONSE_STARTED
RESPONSE_CHUNK
RESPONSE_COMPLETED
TTS_STARTED
TTS_COMPLETED
```

This will also make the UI much easier to build.

---

# 27. UI Architecture

The PySide6 UI should subscribe to the event stream.

```text
Core
 │
 └── EventBus
       │
       ├── UI
       ├── Logging
       ├── Diagnostics
       ├── Metrics
       └── Observability
```

The UI should **not become part of the agent logic**.

---

# 28. Streaming

Conversation response streaming should be independent from task execution.

Example:

```text
User
 ↓
Fast model
 ↓
"Sure, I'll handle those."
 ↓
TTS begins
 ↓
tasks continue in background
```

Then:

```text
Task A completed
Task B completed
```

can be streamed separately.

For batch requests:

```text
Task A ✓ Spotify opened
Task B ✓ VS Code opened
Task C ⏳ Running tests...
```

The UI can show live task state.

---

# 29. Task State Machine

Use explicit states:

```text
CREATED
   ↓
READY
   ↓
PLANNING
   ↓
WAITING_FOR_DEPENDENCY
   ↓
WAITING_FOR_PERMISSION
   ↓
EXECUTING
   ↓
VERIFYING
   ↓
COMPLETED
```

Failure states:

```text
FAILED
CANCELLED
TIMEOUT
AMBIGUOUS
BLOCKED
```

---

# 30. Agent-to-Agent Communication

Do **not** allow agents to freely chat with one another.

Avoid:

```text
Agent A:
"Hey Agent B, what do you think?"

Agent B:
"I think..."

```

This creates latency and unpredictable behavior.

Instead:

```text
Coordinator
     ↓
structured task
     ↓
Agent
     ↓
structured result
     ↓
Coordinator
```

Example:

```json
{
  "task_id": "T-104",
  "status": "COMPLETED",
  "result": {
    "opened": true,
    "project": "backend"
  }
}
```

---

# 31. Memory

Keep memory asynchronous.

```text
Interactive path
      │
      ├── Session memory
      │
      └── Task state

Background
      │
      ├── SQLite
      ├── embeddings
      └── long-term memory
```

Memory operations must never block a user interaction.

---

# 32. Proactive Engine

Proactive behavior should remain isolated.

It must not be allowed to compete with active user interaction.

Priority:

```text
USER
 ↓
ACTIVE TASK
 ↓
BACKGROUND
 ↓
PROACTIVE
```

And importantly, passive microphone speech must never automatically become a user command.

This preserves the P0.26 wake-gating requirement.

---

# 33. Voice Pipeline

The existing P0.24 production audio path should be preserved.

```text
Microphone
 ↓
Wake detection
 ↓
"hey sam"
 ↓
Active listening
 ↓
STT
 ↓
UnifiedInputPipeline
 ↓
Fast Router
```

Strict rule:

```text
VAD != activation
STT != activation
"sam" != activation
fuzzy wake != activation
```

Only the configured wake phrase:

```text
hey sam
```

activates the conversational command path.

P0.25's heartbeat fix should remain intact.

---

# 34. Conversation While Tasks Run

This is where the architecture becomes significantly more capable.

Example:

```text
User:
"Open Spotify and VS Code."
```

Tasks start.

Then:

```text
User:
"What are you doing?"
```

This should be treated as a **conversation request**, not as a task that waits for Spotify/VS Code.

Sam can respond:

> "I'm opening Spotify and your VS Code workspace."

Then:

```text
User:
"Stop VS Code."
```

Coordinator identifies the relevant task/resource and cancels it.

---

# 35. Task Priorities

Suggested:

```text
P0  USER INTERRUPTION
P1  USER COMMAND
P2  ACTIVE TASK
P3  RECOVERY
P4  BACKGROUND
P5  PROACTIVE
P6  MEMORY / EMBEDDING
```

This ensures the assistant remains responsive.

---

# 36. Terminal Safety

Terminal execution needs more than a generic permission check.

Commands should be classified.

For example:

```text
READ_ONLY
SAFE_WRITE
MODIFY
DESTRUCTIVE
SYSTEM_LEVEL
UNKNOWN
```

Examples:

```text
python --version
git status
dir
```

can generally be treated differently from:

```text
del *
rmdir /s
format
reg delete
```

The final classification must happen before execution.

The model should never be able to bypass the terminal policy.

---

# 37. App-Specific Concurrency

The resource manager should understand application semantics.

### WhatsApp

Mostly serialized.

```text
Search contact
    ↓
Open chat
    ↓
Send message
```

### Spotify

Commands can be coordinated around one controller.

```text
search → select → play
```

### Browser

Potentially parallel across independent tabs/pages.

### Files

Read operations can often parallelize.

Writes to the same resource should serialize.

### VS Code

Workspace operations should generally serialize where they affect the same workspace.

### Terminal

Independent processes can run concurrently if explicitly permitted.

---

# 38. Observability

Every task should have a trace.

Example:

```text
TRACE: BATCH-104
│
├── T-104-A
│   ├── planning: 42ms
│   ├── tool: spotify.open
│   ├── execution: 310ms
│   └── verification: 12ms
│
└── T-104-B
    ├── planning: 42ms
    ├── tool: vscode.open
    ├── execution: 540ms
    └── verification: 18ms
```

Metrics:

```text
intent_latency
planning_latency
model_latency
tool_latency
queue_wait
execution_latency
verification_latency
tts_latency
total_task_latency
```

This will let us optimize actual bottlenecks instead of guessing.

---

# 39. Proposed Module Architecture

I recommend eventually moving toward:

```text
ai-assistant/
│
├── core/
│   ├── coordinator/
│   ├── scheduler/
│   ├── task_graph/
│   ├── session/
│   ├── context/
│   ├── events/
│   ├── permissions/
│   ├── resources/
│   ├── cancellation/
│   └── results/
│
├── agents/
│   ├── coordinator_agent/
│   ├── planner_agent/
│   ├── execution_agent/
│   └── verifier/
│
├── models/
│   ├── fast/
│   ├── heavy/
│   ├── model_router/
│   └── resource_manager/
│
├── tools/
│   ├── registry/
│   ├── schemas/
│   ├── whatsapp/
│   ├── browser/
│   ├── spotify/
│   ├── files/
│   ├── vscode/
│   ├── antigravity/
│   └── terminal/
│
├── automation/
│   ├── native/
│   ├── uia/
│   ├── vision/
│   └── fallback/
│
├── voice_runtime/
│
├── memory/
│
├── services/
│
├── ui/
│
├── observability/
│
└── tests/
```

This is a **logical target architecture**, not a request to immediately reorganize the repository.

---

# 40. Critical Architectural Rule

The LLM should decide:

> **What should happen?**

The scheduler should decide:

> **When should it happen?**

The tool layer should decide:

> **How can it safely happen?**

The verifier should decide:

> **Did it happen?**

The Coordinator should decide:

> **What should happen next?**

This separation is extremely important.

---

# 41. End-to-End Example

User says:

> "Open Spotify and play some relaxing music, open my backend project in VS Code, and tell Rahul that I'm going to be late."

### Step 1 — Fast Router

```text
3 intents detected
```

### Step 2 — Coordinator

Creates:

```text
T1 Spotify open
T2 Spotify search
T3 Spotify play

T4 VS Code open
T5 Open backend project

T6 Find Rahul
T7 Send WhatsApp message
```

Dependencies:

```text
T1 → T2 → T3

T4 → T5

T6 → T7
```

### Step 3 — Permission

```text
T1 SAFE
T2 SAFE
T3 SAFE

T4 SAFE
T5 SAFE

T6 SAFE
T7 CONFIRMATION_REQUIRED
```

### Step 4 — Scheduler

Runs:

```text
T1
T4
T6
```

concurrently.

### Step 5

After dependencies:

```text
T2
T5
```

run.

Then:

```text
T3
```

runs.

WhatsApp reaches:

```text
T7 → WAITING_FOR_CONFIRMATION
```

Sam says:

> "I found Rahul. Send 'I'm going to be late'?"

User:

> "Yes."

Then:

```text
T7 → EXECUTING
     ↓
VERIFY
     ↓
COMPLETED
```

Final:

> "Done. Spotify is playing, your backend project is open in VS Code, and the message was sent to Rahul."

That is the type of orchestration we should build.

---

# 42. What We Should NOT Build

Avoid these architectural traps:

### ❌ One giant autonomous agent

```text
LLM → everything
```

### ❌ One permanent agent per application

```text
WhatsApp Agent
Spotify Agent
Browser Agent
VSCode Agent
...
```

This wastes model/context resources.

### ❌ LLM-controlled scheduling

The LLM should propose the graph, not manage threads.

### ❌ Free-form agent-to-agent conversations

Use structured messages.

### ❌ One giant conversation context

Use scoped context.

### ❌ Every action through vision

Use deterministic mechanisms first.

### ❌ Every task through the 7B model

Use the 1.7B fast path whenever possible.

### ❌ Parallel execution without resource locks

This will create race conditions.

### ❌ Verification failure = execution failure

These must remain separate.

---

# 43. Implementation Strategy

I strongly recommend **not modifying the code yet**.

First do:

```text
PHASE 1
Architecture specification
        ↓
PHASE 2
Repository inspection
        ↓
PHASE 3
Migration plan
        ↓
PHASE 4
Core orchestration skeleton
        ↓
PHASE 5
Task graph + scheduler
        ↓
PHASE 6
Tool registry
        ↓
PHASE 7
Model arbitration
        ↓
PHASE 8
Capability migration
        ↓
PHASE 9
Conversation/interruptions
        ↓
PHASE 10
Observability
        ↓
PHASE 11
Stress/concurrency testing
```