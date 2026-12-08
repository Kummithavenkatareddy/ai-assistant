"""
Intentional Speech / Addressing Gate for Sam.

Evaluates whether a completed STT transcript was intentionally addressed to Sam,
preventing ambient or casual speech from reaching UnifiedInputPipeline.

Pipeline position:
    STT transcript
        ↓
    IntentionalSpeechGate.evaluate()
        ↓
    ACCEPT / UNCERTAIN / DISCARD

Design principles:
    - Deterministic, lightweight, local, fast, explainable.
    - No LLM calls, no network dependency.
    - Provider-independent (works with Local STT, Sarvam STT, etc.).
    - Does NOT touch microphone hardware or audio streams.
    - Configurable thresholds via settings.json "intentional_speech" key.
"""

from __future__ import annotations

import re
from enum import Enum
from dataclasses import dataclass, field
from typing import List, Optional, Dict, Any

from logs.logger import logger


# ---------------------------------------------------------------------------
# Decision types
# ---------------------------------------------------------------------------

class SpeechCategory(str, Enum):
    """Classification of detected speech intent."""
    DIRECT_COMMAND = "DIRECT_COMMAND"
    FOLLOW_UP = "FOLLOW_UP"
    UNCERTAIN = "UNCERTAIN"
    CASUAL_SPEECH = "CASUAL_SPEECH"


class SpeechDecision(str, Enum):
    """Final gate decision."""
    ACCEPT = "ACCEPT"
    UNCERTAIN = "UNCERTAIN"
    DISCARD = "DISCARD"


@dataclass
class IntentionalSpeechResult:
    """Result of intentional speech evaluation."""
    accepted: bool
    decision: SpeechDecision
    category: SpeechCategory
    score: float
    reasons: List[str] = field(default_factory=list)
    transcript: str = ""
    normalized_transcript: str = ""


def strip_addressing_prefix(text: str) -> str:
    """
    Strips explicit Sam addressing prefixes ('hey sam', 'hi sam', 'ok sam', 'sam')
    from the beginning of a user utterance, leaving only the underlying command.
    """
    if not text:
        return ""
    return re.sub(
        r'^(?:(?:hey|hi|okay|ok)\s+sam|sam)\b[\s,.:!?-]*',
        '',
        text.strip(),
        flags=re.IGNORECASE
    ).strip()


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

@dataclass
class IntentionalSpeechConfig:
    """Configuration for the intentional speech gate."""
    enabled: bool = True
    accept_threshold: float = 0.65
    uncertain_threshold: float = 0.40
    # Signal weights
    weight_active_session: float = 0.40
    weight_waiting_for_user: float = 0.45
    weight_explicit_addressing: float = 0.50
    weight_command_likeness: float = 0.30
    weight_follow_up: float = 0.30
    weight_low_quality_penalty: float = -0.20


def load_intentional_speech_config() -> IntentionalSpeechConfig:
    """Load config from settings.json, falling back to defaults."""
    try:
        from config.settings import load_settings
        cfg = load_settings().get("intentional_speech", {})
        if not cfg:
            return IntentionalSpeechConfig()
        return IntentionalSpeechConfig(
            enabled=cfg.get("enabled", True),
            accept_threshold=float(cfg.get("accept_threshold", 0.65)),
            uncertain_threshold=float(cfg.get("uncertain_threshold", 0.40)),
            weight_active_session=float(cfg.get("weight_active_session", 0.40)),
            weight_waiting_for_user=float(cfg.get("weight_waiting_for_user", 0.45)),
            weight_explicit_addressing=float(cfg.get("weight_explicit_addressing", 0.50)),
            weight_command_likeness=float(cfg.get("weight_command_likeness", 0.30)),
            weight_follow_up=float(cfg.get("weight_follow_up", 0.30)),
            weight_low_quality_penalty=float(cfg.get("weight_low_quality_penalty", -0.20)),
        )
    except Exception:
        return IntentionalSpeechConfig()


# ---------------------------------------------------------------------------
# Pattern definitions
# ---------------------------------------------------------------------------

# Explicit Sam addressing patterns
_SAM_ADDRESS_PATTERNS = [
    re.compile(r"^(?:hey|hi|okay|ok)\s+sam\b", re.IGNORECASE),
    re.compile(r"^sam[\s,]", re.IGNORECASE),
    re.compile(r"\bsam\b", re.IGNORECASE),
]

# Command-like patterns (imperative verbs, questions, requests)
_COMMAND_PATTERNS = [
    # Imperative verbs at start
    re.compile(
        r"^(?:open|close|launch|start|stop|play|pause|show|hide|find|search|send|tell|"
        r"set|turn|switch|run|check|look|create|delete|move|copy|paste|save|download|"
        r"upload|install|update|call|message|email|remind|schedule|cancel|undo|redo|"
        r"maximize|minimize|mute|unmute|lock|unlock|type|write|read|list|go|navigate|"
        r"scroll|click|press|select|refresh|restart|shutdown|log|connect|disconnect|"
        r"enable|disable|activate|deactivate|add|remove|change|increase|decrease|translate|"
        r"explain|summarize|calculate|convert|compare)\b",
        re.IGNORECASE,
    ),
    # Question patterns
    re.compile(
        r"^(?:what|when|where|who|how|why|which|is|are|do|does|did|can|could|will|would|should|"
        r"have|has|was|were)\b.*\??\s*$",
        re.IGNORECASE,
    ),
    # "Can you..." / "Could you..." / "Please..."
    re.compile(r"^(?:can|could|would|will)\s+you\b", re.IGNORECASE),
    re.compile(r"^please\b", re.IGNORECASE),
    # "I want..." / "I need..."
    re.compile(r"^i\s+(?:want|need|would\s+like)\b", re.IGNORECASE),
]

# Follow-up patterns (short continuations in active conversation)
_FOLLOW_UP_PATTERNS = [
    re.compile(r"^(?:and|also|what\s+about|how\s+about|or)\b", re.IGNORECASE),
    re.compile(r"^(?:yes|no|yeah|yep|nope|sure|okay|ok|right|correct|exactly|continue|proceed|resume)\s*[.!?]?\s*$", re.IGNORECASE),
    re.compile(r"^(?:do\s+(?:it|that)|try\s+(?:it|that|again)|send\s+it|open\s+it|close\s+it|"
               r"show\s+(?:it|me|that)|tell\s+me|go\s+ahead|never\s*mind|cancel\s+(?:it|that))\s*[.!?]?\s*$",
               re.IGNORECASE),
    re.compile(r"^(?:the\s+)?(?:next|previous|last|first|other|same)\s+(?:one|thing|option|step)\s*[.!?]?\s*$",
               re.IGNORECASE),
    re.compile(r"^(?:next\s+step|stop\s+talking|stop\s+speaking|stop|wait|hold\s+on)\s*[.!?]?\s*$", re.IGNORECASE),
    re.compile(r"^(?:are\s+you\s+)?still\s+(?:listening|there)\s*[.!?]?\s*$", re.IGNORECASE),
    re.compile(r"^(?:this|that)\s+one\s*[.!?]?\s*$", re.IGNORECASE),
    re.compile(r"^(?:now|then|next|so)\s+(?:play|search|open|launch|start|show|find|do|try|give|tell)\b", re.IGNORECASE),
    re.compile(r"^play\s+this(?:\s+one)?\b", re.IGNORECASE),
]

# Casual / ambient speech patterns (not directed at assistant)
_CASUAL_PATTERNS = [
    re.compile(r"^(?:hmm+|huh|uh+|um+|ah+|oh+|wow|ooh|oops|whoa)\s*[.!?,]*\s*$", re.IGNORECASE),
    re.compile(r"^(?:(?:hmm+|huh|uh+|um+|ah+|oh+|wow|ooh|oops|whoa)\s*[,.]?\s*)?(?:that's\s+(?:interesting|nice|cool|great|fine|good|funny|weird|strange|okay))\s*[.!?]?\s*$",
               re.IGNORECASE),
    re.compile(r"^(?:i\s+don'?t\s+know|i\s+guess|i\s+think\s+so|maybe|probably|perhaps|"
               r"let'?s\s+see|we'?ll\s+see|i\s+see|right|okay|alright)\s*[.!?]?\s*$",
               re.IGNORECASE),
    re.compile(r"^(?:yeah|yep|nah|nope)\s*[,.]?\s*(?:probably|maybe|i\s+think|i\s+guess)\s*[.!?]?\s*$",
               re.IGNORECASE),
]


# ---------------------------------------------------------------------------
# Gate implementation
# ---------------------------------------------------------------------------

class IntentionalSpeechGate:
    """
    Evaluates whether a transcript was intentionally addressed to Sam.

    Uses multiple lightweight signals:
        - Conversation state (ACTIVE_LISTENING, WAITING_FOR_USER)
        - Explicit addressing ("Sam, ...", "Hey Sam, ...")
        - Command-likeness (imperative verbs, questions)
        - Follow-up patterns (short continuations)
        - Casual speech detection (ambient phrases)

    Does NOT:
        - Open microphone or audio streams
        - Call LLM or network APIs
        - Depend on STT provider identity
    """

    def __init__(self, config: Optional[IntentionalSpeechConfig] = None):
        self.config = config or load_intentional_speech_config()

    def evaluate(
        self,
        transcript: str,
        conversation_state: str = "IDLE",
        turn_count: int = 0,
    ) -> IntentionalSpeechResult:
        """
        Evaluate whether the transcript is intentional speech directed at Sam.

        Args:
            transcript: The STT transcript text.
            conversation_state: Current ConversationSessionState value string
                (e.g. "ACTIVE_LISTENING", "WAITING_FOR_USER", "IDLE").
            turn_count: Number of completed turns in the current session.

        Returns:
            IntentionalSpeechResult with decision, score, category, and reasons.
        """
        # If gate is disabled, accept everything
        if not self.config.enabled:
            return IntentionalSpeechResult(
                accepted=True,
                decision=SpeechDecision.ACCEPT,
                category=SpeechCategory.DIRECT_COMMAND,
                score=1.0,
                reasons=["gate_disabled"],
                transcript=transcript,
            )

        clean = (transcript or "").strip()
        if not clean:
            return IntentionalSpeechResult(
                accepted=False,
                decision=SpeechDecision.DISCARD,
                category=SpeechCategory.CASUAL_SPEECH,
                score=0.0,
                reasons=["empty_transcript"],
                transcript=transcript,
            )

        score = 0.0
        reasons: List[str] = []

        # --- Signal A: Conversation state ---
        is_active_session = conversation_state in (
            "ACTIVE_LISTENING", "TRANSCRIBING", "INPUT_READY", "PROCESSING",
            "SPEAKING", "INTERRUPTING",
        )
        is_waiting = conversation_state == "WAITING_FOR_USER"

        if is_active_session:
            score += self.config.weight_active_session
            reasons.append("active_session")
        elif is_waiting:
            score += self.config.weight_waiting_for_user
            reasons.append("waiting_for_user")
        # IDLE state contributes no positive signal

        # --- Signal A2: Active Pending Clarification / Slot Interaction ---
        is_pending_response = False
        try:
            from interaction.pending.pending_interaction import get_pending_interaction_manager
            pim = get_pending_interaction_manager()
            active_pi = pim.get_active()
            if active_pi and not getattr(active_pi, "is_expired", False) and not getattr(active_pi, "resolved", False):
                is_pending_response = True
                score += 0.50
                reasons.append("pending_interaction_response")
        except Exception:
            pass

        # --- Signal B: Explicit Sam addressing ---
        has_sam_address = self._check_addressing(clean)
        if has_sam_address:
            score += self.config.weight_explicit_addressing
            reasons.append("explicit_sam_addressing")

        # --- Signal C: Command-likeness ---
        is_command = self._check_command_likeness(clean)
        if is_command:
            score += self.config.weight_command_likeness
            reasons.append("command_like")

        # --- Signal D: Follow-up pattern ---
        is_follow_up = self._check_follow_up(clean)
        if is_follow_up and (is_active_session or is_waiting or turn_count > 0 or is_pending_response):
            score += self.config.weight_follow_up
            reasons.append("follow_up_pattern")

        # --- Signal E: Casual speech penalty (suppressed if responding to pending interaction) ---
        is_casual = self._check_casual(clean)
        if is_casual and not is_pending_response:
            # Only apply full penalty if no other strong signals
            if not has_sam_address and not is_command and not is_follow_up:
                score += self.config.weight_low_quality_penalty
                reasons.append("casual_phrase")
            elif is_casual and not has_sam_address:
                # Mild penalty even with some signals
                score += self.config.weight_low_quality_penalty * 0.5
                reasons.append("mild_casual_penalty")

        # --- Signal E2: Active continuous-session coherent speech ---
        # Once wakeword has activated a session, natural statements and multi-word
        # follow-ups ("tell me more", "I'm so happy to be here", "today's news in chrome")
        # should be accepted unless clearly ambient filler noise.
        words_alpha = [w for w in re.findall(r"[A-Za-z0-9']+", clean) if len(w) >= 1]
        is_coherent_conversational = (
            (is_active_session or is_waiting)
            and not is_casual
            and (len(words_alpha) >= 2 or is_command or is_follow_up or is_pending_response)
        )
        if is_coherent_conversational and score < self.config.accept_threshold:
            score = self.config.accept_threshold
            reasons.append("active_session_conversational")

        # --- Clamp and round score (avoid float imprecision at boundaries) ---
        score = round(max(0.0, min(1.0, score)), 3)

        # --- Determine category ---
        category = self._classify(
            has_sam_address=has_sam_address,
            is_command=is_command,
            is_follow_up=is_follow_up,
            is_casual=is_casual,
            is_active_session=is_active_session,
            is_waiting=is_waiting,
        )

        # --- Determine decision ---
        if score >= self.config.accept_threshold:
            decision = SpeechDecision.ACCEPT
            accepted = True
        elif score >= self.config.uncertain_threshold:
            decision = SpeechDecision.UNCERTAIN
            accepted = False
        else:
            decision = SpeechDecision.DISCARD
            accepted = False

        normalized = strip_addressing_prefix(clean)
        result = IntentionalSpeechResult(
            accepted=accepted,
            decision=decision,
            category=category,
            score=score,
            reasons=reasons,
            transcript=clean,
            normalized_transcript=normalized if normalized else clean,
        )

        # --- Observability ---
        self._log_decision(result)

        return result

    # ----- Signal detectors -----

    @staticmethod
    def _check_addressing(text: str) -> bool:
        """Check if transcript explicitly addresses Sam."""
        for pattern in _SAM_ADDRESS_PATTERNS:
            if pattern.search(text):
                return True
        return False

    @staticmethod
    def _check_command_likeness(text: str) -> bool:
        """Check if transcript looks like a command or question."""
        # 1. Check original text
        for pattern in _COMMAND_PATTERNS:
            if pattern.search(text):
                return True
        # 2. Check after stripping Sam addressing prefix
        stripped = strip_addressing_prefix(text)
        if stripped and stripped != text:
            for pattern in _COMMAND_PATTERNS:
                if pattern.search(stripped):
                    return True
        # 3. Check after stripping conversational prefixes (now, please, then, just, so, etc.)
        candidates = [text]
        if stripped and stripped != text:
            candidates.append(stripped)
        conv_prefixes = re.compile(
            r'^(?:now|please|then|just|so|also|next|and\s+now|can\s+you(?:\s+please)?|could\s+you(?:\s+please)?)\b[\s,.:!?-]*',
            re.IGNORECASE
        )
        for c in candidates:
            c_stripped = conv_prefixes.sub('', c).strip()
            if c_stripped and c_stripped != c:
                for pattern in _COMMAND_PATTERNS:
                    if pattern.search(c_stripped):
                        return True
        return False

    @staticmethod
    def _check_follow_up(text: str) -> bool:
        """Check if transcript looks like a conversational follow-up."""
        for pattern in _FOLLOW_UP_PATTERNS:
            if pattern.search(text):
                return True
        return False

    @staticmethod
    def _check_casual(text: str) -> bool:
        """Check if transcript looks like casual/ambient speech."""
        for pattern in _CASUAL_PATTERNS:
            if pattern.search(text):
                return True
        return False

    @staticmethod
    def _classify(
        has_sam_address: bool,
        is_command: bool,
        is_follow_up: bool,
        is_casual: bool,
        is_active_session: bool,
        is_waiting: bool,
    ) -> SpeechCategory:
        """Classify the speech into a category."""
        if has_sam_address or is_command:
            return SpeechCategory.DIRECT_COMMAND
        if is_follow_up and (is_active_session or is_waiting):
            return SpeechCategory.FOLLOW_UP
        if is_casual and not is_command and not has_sam_address:
            return SpeechCategory.CASUAL_SPEECH
        return SpeechCategory.UNCERTAIN

    @staticmethod
    def _log_decision(result: IntentionalSpeechResult) -> None:
        """Structured observability logging."""
        log_msg = (
            f"[IntentionalSpeech]\n"
            f"  transcript=\"{result.transcript[:80]}\"\n"
            f"  category={result.category.value}\n"
            f"  score={result.score:.3f}\n"
            f"  decision={result.decision.value}\n"
            f"  reasons={result.reasons}"
        )
        if result.decision == SpeechDecision.ACCEPT:
            logger.info(log_msg)
        elif result.decision == SpeechDecision.UNCERTAIN:
            logger.info(log_msg)
        else:
            logger.debug(log_msg)


# ---------------------------------------------------------------------------
# Module-level singleton
# ---------------------------------------------------------------------------

_gate_instance: Optional[IntentionalSpeechGate] = None


def get_intentional_speech_gate() -> IntentionalSpeechGate:
    """Returns singleton IntentionalSpeechGate instance."""
    global _gate_instance
    if _gate_instance is None:
        _gate_instance = IntentionalSpeechGate()
    return _gate_instance
