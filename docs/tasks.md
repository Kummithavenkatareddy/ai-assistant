# `task.md`

````markdown
# BUDDY — Development Task Roadmap

**Project:** BUDDY  
**Type:** Local Windows Desktop AI Assistant  
**Primary Goal:** Build a reliable, general-purpose Windows computer-use platform that can understand user intent, plan actions, operate installed applications, and verify results.

---

# 1. Product North Star

BUDDY should not be designed as a collection of hardcoded automations such as:

- "WhatsApp automation"
- "Open Chrome"
- "Click this coordinate"
- "Type here"
- "Press Enter"

Instead, BUDDY should become a reusable Windows automation platform.

The target flow is:

```text
User
  ↓
Voice / Text Input
  ↓
Executive Agent
  ↓
AI Gateway
  ↓
Permission Engine
  ↓
Desktop Automation Router
  ↓
Capability
  ↓
Automation Adapter
  ├── Native API
  ├── Windows UI Automation
  ├── Application-specific interface
  └── Vision fallback
  ↓
Action Executor
  ↓
Verification Engine
  ↓
ActionResult
  ↓
Executive Agent
````

The Executive Agent decides:

> WHAT should happen?

The automation system decides:

> HOW can it be performed reliably?

---

# 2. Current Baseline

## 2.1 Existing Test Baseline

The current regression suites reported:

```text
tests/test_browser_controller.py
3 passed

tests/test_whatsapp_contact_resolver.py
12 passed

tests/test_whatsapp_automation.py
11 passed

tests/test_executive_agent.py
4 passed

tests/test_ai_gateway.py
7 passed

tests/test_p0_1_action_execution_regression.py
10 passed

tests/test_whatsapp_risk_policy.py
12 passed

tests/test_p0_reliability_hardening.py
12 passed
```

Total:

```text
71 passed
0 failed
```

This is the current regression baseline.

Important:

> Passing the existing 71 tests does NOT mean the complete general-purpose Windows automation architecture is finished.

The tests primarily validate the currently implemented browser, WhatsApp, agent, gateway, permission, and reliability behavior.

---

# 3. Status Legend

```text
[DONE]       Implemented and validated
[PARTIAL]    Exists but requires architectural migration/hardening
[TODO]       Not implemented
[BLOCKED]    Cannot continue until dependency is resolved
[VERIFY]     Implemented but requires real-machine validation
```

---

# 4. Phase 0 — Documentation and Contracts

## TASK-001 — Establish Product Requirements

**Status:** [DONE]

Create and maintain:

```text
PRD.md
```

Requirements must describe BUDDY as a general Windows automation platform.

Acceptance criteria:

* WhatsApp is treated as one capability.
* Browser is treated as one capability.
* Generic Windows automation is a first-class component.
* Future applications can be added without redesigning the Executive Agent.

---

## TASK-002 — Establish Architecture

**Status:** [DONE]

Maintain:

```text
Architecture.md
```

Architecture must define:

* Executive Agent
* AI Gateway
* Permission Engine
* Desktop Automation Router
* Capability Registry
* Generic Windows Capability
* Application Capabilities
* Automation Adapters
* Action Executor
* Verification Engine

---

## TASK-003 — Establish Global Rules

**Status:** [DONE]

Maintain:

```text
rules.md
```

Rules must define:

* WHAT vs HOW separation
* automation priority
* safety rules
* ambiguity handling
* verification semantics
* capability boundaries
* retry rules
* logging
* model architecture
* WhatsApp rules
* browser rules

---

## TASK-004 — Establish Technical Design

**Status:** [DONE]

Maintain:

```text
design.md
```

The design must describe implementation-level contracts and component behavior.

---

# 5. Phase 1 — Core Execution Contracts

## TASK-010 — Standardize Action Model

**Status:** [PARTIAL]

Create one structured action representation.

Example:

```python
Action(
    action_type="click",
    target={
        "role": "button",
        "name": "Search"
    },
    parameters={},
    risk_level="LOW"
)
```

Supported action types should eventually include:

```text
launch_app
focus_window
close_window

inspect_window
inspect_ui

click
double_click
right_click

type_text
press_key
hotkey

select
scroll
drag

read_text

open_url

send_message

filesystem_operation

execute_command
```

Acceptance criteria:

* Executive Agent produces structured actions.
* Automation Router consumes structured actions.
* Low-level HWND/coordinate details do not leak into the Executive Agent.

---

## TASK-011 — Standardize ActionResult

**Status:** [PARTIAL]

All automation capabilities should return a common result.

Example:

```python
ActionResult(
    success=True,
    verified=True,
    verification_status="VERIFIED",
    capability="whatsapp",
    action_type="send_message",
    message="Message submitted successfully",
    evidence={}
)
```

Possible verification states:

```text
VERIFIED
UNAVAILABLE
FAILED
TIMEOUT
AMBIGUOUS
NOT_SUPPORTED
```

Important rule:

```text
verification unavailable != action failure
```

---

## TASK-012 — Separate Execution From Verification

**Status:** [PARTIAL]

Execution and verification must remain separate.

```text
execute()
   ↓
result
   ↓
verify()
   ↓
verified result
```

Do not assume:

```text
click succeeded
=
desired state changed
```

---

# 6. Phase 2 — Generic Windows Automation Foundation

This phase is the most important architectural expansion.

## TASK-020 — Build Windows Application Discovery

**Status:** [TODO]

Create a reusable application discovery service.

Responsibilities:

```text
find installed applications
find executable paths
find packaged applications
identify launch methods
```

Possible sources:

```text
Windows Registry
Start Menu
AppX / packaged application metadata
known executable locations
```

Acceptance criteria:

```text
"Open WhatsApp"
"Open Chrome"
"Open VS Code"
"Open Spotify"
```

must resolve to an application capability without hardcoded per-command logic in the Executive Agent.

---

## TASK-021 — Build Process Discovery

**Status:** [PARTIAL]

Create reusable process discovery.

Responsibilities:

```text
find process by executable
find process by application identity
enumerate process instances
get process ID
determine running state
```

Must support multiple instances.

---

## TASK-022 — Build Window Manager

**Status:** [PARTIAL]

Create:

```text
WindowsWindowManager
```

Responsibilities:

```text
enumerate windows
find windows
get title
get class
get process owner
get HWND
focus window
restore window
minimize window
maximize window
close window
```

Must support:

* normal Win32 applications
* Windows packaged applications
* multiple windows
* background worker threads
* desktop/thread isolation where applicable

---

## TASK-023 — Build UI Automation Adapter

**Status:** [TODO]

Create a reusable Windows UI Automation adapter.

Target capabilities:

```text
find element
find by name
find by automation ID
find by control type
find by role
read text
invoke button
set value
select item
expand
collapse
scroll
```

The adapter should hide implementation details from capabilities.

---

## TASK-024 — Normalize UI Elements

**Status:** [TODO]

Create a platform-neutral representation:

```python
UIElement(
    name="Search",
    role="button",
    automation_id="searchButton",
    control_type="Button",
    bounds=None,
    enabled=True,
    visible=True,
    value=None
)
```

The rest of BUDDY should work with this abstraction rather than raw UIA objects.

---

## TASK-025 — Build Semantic Element Resolver

**Status:** [TODO]

The resolver should support:

```text
name
role
automation_id
control_type
text
relationship
application
window
```

Example:

```text
"click the Search button"
```

should resolve to:

```text
role=button
name=Search
```

rather than:

```text
x=421
y=87
```

---

## TASK-026 — Build Input Controller

**Status:** [TODO]

Centralize:

```text
mouse
keyboard
text input
hotkeys
scroll
drag
```

No capability should implement its own random input mechanism unless required by the application.

---

## TASK-027 — Build Vision Adapter

**Status:** [TODO]

Vision should be a fallback.

Priority:

```text
Native API
    ↓
Windows UI Automation
    ↓
Application-specific interface
    ↓
Semantic input
    ↓
Vision
```

Vision must not become the default mechanism simply because it is easier to prototype.

---

# 7. Phase 3 — Desktop Automation Router

## TASK-030 — Implement Capability Registry

**Status:** [PARTIAL]

Create a registry containing capabilities such as:

```text
GenericWindowsCapability
BrowserCapability
WhatsAppCapability
VSCodeCapability
ExplorerCapability
SpotifyCapability
TerminalCapability
```

---

## TASK-031 — Implement Capability Discovery

**Status:** [TODO]

Given:

```text
intent
application
action
target
```

the router should determine which capability can execute it.

Example:

```text
"Open Chrome"
        ↓
BrowserCapability

"Send WhatsApp message"
        ↓
WhatsAppCapability

"Open Downloads folder"
        ↓
ExplorerCapability

"Click the Run button in VS Code"
        ↓
VSCodeCapability
```

---

## TASK-032 — Implement Capability Scoring

**Status:** [TODO]

Capabilities should report:

```text
supported
confidence
required automation method
estimated reliability
```

Router chooses the most appropriate capability.

Do not use arbitrary `if/elif` chains inside the Executive Agent.

---

## TASK-033 — Implement Automation Method Selection

**Status:** [TODO]

For a capability:

```text
Native API
UI Automation
Application-specific method
Input simulation
Vision
```

select the most reliable supported method.

---

# 8. Phase 4 — Permission and Safety

## TASK-040 — Centralize Permission Evaluation

**Status:** [PARTIAL]

Permission levels:

```text
SAFE
CONFIRMATION_REQUIRED
DANGEROUS
```

Permission decisions must occur centrally.

---

## TASK-041 — Remove Unnecessary Confirmation Friction

**Status:** [TODO]

Do not ask:

```text
"Are you sure?"
```

for every ordinary explicit low-risk action.

Example:

```text
User: Open Chrome.
→ execute

User: Open VS Code.
→ execute

User: Search YouTube for Python tutorials.
→ execute
```

Confirmation should be associated with risk, ambiguity, or meaningful external side effects.

---

## TASK-042 — Handle Ambiguous Targets

**Status:** [PARTIAL]

Example:

```text
Send a message to Rahul.
```

If WhatsApp contains:

```text
Rahul Kumar
Rahul K
Rahul Sharma
```

BUDDY must not randomly choose one.

Return:

```text
AMBIGUOUS_CONTACT
```

and request clarification.

---

# 9. Phase 5 — Verification and Recovery

## TASK-050 — Build Verification Engine

**Status:** [PARTIAL]

Verification should support:

```text
window state
UI state
text state
application state
process state
expected result
```

---

## TASK-051 — Build Failure Taxonomy

**Status:** [PARTIAL]

Standardize failures:

```text
APP_NOT_FOUND
APP_NOT_INSTALLED
LAUNCH_FAILED
LAUNCH_TIMEOUT

WINDOW_NOT_FOUND
WINDOW_FOCUS_FAILED

ELEMENT_NOT_FOUND
ELEMENT_AMBIGUOUS
ELEMENT_DISABLED

INPUT_FAILED
ACTION_TIMEOUT

VERIFICATION_FAILED
VERIFICATION_UNAVAILABLE

PERMISSION_DENIED
AMBIGUOUS_TARGET

NOT_SUPPORTED
```

---

## TASK-052 — Build Retry Policy

**Status:** [TODO]

Retries must be action-aware.

Safe example:

```text
focus window
→ retry
```

Potentially dangerous:

```text
send message
→ do NOT blindly retry
```

because sending twice is not equivalent to sending once.

---

## TASK-053 — Build Recovery Planner

**Status:** [TODO]

Example:

```text
click failed
    ↓
element still exists?
    ↓
refresh UI tree
    ↓
retry resolution
    ↓
try alternate supported adapter
    ↓
fail with structured reason
```

Do not blindly repeat the same failed action.

---

# 10. Phase 6 — WhatsApp Capability Migration

This is a high-priority migration.

## TASK-060 — Remove Contact Database Dependency

**Status:** [TODO]

Remove the architecture where:

```text
contact name
    ↓
contacts.py
    ↓
contacts.db
    ↓
stored phone number
    ↓
WhatsApp deep link
```

This is not the desired architecture for name-based WhatsApp actions.

---

## TASK-061 — Stop Using Stored Numbers for Name Resolution

**Status:** [TODO]

For:

```text
"Send a WhatsApp message to Harshith"
```

BUDDY must NOT:

```text
look up Harshith in contacts.db
```

and must NOT:

```text
retrieve a previously stored phone number
```

---

## TASK-062 — Implement WhatsApp UI Search

**Status:** [TODO]

Target flow:

```text
launch WhatsApp
      ↓
focus WhatsApp
      ↓
find Search control
      ↓
type recipient name
      ↓
inspect search results
      ↓
resolve matching result
```

Resolution must originate from WhatsApp itself.

---

## TASK-063 — Implement WhatsApp Result Disambiguation

**Status:** [TODO]

If WhatsApp returns multiple matches:

```text
Rahul Kumar
Rahul K
Rahul Sharma
```

BUDDY must not guess.

Return:

```text
AMBIGUOUS_CONTACT
```

unless the user's instruction provides enough information to distinguish the target.

---

## TASK-064 — Implement WhatsApp Chat Selection

**Status:** [TODO]

After resolving the recipient:

```text
select result
      ↓
verify target chat
      ↓
focus composer
```

---

## TASK-065 — Implement Actual Message Sending

**Status:** [TODO]

Current architecture has demonstrated typing into the message field but must reliably perform the actual send operation.

Target:

```text
resolve recipient
      ↓
open chat
      ↓
type message
      ↓
submit/send
      ↓
verify submission
```

---

## TASK-066 — Correct WhatsApp Verification Semantics

**Status:** [TODO]

Do not report:

```text
DELIVERED
```

unless there is actual evidence of delivery.

Distinguish:

```text
MESSAGE_TYPED
MESSAGE_SUBMITTED
MESSAGE_SENT
DELIVERY_CONFIRMED
READ_CONFIRMED
```

where evidence allows.

At minimum:

```text
success=True
verification_status=MESSAGE_SUBMITTED
```

should mean the message was actually submitted through WhatsApp.

---

## TASK-067 — Keep Phone-Number Path Separate

**Status:** [TODO]

If the user explicitly provides a phone number:

```text
Send WhatsApp message to +91XXXXXXXXXX
```

that can be treated as a phone-number target.

But:

```text
name → stored database number
```

must not happen.

---

# 11. Phase 7 — Browser Capability

## TASK-070 — Maintain Browser Capability

**Status:** [PARTIAL]

Browser automation must remain a specialized capability built on the general automation architecture.

---

## TASK-071 — Preserve OS Launch Fallback

**Status:** [DONE]

If Playwright browser binaries are unavailable:

```text
OS browser launch
```

may be used.

---

## TASK-072 — Preserve Verification Semantics

**Status:** [DONE]

Current invariant:

```text
verification_status=UNAVAILABLE
```

does not automatically mean:

```text
action failed
```

---

## TASK-073 — Improve Browser Verification

**Status:** [TODO]

When possible, verify:

```text
browser window exists
correct URL/tab exists
expected page state exists
```

Use Playwright/CDP where reliably available.

---

## TASK-074 — Add Browser Semantic Actions

**Status:** [TODO]

Eventually support:

```text
open URL
search
click link
fill form
read page
select
scroll
download
```

without exposing browser implementation details to the Executive Agent.

---

# 12. Phase 8 — Generic Windows Capability

## TASK-080 — Launch Applications

**Status:** [PARTIAL]

Generic command:

```text
"Open Spotify"
```

should work through application discovery.

---

## TASK-081 — Focus Applications

**Status:** [PARTIAL]

Generic command:

```text
"Bring VS Code to the front"
```

should use WindowsWindowManager.

---

## TASK-082 — Inspect Windows

**Status:** [TODO]

BUDDY should be able to inspect:

```text
title
process
class
controls
visible UI elements
```

---

## TASK-083 — Generic Click

**Status:** [TODO]

Support semantic clicking:

```text
click button "Save"
```

---

## TASK-084 — Generic Text Input

**Status:** [TODO]

Support:

```text
type "hello"
```

into a resolved text field.

---

## TASK-085 — Generic Keyboard Actions

**Status:** [TODO]

Support:

```text
Enter
Escape
Ctrl+C
Ctrl+V
Alt+Tab
Ctrl+Shift+P
```

etc.

---

## TASK-086 — Generic UI Reading

**Status:** [TODO]

Support:

```text
read visible text
read selected item
read control state
```

---

# 13. Phase 9 — Application Capabilities

## TASK-090 — VS Code Capability

**Status:** [TODO]

Initial actions:

```text
open VS Code
focus VS Code
open project
open file
search
run command
open terminal
```

Use the most deterministic interface available.

---

## TASK-091 — Explorer Capability

**Status:** [TODO]

Initial actions:

```text
open folder
navigate
create folder
open file
rename
copy
move
delete
```

Use filesystem APIs when the task is fundamentally filesystem-related instead of unnecessarily automating GUI clicks.

---

## TASK-092 — Terminal Capability

**Status:** [TODO]

Support:

```text
open terminal
execute command
read output
verify exit status
```

Permission rules must be applied before dangerous commands.

---

## TASK-093 — Spotify Capability

**Status:** [TODO]

Initial actions:

```text
open Spotify
search
play
pause
next
previous
```

Use application-native interfaces if reliably available.

---

# 14. Phase 10 — Voice and Task Management

## TASK-100 — Separate Voice Input From Execution

**Status:** [PARTIAL]

Architecture:

```text
Voice Input Producer
        ↓
Command Queue
        ↓
Executive Agent
        ↓
Execution
```

Voice capture should not block because another action is executing.

---

## TASK-101 — Queue Incoming Commands

**Status:** [PARTIAL]

If BUDDY is executing a long action:

```text
User command 1
User command 2
User command 3
```

should be handled through a controlled queue.

---

## TASK-102 — Support Cancellation

**Status:** [TODO]

User should eventually be able to say:

```text
Stop
Cancel
Never mind
```

and BUDDY should cancel cancellable work.

Do not cancel irreversible actions after their external side effect has already occurred.

---

## TASK-103 — Maintain Execution Context

**Status:** [TODO]

Track:

```text
current task
current action
target application
target window
action history
verification state
```

---

# 15. Phase 11 — AI Model Architecture

## TASK-110 — Keep One Local Model Resident

**Status:** [PARTIAL]

Target model:

```text
Qwen2.5-VL-7B-int4
```

Target runtime:

```text
OpenVINO GenAI
```

Target device:

```text
GPU
```

The model should be loaded once and remain resident.

---

## TASK-111 — Remove Multi-Profile Model Switching

**Status:** [TODO]

Do not return to:

```text
BALANCED_7B
ECO_3B
UNIFIED_7B_VL
HEAVY_14B
```

style load/unload architecture.

---

## TASK-112 — Preserve Provider Fallback

**Status:** [PARTIAL]

Provider order:

```text
Qwen2.5-VL-7B-int4
        ↓
Gemini
        ↓
OpenRouter
```

---

## TASK-113 — Resolve Local Model Packaging

**Status:** [VERIFY]

Previous runtime reported:

```text
Empty weights data in bin file or bin file cannot be found
```

and fallback errors for missing:

```text
model.safetensors
pytorch_model.bin
```

This must be resolved before local Qwen execution can be considered production-ready.

---

# 16. Phase 12 — Testing

## TASK-120 — Preserve Existing 71-Test Baseline

**Status:** [DONE]

Every architectural migration must preserve or intentionally update the regression baseline.

---

## TASK-121 — Add Generic Windows Tests

**Status:** [TODO]

Test:

```text
application discovery
process discovery
window discovery
window focusing
UI element discovery
semantic clicking
text input
keyboard input
verification
```

---

## TASK-122 — Add Router Tests

**Status:** [TODO]

Test:

```text
capability registration
capability selection
priority
confidence
unsupported actions
fallback
```

---

## TASK-123 — Add UI Automation Tests

**Status:** [TODO]

Test with controlled applications where possible.

---

## TASK-124 — Add WhatsApp Real-Environment Tests

**Status:** [TODO]

Validate:

```text
launch
focus
search
name resolution
ambiguous results
chat selection
typing
actual send
verification
```

Do not use arbitrary third-party recipients for automated testing.

---

## TASK-125 — Add Browser Real-Environment Tests

**Status:** [TODO]

Validate:

```text
launch
window discovery
URL navigation
verification
fallback behavior
```

---

## TASK-126 — Add Failure Injection Tests

**Status:** [TODO]

Simulate:

```text
application unavailable
window unavailable
element missing
element ambiguous
focus failure
timeout
verification unavailable
permission denied
```

---

# 17. Phase 13 — Reliability and Performance

## TASK-130 — Add Timeouts Everywhere

**Status:** [PARTIAL]

No automation call should wait indefinitely.

---

## TASK-131 — Bound Polling

**Status:** [PARTIAL]

Use bounded polling for:

```text
process startup
window creation
focus
UI element availability
verification
```

---

## TASK-132 — Avoid Unnecessary Vision

**Status:** [TODO]

Vision should only execute when deterministic methods cannot perform the task.

---

## TASK-133 — Minimize AI Calls

**Status:** [TODO]

AI should perform:

```text
intent interpretation
planning
semantic decisions
ambiguous reasoning
```

Deterministic automation should perform:

```text
window lookup
element lookup
click
type
keyboard
process inspection
verification
```

Do not ask the model to solve deterministic problems unnecessarily.

---

# 18. Phase 14 — Security

## TASK-140 — Protect Secrets

**Status:** [TODO]

Do not place:

```text
API keys
tokens
passwords
credentials
```

inside source code.

---

## TASK-141 — Audit Dangerous Commands

**Status:** [TODO]

Commands involving:

```text
file deletion
system changes
credential access
financial actions
bulk communication
external side effects
```

must pass permission policy.

---

## TASK-142 — Prevent Arbitrary Automation Injection

**Status:** [TODO]

Validate structured actions before execution.

The model must not directly execute arbitrary Python or OS operations merely because it generated them.

---

# 19. Phase 15 — Observability

## TASK-150 — Standardize Structured Logs

**Status:** [PARTIAL]

Every action should expose:

```text
task_id
action_id
capability
action_type
target
automation_method
start_time
duration
success
verification_status
failure_reason
```

---

## TASK-151 — Add Automation Method Logs

**Status:** [TODO]

Example:

```text
ACTION: click Search
METHOD: Windows UI Automation
RESULT: success
VERIFICATION: verified
```

This makes failures diagnosable.

---

# 20. Phase 16 — Architecture Cleanup

## TASK-160 — Remove Application Logic From Executive Agent

**Status:** [TODO]

The Executive Agent must not contain:

```python
if whatsapp:
    ...
elif chrome:
    ...
elif spotify:
    ...
```

It should produce intent/actions.

---

## TASK-161 — Remove Application-Specific Logic From Generic Layer

**Status:** [TODO]

Generic Windows automation must not contain:

```text
WhatsApp-specific selectors
Chrome-specific logic
Spotify-specific logic
```

unless those are properly encapsulated inside their capabilities.

---

## TASK-162 — Prevent God Objects

**Status:** [TODO]

Avoid one class responsible for:

```text
AI
planning
permissions
Windows
UI automation
WhatsApp
browser
voice
verification
```

Each subsystem should have one clear responsibility.

---

# 21. Recommended Implementation Order

The implementation order should be:

```text
1.  Action / ActionResult contracts
        ↓
2.  Windows application discovery
        ↓
3.  Process + window manager
        ↓
4.  Windows UI Automation adapter
        ↓
5.  UIElement abstraction
        ↓
6.  Semantic element resolver
        ↓
7.  Input controller
        ↓
8.  DesktopAutomationRouter
        ↓
9.  Capability registry
        ↓
10. GenericWindowsCapability
        ↓
11. Verification Engine
        ↓
12. Retry / recovery
        ↓
13. WhatsApp migration
        ↓
14. Browser hardening
        ↓
15. VS Code capability
        ↓
16. Explorer capability
        ↓
17. Terminal capability
        ↓
18. Spotify capability
        ↓
19. Voice queue / cancellation
        ↓
20. Vision fallback
        ↓
21. End-to-end reliability testing
```

---

# 22. Immediate Next Tasks

The immediate implementation priorities are:

## Priority 0

```text
TASK-060  Remove Contact Database Dependency
TASK-061  Stop Stored-Number Name Resolution
TASK-062  WhatsApp UI Search
TASK-063  WhatsApp Result Disambiguation
TASK-065  Actual Message Sending
TASK-066  Correct WhatsApp Verification
```

Reason:

The current WhatsApp flow is functionally capable of launching/focusing and typing, but the recipient-resolution architecture does not match the intended product design.

---

## Priority 1

```text
TASK-020  Application Discovery
TASK-022  WindowsWindowManager
TASK-023  UI Automation Adapter
TASK-024  UIElement
TASK-025  Semantic Element Resolver
TASK-026  Input Controller
```

These form the foundation for general Windows automation.

---

## Priority 2

```text
TASK-030  Capability Registry
TASK-031  Capability Discovery
TASK-032  Capability Scoring
TASK-033  Automation Method Selection
```

These establish the reusable automation platform.

---

## Priority 3

```text
TASK-050  Verification Engine
TASK-051  Failure Taxonomy
TASK-052  Retry Policy
TASK-053  Recovery Planner
```

These turn automation from:

```text
"it executed"
```

into:

```text
"it executed and we know what happened."
```

---

# 23. Definition of Done

BUDDY should not be considered production-ready merely because individual commands work.

A capability is considered complete when:

```text
1. Intent can be represented structurally.
2. Correct capability can be selected.
3. Best available automation method is selected.
4. Permission policy is evaluated.
5. Action executes deterministically where possible.
6. No unnecessary vision is used.
7. Action result is structured.
8. Result is independently verified where possible.
9. Failures have structured reasons.
10. Retries are safe.
11. Ambiguous targets are not guessed.
12. External side effects are handled safely.
13. Automated tests cover the behavior.
14. Real Windows validation succeeds.
15. Logs make failures diagnosable.
```

---

# 24. Final Architecture Goal

The final system should make it possible to add a new application without rewriting the entire assistant.

For example, adding a new application should primarily require:

```text
NewApplicationCapability
        ↓
capability registration
        ↓
application-specific adapters/selectors
        ↓
tests
```

The rest of BUDDY should already provide:

```text
AI reasoning
permissions
routing
window management
UI automation
input
verification
logging
recovery
```

That is the core architectural goal.

---

# 25. North-Star Rule

> BUDDY is not a WhatsApp bot, browser bot, or collection of scripted automations.

> BUDDY is a general-purpose Windows computer-use platform where AI determines intent and plans actions, while deterministic automation infrastructure performs and verifies those actions reliably.

Every future implementation decision should be evaluated against this principle.