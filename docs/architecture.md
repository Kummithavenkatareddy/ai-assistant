# BUDDY — System Architecture

## 1. Architecture Purpose

BUDDY is designed as a **general-purpose Windows AI agent**, not as a collection of independent automation scripts.

The architecture separates:

1. Understanding what the user wants
2. Reasoning and planning
3. Permission and safety evaluation
4. Determining how an action should be executed
5. Operating Windows or an application
6. Verifying the resulting state
7. Recovering from failures

The central architectural principle is:

> **The AI decides WHAT should happen. The automation platform decides HOW it should happen.**

This separation allows BUDDY to support many Windows applications without embedding application-specific implementation details into the AI agent.

---

# 2. High-Level Architecture

```text
┌──────────────────────────────────────────────────────────┐
│                         USER                             │
│                                                          │
│  Voice / Text / Future Input Interfaces                  │
└───────────────────────────┬──────────────────────────────┘
                            │
                            ▼
┌──────────────────────────────────────────────────────────┐
│                    EXECUTIVE AGENT                       │
│                                                          │
│  Intent Understanding                                    │
│  Planning                                                 │
│  Task Decomposition                                      │
│  Context Management                                      │
│  Recovery Decisions                                      │
└───────────────────────────┬──────────────────────────────┘
                            │
                            ▼
┌──────────────────────────────────────────────────────────┐
│                      AI GATEWAY                          │
│                                                          │
│  Local Qwen2.5-VL-7B-int4                                │
│  Gemini fallback                                         │
│  OpenRouter fallback                                     │
└───────────────────────────┬──────────────────────────────┘
                            │
                            ▼
┌──────────────────────────────────────────────────────────┐
│                   PERMISSION ENGINE                      │
│                                                          │
│  SAFE                                                     │
│  CONFIRMATION_REQUIRED                                   │
│  DANGEROUS                                               │
└───────────────────────────┬──────────────────────────────┘
                            │
                            ▼
┌──────────────────────────────────────────────────────────┐
│              DESKTOP AUTOMATION ROUTER                   │
│                                                          │
│  Capability discovery                                    │
│  Execution strategy selection                            │
│  Fallback selection                                      │
│  Automation ranking                                      │
└──────────────┬───────────────┬───────────────┬───────────┘
               │               │               │
               ▼               ▼               ▼
        Native APIs       Windows UIA       Vision
        / App APIs        / Accessibility   Fallback
               │               │               │
               └───────────────┼───────────────┘
                               │
                               ▼
┌──────────────────────────────────────────────────────────┐
│                 APPLICATION CAPABILITIES                 │
│                                                          │
│  Generic Windows                                         │
│  Browser                                                 │
│  WhatsApp                                                │
│  VS Code                                                 │
│  File Explorer                                           │
│  Terminal                                                │
│  Spotify                                                 │
│  Future applications                                     │
└───────────────────────────┬──────────────────────────────┘
                            │
                            ▼
┌──────────────────────────────────────────────────────────┐
│                    ACTION EXECUTOR                       │
│                                                          │
│  Execute action                                          │
│  Handle timeout                                          │
│  Handle failure                                          │
│  Return structured result                                │
└───────────────────────────┬──────────────────────────────┘
                            │
                            ▼
┌──────────────────────────────────────────────────────────┐
│                  VERIFICATION ENGINE                     │
│                                                          │
│  State verification                                      │
│  Evidence collection                                     │
│  Verification status                                     │
└───────────────────────────┬──────────────────────────────┘
                            │
                            ▼
                    ┌───────────────┐
                    │ ACTION RESULT │
                    └───────┬───────┘
                            │
                            ▼
                    EXECUTIVE AGENT
````

---

# 3. Architectural Layers

BUDDY is divided into logical layers.

```text
Layer 1   User Interface / Input
Layer 2   Executive Agent
Layer 3   AI Gateway
Layer 4   Permission & Policy
Layer 5   Automation Orchestration
Layer 6   Application Capabilities
Layer 7   Automation Adapters
Layer 8   Execution
Layer 9   Verification
Layer 10  Recovery / Feedback
```

Each layer has a defined responsibility.

---

# 4. User Input Layer

The input layer is responsible for receiving user requests.

Potential interfaces:

```text
Voice
Text
Future GUI
Future API
```

The input layer should not directly execute Windows operations.

Example:

```text
User:
"Open VS Code and open my Buddy project."
```

The input layer forwards the request to the Executive Agent.

---

# 5. Executive Agent

The Executive Agent is the primary reasoning/orchestration component.

## Responsibilities

The Executive Agent:

* understands user intent
* determines required applications
* determines targets
* creates plans
* decomposes complex requests
* produces structured actions
* consumes execution results
* decides whether another action is necessary
* decides when recovery is appropriate
* requests clarification when required

## It must NOT

The Executive Agent should not directly:

* call Win32 APIs
* manipulate HWNDs
* use PyAutoGUI directly
* traverse UI Automation trees
* perform coordinate clicking
* contain application-specific UI selectors

Those responsibilities belong below the automation boundary.

---

# 6. AI Gateway

All model access should be centralized through the AI Gateway.

## Target model architecture

```text
Local:
Qwen2.5-VL-7B-int4
        │
        ▼
OpenVINO GPU

Fallback:
Gemini

Fallback:
OpenRouter
```

The local model should be loaded once and remain resident during normal operation.

The AI Gateway provides a consistent interface to the rest of BUDDY.

The gateway may support:

```text
reasoning
planning
vision
structured output
classification
action interpretation
```

Application automation code should not directly choose AI providers.

---

# 7. Permission Engine

The Permission Engine is a centralized policy layer.

Every executable action should pass through the permission system before execution.

Conceptual levels:

```text
SAFE
CONFIRMATION_REQUIRED
DANGEROUS
```

The permission engine considers factors such as:

* operation type
* target
* application
* external side effects
* reversibility
* destructive potential
* ambiguity
* user intent
* action scope

The Permission Engine must remain independent of individual applications.

---

# 8. Desktop Automation Router

The DesktopAutomationRouter is the central automation orchestration layer.

Its job is to answer:

> Given this structured action, what is the most reliable way to execute it?

Example:

```text
Action:

application = VS Code
operation = open_project
target = C:\Users\kvred\projects\ai-assistant
```

The router evaluates available mechanisms:

```text
VSCode capability
    ↓
Native/application interface
    ↓
Windows UI Automation
    ↓
Keyboard/mouse
    ↓
Vision fallback
```

The router should choose the highest-confidence appropriate mechanism.

---

# 9. Capability Architecture

The system uses an extensible capability architecture.

```text
CapabilityRegistry
│
├── GenericWindowsCapability
├── BrowserCapability
├── WhatsAppCapability
├── VSCodeCapability
├── ExplorerCapability
├── TerminalCapability
├── SpotifyCapability
└── Future capabilities
```

Each capability describes what it knows how to do.

---

# 10. Generic Windows Capability

GenericWindowsCapability provides operations that are not specific to one application.

It is the foundation of the entire system.

Potential operations:

```text
discover_application
launch_application
close_application
focus_window
find_window
enumerate_windows
inspect_ui
find_control
click_control
type_text
read_text
select_item
scroll
press_key
hotkey
open_menu
close_dialog
wait_for_window
wait_for_control
verify_state
```

These primitives should be reusable by application-specific capabilities.

---

# 11. Application Capability

Application-specific capabilities sit above generic Windows automation.

Example:

```text
VSCodeCapability
```

may implement:

```text
open_project
open_file
open_terminal
run_tests
```

Internally it may use:

```text
native mechanism
or
UI Automation
or
keyboard shortcuts
or
vision fallback
```

The Executive Agent should only see the high-level capability operation.

---

# 12. Capability Interface

Capabilities should expose a common conceptual interface.

Example:

```text
ApplicationCapability
├── name
├── supported_applications
├── supported_operations
├── can_handle(action)
├── estimate_confidence(action)
├── execute(action)
├── verify(action)
└── recover(action, result)
```

The exact implementation can evolve.

The architectural requirement is that capabilities remain modular.

---

# 13. Capability Registry

The CapabilityRegistry maintains available capabilities.

Conceptually:

```text
register(capability)
unregister(capability)
find_capabilities(action)
rank_capabilities(action)
```

Example:

```text
Action:
open project in VS Code
```

Registry:

```text
VSCodeCapability
GenericWindowsCapability
```

The router can determine that VSCodeCapability provides a more specialized implementation.

---

# 14. Automation Mechanisms

BUDDY should support multiple execution mechanisms.

## Priority order

```text
1. Native APIs / application interfaces
2. Windows UI Automation
3. Application-specific deterministic mechanisms
4. Semantic keyboard/mouse automation
5. Vision-based automation
```

The router should prefer the mechanism with the best combination of:

```text
reliability
determinism
speed
observability
verification support
```

---

# 15. Native Automation

Native interfaces should be preferred when they genuinely exist and are stable.

Examples can include:

```text
browser debugging/control interfaces
application APIs
Windows shell APIs
Win32 APIs
application SDKs
protocol interfaces
```

Native automation should not be invented where no real interface exists.

The system must distinguish:

```text
actual supported interface
```

from:

```text
assumed interface
```

---

# 16. Windows UI Automation

Windows UI Automation is the primary general-purpose structured desktop automation mechanism.

It should allow BUDDY to inspect applications through accessibility information.

Potential information:

```text
control type
name
automation ID
class name
role
value
state
parent
children
supported patterns
```

Potential operations:

```text
Invoke
Value
Selection
Expand/Collapse
Toggle
Scroll
Text
Window
```

Where supported by the target application.

---

# 17. Window Management Layer

Window management should be centralized.

Responsibilities:

```text
enumerate windows
identify application windows
identify window classes
find matching windows
focus window
restore window
minimize window
maximize window
close window
verify foreground window
```

Application capabilities should not each implement their own inconsistent window-focusing logic.

---

# 18. UI Element Resolution

UI element resolution should use stable properties whenever possible.

Preferred matching:

```text
Automation ID
Control type + name
Accessibility properties
Application-specific stable identifier
Window relationship
```

Avoid:

```text
hardcoded screen coordinates
```

unless no better mechanism exists.

Vision may be used when structured properties are unavailable.

---

# 19. Input Controller

The InputController provides semantic input primitives.

Potential operations:

```text
click
double_click
type
press_key
hotkey
scroll
drag
```

The controller should remain independent from high-level application logic.

Example:

```text
WhatsAppCapability
        ↓
find message composer
        ↓
InputController.type(message)
```

The WhatsApp capability should not contain low-level mouse implementation logic.

---

# 20. Vision Automation

Vision is the final fallback layer.

Conceptually:

```text
Screenshot
    ↓
Vision model
    ↓
UI understanding
    ↓
Target identification
    ↓
Automation action
    ↓
Verification
```

Vision should not automatically mean:

```text
AI predicts coordinates
    ↓
blind click
```

The system should still apply:

* permission rules
* execution boundaries
* timeouts
* verification
* safety policies

---

# 21. Action Executor

The ActionExecutor performs the selected action.

Responsibilities:

```text
receive action
validate action
execute action
enforce timeout
capture execution result
trigger verification
return ActionResult
```

It should not contain application-specific business logic.

---

# 22. Action Model

A structured action should conceptually contain:

```text
Action
├── id
├── application
├── capability
├── operation
├── target
├── arguments
├── risk_level
├── timeout
├── verification_policy
└── retry_policy
```

Example:

```text
application:
    File Explorer

capability:
    ExplorerCapability

operation:
    create_folder

target:
    Documents

arguments:
    name = "Projects"
```

---

# 23. Action Result

All execution paths should return a common result structure.

```text
ActionResult
├── success
├── verified
├── verification_status
├── failure_code
├── failure_reason
├── execution_method
├── evidence
└── metadata
```

Example:

```text
success = true
verified = true
verification_status = VERIFIED
execution_method = UI_AUTOMATION
```

Another valid result:

```text
success = true
verified = false
verification_status = UNAVAILABLE
```

This means execution completed but verification was not available.

It must not automatically be treated as an execution failure.

---

# 24. Verification Engine

The Verification Engine is independent from execution.

This is intentional.

Execution answers:

> Did the automation operation complete?

Verification answers:

> Did the desired state actually occur?

Examples:

```text
launch application
    ↓
verify window exists

click button
    ↓
verify expected UI state

create folder
    ↓
verify folder exists

send message
    ↓
verify message submission state
```

---

# 25. Verification Status

Possible statuses include:

```text
VERIFIED
UNVERIFIED
UNAVAILABLE
FAILED
```

The exact enum can evolve.

Important invariant:

```text
UNAVAILABLE ≠ FAILED
```

If verification cannot be performed, the action result must preserve that distinction.

---

# 26. Recovery Engine

The system should support bounded recovery.

Example:

```text
Primary mechanism
        ↓
FAILED

Alternative mechanism
        ↓
FAILED

Vision fallback
        ↓
SUCCESS

Verification
        ↓
VERIFIED
```

Recovery decisions should consider:

* action idempotency
* risk
* failure reason
* available mechanisms
* previous attempts
* timeout budget

---

# 27. Retry Policy

Retries must be controlled.

Safe example:

```text
focus window
```

may be retried.

Potentially unsafe example:

```text
send message
```

must not blindly retry because the first attempt may already have succeeded.

Therefore every action should have a retry classification.

Conceptually:

```text
IDEMPOTENT
CONDITIONALLY_IDEMPOTENT
NON_IDEMPOTENT
```

---

# 28. Generic Windows Application Flow

Example:

```text
User:
"Open Notepad."
```

Flow:

```text
User
 ↓
Executive Agent
 ↓
Action:
launch_application(Notepad)
 ↓
Permission Engine
 ↓
DesktopAutomationRouter
 ↓
GenericWindowsCapability
 ↓
Application Discovery
 ↓
Launch
 ↓
Window Manager
 ↓
Verification
 ↓
ActionResult
 ↓
Executive Agent
```

---

# 29. Generic UI Interaction Flow

Example:

```text
User:
"Click the Save button."
```

Flow:

```text
Executive Agent
 ↓
Target:
Save button
 ↓
DesktopAutomationRouter
 ↓
UI Element Resolver
 ↓
Find control
 ↓
UI Automation Invoke
 ↓
Verification
 ↓
Result
```

If UI Automation cannot identify the control:

```text
UI Automation
      ↓
Unavailable
      ↓
Application-specific mechanism
      ↓
Unavailable
      ↓
Vision fallback
```

---

# 30. Browser Architecture

Browser automation should be implemented as an application capability.

```text
BrowserCapability
        │
        ├── Browser-native mechanism
        │
        ├── UI Automation
        │
        ├── Keyboard/mouse
        │
        └── Vision fallback
```

Browser-specific implementation must remain behind the capability interface.

The Executive Agent should reason in terms of:

```text
navigate
search
click
type
read
download
```

rather than browser implementation details.

---

# 31. WhatsApp Architecture

WhatsApp follows the same capability model.

```text
WhatsAppCapability
        │
        ├── WhatsApp UI / deterministic mechanism
        ├── Windows UI Automation
        ├── semantic input
        └── vision fallback
```

For name-based contact selection:

```text
User name
    ↓
WhatsApp search UI
    ↓
WhatsApp search results
    ↓
Resolve intended conversation
    ↓
Open conversation
```

The system must not depend on:

```text
contacts.db
```

for this workflow.

Stored contact mappings must not silently determine the recipient.

---

# 32. Generic vs Specialized Automation

The architecture must preserve this distinction.

## Generic

```text
find_window
click_control
type_text
read_text
focus_window
launch_application
```

## Specialized

```text
WhatsApp:
    search_contact
    send_message

Browser:
    navigate
    open_tab
    download

VS Code:
    open_project
    run_tests

Explorer:
    move_file
    create_folder
```

Specialized capabilities should reuse generic automation primitives whenever possible.

---

# 33. Example: VS Code

User:

```text
"Open my Buddy project in VS Code."
```

Executive Agent:

```text
application = VS Code
operation = open_project
target = C:\Users\kvred\projects\ai-assistant
```

Router:

```text
VSCodeCapability
```

Capability:

```text
try application-specific mechanism
        ↓
try UI Automation
        ↓
try keyboard shortcut
        ↓
try vision if necessary
```

Verification:

```text
VS Code window exists
AND
expected project/workspace is open
```

---

# 34. Example: File Explorer

User:

```text
"Create a folder called Projects in Documents."
```

Plan:

```text
1. Open File Explorer
2. Navigate to Documents
3. Create folder
4. Enter "Projects"
5. Verify folder exists
```

Possible implementation:

```text
ExplorerCapability
        ↓
Windows Shell / native API
        OR
UI Automation
        OR
semantic keyboard interaction
```

The user does not need to know which mechanism was used.

---

# 35. Example: Terminal

User:

```text
"Run the tests in my Buddy project."
```

Possible flow:

```text
Executive Agent
 ↓
TerminalCapability
 ↓
Open/focus terminal
 ↓
Navigate to project
 ↓
Execute test command
 ↓
Read terminal output
 ↓
Verify completion
 ↓
Return result
```

For commands with potentially dangerous side effects, the Permission Engine must evaluate the command before execution.

---

# 36. Multi-Application Tasks

The architecture must support tasks involving multiple applications.

Example:

```text
"Download the report from Chrome and send it to Rahul on WhatsApp."
```

Possible plan:

```text
ChromeCapability
    ↓
download report
    ↓
Verification
    ↓
Explorer / File system
    ↓
verify file
    ↓
WhatsAppCapability
    ↓
search recipient
    ↓
open chat
    ↓
attach file
    ↓
send
    ↓
verify submission
```

Each application remains modular.

The Executive Agent coordinates the workflow.

---

# 37. State and Context

The system should maintain task state.

Conceptually:

```text
TaskContext
├── user_request
├── current_plan
├── current_step
├── completed_steps
├── action_results
├── application_context
├── discovered_targets
└── recovery_history
```

This allows BUDDY to reason about what has already happened.

---

# 38. Application Context

Application-specific context should be represented separately from global task context.

Example:

```text
WhatsAppContext
├── window
├── current_chat
├── search_state
└── composer_state
```

Example:

```text
BrowserContext
├── browser
├── active_window
├── active_tab
└── navigation_state
```

The exact state model can evolve.

---

# 39. Concurrency Model

BUDDY should separate:

```text
Input
```

from:

```text
Reasoning
```

and:

```text
Execution
```

The voice/input subsystem should be able to receive new input without corrupting an active task.

Conceptually:

```text
Input Producer
      ↓
Command Queue
      ↓
Executive Agent
      ↓
Task Queue
      ↓
Execution
```

Long-running execution should not block the entire input system.

---

# 40. Voice Architecture

Voice should eventually operate as:

```text
Microphone
    ↓
Wake Word / Activation
    ↓
Speech Recognition
    ↓
Input Queue
    ↓
Executive Agent
```

The listening subsystem should remain separate from execution.

BUDDY should not require the voice listener to restart whenever an action is being executed.

---

# 41. Threading and Desktop Isolation

Windows desktop automation may encounter restrictions involving:

* foreground windows
* input desktops
* thread desktop assignment
* UI Automation access
* application process boundaries
* packaged applications

These concerns belong inside the Windows automation infrastructure.

Application capabilities should not duplicate low-level Windows desktop-management code.

---

# 42. Error Taxonomy

The architecture should use structured failure codes.

Examples:

```text
APPLICATION_NOT_FOUND
APPLICATION_NOT_INSTALLED
APPLICATION_LAUNCH_FAILED

WINDOW_NOT_FOUND
WINDOW_FOCUS_FAILED

CONTROL_NOT_FOUND
CONTROL_NOT_INTERACTABLE

TARGET_AMBIGUOUS

AUTOMATION_UNSUPPORTED

PERMISSION_DENIED

ACTION_TIMEOUT

VERIFICATION_FAILED
VERIFICATION_UNAVAILABLE

VISION_REQUIRED
VISION_FAILED

USER_CLARIFICATION_REQUIRED
```

This allows the Executive Agent to reason about failures instead of receiving arbitrary exception strings.

---

# 43. Logging Architecture

Every significant execution stage should produce structured logs.

```text
IntentReceived
PlanCreated
PermissionEvaluated
CapabilitySelected
AutomationMethodSelected
ActionStarted
ActionCompleted
VerificationStarted
VerificationCompleted
FallbackTriggered
RetryTriggered
FinalResult
```

Logs should include enough context to diagnose failures without exposing unnecessary secrets.

---

# 44. Observability

BUDDY should eventually expose internal execution state for debugging.

Useful information:

```text
Current task
Current action
Selected capability
Selected automation method
Target window
Target control
Execution duration
Verification result
Failure reason
Fallback history
```

This is essential for developing a reliable computer-use system.

---

# 45. Security Boundary

The following components form a security boundary:

```text
Executive Agent
        ↓
Permission Engine
        ↓
Action Executor
```

The AI must not be able to bypass this boundary.

Even if an AI model generates:

```text
execute dangerous action
```

the Permission Engine must still evaluate the action.

Application capabilities must also execute through the centralized policy architecture.

---

# 46. Dependency Direction

High-level components should depend on interfaces rather than concrete application implementations.

Preferred:

```text
Executive Agent
        ↓
Action Interface
        ↓
Automation Router
        ↓
Capability Interface
        ↓
Automation Adapter
```

Avoid:

```text
Executive Agent
        ↓
WhatsApp Python code
        ↓
Win32 calls
        ↓
PyAutoGUI
```

This keeps the architecture extensible.

---

# 47. Plugin/Capability Extensibility

Adding a new application should ideally require:

```text
New Capability
+
Capability Registration
+
Tests
```

and should not require rewriting the core agent.

Example future capability:

```text
DiscordCapability
```

could provide:

```text
search_server
open_channel
send_message
read_messages
```

while reusing:

```text
DesktopAutomationRouter
Windows UI Automation
InputController
VerificationEngine
PermissionEngine
```

---

# 48. Architectural Invariants

The following rules are considered architectural invariants.

### Invariant 1

The Executive Agent decides **what** to do.

### Invariant 2

The automation layer decides **how** to do it.

### Invariant 3

Permission evaluation is centralized.

### Invariant 4

Verification is separate from execution.

### Invariant 5

Generic Windows automation is reusable across applications.

### Invariant 6

Application-specific capabilities are modular.

### Invariant 7

Native/deterministic automation is preferred over vision.

### Invariant 8

Vision is a fallback, not the default.

### Invariant 9

Ambiguous targets must not be guessed.

### Invariant 10

Non-idempotent actions must not be blindly retried.

### Invariant 11

`verification unavailable` must not automatically mean `execution failed`.

### Invariant 12

Application-specific code must not bypass centralized permission policy.

### Invariant 13

WhatsApp name resolution must come from WhatsApp's own interface rather than a local contacts database.

### Invariant 14

Low-level Windows implementation details must remain below the capability/automation boundary.

---

# 49. Long-Term Architecture

The final system should conceptually look like:

```text
                         USER
                           │
                           ▼
                    INPUT SYSTEM
                           │
                           ▼
                   EXECUTIVE AGENT
                           │
                           ▼
                      AI GATEWAY
                           │
                           ▼
                  PERMISSION ENGINE
                           │
                           ▼
               DESKTOP AUTOMATION ROUTER
                           │
          ┌────────────────┼────────────────┐
          │                │                │
          ▼                ▼                ▼
     Native APIs        Windows UIA       Vision
          │                │                │
          └────────────────┼────────────────┘
                           │
                           ▼
                  CAPABILITY REGISTRY
                           │
          ┌────────────────┼─────────────────────┐
          │                │                     │
          ▼                ▼                     ▼
       Generic         Specialized           Future
       Windows         Capabilities          Capabilities
          │                │
          │        ┌───────┼────────┐
          │        │       │        │
          │     Browser WhatsApp VSCode
          │
          ▼
                   ACTION EXECUTOR
                           │
                           ▼
                  VERIFICATION ENGINE
                           │
                           ▼
                     ACTION RESULT
                           │
                           ▼
                    RECOVERY / LOOP
                           │
                           ▼
                   EXECUTIVE AGENT
```

This architecture is the foundation for BUDDY becoming a genuine Windows computer-use agent rather than a collection of application-specific automation scripts.

```
```
