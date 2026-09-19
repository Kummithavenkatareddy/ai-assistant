# BUDDY — Technical Design

## 1. Design Objective

BUDDY is designed as a general-purpose Windows AI agent.

The technical design must support two things simultaneously:

1. **General Windows automation**
2. **Deep application-specific automation where necessary**

The system must not become a collection of hardcoded automation scripts.

The fundamental design principle is:

> The AI determines the intended operation. The automation platform determines the most reliable implementation.

---

# 2. Design Principles

The implementation must follow these principles:

```text
Modular
Deterministic
Verifiable
Extensible
Permission-aware
Failure-aware
Application-independent
````

Primary execution priority:

```text
Native APIs
    ↓
Windows UI Automation
    ↓
Application-specific deterministic automation
    ↓
Semantic keyboard/mouse automation
    ↓
Vision fallback
```

---

# 3. Logical Component Architecture

```text
Input Layer
    │
    ▼
Executive Agent
    │
    ▼
AI Gateway
    │
    ▼
Permission Engine
    │
    ▼
Desktop Automation Router
    │
    ├───────────────┐
    │               │
    ▼               ▼
Capability       Automation
Registry         Adapters
    │               │
    ▼               ▼
Application      Native / UIA /
Capabilities     Input / Vision
    │
    ▼
Action Executor
    │
    ▼
Verification Engine
    │
    ▼
Action Result
    │
    ▼
Executive Agent
```

---

# 4. Component Responsibilities

## 4.1 Executive Agent

Responsible for:

* intent understanding
* planning
* task decomposition
* action generation
* execution-result interpretation
* recovery decisions
* clarification requests

Not responsible for:

* mouse coordinates
* Win32 calls
* UI Automation traversal
* application-specific control selectors
* low-level input handling

---

# 5. AI Gateway Design

The AI Gateway is the only component responsible for model-provider interaction.

Target provider architecture:

```text
Qwen2.5-VL-7B-int4
        │
        ▼
OpenVINO GPU
        │
        ├── unavailable
        ▼
Gemini
        │
        ├── unavailable
        ▼
OpenRouter
```

The local model should be loaded once and kept resident.

The gateway exposes a stable interface such as:

```python
reason(...)
plan(...)
analyze(...)
vision(...)
structured_output(...)
```

The exact API can evolve.

---

# 6. Structured Action Design

The Executive Agent should produce structured actions.

Conceptual model:

```python
Action(
    action_id,
    application,
    capability,
    operation,
    target,
    arguments,
    risk_level,
    timeout,
    verification_policy,
    retry_policy,
)
```

Example:

```python
Action(
    application="File Explorer",
    capability="explorer",
    operation="create_folder",
    target="Documents",
    arguments={
        "name": "Projects"
    }
)
```

The action should be validated before execution.

---

# 7. Action Validation

Validation must occur before permission evaluation and execution.

Validate:

```text
application
capability
operation
target
arguments
risk metadata
timeout
verification policy
```

Invalid actions should never reach the OS automation layer.

---

# 8. Permission Engine Design

The Permission Engine receives a structured action.

Conceptually:

```python
decision = permission_engine.evaluate(action)
```

Possible result:

```text
SAFE
CONFIRMATION_REQUIRED
DANGEROUS
DENIED
```

The permission engine must remain centralized.

Application capabilities must not independently bypass it.

---

# 9. Desktop Automation Router

The DesktopAutomationRouter is the core execution-strategy component.

Responsibilities:

* identify candidate capabilities
* identify candidate execution mechanisms
* rank them
* select the best method
* invoke execution
* manage fallback
* expose execution metadata

Conceptual interface:

```python
router.execute(action)
```

The router should not itself contain every application's implementation.

---

# 10. Capability Registry Design

The CapabilityRegistry stores registered application capabilities.

Conceptually:

```python
registry.register(GenericWindowsCapability())
registry.register(BrowserCapability())
registry.register(WhatsAppCapability())
registry.register(VSCodeCapability())
registry.register(ExplorerCapability())
registry.register(TerminalCapability())
```

The registry should support:

```python
find_capabilities(action)
rank_capabilities(action)
get_capability(name)
register(capability)
```

---

# 11. Capability Interface

A capability should provide a common contract.

Conceptual design:

```python
class ApplicationCapability:

    name

    supported_applications

    supported_operations

    def can_handle(self, action):
        ...

    def confidence(self, action):
        ...

    def execute(self, action):
        ...

    def verify(self, action, execution_result):
        ...

    def recover(self, action, failure):
        ...
```

The exact implementation can change.

The contract should remain stable.

---

# 12. Generic Windows Capability

The GenericWindowsCapability provides reusable Windows operations.

Conceptual API:

```text
discover_application()
launch_application()
close_application()

find_window()
focus_window()
restore_window()
maximize_window()
minimize_window()

inspect_ui()
find_control()

click_control()
type_text()
read_text()
select_item()

press_key()
hotkey()
scroll()

wait_for_window()
wait_for_control()
verify_state()
```

These operations should be available to specialized capabilities.

---

# 13. Application Discovery Design

Application discovery should abstract Windows-specific discovery mechanisms.

Potential sources:

```text
Start Menu
Installed application registration
Packaged application metadata
Executable discovery
Windows registry
Known application metadata
```

The result should be normalized.

Conceptual object:

```python
ApplicationInfo(
    name,
    executable,
    package_name,
    launch_command,
    application_type,
    installed,
    running,
)
```

The system should not assume every application exposes every field.

---

# 14. Process Discovery

Process discovery is separate from application discovery.

Application discovery answers:

> Is this application installed?

Process discovery answers:

> Is this application currently running?

Example:

```text
Application:
WhatsApp

Installed:
true

Running:
true

Process:
WhatsApp.exe
```

The system must not assume executable names are identical to application names.

---

# 15. Window Manager

WindowsWindowManager should provide common window operations.

Conceptual interface:

```python
find_windows(...)
get_window(...)
focus_window(...)
restore_window(...)
minimize_window(...)
maximize_window(...)
close_window(...)
is_foreground(...)
```

The implementation may use Windows APIs internally.

Application capabilities should not duplicate this infrastructure.

---

# 16. Window Identification

Window matching should use multiple signals.

Potential signals:

```text
process ID
process name
window title
window class
application identity
window hierarchy
visibility
```

A single fragile property should not be the only matching mechanism when stronger information is available.

---

# 17. Foreground Window Handling

Foreground handling should be centralized.

Windows may restrict foreground changes depending on:

* process ownership
* thread ownership
* desktop
* focus state
* user interaction
* Windows foreground-lock behavior

The Windows automation layer should encapsulate these details.

Capabilities should request:

```python
window_manager.focus(window)
```

rather than implementing low-level foreground logic themselves.

---

# 18. Windows UI Automation Adapter

The UIA adapter provides structured access to Windows UI Automation.

Conceptual interface:

```python
find_element(...)
find_elements(...)
get_property(...)
get_children(...)
invoke(...)
set_value(...)
select(...)
expand(...)
collapse(...)
scroll(...)
```

The adapter should normalize UI Automation details for the rest of BUDDY.

---

# 19. UI Element Model

A normalized UI element should conceptually contain:

```python
UIElement(
    name,
    control_type,
    automation_id,
    class_name,
    value,
    enabled,
    visible,
    interactable,
    parent,
    metadata,
)
```

Not every application will expose every property.

---

# 20. UI Element Resolver

The resolver translates a semantic target into an actual UI element.

Example:

```text
Target:
"Save button"
```

Resolution strategy:

```text
Automation ID
    ↓
Exact accessible name + control type
    ↓
Stable application metadata
    ↓
Parent/child relationship
    ↓
Alternative structured match
    ↓
Vision fallback
```

Resolution should return confidence and evidence.

---

# 21. Input Controller

InputController abstracts low-level user-like input.

Conceptual interface:

```python
click(element)
double_click(element)
type_text(text)
press_key(key)
hotkey(...)
scroll(...)
drag(...)
```

It should support both:

```text
semantic UI interaction
```

and:

```text
physical input fallback
```

when necessary.

---

# 22. Semantic Interaction First

If UI Automation exposes a button's `Invoke` pattern:

```python
element.invoke()
```

should be preferred over:

```python
move_mouse()
click_mouse()
```

If a text field exposes a value pattern:

```python
element.set_value(text)
```

may be preferable to simulated typing.

This improves reliability and speed.

---

# 23. Keyboard Automation

Keyboard interaction remains important because many desktop applications expose strong keyboard workflows.

Examples:

```text
Ctrl+C
Ctrl+V
Ctrl+S
Ctrl+L
Alt+Tab
Enter
Escape
Arrow keys
```

Keyboard actions should still be represented as structured automation actions.

---

# 24. Vision Adapter

VisionAutomationAdapter is the final structured fallback.

Conceptual flow:

```text
Capture screenshot
        ↓
Vision model
        ↓
Identify target
        ↓
Generate semantic interaction
        ↓
Input Controller
        ↓
Verification
```

The vision subsystem should not directly bypass:

```text
Permission Engine
Action Executor
Verification Engine
```

---

# 25. Vision Target Representation

Vision should ideally return semantic information rather than raw unverified coordinates.

Example:

```text
Target:
"Send button"

Visual evidence:
button visible
text = Send

Estimated region:
x1, y1, x2, y2

Confidence:
0.94
```

The automation layer can then decide whether the confidence is sufficient.

---

# 26. Automation Method Model

Each execution method should provide metadata.

Conceptually:

```python
AutomationMethod(
    name,
    confidence,
    speed,
    deterministic,
    verification_support,
    risk,
)
```

Example:

```text
Windows UI Automation
confidence = high
speed = high
deterministic = true
verification = strong
```

---

# 27. Router Scoring

The router may rank methods using:

```text
support
confidence
determinism
speed
verification
risk
```

Conceptually:

```text
score =
    support
    + confidence
    + determinism
    + verification
    + performance
    - risk_penalty
```

The exact scoring formula is implementation-dependent.

The important design requirement is that the router should not choose a method arbitrarily.

---

# 28. Application-Specific Capability Design

Application-specific capabilities should provide semantic operations.

Example:

```python
WhatsAppCapability.send_message(
    recipient,
    message
)
```

Internally:

```text
resolve WhatsApp window
        ↓
focus window
        ↓
search recipient
        ↓
resolve search result
        ↓
open conversation
        ↓
locate composer
        ↓
enter message
        ↓
send
        ↓
verify submission
```

The caller should not need to know these implementation details.

---

# 29. WhatsApp Name Resolution

Name-based recipient resolution must originate from WhatsApp itself.

Correct:

```text
User:
"Send Harshith a message."

        ↓

WhatsAppCapability
        ↓
WhatsApp search
        ↓
search "Harshith"
        ↓
inspect results
        ↓
resolve target
```

Incorrect:

```text
"Harshith"
    ↓
contacts.db
    ↓
phone number
    ↓
deep link
```

The local contacts database must not become the source of truth for WhatsApp identity.

---

# 30. WhatsApp Ambiguity Handling

If WhatsApp search returns:

```text
Harshith
Harshith Kumar
Harshith R
```

and the system cannot determine the intended person:

```text
TARGET_AMBIGUOUS
```

must be returned.

The system should ask the user for clarification.

It must not choose a result arbitrarily.

---

# 31. WhatsApp Message Execution

Message execution must have explicit stages:

```text
CONTACT_RESOLVED
        ↓
CHAT_OPENED
        ↓
COMPOSER_FOUND
        ↓
MESSAGE_TYPED
        ↓
MESSAGE_SUBMITTED
        ↓
VERIFICATION
```

`MESSAGE_TYPED` must not be treated as `MESSAGE_SUBMITTED`.

---

# 32. WhatsApp Verification

Possible verification evidence:

```text
message appears in current conversation
message bubble is present
composer clears after send
send interaction completes
message timestamp appears
```

The capability must not claim recipient-device delivery unless such evidence is actually available.

---

# 33. Browser Capability Design

BrowserCapability should expose high-level operations.

Example:

```python
navigate(url)
search(query)
open_tab()
close_tab()
switch_tab()
read_page()
click_element()
type_into_field()
download_file()
```

Browser-specific implementation remains inside the capability.

---

# 34. Browser Verification

Examples:

```text
navigate
    ↓
verify expected URL/page

download
    ↓
verify expected file exists

click
    ↓
verify expected page/UI state
```

If verification is unavailable:

```text
success = true
verified = false
verification_status = UNAVAILABLE
```

when execution itself completed successfully.

---

# 35. VS Code Capability Design

Potential high-level operations:

```text
open_project
open_file
close_file
open_terminal
run_command
run_tests
read_terminal_output
```

Possible implementation layers:

```text
VS Code native/deterministic interface
        ↓
UI Automation
        ↓
keyboard shortcuts
        ↓
vision
```

---

# 36. Explorer Capability Design

Potential operations:

```text
open_folder
navigate
create_folder
rename
move
copy
delete
select_file
open_file
```

File-system APIs should be preferred when the requested operation is fundamentally a filesystem operation and does not require GUI interaction.

Example:

```text
"Create a folder called Projects."
```

may be better handled through a filesystem API than simulated Explorer clicks.

This is an important principle:

> Use the lowest-level reliable mechanism that directly represents the user's requested operation.

---

# 37. Terminal Capability Design

Potential operations:

```text
open_terminal
navigate_directory
execute_command
read_output
wait_for_completion
terminate_process
```

Commands must pass through the Permission Engine.

The system must distinguish:

```text
read-only command
```

from:

```text
destructive command
```

---

# 38. Filesystem Automation

Filesystem operations should not unnecessarily depend on File Explorer.

For example:

```text
create directory
copy file
move file
rename file
check existence
```

can often use native filesystem APIs.

The GUI should be used when the user specifically needs GUI interaction or when no better mechanism exists.

---

# 39. Application State Model

Each capability may maintain temporary execution context.

Example:

```python
ApplicationContext(
    application,
    process,
    windows,
    active_window,
    active_target,
)
```

This context should not become a permanent source of truth for user identity or external data.

---

# 40. Task State Model

A multi-step task should track:

```python
TaskState(
    task_id,
    user_request,
    plan,
    current_step,
    completed_steps,
    results,
    failures,
    recovery_attempts,
)
```

This allows the Executive Agent to understand what has already happened.

---

# 41. Multi-Step Execution

Example:

```text
"Download the report from Chrome and send it to Rahul."
```

Possible plan:

```text
1. Open/focus Chrome
2. Navigate/search
3. Download report
4. Verify file
5. Resolve Rahul in WhatsApp
6. Open chat
7. Attach report
8. Send
9. Verify submission
```

Each step should be independently observable.

---

# 42. Action Executor Design

ActionExecutor is responsible for execution lifecycle.

Conceptual flow:

```text
receive Action
      ↓
validate
      ↓
execute
      ↓
capture result
      ↓
verify
      ↓
return ActionResult
```

It should not perform high-level reasoning.

---

# 43. Verification Engine Design

Verification should be capability-aware but centralized.

Conceptually:

```python
verification_engine.verify(
    action,
    execution_result
)
```

The engine may use:

```text
application state
window state
UI elements
filesystem state
process state
visual evidence
application-specific evidence
```

---

# 44. Verification Policies

Possible policies:

```text
NONE
BEST_EFFORT
REQUIRED
STRICT
```

Examples:

```text
Open Calculator
    BEST_EFFORT

Delete critical file
    REQUIRED

Send message
    REQUIRED submission verification
```

The exact policy vocabulary may evolve.

---

# 45. Action Result Design

Example:

```python
ActionResult(
    success=True,
    verified=True,
    verification_status="VERIFIED",
    execution_method="UI_AUTOMATION",
)
```

Verification unavailable:

```python
ActionResult(
    success=True,
    verified=False,
    verification_status="UNAVAILABLE",
)
```

Execution failure:

```python
ActionResult(
    success=False,
    verified=False,
    verification_status="FAILED",
    failure_code="WINDOW_NOT_FOUND",
)
```

---

# 46. Failure Taxonomy

Failures should use stable categories.

```text
APPLICATION_NOT_FOUND
APPLICATION_NOT_INSTALLED
APPLICATION_LAUNCH_TIMEOUT
APPLICATION_LAUNCH_FAILED

WINDOW_NOT_FOUND
WINDOW_TIMEOUT
WINDOW_FOCUS_FAILED

CONTROL_NOT_FOUND
CONTROL_NOT_INTERACTABLE

TARGET_AMBIGUOUS

ACTION_TIMEOUT
ACTION_FAILED

PERMISSION_DENIED

AUTOMATION_UNSUPPORTED

VERIFICATION_FAILED
VERIFICATION_UNAVAILABLE

VISION_REQUIRED
VISION_FAILED

USER_CLARIFICATION_REQUIRED
```

---

# 47. Recovery Design

Recovery should be based on failure type.

Example:

```text
CONTROL_NOT_FOUND
        ↓
try alternative UIA selector
        ↓
try application-specific mechanism
        ↓
try vision
```

Different failures require different recovery.

Do not use the same retry behavior for every exception.

---

# 48. Safe Recovery

Recovery must account for action side effects.

Example:

```text
send_message
    ↓
timeout
```

Do not immediately repeat the send.

Instead:

```text
inspect current conversation
        ↓
determine whether message exists
        ↓
if absent:
    retry
if present:
    treat as submitted
```

---

# 49. Generic Recovery State

The system should record:

```python
RecoveryState(
    attempts,
    mechanisms_tried,
    failures,
    last_known_state,
)
```

This prevents repeated use of the same failed strategy.

---

# 50. Automation Adapter Architecture

Low-level adapters should be isolated.

Possible structure:

```text
automation/
│
├── native/
│   ├── ...
│
├── windows/
│   ├── window_manager
│   ├── process_manager
│   ├── uia_adapter
│   └── desktop_manager
│
├── input/
│   ├── keyboard
│   ├── mouse
│   └── semantic_input
│
└── vision/
    ├── screenshot
    ├── vision_adapter
    └── visual_target_resolver
```

Exact project structure can differ.

The architectural separation should remain.

---

# 51. Generic Automation Pipeline

For a normal Windows action:

```text
Structured Action
        ↓
Permission
        ↓
Router
        ↓
GenericWindowsCapability
        ↓
UI Element Resolver
        ↓
UI Automation
        ↓
Action Executor
        ↓
Verification
```

---

# 52. Specialized Automation Pipeline

For a specialized action:

```text
Structured Action
        ↓
Permission
        ↓
Router
        ↓
Application Capability
        ↓
Preferred Application Mechanism
        ↓
Fallback
        ↓
Action Executor
        ↓
Verification
```

---

# 53. Vision Pipeline

When structured mechanisms fail:

```text
Action
 ↓
Permission
 ↓
Router
 ↓
Vision Adapter
 ↓
Screenshot
 ↓
Vision Model
 ↓
Target Identification
 ↓
Input Controller
 ↓
Verification
```

---

# 54. Application Registration

A new capability should register itself with the registry.

Conceptually:

```python
capability_registry.register(
    VSCodeCapability(...)
)
```

The system should then automatically consider it during routing.

---

# 55. Capability Metadata

Capabilities should expose metadata such as:

```python
CapabilityMetadata(
    name,
    supported_apps,
    supported_operations,
    confidence,
    verification_support,
    risk_profile,
)
```

This helps the router make informed decisions.

---

# 56. Generic Primitive Reuse

Application capabilities should reuse primitives.

Example:

```text
WhatsAppCapability
        ↓
WindowManager.focus()
        ↓
UIResolver.find()
        ↓
InputController.type()
        ↓
VerificationEngine.verify()
```

Do not implement:

```text
WhatsApp-specific focus_window()
WhatsApp-specific type()
WhatsApp-specific verify()
```

when shared infrastructure can perform the same operation.

---

# 57. State Synchronization

The system should avoid stale UI assumptions.

Before performing an important action:

```text
refresh relevant state
```

rather than assuming:

```text
the window is still open
the same chat is still selected
the same tab is still active
the same control is still present
```

---

# 58. UI Race Conditions

Desktop applications may update asynchronously.

The system should use:

```text
wait_for_condition
```

rather than fixed sleeps wherever possible.

Bad:

```python
sleep(5)
click()
```

Preferred:

```python
wait_until(
    condition=window_exists,
    timeout=5
)
```

Fixed delays may remain as bounded fallback where no observable condition exists.

---

# 59. Polling Design

Polling should be:

```text
bounded
```

and:

```text
condition-based
```

Example:

```text
poll window existence
for maximum 3.5 seconds
```

not:

```text
while True:
    sleep(...)
```

---

# 60. Thread Safety

Shared automation infrastructure must be thread-safe where concurrent tasks or background services can access it.

Particularly:

```text
window manager
input controller
model manager
task state
permission state
verification state
```

Physical desktop input may need serialization even when task reasoning is concurrent.

---

# 61. Input Serialization

Only one component should control physical mouse/keyboard input at a time.

Conceptually:

```text
Task A ─┐
        ├── Input Lock ──> Physical Desktop
Task B ─┘
```

This prevents concurrent tasks from interfering with each other.

---

# 62. Desktop Context

BUDDY should maintain a lightweight desktop context.

Possible information:

```text
foreground application
active window
visible windows
active desktop
current task
```

This context should be refreshed when required rather than treated as permanently accurate.

---

# 63. Security Boundary

The following flow must be preserved:

```text
AI
 ↓
Structured Action
 ↓
Validation
 ↓
Permission
 ↓
Execution
```

Never allow:

```text
AI
 ↓
raw OS command
```

without policy evaluation.

---

# 64. Secrets

Secrets must remain outside normal model prompts whenever possible.

Do not unnecessarily send:

* passwords
* API keys
* access tokens
* session cookies
* private credentials

to the AI model.

---

# 65. Logging Design

Logs should use structured fields.

Example:

```text
timestamp
task_id
action_id
application
operation
capability
automation_method
duration
success
verified
failure_code
```

Sensitive arguments should be redacted.

---

# 66. Debug Mode

A development/debug mode may expose additional information:

```text
selected capability
candidate capabilities
selected automation method
UI element metadata
verification evidence
fallback attempts
```

Debug mode should still avoid exposing secrets.

---

# 67. Test Architecture

Testing should exist at multiple levels.

```text
Unit Tests
Integration Tests
Capability Tests
Automation Adapter Tests
Router Tests
Permission Tests
Verification Tests
End-to-End Tests
```

---

# 68. Unit Tests

Test individual components:

```text
Action model
Permission Engine
Capability Registry
Router scoring
UI element matching
Failure classification
Verification status
```

---

# 69. Integration Tests

Test component interactions:

```text
Executive Agent
    ↓
Permission
    ↓
Router
    ↓
Capability
    ↓
Executor
    ↓
Verification
```

---

# 70. Capability Tests

Every capability should test:

```text
supported action
unsupported action
successful execution
target ambiguity
application unavailable
window unavailable
control unavailable
verification
fallback
```

---

# 71. Regression Tests

Existing browser and WhatsApp functionality should remain covered by regression tests while the generic platform evolves.

Current project history includes a reported baseline of:

```text
71 passed
0 failed
```

This is a regression baseline for the implemented functionality, not a claim that all future generic Windows behavior is covered.

---

# 72. Architecture Migration Goal

The project should progressively move from:

```text
application-specific automation
```

toward:

```text
generic Windows automation
+
specialized capabilities
```

Existing implementations should be migrated rather than blindly discarded.

---

# 73. Current WhatsApp Migration

The existing WhatsApp workflow must eventually conform to:

```text
WhatsAppCapability
        ↓
WhatsApp UI search
        ↓
recipient resolution
        ↓
chat selection
        ↓
composer
        ↓
send
        ↓
verification
```

The following must not remain as the architectural source of truth for name-based recipient resolution:

```text
contacts.db
contacts.py
stored name → phone mappings
```

---

# 74. Current Browser Migration

Browser functionality should conform to:

```text
BrowserCapability
        ↓
deterministic browser mechanism
        ↓
UI Automation / semantic interaction
        ↓
vision fallback
        ↓
verification
```

Browser verification failures must distinguish:

```text
execution failure
```

from:

```text
verification unavailable
```

---

# 75. Definition of a Complete Capability

A capability is complete when it has:

```text
1. Capability interface
2. Supported operations
3. Router registration
4. Permission integration
5. Reliable execution
6. Verification
7. Failure classification
8. Recovery behavior
9. Timeout handling
10. Ambiguity handling
11. Automated tests
12. Logging
```

---

# 76. Definition of a Complete Generic Automation Layer

The generic Windows layer is considered mature when it can reliably provide:

```text
Application discovery
Application launch
Process discovery
Window discovery
Window focus
UI inspection
UI element resolution
Button interaction
Text input
Text extraction
Selection
Scrolling
Keyboard shortcuts
Menus
Dialogs
State waiting
Verification
Fallback
```

across a meaningful range of Windows applications.

---

# 77. Long-Term Design Goal

The final design should allow a new application to be added without changing the entire system.

Example:

```text
New Application
        ↓
Capability implementation
        ↓
Register capability
        ↓
Add tests
        ↓
Router automatically considers it
```

The Executive Agent should not need application-specific code changes for every new application.

---

# 78. Final Design Principle

BUDDY should be built as:

```text
                AI AGENT
                   │
                   ▼
             INTENT / PLAN
                   │
                   ▼
              ACTION MODEL
                   │
                   ▼
          PERMISSION / POLICY
                   │
                   ▼
        DESKTOP AUTOMATION ROUTER
                   │
          ┌────────┼────────┐
          ▼        ▼        ▼
       Native     UIA     Vision
          │        │        │
          └────────┼────────┘
                   ▼
             CAPABILITIES
                   │
                   ▼
              EXECUTION
                   │
                   ▼
             VERIFICATION
                   │
                   ▼
              RECOVERY
                   │
                   ▼
                 RESULT
```

The architecture must optimize for **reliable computer use**, not merely successful automation demos.

A feature that works once is not enough.

A feature becomes part of BUDDY when it is:

```text
reusable
+
safe
+
deterministic
+
verifiable
+
recoverable
+
testable
```