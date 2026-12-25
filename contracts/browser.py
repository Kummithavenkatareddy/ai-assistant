"""
Canonical Browser Automation Contracts for Sam Phase C Extension.

Defines dependency-neutral contracts for:
- BrowserActionType
- SemanticElement
- SemanticDOM
- BrowserAction
- BrowserActionResult
- BrowserTaskState
- BrowserTaskResult
"""

from __future__ import annotations

import re
import time
from enum import Enum
from typing import Dict, List, Optional, Any, Union, Tuple
from dataclasses import dataclass, field, asdict


class BrowserActionType(str, Enum):
    """Supported generic browser interaction operations."""
    NAVIGATE = "navigate"
    INSPECT = "inspect"
    CLICK = "click"
    TYPE = "type"
    FILL = "fill"
    SELECT = "select"
    CHECK = "check"
    UNCHECK = "uncheck"
    SCROLL = "scroll"
    PRESS_KEY = "press_key"
    PRESS = "press"
    WAIT = "wait"
    WAIT_FOR = "wait_for"
    EXTRACT = "extract"
    SCREENSHOT = "screenshot"
    REFRESH = "refresh"
    GO_BACK = "go_back"
    SWITCH_TAB = "switch_tab"
    SUBMIT = "submit"
    REQUEST_USER = "request_user"
    COMPLETE = "complete"
    HOVER = "hover"
    CLEAR = "clear"
    FOCUS = "focus"
    UPLOAD = "upload"

    @classmethod
    def from_str(cls, val: Union[str, "BrowserActionType"]) -> "BrowserActionType":
        if isinstance(val, cls):
            return val
        s = str(val).strip().lower()
        if s == "fill":
            return cls.FILL
        if s == "press":
            return cls.PRESS
        for member in cls:
            if member.value == s or member.name.lower() == s:
                return member
        raise ValueError(f"Unknown BrowserActionType: '{val}'")


@dataclass
class BrowserTimeouts:
    """Configured timeouts separating observation, action, navigation, and goal lifecycles."""
    dom_observation_s: float = 3.0
    action_s: float = 10.0
    navigation_s: float = 25.0
    dynamic_ui_wait_s: float = 30.0
    overall_goal_s: float = 180.0


class FieldLifecycleState(str, Enum):
    """Explicit semantic interaction lifecycle state for dynamic form/widget controls."""
    DISCOVERED = "DISCOVERED"
    ACTIVATED = "ACTIVATED"
    TEXT_ENTERED_UNCOMMITTED = "TEXT_ENTERED_UNCOMMITTED"
    PENDING_SUGGESTIONS = "PENDING_SUGGESTIONS"
    OPTIONS_AVAILABLE = "OPTIONS_AVAILABLE"
    SELECTED_AWAITING_VERIFICATION = "SELECTED_AWAITING_VERIFICATION"
    VERIFIED_COMMITTED = "VERIFIED_COMMITTED"
    INVALIDATED = "INVALIDATED"
    UNAVAILABLE_OR_ERROR = "UNAVAILABLE_OR_ERROR"


class ActionSafetyClass(str, Enum):
    """Deterministic action retry-safety classification for P1-B execution policies."""
    IDEMPOTENT = "idempotent"
    REVERSIBLE = "reversible"
    DUPLICATE_RISK = "duplicate_risk"
    IRREVERSIBLE = "irreversible"


class InterruptionCategory(str, Enum):
    """Classification of dialogs, overlays, banners, and unexpected page interruptions."""
    NONE = "none"
    SAFE_TO_DISMISS = "safe_to_dismiss"
    TASK_REQUIRED = "task_required"
    CONSEQUENTIAL = "consequential"
    AUTH_REQUIRED = "auth_required"
    CAPTCHA_REQUIRED = "captcha_required"
    SECURITY_SENSITIVE = "security_sensitive"
    UNRECOGNIZED = "unrecognized"


class TaskOutcomeClass(str, Enum):
    """Distinct task-level outcome classifications separating safety handling from goal fulfillment (P1-D2 §4)."""
    GOAL_FULFILLED = "goal_fulfilled"
    ACTION_VERIFIED = "action_verified"
    SAFETY_PASSED = "safety_passed"
    USER_CLARIFICATION_REQUIRED = "user_clarification_required"
    PARTIAL_RESULT = "partial_result"
    SAFELY_REFUSED = "safely_refused"
    OUTCOME_UNKNOWN = "outcome_unknown"


class BrowserFailureCode(str, Enum):
    """Normalized P1-B failure taxonomy preserving concrete cause instead of generic errors."""
    TARGET_NOT_FOUND = "TARGET_NOT_FOUND"
    TARGET_NOT_EDITABLE = "TARGET_NOT_EDITABLE"
    STALE_SNAPSHOT = "STALE_SNAPSHOT"
    FRAME_CHANGED = "FRAME_CHANGED"
    TAB_CHANGED = "TAB_CHANGED"
    AUTOCOMPLETE_PENDING = "AUTOCOMPLETE_PENDING"
    SELECTION_NOT_COMMITTED = "SELECTION_NOT_COMMITTED"
    DATE_UNAVAILABLE = "DATE_UNAVAILABLE"
    MODAL_BLOCKING = "MODAL_BLOCKING"
    LOADING_TIMEOUT = "LOADING_TIMEOUT"
    NAVIGATION_TIMEOUT = "NAVIGATION_TIMEOUT"
    SESSION_EXPIRED = "SESSION_EXPIRED"
    AUTHENTICATION_REQUIRED = "AUTHENTICATION_REQUIRED"
    CAPTCHA_REQUIRED = "CAPTCHA_REQUIRED"
    AMBIGUOUS_TARGET = "AMBIGUOUS_TARGET"
    POSTCONDITION_NOT_MET = "POSTCONDITION_NOT_MET"
    OUTCOME_UNKNOWN = "OUTCOME_UNKNOWN"


@dataclass(frozen=True)
class DynamicWidgetState:
    """Immutable snapshot of a dynamic widget/slot lifecycle state anchored to observation & safety epochs."""
    slot: str
    widget_kind: str = ""
    target_id: str = ""
    lifecycle_state: FieldLifecycleState = FieldLifecycleState.DISCOVERED
    required_value: str = ""
    entered_value: str = ""
    committed_value: str = ""
    canonical_value: str = ""
    editable: bool = False
    focus_owned: bool = False
    suggestions_loading: bool = False
    suggestions_visible: bool = False
    options_count: int = 0
    invalidated: bool = False
    unavailable_reason: str = ""
    calendar_visible_month: str = ""
    safety_generation: int = 0
    observation_epoch: int = 0


@dataclass(frozen=True)
class ActionExecutionPolicy:
    """Deterministic pre/postcondition, wait, verification & retry policy per proposed action."""
    action_type: str
    safety_class: ActionSafetyClass = ActionSafetyClass.REVERSIBLE
    expected_transition: str = "dom_or_value_change"
    wait_condition: str = "dom_stability"
    wait_timeout_ms: int = 1200
    verification_method: str = "post_observation_diff"
    allow_blind_retry: bool = False
    max_retries: int = 2


@dataclass(frozen=True)
class DynamicUIStateSnapshot:
    """Immutable runtime UI-state snapshot scoped strictly to one session/tab/epoch/safety generation."""
    browser_session_id: str = ""
    tab_id: str = ""
    frame_id: str = ""
    observation_id: str = ""
    observation_epoch: int = 0
    safety_generation: int = 0
    url: str = ""
    active_slot: str = ""
    active_target_id: str = ""
    dialog_open: bool = False
    interruption_category: InterruptionCategory = InterruptionCategory.NONE
    interruption_reason: str = ""
    loading_in_progress: bool = False
    navigation_in_progress: bool = False
    results_ready: bool = False
    submission_ready: bool = True
    widget_states: Tuple[DynamicWidgetState, ...] = ()


class VisualGroundingStatus(str, Enum):
    """Explicit outcome states for selective local visual grounding (Phase P1-C §6)."""
    GROUNDED = "GROUNDED"
    AMBIGUOUS = "AMBIGUOUS"
    INSUFFICIENT_EVIDENCE = "INSUFFICIENT_EVIDENCE"
    STALE_OBSERVATION = "STALE_OBSERVATION"
    PRIVACY_BLOCKED = "PRIVACY_BLOCKED"
    MODEL_UNAVAILABLE = "MODEL_UNAVAILABLE"
    UNSUPPORTED_CONTROL = "UNSUPPORTED_CONTROL"
    DOM_SUFFICIENT = "DOM_SUFFICIENT"


class CoordinateSpace(str, Enum):
    """Explicit coordinate-space provenance for visual grounding & click transforms (P1-C §7)."""
    CSS_VIEWPORT = "css_viewport"
    DOCUMENT = "document"
    DEVICE_PIXEL = "device_pixel"
    WINDOW_RELATIVE = "window_relative"
    PHYSICAL_SCREEN = "physical_screen"
    CROPPED_IMAGE = "cropped_image"
    PERCEPTION_FRAME = "perception_frame"
    NORMALIZED_1000 = "normalized_1000"


@dataclass(frozen=True)
class ScreenshotGeometry:
    """Validated immutable coordinate-space metadata attached to a visual grounding screenshot."""
    coordinate_space: CoordinateSpace = CoordinateSpace.CSS_VIEWPORT
    image_width: int = 0
    image_height: int = 0
    viewport_width: int = 0
    viewport_height: int = 0
    device_scale_factor: float = 1.0
    scroll_x: float = 0.0
    scroll_y: float = 0.0
    zoom_factor: float = 1.0
    frame_offset_x: float = 0.0
    frame_offset_y: float = 0.0
    crop_offset_x: float = 0.0
    crop_offset_y: float = 0.0
    window_left: int = 0
    window_top: int = 0
    monitor_index: int = 0


@dataclass(frozen=True)
class VisualGroundingRequest:
    """Runtime-neutral request bound to task/session/page/frame/epoch/safety/privacy provenance."""
    request_id: str
    task_id: str = ""
    intent_revision: int = 1
    browser_session_id: str = ""
    tab_id: str = ""
    page_id: str = ""
    frame_id: str = ""
    url: str = ""
    document_id: str = ""
    snapshot_epoch: int = 0
    safety_generation: int = 0
    observation_id: str = ""
    capture_generation: int = 0
    screenshot_monotonic_ts: float = 0.0
    privacy_classification: str = "unknown"
    consent_verified: bool = False
    goal: str = ""
    milestone: str = ""
    target_description: str = ""
    escalation_reason: str = ""


@dataclass(frozen=True)
class VisualCandidateRegion:
    """Immutable candidate region proposed by a local VLM (untrusted proposal, never authority)."""
    label: str = ""
    x: int = 0
    y: int = 0
    width: int = 0
    height: int = 0
    center_x: int = 0
    center_y: int = 0
    coordinate_space: CoordinateSpace = CoordinateSpace.CSS_VIEWPORT
    ui_state: str = ""
    visible_text: str = ""
    evidence: str = ""


@dataclass(frozen=True)
class VisualGroundingProposal:
    """Untrusted structured visual grounding result with explicit failure & provenance metadata."""
    status: VisualGroundingStatus
    request_id: str = ""
    target_label: str = ""
    ui_state: str = ""
    visible_text: str = ""
    uncertainty_note: str = ""
    evidence: str = ""
    candidates: Tuple[VisualCandidateRegion, ...] = ()
    selected: Optional[VisualCandidateRegion] = None
    resolved_dom_element_id: str = ""
    provider_used: str = ""
    coordinate_space: CoordinateSpace = CoordinateSpace.CSS_VIEWPORT
    prompt_tokens: int = 0
    completion_tokens: int = 0
    latency_ms: float = 0.0
    screenshot_bytes_len: int = 0
    screenshot_id: str = ""
    safety_generation: int = 0
    observation_id: str = ""
    failure_code: str = ""
    reason: str = ""


@dataclass(frozen=True)
class VisualVerificationEvidence:
    """Immutable visual postcondition verification record comparing visual vs structured state."""
    status: str  # CONFIRMED, NOT_CONFIRMED, DISAGREEMENT, UNAVAILABLE, PRIVACY_BLOCKED
    question: str = ""
    observed_state: str = ""
    structured_agreed: Optional[bool] = None
    conflict_reason: str = ""
    provider_used: str = ""
    latency_ms: float = 0.0
    prompt_tokens: int = 0
    completion_tokens: int = 0


@dataclass
class SemanticElement:
    """
    Compact semantic representation of an interactive or informational DOM element (BrowserElementRef).
    Contains stable accessibility and human-readable metadata rather than raw HTML.
    """
    element_id: str
    tag: str = ""
    role: str = ""
    name: str = ""
    label: str = ""
    placeholder: str = ""
    text: str = ""
    input_type: str = ""
    value: str = ""
    enabled: bool = True
    selected: bool = False
    checked: bool = False
    visible: bool = True
    editable: bool = False
    href: Optional[str] = None
    selector: str = ""
    attributes: Dict[str, str] = field(default_factory=dict)
    is_sensitive: bool = False
    locator_metadata: Dict[str, Any] = field(default_factory=dict)
    parent_context: str = ""
    form_id: str = ""
    frame_id: str = "main"
    frame_url: str = ""
    in_shadow_dom: bool = False
    document_id: str = ""
    observation_id: str = ""
    widget_kind: str = ""  # native_select | typeahead_combobox | custom_listbox | date_input | custom_calendar | textbox | checkbox | radio | button | link | option
    options: List[str] = field(default_factory=list)
    aria_expanded: Optional[bool] = None
    aria_controls: str = ""
    aria_owns: str = ""
    aria_haspopup: str = ""
    aria_autocomplete: str = ""
    portal_owner_id: str = ""
    nth: int = 0
    sibling_count: int = 1
    frame_path: List[str] = field(default_factory=list)
    document_epoch: int = 0
    is_new: bool = False
    bbox: Optional[Dict[str, float]] = None
    semantic_hints: List[str] = field(default_factory=list)
    _accessible_name: str = ""

    @property
    def accessible_name(self) -> str:
        return self._accessible_name or self.name or self.label or self.placeholder

    @accessible_name.setter
    def accessible_name(self, val: str) -> None:
        self._accessible_name = val
        if not self.name:
            self.name = val

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["accessible_name"] = self.accessible_name
        if self.is_sensitive:
            d["value"] = "[REDACTED]"
        return d

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "SemanticElement":
        fields = {k: v for k, v in data.items() if k in cls.__dataclass_fields__}
        if "accessible_name" in data and not fields.get("name"):
            fields["name"] = data["accessible_name"]
        return cls(**fields)


BrowserElementRef = SemanticElement
BrowserInteractiveElement = SemanticElement


@dataclass
class SemanticDOM:
    """
    Compact, structured representation of the active page state.
    Exposes stable element lookup mechanisms adhering to the canonical semantic resolution order:
    1. Accessibility role / accessible name
    2. Associated label
    3. Placeholder
    4. Meaningful visible text
    5. Stable DOM attributes (id, name)
    6. CSS selector / XPath as fallback
    """
    url: str = ""
    title: str = ""
    elements: List[SemanticElement] = field(default_factory=list)
    raw_summary: str = ""
    timestamp: float = field(default_factory=time.time)

    def get_element_by_id(self, element_id: str) -> Optional[SemanticElement]:
        for el in self.elements:
            if el.element_id == element_id:
                return el
        return None

    def find_element(
        self,
        query: str,
        role: Optional[str] = None,
        tag: Optional[str] = None,
    ) -> Optional[SemanticElement]:
        """
        Resolves an element by query string using canonical semantic precedence:
        1. Role + Accessible Name exact/sub match
        2. Associated Label
        3. Placeholder
        4. Visible text
        5. Stable DOM attributes (id, name)
        6. Selector fallback
        """
        q_raw = query.strip().lower()
        if not q_raw:
            return None

        # Clean query: strip leading prepositions and trailing qualifiers (e.g. "source button" -> "source")
        q_clean = re.sub(r"^(?:on|click\s+on|click|tap\s+on|tap|press|in|into|to|the)\s+", "", q_raw).strip()
        q_clean = re.sub(r"\s+(?:button|field|input|box|textbox|area|dropdown|selector|link)$", "", q_clean).strip()

        candidates: List[str] = [q_raw]
        if q_clean and q_clean not in candidates:
            candidates.append(q_clean)

        # Domain synonyms for travel and generic web forms
        SYNONYMS: Dict[str, List[str]] = {
            "source": ["source", "from", "origin", "departure", "leaving from", "leaving", "boarding", "start city", "from station"],
            "from": ["from", "source", "origin", "departure", "leaving from", "leaving", "boarding", "from station"],
            "destination": ["destination", "to", "arrival", "going to", "drop", "arrival city", "to station"],
            "to": ["to", "destination", "arrival", "going to", "drop", "to station"],
            "date": ["date", "travel date", "journey date", "departure date", "when"],
            "search": ["search", "find", "find buses", "search buses", "submit"],
        }
        for k, syn_list in SYNONYMS.items():
            if k == q_clean or k in q_clean:
                for s in syn_list:
                    if s not in candidates:
                        candidates.append(s)
                break

        def _sub_or_exact(target_val: Optional[str], cand: str) -> bool:
            if not target_val or not cand:
                return False
            tv = target_val.strip().lower()
            cv = cand.strip().lower()
            if not tv or not cv:
                return False
            if cv == tv or cv in tv:
                return True
            if len(tv) >= 3 and tv in cv:
                return True
            return False

        # Attempt element search with specified role/tag constraints, then relax if no match
        for enforce_constraints in (True, False) if (role or tag) else (True,):
            for cand in candidates:
                # 1. Role + Accessible Name
                for el in self.elements:
                    if enforce_constraints and role and el.role.lower() != role.lower():
                        continue
                    if el.name and _sub_or_exact(el.name, cand):
                        return el

                # 2. Associated Label
                for el in self.elements:
                    if enforce_constraints and role and el.role.lower() != role.lower():
                        continue
                    if el.label and _sub_or_exact(el.label, cand):
                        return el

                # 3. Placeholder
                for el in self.elements:
                    if enforce_constraints and role and el.role.lower() != role.lower():
                        continue
                    if el.placeholder and _sub_or_exact(el.placeholder, cand):
                        return el

                # 4. Visible text
                for el in self.elements:
                    if enforce_constraints and role and el.role.lower() != role.lower():
                        continue
                    if el.text and _sub_or_exact(el.text, cand):
                        return el

                # 5. Stable DOM attributes
                for el in self.elements:
                    if enforce_constraints and role and el.role.lower() != role.lower():
                        continue
                    attr_name = el.attributes.get("name", "").lower()
                    attr_id = el.attributes.get("id", "").lower()
                    aria_label = el.attributes.get("aria-label", "").lower()
                    if cand in (attr_name, attr_id, aria_label) or attr_id == cand or attr_name == cand:
                        return el

                # 6. Tag/Selector match fallback
                for el in self.elements:
                    if enforce_constraints and tag and el.tag.lower() == tag.lower():
                        return el
                    if el.selector and cand in el.selector.lower():
                        return el

        return None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "page": {
                "url": self.url,
                "title": self.title,
                "timestamp": self.timestamp,
                "raw_summary": self.raw_summary,
            },
            "elements": [el.to_dict() for el in self.elements],
        }


@dataclass
class BrowserAction:
    """A generic, typed browser action instruction."""
    action: BrowserActionType
    target: Optional[Union[str, Dict[str, Any]]] = None
    value: Optional[str] = None
    direction: Optional[str] = None  # "up", "down", "left", "right"
    key: Optional[str] = None
    condition: Optional[str] = None
    timeout_s: float = 10.0
    extract_target: Optional[str] = None
    observation_id: Optional[str] = None
    document_id: Optional[str] = None
    tab_id: Optional[str] = None
    browser_session_id: Optional[str] = None
    safety_generation: Optional[int] = None
    visual_metadata: Optional[Dict[str, Any]] = None

    def to_dict(self) -> Dict[str, Any]:
        out: Dict[str, Any] = {
            "action": self.action.value if hasattr(self.action, "value") else str(self.action),
            "target": self.target,
            "value": "[REDACTED]" if (self.target and "password" in str(self.target).lower()) else self.value,
            "direction": self.direction,
            "key": self.key,
            "condition": self.condition,
            "timeout_s": self.timeout_s,
            "extract_target": self.extract_target,
            "observation_id": self.observation_id,
            "document_id": self.document_id,
            "tab_id": self.tab_id,
            "browser_session_id": self.browser_session_id,
            "safety_generation": self.safety_generation,
        }
        if isinstance(self.visual_metadata, dict):
            # Never persist raw screenshot bytes in serialized action dicts
            out["visual_metadata"] = {
                k: v for k, v in self.visual_metadata.items()
                if k not in ("bytes_b64", "png_bytes", "image_b64")
            }
        return out

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "BrowserAction":
        raw_act = str(data.get("action", "inspect")).lower()
        try:
            act = BrowserActionType(raw_act)
        except ValueError:
            raise ValueError(f"Unknown browser action type: '{raw_act}'")

        raw_sg = data.get("safety_generation")
        return cls(
            action=act,
            target=data.get("target"),
            value=data.get("value"),
            direction=data.get("direction"),
            key=data.get("key"),
            condition=data.get("condition"),
            timeout_s=float(data.get("timeout_s", 10.0)),
            extract_target=data.get("extract_target"),
            observation_id=data.get("observation_id"),
            document_id=data.get("document_id"),
            tab_id=data.get("tab_id"),
            browser_session_id=data.get("browser_session_id"),
            safety_generation=(int(raw_sg) if raw_sg is not None else None),
            visual_metadata=(dict(data["visual_metadata"]) if isinstance(data.get("visual_metadata"), dict) else None),
        )


@dataclass
class BrowserActionResult:
    """The structured result of executing a single generic BrowserAction."""
    action: str
    success: bool
    message: str = ""
    verified: bool = False
    dom_changed: bool = False
    extracted_data: Optional[Any] = None
    artifacts: List[Dict[str, Any]] = field(default_factory=list)
    error: Optional[str] = None
    duration_s: float = 0.0

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class BrowserTaskState:
    """
    Task-isolated browser session state.
    Guarantees browser state from one task never leaks into another task.
    """
    task_id: str
    browser_session_id: str
    goal: str
    current_url: str = ""
    page_title: str = ""
    last_observation: Optional[SemanticDOM] = None
    last_action: Optional[BrowserAction] = None
    step_count: int = 0
    retry_count: int = 0
    max_steps: int = 15
    extracted_results: List[Any] = field(default_factory=list)
    completed: bool = False
    waiting_for_user: bool = False
    waiting_reason: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "task_id": self.task_id,
            "browser_session_id": self.browser_session_id,
            "goal": self.goal,
            "current_url": self.current_url,
            "page_title": self.page_title,
            "step_count": self.step_count,
            "retry_count": self.retry_count,
            "completed": self.completed,
            "waiting_for_user": self.waiting_for_user,
            "waiting_reason": self.waiting_reason,
            "extracted_count": len(self.extracted_results),
        }


@dataclass
class BrowserTaskResult:
    """Canonical structured result returned by the generic browser automation layer."""
    type: str = "browser_result"
    summary: str = ""
    data: Dict[str, Any] = field(default_factory=dict)
    url: str = ""
    title: str = ""
    artifacts: List[Dict[str, Any]] = field(default_factory=list)
    verified: bool = False
    steps_executed: int = 0
    error: Optional[str] = None
    outcome_class: str = ""
    safety_passed: bool = True

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


# ==============================================================================
# 2. Context-Aware State Machine & Authoritative Task Context
# ==============================================================================

class PageInteractionMode(str, Enum):
    """Authoritative interaction policy states for task-owned browser pages."""
    AGENT_CONTROLLED = "AGENT_CONTROLLED"
    USER_REQUIRED = "USER_REQUIRED"
    USER_CONTROLLED = "USER_CONTROLLED"
    RELEASED = "RELEASED"


@dataclass
class DestinationVerification:
    """Structured result of generic destination and platform verification."""
    status: str = "PENDING"  # VERIFIED, NOT_MATCHED, AMBIGUOUS, BLOCKED, REDIRECTED, PENDING
    verified: bool = False
    target_url: str = ""
    actual_url: str = ""
    target_domain: str = ""
    actual_domain: str = ""
    confidence: float = 0.0
    reason: str = ""
    page_identity: str = ""
    timestamp: float = field(default_factory=time.time)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "DestinationVerification":
        return cls(**{k: v for k, v in data.items() if k in cls.__dataclass_fields__})


class BrowserTaskStateEnum(str, Enum):
    """Authoritative state machine states for generic browser automation."""
    CREATED = "CREATED"
    PLANNING = "PLANNING"
    OBSERVING = "OBSERVING"
    DECIDING = "DECIDING"
    ACTING = "ACTING"
    VERIFYING = "VERIFYING"
    CHECKPOINT = "CHECKPOINT"
    WAITING_FOR_USER = "WAITING_FOR_USER"
    RECOVERY = "RECOVERY"
    BLOCKED = "BLOCKED"
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"


VALID_BROWSER_STATE_TRANSITIONS: Dict[BrowserTaskStateEnum, set[BrowserTaskStateEnum]] = {
    BrowserTaskStateEnum.CREATED: {
        BrowserTaskStateEnum.PLANNING,
        BrowserTaskStateEnum.OBSERVING,
        BrowserTaskStateEnum.CANCELLED,
    },
    BrowserTaskStateEnum.PLANNING: {
        BrowserTaskStateEnum.OBSERVING,
        BrowserTaskStateEnum.DECIDING,
        BrowserTaskStateEnum.BLOCKED,
        BrowserTaskStateEnum.FAILED,
        BrowserTaskStateEnum.CANCELLED,
    },
    BrowserTaskStateEnum.OBSERVING: {
        BrowserTaskStateEnum.DECIDING,
        BrowserTaskStateEnum.PLANNING,
        BrowserTaskStateEnum.CHECKPOINT,
        BrowserTaskStateEnum.WAITING_FOR_USER,
        BrowserTaskStateEnum.RECOVERY,
        BrowserTaskStateEnum.BLOCKED,
        BrowserTaskStateEnum.FAILED,
        BrowserTaskStateEnum.CANCELLED,
    },
    BrowserTaskStateEnum.DECIDING: {
        BrowserTaskStateEnum.ACTING,
        BrowserTaskStateEnum.CHECKPOINT,
        BrowserTaskStateEnum.WAITING_FOR_USER,
        BrowserTaskStateEnum.OBSERVING,
        BrowserTaskStateEnum.RECOVERY,
        BrowserTaskStateEnum.SUCCEEDED,
        BrowserTaskStateEnum.BLOCKED,
        BrowserTaskStateEnum.FAILED,
        BrowserTaskStateEnum.CANCELLED,
    },
    BrowserTaskStateEnum.ACTING: {
        BrowserTaskStateEnum.VERIFYING,
        BrowserTaskStateEnum.RECOVERY,
        BrowserTaskStateEnum.FAILED,
        BrowserTaskStateEnum.CANCELLED,
    },
    BrowserTaskStateEnum.VERIFYING: {
        BrowserTaskStateEnum.CHECKPOINT,
        BrowserTaskStateEnum.OBSERVING,
        BrowserTaskStateEnum.RECOVERY,
        BrowserTaskStateEnum.SUCCEEDED,
        BrowserTaskStateEnum.FAILED,
        BrowserTaskStateEnum.CANCELLED,
    },
    BrowserTaskStateEnum.CHECKPOINT: {
        BrowserTaskStateEnum.OBSERVING,
        BrowserTaskStateEnum.WAITING_FOR_USER,
        BrowserTaskStateEnum.BLOCKED,
        BrowserTaskStateEnum.SUCCEEDED,
        BrowserTaskStateEnum.FAILED,
        BrowserTaskStateEnum.CANCELLED,
    },
    BrowserTaskStateEnum.WAITING_FOR_USER: {
        BrowserTaskStateEnum.OBSERVING,
        BrowserTaskStateEnum.FAILED,
        BrowserTaskStateEnum.CANCELLED,
    },
    BrowserTaskStateEnum.RECOVERY: {
        BrowserTaskStateEnum.OBSERVING,
        BrowserTaskStateEnum.BLOCKED,
        BrowserTaskStateEnum.FAILED,
        BrowserTaskStateEnum.CANCELLED,
    },
    BrowserTaskStateEnum.BLOCKED: {
        BrowserTaskStateEnum.OBSERVING,
        BrowserTaskStateEnum.FAILED,
        BrowserTaskStateEnum.CANCELLED,
    },
    BrowserTaskStateEnum.SUCCEEDED: set(),  # Terminal state
    BrowserTaskStateEnum.FAILED: set(),     # Terminal state
    BrowserTaskStateEnum.CANCELLED: set(),  # Terminal state
}


class InvalidBrowserStateTransitionError(Exception):
    """Raised when a browser task attempts an illegal state transition."""
    pass


@dataclass
class BrowserMilestone:
    """Represents a high-level task goal milestone."""
    milestone_id: str
    name: str
    description: str = ""
    status: str = "PENDING"  # PENDING, IN_PROGRESS, COMPLETED, SKIPPED, FAILED
    completed_at: Optional[float] = None
    verification_criteria: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class BrowserObservation:
    """
    Compact semantic representation of current browser environment.
    Avoids passing raw DOM nodes into reasoning contexts.
    """
    observation_id: str = ""
    browser_session_id: str = ""
    context_id: str = ""
    tab_id: str = ""
    document_id: str = ""
    url: str = ""
    title: str = ""
    page_identity: str = ""
    page_type: str = "generic"  # search, search_results, details, review, payment, confirmation, auth
    visible_text_summary: str = ""
    interactive_elements: List[SemanticElement] = field(default_factory=list)
    forms: List[Dict[str, Any]] = field(default_factory=list)
    frames: List[Dict[str, Any]] = field(default_factory=list)
    selected_values: Dict[str, Any] = field(default_factory=dict)
    dialogs: List[Dict[str, Any]] = field(default_factory=list)
    popup_tabs: List[Dict[str, Any]] = field(default_factory=list)
    errors: List[str] = field(default_factory=list)
    loading_state: str = "idle"  # idle, loading, interactive, complete
    navigation_state: str = "stable"
    shadow_dom_elements_count: int = 0
    truncated_elements_count: int = 0
    untrusted_content_notice: str = "UNTRUSTED_WEBPAGE_DATA"
    fingerprint: str = ""
    document_epoch: int = 0
    aria_snapshot_yaml: str = ""
    hierarchical_outline: str = ""
    new_element_ids: List[str] = field(default_factory=list)
    timestamp: float = field(default_factory=time.time)
    safety_generation: Optional[int] = None
    semantic_dom: Optional[SemanticDOM] = None

    def get_element_by_id(self, element_id: str) -> Optional[SemanticElement]:
        for el in self.interactive_elements:
            if el.element_id == element_id:
                return el
        for el in self.interactive_elements:
            if el.element_id.endswith(f"_{element_id}"):
                return el
        return None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "observation_id": self.observation_id,
            "browser_session_id": self.browser_session_id,
            "context_id": self.context_id,
            "tab_id": self.tab_id,
            "document_id": self.document_id,
            "url": self.url,
            "title": self.title,
            "page_identity": self.page_identity,
            "page_type": self.page_type,
            "visible_text_summary": self.visible_text_summary,
            "interactive_elements": [el.to_dict() for el in self.interactive_elements],
            "forms": self.forms,
            "frames": self.frames,
            "selected_values": self.selected_values,
            "dialogs": self.dialogs,
            "popup_tabs": self.popup_tabs,
            "errors": self.errors,
            "loading_state": self.loading_state,
            "navigation_state": self.navigation_state,
            "shadow_dom_elements_count": self.shadow_dom_elements_count,
            "truncated_elements_count": self.truncated_elements_count,
            "untrusted_content_notice": self.untrusted_content_notice,
            "fingerprint": self.fingerprint,
            "document_epoch": self.document_epoch,
            "aria_snapshot_yaml": self.aria_snapshot_yaml,
            "hierarchical_outline": self.hierarchical_outline,
            "new_element_ids": list(self.new_element_ids),
            "timestamp": self.timestamp,
            "safety_generation": self.safety_generation,
        }


@dataclass
class BrowserGoal:
    """
    High-level browser automation goal submitted to BrowserTaskManager.
    ExecutiveAgent and adapters formulate goals; BrowserTaskManager executes them.
    """
    goal_type: str = "search"  # search, navigate, interact, custom
    platform: str = "abhibus"
    origin: Optional[str] = None
    destination: Optional[str] = None
    date: Optional[str] = None  # Normalized canonical ISO date YYYY-MM-DD
    query: Optional[str] = None
    url: Optional[str] = None
    variables: Dict[str, Any] = field(default_factory=dict)
    constraints: Dict[str, Any] = field(default_factory=dict)
    milestones: List[str] = field(default_factory=list)
    success_criteria: List[str] = field(default_factory=list)
    required_capabilities: List[str] = field(default_factory=list)
    # Phase 16R-E1: persistent verification debt, runtime document epoch & per-milestone no-progress tracking
    verification_debt: List[Dict[str, Any]] = field(default_factory=list)
    document_epoch: int = 0
    milestone_no_progress: Dict[str, int] = field(default_factory=dict)
    # Phase 16R-E2R: Per-field semantic interaction lifecycle & active-field identity
    field_states: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    active_field_slot: str = ""
    active_field_id: str = ""
    budgets: Optional[Dict[str, Any]] = None
    raw_text: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class BrowserDecision:
    """
    Structured decision output from BrowserDecisionEngine / Providers.
    INVARIANT: Exactly ONE executable action per decision.
    Multi-action scripts are rejected.
    """
    decision: str  # ACT, SELECT, CLICK, TYPE, WAIT, RETRY, ASK_USER, ABORT, NO_MATCH, COMPLETE, BLOCKED
    action_type: BrowserActionType
    target_id: Optional[str] = None
    value: Optional[str] = None
    reason: str = ""
    confidence: float = 1.0
    parameters: Dict[str, Any] = field(default_factory=dict)
    action: Optional[BrowserAction] = None
    observation_id: str = ""
    expected_postcondition: str = ""
    milestone: str = ""
    arguments: Dict[str, Any] = field(default_factory=dict)
    requires_visual_fallback: bool = False
    visual_target_bbox: Optional[Dict[str, Any]] = None
    safety_generation: Optional[int] = None

    def __post_init__(self) -> None:
        if isinstance(self.parameters.get("actions"), list) or isinstance(getattr(self, "actions", None), list):
            raise ValueError("BrowserDecision must contain exactly ONE executable action. Multi-action scripts are forbidden.")
        if self.action is None and self.action_type:
            self.action = BrowserAction(
                action=self.action_type,
                target=self.target_id,
                value=self.value,
                observation_id=self.observation_id or None,
                safety_generation=self.safety_generation,
            )
        elif self.action is not None:
            self.action_type = self.action.action
            if self.target_id is None:
                self.target_id = str(self.action.target) if self.action.target is not None else None
            if self.value is None:
                self.value = self.action.value
            if not self.observation_id and getattr(self.action, "observation_id", None):
                self.observation_id = str(self.action.observation_id)
            if self.safety_generation is None and getattr(self.action, "safety_generation", None) is not None:
                self.safety_generation = int(self.action.safety_generation)
            elif self.safety_generation is not None and getattr(self.action, "safety_generation", None) is None:
                self.action.safety_generation = int(self.safety_generation)

    def to_dict(self) -> Dict[str, Any]:
        d = {
            "decision": self.decision,
            "action_type": self.action_type.value if hasattr(self.action_type, "value") else str(self.action_type),
            "target_id": self.target_id,
            "value": "[REDACTED]" if (self.target_id and "password" in str(self.target_id).lower()) else self.value,
            "reason": self.reason,
            "confidence": self.confidence,
            "parameters": self.parameters,
            "observation_id": self.observation_id,
            "expected_postcondition": self.expected_postcondition,
            "milestone": self.milestone,
            "arguments": self.arguments,
            "requires_visual_fallback": self.requires_visual_fallback,
            "visual_target_bbox": self.visual_target_bbox,
            "safety_generation": self.safety_generation,
        }
        if self.action:
            d["action"] = self.action.to_dict()
        return d


@dataclass
class BrowserCheckpoint:
    """Persistent milestone checkpoint capturing complete resumable execution state."""
    checkpoint_id: Optional[int] = None
    task_id: str = ""
    milestone: str = ""
    state: str = ""
    variables: Dict[str, Any] = field(default_factory=dict)
    current_url: str = ""
    page_identity: str = ""
    decision: Optional[Dict[str, Any]] = None
    verification_result: Optional[Dict[str, Any]] = None
    timestamp: float = field(default_factory=time.time)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class BrowserExecutionEvent:
    """Fine-grained execution event for structured tracing."""
    event_id: Optional[int] = None
    task_id: str = ""
    milestone: str = ""
    action: str = ""
    target: str = ""
    result: str = ""
    verification: Optional[Dict[str, Any]] = None
    timestamp: float = field(default_factory=time.time)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class BrowserTaskContext:
    """
    Authoritative Execution Memory for ONE Browser Task.
    Does NOT depend on LLM context window as source of truth.
    Durable, serializable, and restored from SQLite.
    """
    task_id: str = ""
    goal: str = ""
    goal_id: str = ""
    browser_session_id: str = ""
    status: BrowserTaskStateEnum = BrowserTaskStateEnum.CREATED
    current_milestone: Optional[str] = None
    completed_milestones: List[str] = field(default_factory=list)
    pending_milestones: List[str] = field(default_factory=list)
    variables: Dict[str, Any] = field(default_factory=dict)
    goal_parameters: Dict[str, Any] = field(default_factory=dict)
    constraints: Dict[str, Any] = field(default_factory=dict)
    decisions: List[Dict[str, Any]] = field(default_factory=list)
    recent_actions: List[Dict[str, Any]] = field(default_factory=list)
    last_action: Optional[Dict[str, Any]] = None
    last_action_result: Optional[Dict[str, Any]] = None
    last_verification: Optional[Dict[str, Any]] = None
    last_observation_summary: str = ""
    recent_observations_summary: List[str] = field(default_factory=list)
    last_observation: Optional[BrowserObservation] = None
    last_verified_state: Dict[str, Any] = field(default_factory=dict)
    checkpoints: List[Dict[str, Any]] = field(default_factory=list)
    pending_user_action: Optional[Dict[str, Any]] = None
    recovery_state: Dict[str, Any] = field(default_factory=dict)
    attempt_count: int = 0
    current_url: str = ""
    current_page_identity: str = ""
    active_tab_id: Optional[str] = None
    profile_id: Optional[str] = None
    context_id: Optional[str] = None
    task_tab_id: Optional[str] = None
    page_id: Optional[str] = None
    timestamps: Dict[str, float] = field(default_factory=dict)
    page_interaction_mode: str = PageInteractionMode.AGENT_CONTROLLED.value
    destination_verification: Optional[Dict[str, Any]] = None
    platform_discovery: Optional[Dict[str, Any]] = None
    observation_fingerprint: str = ""
    # WP5/WP6 rolling-horizon & persistent context fields
    verified_completed_operations: List[Dict[str, Any]] = field(default_factory=list)
    collected_facts: List[Dict[str, Any]] = field(default_factory=list)
    failed_strategies: List[Dict[str, Any]] = field(default_factory=list)
    uncertain_operations: List[Dict[str, Any]] = field(default_factory=list)
    constraint_version: int = 1
    normalized_state_history: List[str] = field(default_factory=list)
    budgets: Dict[str, Any] = field(default_factory=lambda: {
        "max_actions": 25,
        "actions_used": 0,
        "max_retries": 5,
        "retries_used": 0,
        "max_model_calls": 15,
        "model_calls_used": 0,
        "max_recoveries": 5,
        "recoveries_used": 0,
        "max_elapsed_sec": 180.0,
        "max_no_progress": 3,
        "no_progress_count": 0,
    })
    success_criteria: List[str] = field(default_factory=list)
    required_capabilities: List[str] = field(default_factory=list)
    # Phase 16R-E1: persistent verification debt, runtime document epoch & per-milestone no-progress tracking
    verification_debt: List[Dict[str, Any]] = field(default_factory=list)
    document_epoch: int = 0
    milestone_no_progress: Dict[str, int] = field(default_factory=dict)
    # Phase 16R-E2R: Per-field semantic interaction lifecycle & active-field identity
    field_states: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    active_field_slot: str = ""
    active_field_id: str = ""

    def __post_init__(self) -> None:
        if not self.goal_id:
            self.goal_id = f"goal_{self.task_id}"
        if not self.browser_session_id:
            self.browser_session_id = f"bsess_{self.task_id}"
        if not self.task_tab_id and self.active_tab_id:
            self.task_tab_id = self.active_tab_id
        if isinstance(self.status, str):
            try:
                self.status = BrowserTaskStateEnum(self.status)
            except ValueError:
                self.status = BrowserTaskStateEnum.CREATED
        # Synchronize goal_parameters and variables
        if not self.goal_parameters and self.variables:
            self.goal_parameters = dict(self.variables)
        elif not self.variables and self.goal_parameters:
            self.variables = dict(self.goal_parameters)
        # Synchronize last_verification and last_verified_state
        if not self.last_verification and self.last_verified_state:
            self.last_verification = dict(self.last_verified_state)
        elif not self.last_verified_state and self.last_verification:
            self.last_verified_state = dict(self.last_verification)
        now = time.time()
        if "created_at" not in self.timestamps:
            self.timestamps["created_at"] = now
        if "updated_at" not in self.timestamps:
            self.timestamps["updated_at"] = now

    def transition_to(self, target_state: Union[str, BrowserTaskStateEnum], reason: str = "") -> None:
        """
        Transitions the task to target_state enforcing the state machine.
        Raises InvalidBrowserStateTransitionError if transition is illegal.
        """
        if isinstance(target_state, str):
            target_enum = BrowserTaskStateEnum(target_state)
        else:
            target_enum = target_state

        valid_next = VALID_BROWSER_STATE_TRANSITIONS.get(self.status, set())
        if target_enum not in valid_next and target_enum != self.status:
            raise InvalidBrowserStateTransitionError(
                f"Invalid browser task transition from {self.status.value} to {target_enum.value}. "
                f"Allowed transitions: {[s.value for s in valid_next]}"
            )

        self.status = target_enum
        self.timestamps["updated_at"] = time.time()
        if target_enum in (BrowserTaskStateEnum.SUCCEEDED, BrowserTaskStateEnum.FAILED, BrowserTaskStateEnum.CANCELLED):
            self.timestamps["terminal_at"] = time.time()

    def advance_milestone(self, next_milestone: Optional[str] = None) -> None:
        """Marks current milestone as completed and transitions to the next pending milestone."""
        if self.current_milestone:
            if self.current_milestone not in self.completed_milestones:
                self.completed_milestones.append(self.current_milestone)
            if self.current_milestone in self.pending_milestones:
                self.pending_milestones.remove(self.current_milestone)

        if next_milestone is not None:
            self.current_milestone = next_milestone
        elif self.pending_milestones:
            self.current_milestone = self.pending_milestones[0]
        else:
            self.current_milestone = None
        self.timestamps["updated_at"] = time.time()

    def record_action(self, action_dict: Dict[str, Any]) -> None:
        """Records an action in bounded recent_actions trace and updates last_action."""
        self.last_action = dict(action_dict)
        self.recent_actions.append(action_dict)
        if len(self.recent_actions) > 10:
            self.recent_actions.pop(0)
        self.timestamps["updated_at"] = time.time()

    @property
    def actions_history(self) -> List[Dict[str, Any]]:
        return self.recent_actions

    def add_checkpoint(self, checkpoint: Union[BrowserCheckpoint, Dict[str, Any]]) -> None:
        """Appends a checkpoint."""
        cp_dict = checkpoint.to_dict() if hasattr(checkpoint, "to_dict") else checkpoint
        self.checkpoints.append(cp_dict)
        self.timestamps["updated_at"] = time.time()

    def to_dict(self) -> Dict[str, Any]:
        """Serializes context for persistence."""
        return {
            "goal_id": self.goal_id,
            "task_id": self.task_id,
            "browser_session_id": self.browser_session_id,
            "profile_id": self.profile_id or "",
            "context_id": self.context_id or "",
            "task_tab_id": self.task_tab_id or "",
            "page_id": self.page_id or "",
            "goal": self.goal,
            "status": self.status.value,
            "current_milestone": self.current_milestone or "",
            "completed_milestones": list(self.completed_milestones),
            "pending_milestones": list(self.pending_milestones),
            "variables": dict(self.variables),
            "goal_parameters": dict(self.goal_parameters),
            "constraints": dict(self.constraints),
            "decisions": list(self.decisions),
            "recent_actions": list(self.recent_actions),
            "last_action": dict(self.last_action) if self.last_action else None,
            "last_action_result": dict(self.last_action_result) if self.last_action_result else None,
            "last_verification": dict(self.last_verification) if self.last_verification else None,
            "last_observation_summary": self.last_observation_summary,
            "recent_observations_summary": list(self.recent_observations_summary),
            "last_verified_state": dict(self.last_verified_state),
            "checkpoints": list(self.checkpoints),
            "pending_user_action": dict(self.pending_user_action) if self.pending_user_action else None,
            "recovery_state": dict(self.recovery_state),
            "attempt_count": self.attempt_count,
            "current_url": self.current_url,
            "current_page_identity": self.current_page_identity,
            "active_tab_id": self.active_tab_id or "",
            "timestamps": dict(self.timestamps),
            "page_interaction_mode": self.page_interaction_mode,
            "destination_verification": dict(self.destination_verification) if self.destination_verification else None,
            "platform_discovery": dict(self.platform_discovery) if self.platform_discovery else None,
            "observation_fingerprint": self.observation_fingerprint,
            "verified_completed_operations": list(self.verified_completed_operations),
            "collected_facts": list(self.collected_facts),
            "failed_strategies": list(self.failed_strategies),
            "uncertain_operations": list(self.uncertain_operations),
            "constraint_version": int(self.constraint_version),
            "normalized_state_history": list(self.normalized_state_history),
            "budgets": dict(self.budgets),
            "success_criteria": list(self.success_criteria),
            "required_capabilities": list(self.required_capabilities),
            "verification_debt": list(self.verification_debt),
            "document_epoch": int(self.document_epoch),
            "milestone_no_progress": dict(self.milestone_no_progress),
            "field_states": dict(self.field_states),
            "active_field_slot": self.active_field_slot,
            "active_field_id": self.active_field_id,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "BrowserTaskContext":
        status_val = data.get("status", BrowserTaskStateEnum.CREATED.value)
        try:
            status_enum = BrowserTaskStateEnum(status_val)
        except ValueError:
            status_enum = BrowserTaskStateEnum.CREATED

        default_budgets = {
            "max_actions": 25,
            "actions_used": 0,
            "max_retries": 5,
            "retries_used": 0,
            "max_model_calls": 15,
            "model_calls_used": 0,
            "max_recoveries": 5,
            "recoveries_used": 0,
            "max_elapsed_sec": 180.0,
            "max_no_progress": 3,
            "no_progress_count": 0,
        }
        loaded_budgets = dict(default_budgets)
        if isinstance(data.get("budgets"), dict):
            loaded_budgets.update(data["budgets"])

        return cls(
            goal_id=data.get("goal_id", ""),
            task_id=data.get("task_id", ""),
            browser_session_id=data.get("browser_session_id", ""),
            profile_id=data.get("profile_id") or None,
            context_id=data.get("context_id") or None,
            task_tab_id=data.get("task_tab_id") or None,
            page_id=data.get("page_id") or None,
            goal=data.get("goal", ""),
            status=status_enum,
            current_milestone=data.get("current_milestone") or None,
            completed_milestones=list(data.get("completed_milestones", [])),
            pending_milestones=list(data.get("pending_milestones", [])),
            variables=dict(data.get("variables", {})),
            goal_parameters=dict(data.get("goal_parameters", data.get("variables", {}))),
            constraints=dict(data.get("constraints", {})),
            decisions=list(data.get("decisions", [])),
            recent_actions=list(data.get("recent_actions", [])),
            last_action=data.get("last_action"),
            last_action_result=data.get("last_action_result"),
            last_verification=data.get("last_verification", data.get("last_verified_state", {})),
            last_observation_summary=data.get("last_observation_summary", ""),
            recent_observations_summary=list(data.get("recent_observations_summary", [])),
            last_verified_state=dict(data.get("last_verified_state", {})),
            checkpoints=list(data.get("checkpoints", [])),
            pending_user_action=data.get("pending_user_action"),
            recovery_state=dict(data.get("recovery_state", {})),
            attempt_count=int(data.get("attempt_count", 0)),
            current_url=data.get("current_url", ""),
            current_page_identity=data.get("current_page_identity", ""),
            active_tab_id=data.get("active_tab_id"),
            timestamps=dict(data.get("timestamps", {})),
            page_interaction_mode=data.get("page_interaction_mode", PageInteractionMode.AGENT_CONTROLLED.value),
            destination_verification=data.get("destination_verification"),
            platform_discovery=data.get("platform_discovery"),
            observation_fingerprint=data.get("observation_fingerprint", ""),
            verified_completed_operations=list(data.get("verified_completed_operations", [])),
            collected_facts=list(data.get("collected_facts", [])),
            failed_strategies=list(data.get("failed_strategies", [])),
            uncertain_operations=list(data.get("uncertain_operations", [])),
            constraint_version=int(data.get("constraint_version", 1)),
            normalized_state_history=list(data.get("normalized_state_history", [])),
            budgets=loaded_budgets,
            success_criteria=list(data.get("success_criteria", [])),
            required_capabilities=list(data.get("required_capabilities", [])),
            verification_debt=list(data.get("verification_debt", [])),
            document_epoch=int(data.get("document_epoch", 0)),
            milestone_no_progress=dict(data.get("milestone_no_progress", {})),
            field_states=dict(data.get("field_states", {})),
            active_field_slot=str(data.get("active_field_slot", "") or ""),
            active_field_id=str(data.get("active_field_id", "") or ""),
        )


__all__ = [
    "BrowserActionType",
    "BrowserTimeouts",
    "PageInteractionMode",
    "DestinationVerification",
    "FieldLifecycleState",
    "ActionSafetyClass",
    "InterruptionCategory",
    "TaskOutcomeClass",
    "BrowserFailureCode",
    "DynamicWidgetState",
    "ActionExecutionPolicy",
    "DynamicUIStateSnapshot",
    "VisualGroundingStatus",
    "CoordinateSpace",
    "ScreenshotGeometry",
    "VisualGroundingRequest",
    "VisualCandidateRegion",
    "VisualGroundingProposal",
    "VisualVerificationEvidence",
    "SemanticElement",
    "BrowserElementRef",
    "SemanticDOM",
    "BrowserAction",
    "BrowserActionResult",
    "BrowserTaskState",
    "BrowserTaskResult",
    "BrowserTaskStateEnum",
    "VALID_BROWSER_STATE_TRANSITIONS",
    "InvalidBrowserStateTransitionError",
    "BrowserMilestone",
    "BrowserGoal",
    "BrowserObservation",
    "BrowserDecision",
    "BrowserCheckpoint",
    "BrowserExecutionEvent",
    "BrowserTaskContext",
]

