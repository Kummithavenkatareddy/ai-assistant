# BUDDY — Product Requirements Document

## 1. Product Identity

**Product Name:** BUDDY

**Product Type:** Local AI-powered Windows desktop agent

**Primary Goal:**

BUDDY is a general-purpose AI desktop agent that understands natural-language instructions and can autonomously interact with Windows and installed applications to accomplish tasks on the user's behalf.

BUDDY is not primarily a WhatsApp automation tool, browser automation tool, or chatbot.

Those are individual application capabilities built on top of a broader **Windows Desktop Automation Platform**.

The long-term product is:

> An AI agent that can understand what the user wants, plan the required actions, operate Windows applications through reliable automation mechanisms, verify the results, and recover or ask for clarification when execution cannot be completed safely.

---

# 2. Product Vision

The long-term vision is to make BUDDY capable of acting as a practical computer-use agent for Windows.

A user should eventually be able to say things such as:

- "Open VS Code and open my Buddy project."
- "Find the PDF I downloaded yesterday and move it to Documents."
- "Open Chrome and search for the latest Python release."
- "Open WhatsApp and send Rahul a message saying I'll be late."
- "Open Spotify and play my workout playlist."
- "Open File Explorer and create a folder called Projects."
- "Open the terminal and run the tests for my project."
- "Open VS Code, inspect the failing test, and fix it."
- "Open Chrome, download this file, and put it in my Downloads folder."
- "Close Spotify and open Discord."
- "Find the application that is currently using the most CPU."
- "Open my project, run the application, and tell me whether it started successfully."

The specific applications will change over time.

The underlying automation platform must therefore be designed to support new applications without redesigning the entire agent.

---

# 3. Core Product Principle

BUDDY separates **intent and reasoning** from **computer interaction**.

The AI determines:

> WHAT should happen.

The automation system determines:

> HOW it should happen reliably.

For example:

User:

> "Open VS Code and open my Buddy project."

The AI should produce an intent/action such as:

```text
application = VS Code
action = open_project
target = C:\Users\kvred\projects\ai-assistant
````

The AI should NOT need to reason about:

* HWND values
* UI Automation tree traversal
* screen coordinates
* mouse movement
* Windows desktop handles
* foreground-window APIs
* keyboard scan codes

Those belong to the automation layer.

---

# 4. Product Architecture at a High Level

```text
USER
  │
  ▼
EXECUTIVE AGENT
  │
  │ intent understanding
  │ planning
  │ task decomposition
  ▼
AI GATEWAY
  │
  │ model selection/fallback
  ▼
PERMISSION ENGINE
  │
  │ risk evaluation
  ▼
DESKTOP AUTOMATION ROUTER
  │
  ├── Native APIs
  ├── Windows UI Automation
  ├── Application-specific automation
  ├── Keyboard/mouse semantic automation
  └── Vision fallback
  │
  ▼
APPLICATION CAPABILITY
  │
  ├── Generic Windows
  ├── Browser
  ├── WhatsApp
  ├── VS Code
  ├── Explorer
  ├── Terminal
  ├── Spotify
  └── Future applications
  │
  ▼
VERIFICATION ENGINE
  │
  ▼
ACTION RESULT
  │
  ▼
EXECUTIVE AGENT
```

---

# 5. Target User

The primary target user is a technically capable Windows user who wants an AI assistant that can actually operate their computer rather than merely provide text responses.

The system should prioritize:

* practical desktop productivity
* developer workflows
* application control
* file management
* browser interaction
* communication workflows
* terminal workflows
* repetitive desktop tasks
* multi-step automation

The system should remain extensible beyond developer workflows.

---

# 6. Core Capabilities

## 6.1 Natural Language Understanding

BUDDY must accept natural-language instructions through supported input channels.

Examples:

```text
"Open Chrome."

"Open VS Code."

"Search YouTube for Python tutorials."

"Send Rahul a WhatsApp message."

"Create a folder called Projects."

"Run the tests."

"Open my Buddy project in VS Code."
```

The user should not need to know the internal automation system.

---

# 7. Executive Agent

The Executive Agent is responsible for understanding and planning user requests.

Responsibilities:

* interpret user intent
* identify applications involved
* identify targets
* decompose multi-step tasks
* select appropriate capabilities
* generate structured actions
* maintain task context
* react to execution results
* decide when additional reasoning is required
* request clarification when the instruction is ambiguous
* avoid inventing missing information

The Executive Agent should not directly manipulate the Windows desktop.

It delegates execution to the automation architecture.

---

# 8. AI Gateway

BUDDY uses a centralized AI Gateway rather than allowing individual subsystems to independently select models.

The long-term model architecture is:

```text
Primary:
Qwen2.5-VL-7B-int4
        │
        ▼
Local OpenVINO GPU execution

Fallback:
Gemini

Fallback:
OpenRouter
```

The local model should be loaded once and remain resident when possible.

The gateway provides a common interface for:

* reasoning
* vision
* planning
* action interpretation
* structured outputs

The rest of BUDDY should not need to know which provider produced a response.

---

# 9. Windows Desktop Automation Platform

This is the core technical foundation of BUDDY.

The platform must provide reusable automation primitives that work across applications wherever Windows exposes sufficient control.

## Generic Windows operations

The platform should eventually support:

### Application operations

* discover installed applications
* identify application executables
* identify packaged Windows applications
* launch applications
* close applications
* restart applications
* determine whether an application is running

### Window operations

* enumerate windows
* identify application windows
* identify window titles
* identify window classes
* focus windows
* bring windows to foreground
* minimize windows
* maximize windows
* restore windows
* close windows
* manage multiple windows

### UI operations

* inspect UI elements
* locate controls
* identify buttons
* identify text fields
* identify lists
* identify menus
* identify dialogs
* identify checkboxes
* identify radio buttons
* identify tabs
* identify tree views
* read accessible text
* click controls
* type text
* select items
* scroll
* expand/collapse controls
* invoke menus
* use keyboard shortcuts

### State operations

* wait for an element
* wait for a window
* wait for application startup
* detect UI state
* detect changes after actions
* verify expected results

---

# 10. Automation Strategy

BUDDY should use the most deterministic available mechanism.

Preferred hierarchy:

```text
1. Native application/API interface
          ↓
2. Windows UI Automation / accessibility
          ↓
3. Application-specific deterministic automation
          ↓
4. Semantic keyboard/mouse automation
          ↓
5. Vision-based automation
```

The system should not immediately resort to screenshots and coordinate clicking when structured automation is available.

The goal is:

```text
Fast
+
Deterministic
+
Observable
+
Verifiable
```

---

# 11. Desktop Automation Router

The DesktopAutomationRouter is responsible for determining how an action should actually be executed.

The Executive Agent provides something conceptually similar to:

```text
Action:
    application: VS Code
    operation: open_project
    target: C:\Users\kvred\projects\ai-assistant
```

The router determines the appropriate execution mechanism.

For example:

```text
VSCodeCapability
        ↓
Native VS Code mechanism
        ↓
Windows UI Automation
        ↓
Keyboard/mouse
        ↓
Vision fallback
```

The Executive Agent should not need to know which level was used.

---

# 12. Application Capability Architecture

BUDDY must support both generic and specialized capabilities.

## 12.1 Generic Windows Capability

Provides operations applicable to many applications.

Examples:

```text
launch_app
close_app
focus_window
find_window
click_control
type_text
read_text
select_item
scroll
press_key
hotkey
open_menu
wait_for_element
wait_for_window
verify_state
```

This is the foundation of application automation.

---

## 12.2 Application-Specific Capabilities

Specialized capabilities provide higher-level operations when an application requires or benefits from domain-specific behavior.

Examples:

```text
BrowserCapability

WhatsAppCapability

VSCodeCapability

ExplorerCapability

TerminalCapability

SpotifyCapability
```

Future applications should be able to register additional capabilities without modifying the core Executive Agent.

---

# 13. Browser Capability

Browser automation is one application capability built on the general automation architecture.

Potential operations include:

```text
open_browser
navigate
search
open_url
open_tab
close_tab
switch_tab
read_page
click_element
type_into_field
download_file
verify_navigation
```

Browser automation should prefer deterministic browser mechanisms where available.

Vision should be a fallback rather than the default.

---

# 14. WhatsApp Capability

WhatsApp is another application capability.

The long-term design must not depend on a local contacts database for resolving names.

For a request such as:

```text
"Send Harshith a message saying I'll reach home in 10 minutes."
```

The system should:

```text
Open/launch WhatsApp
        ↓
Focus WhatsApp
        ↓
Use WhatsApp's search UI
        ↓
Search for "Harshith"
        ↓
Resolve the result from WhatsApp itself
        ↓
Open the intended conversation
        ↓
Type the message
        ↓
Send the message
        ↓
Verify submission
```

The system must not:

```text
User name
    ↓
contacts.db
    ↓
stored phone number
    ↓
whatsapp://send?phone=...
```

for name-based resolution.

A phone number explicitly provided by the user may be handled as a separate input path.

The automation layer must never invent or select an arbitrary stored number for a contact.

---

# 15. Application Discovery

The long-term system should be capable of discovering applications installed on Windows.

Potential discovery sources include:

* Windows application registration
* Start Menu entries
* packaged application metadata
* executable discovery
* known application registries
* application-specific metadata

Application discovery should produce structured information that can be consumed by the automation layer.

Example:

```text
Application:
    name: Visual Studio Code
    executable: Code.exe
    type: desktop
    installed: true
    running: false
```

---

# 16. Application Capability Registry

BUDDY should maintain a registry of available capabilities.

Conceptually:

```text
CapabilityRegistry
│
├── GenericWindowsCapability
├── BrowserCapability
├── WhatsAppCapability
├── VSCodeCapability
├── ExplorerCapability
├── TerminalCapability
└── FutureCapability
```

Capabilities should expose:

* supported applications
* supported actions
* confidence
* execution methods
* verification methods
* risk classification
* fallback options

The router can then select the most appropriate capability.

---

# 17. Action Model

All executable operations should eventually use a structured action model.

Conceptually:

```text
Action
├── action_id
├── application
├── capability
├── operation
├── target
├── arguments
├── risk_level
├── verification_policy
├── timeout
└── retry_policy
```

Example:

```text
application:
    WhatsApp

operation:
    send_message

target:
    Harshith

arguments:
    message = "I'll reach home in 10 minutes."

verification_policy:
    require_submission_confirmation
```

The exact implementation may evolve, but the system must maintain a clear boundary between intent and execution.

---

# 18. Permission and Safety Model

BUDDY must not treat all desktop actions equally.

The Permission Engine evaluates actions centrally.

Conceptual levels:

```text
SAFE
CONFIRMATION_REQUIRED
DANGEROUS
```

Examples of potentially safe operations:

```text
Open application
Read visible information
Focus window
Navigate UI
Search
Open a local file
```

Examples that may require elevated handling:

```text
Send external communication
Delete important files
Execute potentially destructive commands
Change security settings
Make purchases
Perform irreversible operations
Bulk actions
```

The exact risk classification must be centralized and configurable.

---

# 19. Confirmation Policy

BUDDY should not ask the user for confirmation for every action.

This would make an autonomous assistant impractical.

If the user explicitly instructs BUDDY to perform an ordinary low-risk action, BUDDY should execute it without unnecessary confirmation.

Clarification or confirmation should occur when:

* the target is ambiguous
* the action is potentially dangerous
* the requested operation is irreversible
* the action has significant external impact
* required information is missing
* the system cannot confidently determine the intended target
* policy requires confirmation

For example:

```text
"Send Rahul this message."
```

If multiple Rahul results exist and the system cannot distinguish them:

```text
Ask user to clarify.
```

It must not randomly choose one.

---

# 20. Verification Engine

Execution success must not simply mean:

```text
"the automation command ran without throwing an exception."
```

BUDDY needs a verification layer.

Verification should determine whether the intended state was actually reached.

Examples:

```text
launch Chrome
    ↓
verify Chrome window exists

open VS Code
    ↓
verify VS Code window exists

open project
    ↓
verify expected project/workspace state

send WhatsApp message
    ↓
verify message submission in UI

create folder
    ↓
verify folder exists

download file
    ↓
verify file exists
```

---

# 21. Action Result Semantics

Every execution should return a structured result.

Conceptually:

```text
ActionResult
├── success
├── verified
├── verification_status
├── failure_reason
├── application
├── operation
├── execution_method
├── evidence
└── recovery_information
```

Important distinction:

```text
Execution succeeded
```

is not automatically:

```text
Outcome verified
```

For example:

```text
success = true
verified = false
verification_status = UNAVAILABLE
```

means the automation operation completed but the system could not verify the final state.

That must not automatically be converted into an action failure.

---

# 22. Failure Handling

BUDDY must distinguish between different failure classes.

Examples:

```text
APPLICATION_NOT_FOUND
APPLICATION_NOT_INSTALLED
APPLICATION_LAUNCH_FAILED
WINDOW_NOT_FOUND
WINDOW_FOCUS_FAILED
CONTROL_NOT_FOUND
TARGET_AMBIGUOUS
ACTION_TIMEOUT
PERMISSION_DENIED
VERIFICATION_FAILED
VERIFICATION_UNAVAILABLE
AUTOMATION_UNSUPPORTED
VISION_REQUIRED
VISION_FAILED
USER_CLARIFICATION_REQUIRED
```

Failure information should be actionable.

The Executive Agent may then:

```text
retry
        OR
use another automation mechanism
        OR
use a fallback capability
        OR
ask the user
        OR
report failure
```

---

# 23. Multi-Step Task Execution

BUDDY must eventually support multi-step tasks.

Example:

> "Open VS Code, open my Buddy project, run the tests, and tell me if they pass."

Possible plan:

```text
1. Launch VS Code
2. Focus VS Code
3. Open project
4. Verify project opened
5. Open integrated terminal
6. Run tests
7. Wait for completion
8. Read result
9. Determine test status
10. Report result
```

Each step should produce an ActionResult.

The Executive Agent should use those results to determine the next step.

---

# 24. Autonomous Recovery

When execution fails, BUDDY should not immediately give up.

Example:

```text
Attempt:
Windows UI Automation

Result:
control unavailable

Fallback:
application-specific automation

Result:
failed

Fallback:
vision

Result:
successful

Verify:
success
```

Recovery should be bounded.

BUDDY must avoid infinite retries or uncontrolled action loops.

---

# 25. Vision as a Fallback

Vision is important but should not become the default automation mechanism.

Vision is appropriate when:

* accessibility information is unavailable
* UI Automation cannot identify the control
* the application renders custom UI
* structured automation is unavailable
* the application exposes insufficient metadata

Vision should provide visual understanding while the automation layer remains responsible for actual execution and verification.

---

# 26. Reliability Requirements

BUDDY must prioritize:

### Determinism

Prefer stable selectors, APIs, accessibility properties, window identifiers, and semantic controls over coordinates.

### Observability

Every important action should produce useful logs.

### Verification

Actions should be verified whenever meaningful verification is possible.

### Bounded execution

Every action must have timeouts.

### Safe retries

Retries must not duplicate dangerous or non-idempotent operations.

### Idempotency awareness

The system must distinguish actions that can safely be repeated from actions that cannot.

For example:

```text
Focus window
    → generally repeatable

Open application
    → generally repeatable

Send message
    → NOT safely repeatable
```

The automation layer must account for this.

---

# 27. Logging and Diagnostics

BUDDY should provide structured logs for:

```text
intent received
plan created
permission evaluated
capability selected
automation method selected
action started
action completed
verification started
verification result
fallback selected
retry performed
final result
```

Logs should make it possible to understand:

> Why did BUDDY perform this action?

and:

> Why did BUDDY decide that the action succeeded or failed?

---

# 28. Performance Requirements

The system should minimize unnecessary latency.

Priority:

```text
Native API
    ↓
UI Automation
    ↓
Application-specific deterministic automation
    ↓
Keyboard/mouse
    ↓
Vision
```

The AI should not be invoked for every trivial desktop operation if deterministic automation can perform the operation directly.

For example:

```text
"Open Chrome"
```

should not require a vision model to locate the Chrome icon.

The system should use the appropriate deterministic mechanism.

---

# 29. Extensibility Requirements

Adding a new application should not require rewriting:

* Executive Agent
* AI Gateway
* Permission Engine
* Action Executor
* Verification Engine
* Desktop Automation Router

Instead, the system should allow a new capability to be registered.

Example:

```text
NewApplicationCapability
        ↓
Capability Registry
        ↓
DesktopAutomationRouter
```

This is critical to BUDDY's long-term scalability.

---

# 30. Security Requirements

BUDDY is a local desktop agent with potentially significant computer control.

Therefore:

* permissions must be centralized
* dangerous actions must not bypass the Permission Engine
* applications must not independently implement conflicting permission logic
* action execution must be auditable
* external side effects must be identifiable
* ambiguous targets must not be guessed
* secrets should not be exposed unnecessarily
* credentials should not be stored in plain text
* destructive actions require stronger controls
* arbitrary commands must not be executed solely because an application requested them
* the AI must not be allowed to silently bypass safety controls

---

# 31. Current Application Capability Priorities

The initial capability ecosystem is expected to include:

```text
P0
├── Generic Windows Automation
├── Browser
└── WhatsApp

P1
├── VS Code
├── File Explorer
└── Terminal

P2
├── Spotify
├── Additional productivity applications
└── Additional communication applications

Future
└── User-requested applications
```

These priorities do not change the underlying architecture.

---

# 32. Current Project Status

The current implementation already contains significant infrastructure around:

* Executive Agent
* AI Gateway
* Permission Engine
* Browser automation
* WhatsApp automation
* Windows window discovery
* WhatsApp window focusing
* action execution
* verification
* fallback handling
* automated regression testing

A current regression baseline reported during development is:

```text
71 tests passed
0 tests failed
```

However, this test result does **not** mean the full long-term BUDDY architecture is complete.

The existing test coverage is heavily concentrated around currently implemented functionality, especially browser and WhatsApp execution.

Generic Windows automation remains a major architectural expansion area.

---

# 33. Important Architecture Corrections

The long-term design must avoid treating currently implemented shortcuts as permanent architecture.

In particular:

### Contact databases

WhatsApp name resolution must not depend on:

```text
contacts.db
contacts.py
```

for selecting a WhatsApp recipient by name.

WhatsApp itself should be the source of truth for WhatsApp UI-based name resolution.

### Stored phone numbers

BUDDY must not invent or select arbitrary stored phone numbers for a contact name.

### Coordinate-first automation

Screen coordinates must not be the primary automation strategy.

### Application-specific hacks

A specialized implementation must not become the foundation of the entire desktop automation system.

### Vision-first automation

Vision should not replace structured Windows automation.

---

# 34. Long-Term Success Definition

BUDDY should eventually make the following interaction possible:

```text
USER:

"Buddy, open my project, run the tests,
and if they fail, investigate the failure."
```

BUDDY should be able to:

```text
Understand request
        ↓
Create plan
        ↓
Open appropriate application
        ↓
Locate project
        ↓
Run tests
        ↓
Observe result
        ↓
If successful:
    report success

If failed:
    inspect failure
        ↓
    reason about next action
        ↓
    perform appropriate investigation
        ↓
    report findings
```

The user should not need to manually translate the request into clicks, coordinates, keyboard commands, or application-specific procedures.

That is the fundamental purpose of BUDDY.

---

# 35. Non-Goals

BUDDY is not intended to become:

* a generic chatbot with no computer control
* a collection of unrelated automation scripts
* a collection of hardcoded coordinate macros
* a WhatsApp-only bot
* a browser-only automation tool
* an application-specific automation framework
* a system that blindly executes every AI-generated action
* a system that claims success without verification

---

# 36. Product North Star

The ultimate objective is:

> **BUDDY should be able to understand a user's computer task, determine the applications and actions required, execute those actions through the most reliable available Windows automation mechanism, verify the resulting state, recover when possible, and involve the user only when ambiguity, risk, or missing information genuinely requires human input.**

Everything else in the architecture should support this goal.

```