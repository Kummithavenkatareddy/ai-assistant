"""
Authoritative Layer-1 Voice Intent Router for Buddy / Sam.
core/interaction/router.py

Answers immediately after STT: 'What kind of interaction is this?'
Produces an authoritative InteractionDecision (CHAT, TASK, TASK_CONTROL, CLARIFICATION, IGNORE)
without executing the task or invoking heavy planning layers.

Governing Principles:
1. Cheap-first evaluation hierarchy:
   - Input validation & STT noise -> IGNORE
   - Deterministic control & interruption -> TASK_CONTROL
   - Active pending interaction answering -> CLARIFICATION
   - Deterministic desktop / media / messaging / web actions -> TASK
   - Informational questions, explanations & chit-chat -> CHAT
   - Lightweight heuristic fallback -> CHAT / TASK
2. Zero downstream execution side-effects (does not invoke TaskScheduler, AgentHarness,
   PermissionManager, or browser/WhatsApp drivers).
3. Pure consumer of canonical SessionContext / TurnContext.
4. Emits structured VOICE_INTERACTION_CLASSIFIED event for full observability.
"""

from __future__ import annotations

import re
import threading
from typing import Optional, Dict, Any, List

from logs.logger import logger
from events.state import emit_event
from contracts.decision_routing import InteractionType, InteractionDecision, KNOWN_APP_NAMES
from interaction.sessions.context import SessionContext, TurnContext
from interaction.routing.laya_classifier import LayaIntentClassifier, get_laya_classifier
from interaction.routing.pending_resolver import PendingInteractionResolver, get_pending_interaction_resolver


# ---------------------------------------------------------------------------
# Deterministic Pattern Sets
# ---------------------------------------------------------------------------

_STT_NOISE_TOKENS = frozenset({
    "[noise]", "[silence]", "[applause]", "[music]", "[cough]", "[laughter]",
    "[blank_audio]", "<unk>", "...", "(noise)", "(silence)"
})


def normalize_addressing(text: str) -> str:
    """
    Strips leading or trailing conversational addressing phrases (e.g. 'Hey Sam,', ', Sam')
    while preserving the core command text.
    """
    if not text:
        return ""
    clean = text.strip()

    m_prefix = re.match(r"^(?:hey|hi|hello|ok|okay)?\s*\bsam\b[,:\s]+\s*", clean, re.IGNORECASE)
    if m_prefix:
        remainder = clean[m_prefix.end():].strip()
        if remainder:
            clean = remainder

    m_suffix = re.search(r"[,:\s]+\s*(?:hey|hi|hello|ok|okay)?\s*\bsam\b[.!?]*$", clean, re.IGNORECASE)
    if m_suffix:
        prefix_part = clean[:m_suffix.start()].strip()
        if prefix_part:
            clean = prefix_part

    return clean

_CONTROL_PATTERNS = [
    re.compile(r"^\b(stop|cancel|abort|halt|pause|resume|unpause|terminate|kill)\b", re.IGNORECASE),
    re.compile(r"^\b(never\s*mind|nevermind|forget\s*it|don'?t\s*do\s*that)\b", re.IGNORECASE),
    re.compile(r"^\b(cancel\s*(?:that|this|it|the\s*task|task)?)\b", re.IGNORECASE),
    re.compile(r"^\b(stop\s*(?:that|this|it|talking|listening|the\s*task|task)?)\b", re.IGNORECASE),
    re.compile(r"^\b(be\s*quiet|shut\s*up|quiet|silence)\b", re.IGNORECASE),
    re.compile(r"^\b(hold\s*on|wait\s*(?:a\s*(?:minute|sec|second))?)\b", re.IGNORECASE),
    re.compile(r"^\b(keep\s+going|go\s+on|carry\s+on|next\s+step|continue(?:\s+(?:that|this|the)\s+task|\s+to\s+the\s+next\s+step)?|proceed(?:\s+to\s+the\s+next\s+step)?)\b$", re.IGNORECASE),
    re.compile(r"^\b(new\s*request|new\s*task|start\s*over|different\s*request|start\s*a\s*new\s*request)\b", re.IGNORECASE),
]

_GREETING_PATTERNS = [
    re.compile(r"^\b(hi+|hello+|hey+|howdy|greetings|good\s+(?:morning|afternoon|evening|day|night))\b", re.IGNORECASE),
    re.compile(r"^\b(how\s+are\s+you|how'?s\s+it\s+going|what'?s\s+up|sup|who\s+are\s+you|what\s+can\s+you\s+do)\b", re.IGNORECASE),
    re.compile(r"^\b(are\s+you\s+(?:listening|there|awake|ready|online)|can\s+you\s+hear\s+me|do\s+you\s+hear\s+me)\b", re.IGNORECASE),
    re.compile(r"^\b(thank\s+you|thanks|nice\s+to\s+meet\s+you|you'?re\s+awesome|good\s+job)\b", re.IGNORECASE),
    re.compile(r"^\b(tell\s+me\s+a\s+joke|make\s+me\s+laugh|give\s+me\s+a\s+quote)\b", re.IGNORECASE),
]

_INFORMATIONAL_CHAT_PATTERNS = [
    # What is / What are / What was / What does / What's the difference
    re.compile(r"^(?:what\s+is|what\s+are|what\s+was|what\s+were|what\s+does|what'?s\s+(?:the\s+difference|a|an|your))\b", re.IGNORECASE),
    # How does ... work / How do ... work / How is
    re.compile(r"^(?:how\s+does|how\s+do|how\s+is|how\s+can|how\s+would)\b", re.IGNORECASE),
    # Explain / Can you explain
    re.compile(r"^(?:(?:can\s+you\s+|could\s+you\s+|please\s+)?explain)\b", re.IGNORECASE),
    # Tell me about / Tell me how / Tell me why
    re.compile(r"^(?:tell\s+me\s+(?:about|how|why|what))\b", re.IGNORECASE),
    # Why is / Why does / Why do
    re.compile(r"^(?:why\s+(?:is|does|do|are|would))\b", re.IGNORECASE),
    # Who is / Who was
    re.compile(r"^(?:who\s+(?:is|was|were|invented|created))\b", re.IGNORECASE),
    # Compare / Define / Describe
    re.compile(r"^(?:compare|define|describe)\b", re.IGNORECASE),
    # General time / date queries
    re.compile(r"^(?:what\s+time|what\s+day|what\s+date|when\s+is)\b", re.IGNORECASE),
]

_KNOWN_APP_NAMES = KNOWN_APP_NAMES


def _normalize_text(text: str) -> str:
    """Strips addressing, leading/trailing conversational filler, and trailing punctuation."""
    if not text:
        return ""
    clean = text.strip()

    # Prefix addressing (e.g., "Hey Sam,", "Sam,")
    m_prefix = re.match(r'^(?:hey|hi|hello|ok|okay)?\s*\bsam\b[,:\s]+\s*', clean, re.IGNORECASE)
    if m_prefix:
        remainder = clean[m_prefix.end():].strip()
        if remainder:
            clean = remainder

    # Suffix addressing (e.g., "... Sam.", "... hey Sam")
    m_suffix = re.search(r'[,:\s]+\s*(?:hey|hi|hello|ok|okay)?\s*\bsam\b[.!?]*$', clean, re.IGNORECASE)
    if m_suffix:
        prefix_part = clean[:m_suffix.start()].strip()
        if prefix_part:
            clean = prefix_part

    # Concurrent / background task conversational preambles (e.g. "While that's running,", "In the meantime,")
    m_concurrent = re.match(r'^(?:while\s+(?:that(?:[\'’]s|\s+is)\s+running|you(?:[\'’]re|\s+are)\s+(?:doing\s+that|working)|we\s+wait)|meanwhile|in\s+the\s+meantime|by\s+the\s+way)[,:\s]+\s*', clean, re.IGNORECASE)
    if m_concurrent:
        remainder = clean[m_concurrent.end():].strip()
        if remainder:
            clean = remainder

    # Conversational correction / follow-up / interruption prefixes (e.g. "Actually,", "Instead,", "Rather,", "Wait,", "No wait,")
    m_correction = re.match(r'^(?:actually|instead|rather|sorry|(?:no,?\s+)?wait|hold\s+on)[,:\s\-–—]+\s*', clean, re.IGNORECASE)
    if m_correction:
        remainder = clean[m_correction.end():].strip()
        if remainder:
            clean = remainder

    # Strip conversational polite / filler prefixes (e.g., "can you please", "could you", "please")
    m_polite = re.match(r'^(?:can\s+you(?:\s+please)?|could\s+you(?:\s+please)?|would\s+you(?:\s+please)?|please)\s+', clean, re.IGNORECASE)
    if m_polite:
        clean = clean[m_polite.end():].strip()

    # Strip trailing punctuation
    clean = re.sub(r'[.,!?;:]+$', '', clean).strip()
    return clean


class Layer1IntentRouter:
    """
    Authoritative Layer-1 Voice Intent Router for Buddy / Sam.
    Classifies normalized transcripts into canonical InteractionDecision.
    """

    def __init__(
        self,
        laya_classifier: Optional[LayaIntentClassifier] = None,
        pending_resolver: Optional[PendingInteractionResolver] = None,
    ) -> None:
        self._lock = threading.RLock()
        self._decision_count: int = 0
        self._laya_classifier = laya_classifier
        self._pending_resolver = pending_resolver

    @property
    def decision_count(self) -> int:
        with self._lock:
            return self._decision_count

    def reset_decision_count(self) -> None:
        with self._lock:
            self._decision_count = 0

    def classify(
        self,
        text: str,
        session_context: Optional[SessionContext] = None,
        turn_context: Optional[TurnContext] = None,
        session_id: Optional[str] = None,
        turn_id: Optional[str] = None,
        active_task_id: Optional[str] = None,
        pending_interaction: Optional[Dict[str, Any]] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> InteractionDecision:
        """
        Classifies incoming utterance into exactly one canonical InteractionDecision.
        Does not execute tasks or call heavy planners.
        """
        with self._lock:
            self._decision_count += 1

        original_text = text if text is not None else ""
        raw_trimmed = original_text.strip()

        # Resolve authoritative session & turn identities
        sess_id = session_id or (session_context.session_id if session_context else "default_session")
        t_id = turn_id or (turn_context.turn_id if turn_context else "default_turn")
        active_tid = active_task_id or (session_context.active_task_id if session_context else None)
        pending_int = pending_interaction or (session_context.pending_interaction if session_context else None)

        # Fallback to PendingInteractionManager if not in session_context
        if not pending_int:
            try:
                from interaction.pending.pending_interaction import get_pending_interaction_manager
                pim = get_pending_interaction_manager()
                active_pi = pim.get_active(sess_id)
                if active_pi:
                    pending_int = {
                        "interaction_id": active_pi.interaction_id,
                        "question": active_pi.question,
                        "task_id": active_pi.task_id,
                        "missing_slots": active_pi.missing_slots,
                    }
                    if not active_tid and active_pi.task_id:
                        active_tid = active_pi.task_id
            except Exception:
                pass

        # ------------------------------------------------------------------
        # Level 1: Input Validation & Noise (IGNORE)
        # ------------------------------------------------------------------
        if not raw_trimmed:
            decision = InteractionDecision(
                interaction_type=InteractionType.IGNORE,
                confidence=1.0,
                normalized_text="",
                original_text=original_text,
                reason="empty_transcript",
                session_id=sess_id,
                turn_id=t_id,
                active_task_id=active_tid,
                metadata=metadata or {},
            )
            self._emit_observability(decision)
            return decision

        if raw_trimmed.lower() in _STT_NOISE_TOKENS:
            decision = InteractionDecision(
                interaction_type=InteractionType.IGNORE,
                confidence=1.0,
                normalized_text=raw_trimmed,
                original_text=original_text,
                reason="stt_noise_token",
                session_id=sess_id,
                turn_id=t_id,
                active_task_id=active_tid,
                metadata=metadata or {},
            )
            self._emit_observability(decision)
            return decision

        norm_text = _normalize_text(raw_trimmed)
        lower_norm = norm_text.lower()

        is_explicit_text = str((metadata or {}).get("source") or "").upper() in (
            "TEXT", "TEXT_UI", "FLOATING_DOCK", "REACT_DESKTOP",
        )
        if not lower_norm:
            if is_explicit_text:
                # Intentional typed addressing (e.g., "Sam") should receive a helpful reply, never IGNORE!
                decision = InteractionDecision(
                    interaction_type=InteractionType.CHAT,
                    confidence=0.85,
                    normalized_text=raw_trimmed,
                    original_text=original_text,
                    reason="explicit_typed_greeting",
                    session_id=sess_id,
                    turn_id=t_id,
                    active_task_id=active_tid,
                    metadata=metadata or {},
                )
                self._emit_observability(decision)
                return decision
            # Utterance was purely addressing with no content (e.g., ambient "Sam")
            decision = InteractionDecision(
                interaction_type=InteractionType.IGNORE,
                confidence=0.9,
                normalized_text="",
                original_text=original_text,
                reason="addressing_only_without_content",
                session_id=sess_id,
                turn_id=t_id,
                active_task_id=active_tid,
                metadata=metadata or {},
            )
            self._emit_observability(decision)
            return decision

        # ------------------------------------------------------------------
        # Level 2: Deterministic Task Control (TASK_CONTROL)
        # ------------------------------------------------------------------
        for pat in _CONTROL_PATTERNS:
            if pat.search(lower_norm):
                decision = InteractionDecision(
                    interaction_type=InteractionType.TASK_CONTROL,
                    confidence=0.99,
                    normalized_text=norm_text,
                    original_text=original_text,
                    reason="deterministic_control_command",
                    session_id=sess_id,
                    turn_id=t_id,
                    active_task_id=active_tid,
                    metadata=metadata or {},
                )
                self._emit_observability(decision)
                return decision

        # ------------------------------------------------------------------
        # Level 3: Active Confirmation & Clarification (PendingInteractionResolver)
        # ------------------------------------------------------------------
        resolver = self._pending_resolver or get_pending_interaction_resolver()
        pending_decision = resolver.resolve(
            text=norm_text or raw_trimmed,
            session_id=sess_id,
            turn_id=t_id,
            session_context=session_context,
            active_task_id=active_tid,
            pending_interaction=pending_int,
            metadata=metadata,
        )
        if pending_decision is not None:
            self._emit_observability(pending_decision)
            return pending_decision

        # ------------------------------------------------------------------
        # Deterministic Fast-Path Patterns (Instant O(1) Evaluation)
        # ------------------------------------------------------------------
        for pat in _GREETING_PATTERNS:
            if pat.search(lower_norm):
                decision = InteractionDecision(
                    interaction_type=InteractionType.CHAT,
                    confidence=0.98,
                    normalized_text=norm_text,
                    original_text=original_text,
                    reason="conversational_greeting_or_chit_chat",
                    session_id=sess_id,
                    turn_id=t_id,
                    active_task_id=active_tid,
                    metadata={"decision_source": "deterministic_greeting", **(metadata or {})},
                )
                self._emit_observability(decision)
                return decision

        # Check explicit V4 capability action queries BEFORE generic informational CHAT patterns
        if self._is_v4_capability_task(lower_norm):
            decision = InteractionDecision(
                interaction_type=InteractionType.TASK,
                confidence=0.96,
                normalized_text=norm_text,
                original_text=original_text,
                reason="deterministic_v4_capability_task",
                session_id=sess_id,
                turn_id=t_id,
                active_task_id=active_tid,
                metadata={"decision_source": "deterministic_action", **(metadata or {})},
            )
            self._emit_observability(decision)
            return decision

        for pat in _INFORMATIONAL_CHAT_PATTERNS:
            if pat.search(lower_norm):
                decision = InteractionDecision(
                    interaction_type=InteractionType.CHAT,
                    confidence=0.96,
                    normalized_text=norm_text,
                    original_text=original_text,
                    reason="general_informational_or_reasoning_question",
                    session_id=sess_id,
                    turn_id=t_id,
                    active_task_id=active_tid,
                    metadata={"decision_source": "deterministic_informational", **(metadata or {})},
                )
                self._emit_observability(decision)
                return decision

        if self._is_action_oriented_task(lower_norm):
            decision = InteractionDecision(
                interaction_type=InteractionType.TASK,
                confidence=0.95,
                normalized_text=norm_text,
                original_text=original_text,
                reason="action_oriented_desktop_or_external_task",
                session_id=sess_id,
                turn_id=t_id,
                active_task_id=active_tid,
                metadata={"decision_source": "deterministic_action", **(metadata or {})},
            )
            self._emit_observability(decision)
            return decision

        # ------------------------------------------------------------------
        # Level 4: Laya System 1 Decision Engine (never cold-block live turns)
        # ------------------------------------------------------------------
        injected_laya = self._laya_classifier is not None
        laya = self._laya_classifier or get_laya_classifier()
        laya_eligible = injected_laya or (
            getattr(laya, "is_available", False)
            and (not hasattr(laya, "is_live_voice_enabled") or laya.is_live_voice_enabled())
        )
        if laya_eligible and not getattr(laya, "_load_error", None):
            try:
                laya_res = laya.classify(
                    text=norm_text or raw_trimmed,
                    session_id=sess_id,
                    turn_id=t_id,
                )
                if not laya_res.fallback_used:
                    decision = InteractionDecision(
                        interaction_type=laya_res.interaction_type,
                        confidence=laya_res.confidence,
                        normalized_text=norm_text,
                        original_text=original_text,
                        reason=laya_res.reason,
                        session_id=sess_id,
                        turn_id=t_id,
                        active_task_id=active_tid,
                        metadata={
                            "probabilities": laya_res.probabilities,
                            "latency_ms": laya_res.latency_ms,
                            "model": laya_res.model_name,
                            "device": laya_res.device,
                            "decision_source": "laya_system1",
                            **(metadata or {})
                        },
                    )
                    self._emit_observability(decision)
                    return decision
            except Exception as le:
                logger.debug(f"[Layer1IntentRouter] Laya classification notice: {le}")

        # ------------------------------------------------------------------
        # Level 5: Conservative Heuristic Fallback
        # ------------------------------------------------------------------

        # ------------------------------------------------------------------
        # Level 6: Lightweight Fallback Classification
        # ------------------------------------------------------------------
        # If utterance ends with '?' or contains exploratory question words, CHAT
        if lower_norm.endswith("?") or any(w in lower_norm for w in ("how", "what", "why", "who", "when", "where", "can you", "should i")):
            decision = InteractionDecision(
                interaction_type=InteractionType.CHAT,
                confidence=0.85,
                normalized_text=norm_text,
                original_text=original_text,
                reason="fallback_inquiry_query",
                session_id=sess_id,
                turn_id=t_id,
                active_task_id=active_tid,
                metadata=metadata or {},
            )
            self._emit_observability(decision)
            return decision

        # If utterance begins with imperative command verbs
        if re.match(r"^(?:search|create|delete|remove|download|install|write|read|check|show|list|find|look\s+up|latest\s+news|set|schedule|update)\b", lower_norm):
            decision = InteractionDecision(
                interaction_type=InteractionType.TASK,
                confidence=0.88,
                normalized_text=norm_text,
                original_text=original_text,
                reason="fallback_imperative_command",
                session_id=sess_id,
                turn_id=t_id,
                active_task_id=active_tid,
                metadata=metadata or {},
            )
            self._emit_observability(decision)
            return decision

        # Safe default for continuous voice session: open conversational dialogue
        decision = InteractionDecision(
            interaction_type=InteractionType.CHAT,
            confidence=0.80,
            normalized_text=norm_text,
            original_text=original_text,
            reason="default_conversational_dialogue",
            session_id=sess_id,
            turn_id=t_id,
            active_task_id=active_tid,
            metadata=metadata or {},
        )
        self._emit_observability(decision)
        return decision

    # Convenience alias for Layer-1 routing
    route_interaction = classify

    def _is_strong_new_task(self, text: str) -> bool:
        """Determines if an utterance is an explicit new task command that overrides pending interaction."""
        m_app = re.match(r"^(?:open|launch|start|close)\s+([a-zA-Z0-9_\s]+)", text)
        if m_app:
            remainder = m_app.group(1).strip()
            words = remainder.split()
            first_word = words[0] if words else ""
            if remainder in _KNOWN_APP_NAMES or first_word in _KNOWN_APP_NAMES:
                return True
            if re.match(r"^(?:a\s+|the\s+)?(?:pdf|document|file)\b", remainder):
                return True
        if re.match(r"^(?:play|listen\s+to)\s+(?:music|spotify|song|\w+)", text):
            return True
        if re.match(r"^(?:send\s+(?:a\s+)?message|send\s+whatsapp|message\s+\w+)", text):
            return True
        return False

    def _is_v4_capability_task(self, text: str) -> bool:
        """Identify explicit V4 project/Git/Spotify/WhatsApp status & action queries."""
        if re.match(r"^(?:what\s+(?:is\s+the\s+status\s+of\s+my\s+.+?\s+project|branch\s+am\s+i\s+on|was\s+(?:my|the)\s+last(?:est)?\s+commit|files?\s+are\s+modified|song\s+is\s+(?:currently\s+)?playing|track\s+is\s+(?:currently\s+)?playing|is\s+(?:currently\s+)?playing(?:\s+on\s+spotify)?)|what'?s\s+(?:currently\s+)?playing(?:\s+on\s+spotify)?|is\s+the\s+repo(?:sitory)?\s+clean)\b", text):
            return True
        if re.match(r"^(?:check|inspect|show|get)\s+(?:my\s+|the\s+)?(?:.+?\s+)?(?:project\s+status|git\s+status|repo(?:sitory)?\s+status|branch|latest\s+commit|staged\s+changes|diff)\b", text):
            return True
        if re.match(r"^(?:read|summarize|show|check)\s+(?:.+?'s\s+|my\s+)?(?:latest\s+|recent\s+|last\s+\d+\s+|unread\s+)?(?:whatsapp\s+)?messages?\b", text):
            return True
        if re.match(r"^(?:reply\s+to\s+.+|respond\s+to\s+.+)\b", text):
            return True
        if re.match(r"^(?:next|previous|prev|skip|restart)\s+(?:song|track|music|it)\b", text):
            return True
        return False

    def _is_action_oriented_task(self, text: str) -> bool:
        """Identifies action-oriented desktop/web/messaging tasks."""
        # 1. Direct App Launches / Closes / Compound: "open chrome", "launch vscode", "start spotify", "open spotify and play songs"
        m_app = re.match(r"^(?:open|launch|start|close|quit|switch\s+to)\s+([a-zA-Z0-9_\s]+)", text)
        if m_app:
            remainder = m_app.group(1).strip()
            words = remainder.split()
            first_word = words[0] if words else ""
            two_words = " ".join(words[:2]) if len(words) >= 2 else ""
            if remainder in _KNOWN_APP_NAMES or first_word in _KNOWN_APP_NAMES or two_words in _KNOWN_APP_NAMES:
                return True
            # File / Document opening: "open pdf file", "open a pdf file", "open document"
            if re.match(r"^(?:a\s+|the\s+)?(?:pdf|document|file|text\s+file|image|photo)\b", remainder):
                return True

        # 2. Web / Browser searches & automation
        # "search for Python asyncio documentation", "open browser and search for Docker", "search recent malayalam movies"
        if re.match(r"^(?:search(?:\s+(?:for|google\s+for|web\s+for|the\s+web\s+for|on\s+google\s+for))?|look\s*up|find\s+recent|latest\s+news(?:\s+(?:on|about|for))?|google|browse\s+(?:to|for)|navigate\s+to)\b", text):
            return True
        if re.match(r"^(?:open|launch|start)\s+(?:the\s+)?(?:browser|chrome|google\s+chrome)\s+(?:and|then|\,)\s+search\b", text):
            return True
        if re.match(r"^(?:search\s+.+?\s+(?:on|in)\s+(?:google|youtube|bing|github|browser))$", text):
            return True
        if re.match(r"^(?:open|go\s+to|visit)\s+(?:youtube|github|google|reddit|twitter|gmail|https?://|www\.)\b", text):
            return True

        # 3. Messaging / WhatsApp: "send Suhas good night on WhatsApp", "send a message to Harsh"
        if re.match(r"^(?:send\s+.+?\s+on\s+whatsapp|whatsapp\s+.+|message\s+.+|send\s+(?:a\s+)?message\s+to\s+.+)\b", text):
            return True

        # 4. Media playback: "play my Python playlist", "play music on spotify"
        if re.match(r"^(?:play|listen\s+to)\s+(.+)$", text):
            # Guard against conversational statements like "play nice"
            if not text.startswith("play nice") and not text.startswith("play along"):
                return True

        # 5. System controls: "volume up", "mute", "lock screen"
        if re.match(r"^(?:volume\s+(?:up|down)|turn\s+(?:up|down)\s+the\s+volume|mute|unmute|lock\s+(?:screen|pc|computer)|take\s+a\s+screenshot)\b", text):
            return True

        # 6. Terminal / Execution / Contextual Git & Project Inspection
        if re.match(r"^(?:run|execute)\s+(?:command\s+|terminal\s+|git\s+|python\s+|npm\s+|dir\b|ls\b)", text):
            return True
        if re.match(r"^(?:check|inspect|show|get)\s+(?:my\s+|the\s+)?(?:.+?\s+)?(?:project\s+status|git\s+status|repo(?:sitory)?\s+status|branch|latest\s+commit|staged\s+changes|diff)\b", text):
            return True
        if re.match(r"^(?:what\s+(?:branch\s+am\s+i\s+on|was\s+(?:my|the)\s+last(?:est)?\s+commit|is\s+the\s+status\s+of\s+my\s+.+?\s+project|files?\s+are\s+modified|song\s+is\s+(?:currently\s+)?playing|track\s+is\s+(?:currently\s+)?playing|is\s+(?:currently\s+)?playing(?:\s+on\s+spotify)?)|what'?s\s+(?:currently\s+)?playing(?:\s+on\s+spotify)?|is\s+the\s+repo(?:sitory)?\s+clean)\b", text):
            return True

        # 7. Spotify playback & follow-up controls
        if re.match(r"^(?:next|previous|prev|skip|restart)\s+(?:song|track|music|it)\b", text):
            return True
        if re.match(r"^(?:pause|resume)\s+(?:spotify|music|the\s+song|the\s+track|it)\b", text):
            return True

        # 8. WhatsApp read / summarize / contextual reply
        if re.match(r"^(?:read|summarize|show|check)\s+(?:.+?'s\s+|my\s+)?(?:latest\s+|recent\s+|last\s+\d+\s+|unread\s+)?(?:whatsapp\s+)?messages?\b", text):
            return True
        if re.match(r"^(?:reply\s+to\s+.+|respond\s+to\s+.+)\b", text):
            return True

        # 9. Task retry / re-execution
        if re.match(r"^(?:retry(?:\s+(?:that|this|it|the\s+task|task|action))?|try\s+again)\b", text):
            return True

        return False

    def _emit_observability(self, decision: InteractionDecision) -> None:
        """Dispatches structured event for UI, observability logs, and event streams."""
        payload = {
            "session_id": decision.session_id,
            "turn_id": decision.turn_id,
            "interaction_type": decision.interaction_type.value,
            "confidence": decision.confidence,
            "active_task_id": decision.active_task_id,
            "reason": decision.reason,
            "normalized_text": decision.normalized_text,
        }
        logger.info(
            f"[LAYER1_ROUTER] Classified utterance as {decision.interaction_type.value} "
            f"(confidence={decision.confidence:.2f}, reason={decision.reason}, "
            f"session_id={decision.session_id}, turn_id={decision.turn_id})"
        )
        try:
            emit_event("VOICE_INTERACTION_CLASSIFIED", payload)
        except Exception as e:
            logger.debug(f"[Layer1IntentRouter] emit_event notice: {e}")

        try:
            from events.bus import get_event_bus
            eb = get_event_bus()
            eb.publish("VOICE_INTERACTION_CLASSIFIED", payload)
            eb.publish("INTERACTION_DECISION_FINALIZED", decision.to_dict())
        except Exception:
            pass


# ---------------------------------------------------------------------------
# Singleton Accessors
# ---------------------------------------------------------------------------

_global_layer1_router: Optional[Layer1IntentRouter] = None
_l1_lock = threading.Lock()


def get_layer1_intent_router() -> Layer1IntentRouter:
    """Returns thread-safe singleton Layer1IntentRouter instance."""
    global _global_layer1_router
    if _global_layer1_router is None:
        with _l1_lock:
            if _global_layer1_router is None:
                _global_layer1_router = Layer1IntentRouter()
    return _global_layer1_router


def reset_layer1_intent_router() -> None:
    """Resets singleton Layer1IntentRouter instance (primarily for testing)."""
    global _global_layer1_router
    with _l1_lock:
        _global_layer1_router = None
