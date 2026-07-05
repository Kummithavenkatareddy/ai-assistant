# Neural Vision Integration Specification

This document maps out the integration pathways and hooks for the upcoming Neural Vision Subsystem. It defines how visual perception will interface with screen understanding, conversation manager, executive planning, and desktop automation, without modifying any active code.

---

## 1. Visual Perception & Automation Integration

The upcoming neural vision integration will connect screen perception with reactive chat and desktop automation commands.

```mermaid
graph TD
    subgraph Perception [Visual Perception]
        VS[Vision Manager: screen captures]
        SU[Screen Understanding: OCR / element bounding boxes]
    end

    subgraph Orchestration [Cognitive Core]
        CM[Conversation Manager: prompt injection]
        EA[Executive Agent: visual task planning]
    end

    subgraph Execution [Action Execution]
        DA[Desktop Automation: mouse clicks / typing]
        AE[Action Executor: permission validation]
    end

    VS -->|Pipes PIL Image| SU
    SU -->|Injects Structured UI JSON| CM
    SU -->|Provides Target Bounding Box Coordinates| EA
    EA -->|Generates visual click step| AE
    AE -->|Dispatches coordinate arguments| DA
```

### Integration Flow Channels

#### 1. Perception Pipeline (`Vision Manager`)
* Responsible for taking screenshot frames from the OS (primary monitor, active window, or region box).
* Compresses and converts frames to base64 for API transmission, or feeds PIL images directly to local models.

#### 2. Screen Understanding
* Translates raw pixel buffers into a structured JSON mapping:
  - Identifies foreground UI elements (buttons, fields, forms).
  - Performs OCR to extract error messages, console traces, or headers.
  - Generates a text-based layout summary describing the active screen state.

#### 3. Context Injection (`Conversation Manager`)
* Periodically fetches screen context via `VisionManager.get_screen_context()`.
* Injects screen structure logs (active file text, console errors, page layout) directly into the `SYSTEM_PROMPT` template so Buddy can chat about what the user is looking at.

#### 4. Goal Planning (`Executive Agent`)
* Uses visual error feedback (e.g. standard errors parsed via vision) during `_replan_on_failure` sequences.
* Compiles planning tasks that reference visual targets (e.g., *"click on the VS Code run button"*).

#### 5. Desktop Automation
* Translates bounding box percentages or target labels returned by screen understanding into concrete screen coordinates.
* Uses PyAutoGUI or win32api to click, drag, or type on specific UI elements.

---

## 2. Code Modification Impact Map

To support full visual perception and desktop automation, the following codebase files will require modifications:

### 1. `core/conversation_manager.py`
* **Modification**: Enhance `get_llm_context()` to merge more granular layout records (e.g. lists of visible UI buttons and form fields) into prompt inputs.
* **Impact**: Improves chat contextual awareness.

### 2. `core/executive_agent.py`
* **Modification**: Modify `_plan_goal()` to analyze active screen layouts when resolving goals like *"continue my work"* or *"fix this code syntax error"*.
* **Impact**: Permits vision-driven planning.

### 3. `services/action_executor.py`
* **Modification**: Register new action handlers for visual automation (e.g. `mouse_click`, `keyboard_type_at`, `drag_element`).
* **Impact**: Routes compound click instructions to OS wrappers.

### 4. `actions/vision_actions.py`
* **Modification**: Add execution logic mapping text labels to screen bounding boxes using OCR, and dispatch clicks to coordinates.
* **Impact**: Core module for visual-target resolution.

### 5. `core/desktop_context_manager.py`
* **Modification**: Append layout descriptions and visual metrics directly to the polled context.
* **Impact**: Automates background screen polling schedules.

### 6. `ws/server.py`
* **Modification**: Add WebSocket endpoints to allow the frontend client to transmit manual click coordinate bounding boxes or coordinate scales.
* **Impact**: Synchronizes mouse clicks over local sockets.
