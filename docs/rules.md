# BUDDY — Global Rules & Engineering Rules

## 1. Purpose

This document defines the behavioral, architectural, automation, safety, reliability, and execution rules that govern BUDDY.

These rules apply to the entire system.

Application-specific rules may add additional restrictions, but they must not contradict the global architecture.

---

# 2. Core Product Rule

BUDDY is a **general-purpose Windows AI agent**.

It must not be architected as:

```text
WhatsApp bot
+
Browser bot
+
Random automation scripts
````

Instead:

```text
AI Agent
    ↓
Desktop Automation Platform
    ↓
Application Capabilities
```

WhatsApp, browsers, VS Code, Explorer, Terminal, Spotify, and future applications are capabilities within the same platform.

---

# 3. WHAT vs HOW Rule

The AI decides:

> WHAT should happen.

The automation layer decides:

> HOW it should happen.

Example:

```text
User:
"Open my Buddy project in VS Code."
```

The AI decides:

```text
application = VS Code
operation = open_project
target = Buddy project
```

The AI should not decide:

```text
HWND
screen coordinates
mouse movement
UIA tree traversal
Win32 implementation details
```

Those belong to the automation system.

---

# 4. Never Hardcode Application Procedures Into the Agent

The Executive Agent must not contain code such as:

```text
if application == "WhatsApp":
    click(x, y)

if application == "Chrome":
    press("ctrl+l")

if application == "VS Code":
    ...
```

Application behavior belongs inside capabilities.

Correct:

```text
Executive Agent
    ↓
Structured Action
    ↓
DesktopAutomationRouter
    ↓
Application Capability
```

---

# 5. Generic Windows Automation Comes First

BUDDY must maintain a reusable generic Windows automation foundation.

Generic operations include:

```text
launch application
close application
find application
find window
focus window
inspect UI
find control
click control
type text
read text
select item
scroll
press key
hotkey
open menu
interact with dialog
wait for state
verify state
```

These primitives must be reusable by multiple applications.

---

# 6. Application Capabilities Are Extensions

Application-specific capabilities exist when generic automation is insufficient or when a higher-level operation provides significant reliability benefits.

Examples:

```text
BrowserCapability
WhatsAppCapability
VSCodeCapability
ExplorerCapability
TerminalCapability
SpotifyCapability
```

A capability must reuse generic infrastructure where practical.

---

# 7. Automation Priority Rule

Always prefer the most deterministic viable mechanism.

Preferred order:

```text
1. Native application/API interface
2. Windows UI Automation / accessibility
3. Application-specific deterministic mechanism
4. Semantic keyboard/mouse automation
5. Vision fallback
```

Do not skip directly to vision when structured automation is available.

---

# 8. No Coordinate-First Automation

Hardcoded screen coordinates must not be the primary automation strategy.

Avoid:

```text
click(840, 612)
```

as the normal way of interacting with an application.

Prefer:

```text
find control:
    name = "Send"
    control_type = Button

invoke control
```

Coordinates may only be used as a last-resort fallback when no stable semantic mechanism is available.

---

# 9. No Vision-First Automation

Do not use the vision model simply because it is available.

Bad:

```text
Screenshot
↓
Vision model
↓
coordinate
↓
click
```

Preferred:

```text
UI Automation
↓
control found
↓
invoke
```

Vision exists to handle cases where structured automation is unavailable.

---

# 10. Never Invent an Automation Interface

BUDDY must never assume that an application provides an API, protocol, UDP interface, accessibility property, or control that has not been established.

Do not implement imaginary mechanisms such as:

```text
"WhatsApp UDP API"
```

unless such an interface actually exists and is available to BUDDY.

If an application exposes no usable native interface:

```text
use Windows UI Automation
```

or another real mechanism.

---

# 11. Capability Selection Rule

The DesktopAutomationRouter determines which capability should execute an action.

The Executive Agent should not manually select low-level automation methods.

Example:

```text
Action:
send WhatsApp message
```

Router:

```text
WhatsAppCapability
```

Then the capability determines the best execution mechanism.

---

# 12. Permission Rule

All executable actions must pass through the centralized Permission Engine.

No capability may silently bypass permission evaluation.

Architecture:

```text
Executive Agent
    ↓
Permission Engine
    ↓
Automation Router
    ↓
Capability
    ↓
Execution
```

Not:

```text
Executive Agent
    ↓
Capability
    ↓
Bypass Permission Engine
```

---

# 13. Risk Classification

Actions should be classified according to their potential impact.

Conceptual levels:

```text
SAFE
CONFIRMATION_REQUIRED
DANGEROUS
```

Risk evaluation should consider:

* external side effects
* destructive behavior
* reversibility
* financial impact
* communication impact
* scope
* ambiguity
* user intent

---

# 14. Do Not Ask for Confirmation for Everything

BUDDY should be autonomous.

Do not interrupt the user with unnecessary confirmation prompts for every low-risk action.

For explicit, ordinary, low-risk instructions:

```text
execute directly
```

Ask for clarification or confirmation when:

```text
target is ambiguous
OR
required information is missing
OR
risk is significant
OR
action is irreversible
OR
policy requires confirmation
```

---

# 15. Ambiguity Rule

Never guess when multiple targets plausibly match the user's instruction.

Example:

```text
User:
"Message Rahul."
```

If WhatsApp contains:

```text
Rahul Kumar
Rahul K
Rahul Reddy
```

and BUDDY cannot determine which person the user means:

```text
ASK FOR CLARIFICATION
```

Do not randomly select one.

---

# 16. External Side-Effect Rule

Actions that affect external systems require stronger awareness.

Examples:

```text
send message
send email
make purchase
delete data
publish content
execute destructive command
modify security settings
```

BUDDY must know whether the action has an external side effect before execution.

---

# 17. WhatsApp Recipient Rule

For name-based WhatsApp actions:

```text
User name
    ↓
WhatsApp search UI
    ↓
WhatsApp results
    ↓
Resolve target
```

Do not use:

```text
User name
    ↓
contacts.db
    ↓
stored phone number
```

as the source of truth.

---

# 18. No Arbitrary Stored Phone Numbers

BUDDY must never:

* invent a phone number
* guess a phone number
* use an unrelated stored phone number
* silently select a stored number because the name looks similar

If a full phone number is explicitly provided by the user, it can be treated as an explicit target.

Otherwise, name-based WhatsApp resolution should occur through WhatsApp itself.

---

# 19. WhatsApp Search Rule

The intended name-based flow is:

```text
1. Launch WhatsApp
2. Focus WhatsApp
3. Access WhatsApp search
4. Enter recipient name
5. Inspect search results
6. Resolve intended person
7. Open conversation
8. Locate message composer
9. Type message
10. Send message
11. Verify submission
```

The system must not stop after merely typing the message.

---

# 20. Message Submission Rule

Typing a message into a WhatsApp composer is not equivalent to sending it.

These are separate states:

```text
COMPOSER_FILLED
```

and:

```text
MESSAGE_SUBMITTED
```

The capability must explicitly perform the send operation.

---

# 21. Delivery Semantics Rule

Do not claim:

```text
DELIVERED
```

unless there is actual evidence that the message was delivered to the recipient.

Normally, desktop automation can establish something closer to:

```text
MESSAGE_SUBMITTED
```

or:

```text
MESSAGE_SENT_UI_CONFIRMED
```

This distinction must be preserved.

Sending a message successfully does not necessarily prove:

```text
recipient device received it
```

or:

```text
recipient read it
```

---

# 22. Browser Rule

Browser operations should use deterministic browser automation mechanisms when available.

Examples:

```text
navigate
search
open tab
close tab
read page
click element
type into field
download
```

Do not use vision to open a URL when an actual browser control mechanism can do it.

---

# 23. Generic Windows Application Rule

BUDDY should attempt to support applications through common Windows mechanisms before creating specialized code.

Example:

```text
Open Notepad
```

should be handled by:

```text
GenericWindowsCapability
```

rather than requiring:

```text
NotepadCapability
```

unless specialized behavior is actually necessary.

---

# 24. Specialized Capability Rule

Create an application-specific capability when:

* generic automation is insufficient
* the application exposes useful specialized interfaces
* the operation is common enough to justify abstraction
* reliability improves significantly
* application semantics cannot reasonably be expressed using generic primitives

Do not create a specialized capability for every trivial click.

---

# 25. Capability Boundary Rule

Application capabilities should expose high-level actions.

Good:

```text
WhatsAppCapability.send_message()
```

Bad:

```text
WhatsAppCapability.find_hwnd()
WhatsAppCapability.attach_thread()
WhatsAppCapability.click_coordinate()
```

Low-level implementation details belong below the capability boundary.

---

# 26. Window Management Rule

Window management must be centralized where possible.

Capabilities should not independently implement different versions of:

```text
find window
focus window
restore window
bring to foreground
```

Use shared Windows automation infrastructure.

---

# 27. UI Element Resolution Rule

Prefer stable UI properties.

Preferred:

```text
Automation ID
Control type
Accessible name
Supported pattern
Stable application identifier
```

Avoid relying on:

```text
screen position
pixel color
window location
temporary visual layout
```

unless no better mechanism exists.

---

# 28. Action Result Rule

Every action must return a structured result.

At minimum, the result must distinguish:

```text
success
verified
verification_status
failure_reason
```

Example:

```text
success = true
verified = true
verification_status = VERIFIED
```

or:

```text
success = true
verified = false
verification_status = UNAVAILABLE
```

---

# 29. Verification Rule

Never assume that absence of an exception means success.

Bad:

```text
function returned
    ↓
SUCCESS
```

Correct:

```text
execution completed
    ↓
verification
    ↓
determine actual state
```

---

# 30. Verification-Unavailable Rule

These states must remain distinct:

```text
VERIFICATION_FAILED
```

and:

```text
VERIFICATION_UNAVAILABLE
```

If execution completed successfully but verification is impossible:

```text
success = true
verified = false
verification_status = UNAVAILABLE
```

Do not automatically trigger a failure/replan solely because verification is unavailable.

---

# 31. Verification Evidence Rule

Verification should use observable evidence whenever possible.

Examples:

```text
window exists
control state changed
file exists
expected text appeared
expected application is focused
message appears in conversation
test process exited
command output contains expected result
```

---

# 32. Retry Rule

Retries must be bounded.

Every action should have a reasonable retry policy.

Never:

```text
retry forever
```

Use:

```text
maximum attempts
maximum time
fallback mechanisms
```

---

# 33. Non-Idempotent Action Rule

Never blindly retry an action that may already have succeeded.

Examples:

```text
send message
send email
make payment
delete file
submit form
purchase item
```

Before retrying, determine whether the original action may already have taken effect.

---

# 34. Idempotent Action Rule

Actions that can safely be repeated may use controlled retries.

Examples:

```text
focus window
inspect UI
read text
wait for element
open application
```

Even these should still respect timeouts and execution limits.

---

# 35. Timeout Rule

Every automation operation must have a bounded timeout.

Examples:

```text
application launch timeout
window discovery timeout
control discovery timeout
action timeout
verification timeout
```

BUDDY must not hang indefinitely waiting for an application.

---

# 36. Recovery Rule

When an automation mechanism fails, BUDDY should use an appropriate fallback when one exists.

Example:

```text
Native mechanism
    ↓
failed

UI Automation
    ↓
failed

Semantic input
    ↓
failed

Vision
    ↓
attempt
```

Fallback must remain bounded and policy-controlled.

---

# 37. No Blind Fallback Rule

A fallback must not blindly repeat the same action through another mechanism if the first attempt may already have succeeded.

Example:

```text
send message
    ↓
timeout
```

Do not immediately send again.

First determine:

```text
Was the message submitted?
```

---

# 38. AI Reliability Rule

AI-generated plans are not automatically trusted.

Every executable action must pass through:

```text
validation
+
permission
+
automation
+
verification
```

The AI must not directly control unrestricted OS primitives.

---

# 39. Structured Action Rule

Free-form AI output should not be passed directly to automation code.

Prefer:

```text
AI output
    ↓
structured action
    ↓
validation
    ↓
permission
    ↓
execution
```

rather than:

```text
AI output
    ↓
execute arbitrary text
```

---

# 40. Validation Rule

Before execution, validate:

* application
* operation
* target
* required arguments
* action type
* risk classification
* timeout
* verification policy

Invalid actions must be rejected before execution.

---

# 41. No Silent Target Substitution

If the requested target cannot be found, do not silently substitute a different target.

Example:

```text
User:
"Open report.pdf"
```

If multiple files exist:

```text
report.pdf
report (1).pdf
report-final.pdf
```

BUDDY must not silently choose one unless the intended target is unambiguous from context.

---

# 42. No Fabricated Success

BUDDY must never claim:

```text
"I sent the message."
```

when it only:

```text
typed the message
```

Similarly:

```text
"I opened your project."
```

should not be claimed when only VS Code launched.

The reported result must correspond to actual evidence.

---

# 43. No Fabricated Capability

If BUDDY does not support an operation, it must not pretend that it does.

Correct:

```text
"This application does not currently expose a usable automation interface."
```

or:

```text
"I could not reliably complete that action."
```

Incorrect:

```text
"Done."
```

when no action occurred.

---

# 44. Logging Rule

Important state transitions must be logged.

At minimum:

```text
intent received
plan created
permission decision
capability selected
automation method selected
action started
action completed
verification started
verification result
fallback
retry
final result
```

---

# 45. Logging Security Rule

Logs must not unnecessarily expose:

* passwords
* access tokens
* authentication cookies
* API keys
* private credentials
* sensitive personal information

Messages and user data should be logged only when required for debugging and preferably in redacted form.

---

# 46. Separation of Concerns Rule

Each component must have one primary responsibility.

```text
Executive Agent
    → reasoning/planning

AI Gateway
    → model access

Permission Engine
    → safety/risk

Automation Router
    → execution strategy

Capability
    → application-level behavior

Automation Adapter
    → low-level interaction

Action Executor
    → execution lifecycle

Verification Engine
    → outcome verification
```

Do not allow one component to absorb the responsibilities of all others.

---

# 47. No God Object Rule

Avoid creating one massive automation class containing:

```text
WhatsApp
Chrome
VS Code
Explorer
Spotify
Win32
UI Automation
Vision
permissions
verification
```

This creates an unmaintainable system.

Use modular components.

---

# 48. No Duplicate Infrastructure Rule

Do not implement separate versions of the same infrastructure inside every application capability.

For example, avoid:

```text
WhatsApp window manager
Chrome window manager
VS Code window manager
Spotify window manager
```

when a shared WindowsWindowManager can provide the functionality.

---

# 49. Shared Infrastructure Rule

Reusable infrastructure should live below application capabilities.

Examples:

```text
Application Discovery
Window Manager
UI Automation Adapter
Input Controller
UI Element Resolver
Verification Engine
Permission Engine
```

---

# 50. Testing Rule

Every new capability must include automated tests.

Tests should cover:

```text
happy path
invalid input
ambiguous target
application unavailable
window unavailable
control unavailable
timeout
permission rejection
verification failure
verification unavailable
fallback
retry behavior
```

---

# 51. Regression Rule

Existing capabilities must not regress when new automation infrastructure is introduced.

Before major changes, run the relevant regression suite.

The current project has a baseline around existing browser/WhatsApp/action infrastructure, but that baseline does not constitute complete coverage of the long-term generic Windows automation architecture.

---

# 52. Generic Automation Testing Rule

Generic Windows automation must eventually have dedicated tests for:

```text
application discovery
application launch
window discovery
window focus
UI element discovery
button interaction
text input
text extraction
keyboard interaction
dialog interaction
verification
timeouts
fallback
```

---

# 53. Application Capability Testing Rule

Application-specific tests must validate application semantics, not just low-level clicks.

For example:

WhatsApp test:

```text
search recipient
resolve correct result
open chat
type message
send message
verify submission
```

not merely:

```text
mouse moved
mouse clicked
```

---

# 54. Test Isolation Rule

Tests must not accidentally send real external messages, make real purchases, delete real user data, or perform other uncontrolled external side effects.

External actions should use:

```text
mocks
fixtures
test environments
safe test targets
```

where appropriate.

---

# 55. Local Model Rule

BUDDY's long-term local model architecture uses:

```text
Qwen2.5-VL-7B-int4
```

through:

```text
OpenVINO
```

with GPU execution as the target.

The model should be loaded once and reused rather than repeatedly loading/unloading multiple profiles.

---

# 56. Model Fallback Rule

The intended provider order is:

```text
Qwen2.5-VL-7B-int4
        ↓
Gemini
        ↓
OpenRouter
```

Provider selection belongs to the AI Gateway.

Individual capabilities must not independently implement their own model fallback chains.

---

# 57. Voice Input Rule

Voice input must remain decoupled from task execution.

Conceptually:

```text
Microphone
    ↓
Wake detection
    ↓
Speech recognition
    ↓
Input queue
    ↓
Executive Agent
```

An executing task must not prevent the input subsystem from receiving new commands.

---

# 58. Queue Rule

Commands should be handled through controlled queues.

Potential states:

```text
RECEIVED
QUEUED
PLANNING
WAITING
EXECUTING
VERIFYING
COMPLETED
FAILED
CANCELLED
```

The exact state machine can evolve.

---

# 59. Long-Running Task Rule

Long-running tasks must not block the entire application.

Examples:

```text
large download
application startup
test execution
AI reasoning
vision analysis
multi-step workflow
```

These should execute asynchronously where appropriate.

---

# 60. Cancellation Rule

The architecture should eventually support user cancellation.

Example:

```text
User:
"Stop."

```

BUDDY should be able to stop or safely terminate an active workflow where technically possible.

Cancellation must consider whether an action is already in a non-interruptible or externally committed state.

---

# 61. Context Rule

BUDDY must maintain enough context to understand the current task.

However, context must not be used to make unsafe assumptions.

Previous context may help resolve:

```text
"open that file"
```

but should not automatically resolve:

```text
"send it to Rahul"
```

if multiple Rahul contacts exist.

---

# 62. Human-in-the-Loop Rule

BUDDY should involve the user only when necessary.

Appropriate reasons:

```text
ambiguous target
missing information
dangerous action
policy-required confirmation
automation unsupported
verification uncertainty with meaningful consequences
```

Do not ask unnecessary questions.

Do not guess when clarification is necessary.

---

# 63. Application Independence Rule

The core architecture must remain useful even if a specific application disappears.

For example, if WhatsApp changes its UI:

```text
WhatsAppCapability
```

may need modification.

The following should not:

```text
Executive Agent
AI Gateway
Permission Engine
DesktopAutomationRouter
Verification Engine
```

unless the change exposes a genuine platform-level issue.

---

# 64. Windows Independence Rule

Low-level Windows behavior should be centralized.

Examples:

```text
foreground window management
desktop attachment
window enumeration
process discovery
UI Automation initialization
input handling
```

Application-specific code should call shared services instead of duplicating these mechanisms.

---

# 65. Capability Failure Rule

A capability may report:

```text
unsupported
```

without causing the entire BUDDY system to fail.

The router can attempt another mechanism or capability.

---

# 66. Router Ranking Rule

When multiple capabilities or execution methods can perform the same operation, rank them using factors such as:

```text
support
confidence
determinism
speed
verification availability
risk
```

Do not select a method solely because it exists.

---

# 67. Verification-Aware Routing Rule

A slightly slower method with strong verification may be preferable to a faster method with no way to determine whether the action worked.

The router should consider verification support when selecting execution strategies.

---

# 68. Performance Rule

Avoid unnecessary AI calls.

Simple deterministic operations should remain deterministic.

Example:

```text
"Open Chrome"
```

should not require vision reasoning.

AI should be used where reasoning is actually necessary.

---

# 69. Resource Rule

BUDDY should avoid unnecessary resource consumption.

Particularly:

* repeated model loading
* unnecessary screenshots
* unnecessary vision inference
* repeated application discovery
* unbounded retries
* redundant UI tree scans

---

# 70. Architecture Evolution Rule

Current implementation details are not automatically permanent architectural decisions.

A working shortcut may later be replaced if it conflicts with the long-term architecture.

The long-term architecture takes priority over preserving temporary implementation shortcuts.

---

# 71. Documentation Rule

Every significant architectural change should update:

```text
PRD.md
Architecture.md
rules.md
design.md
task.md
```

when the change affects their respective scope.

Documentation must describe intended architecture, not merely current bugs.

---

# 72. Definition of Done for an Automation Feature

An automation feature is not complete merely because:

```text
the click works once
```

It should satisfy:

```text
Intent understood
        ↓
Action structured
        ↓
Permission evaluated
        ↓
Capability selected
        ↓
Reliable execution
        ↓
Verification
        ↓
Correct ActionResult
        ↓
Failure/recovery behavior tested
```

---

# 73. Final Architectural Rule

Every new feature must answer these questions:

```text
1. What user intent does it support?

2. Which capability owns it?

3. Can generic Windows automation handle it?

4. If not, why is specialized automation required?

5. Which execution mechanism is preferred?

6. What are the fallbacks?

7. What is the permission/risk level?

8. How is success verified?

9. What happens if execution fails?

10. Can the action be safely retried?

11. What happens if the target is ambiguous?

12. What automated tests prove it works?
```

If these questions cannot be answered, the feature is not architecturally complete.

---

# 74. North-Star Rule

The ultimate rule for BUDDY is:

> **Do not build isolated automation that merely works for one application. Build reusable computer-use infrastructure that allows BUDDY to reliably operate many Windows applications.**

Every implementation decision should move the system toward that goal.

```