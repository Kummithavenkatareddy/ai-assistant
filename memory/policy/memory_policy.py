"""
Memory Write Policy and Sanitization Boundary for Sam Persistent Memory (R3).

Responsibilities:
1. Determines whether input/event should become persistent long-term memory.
2. Rejects and redacts secrets, credentials, API keys, tokens, and passwords.
3. Filters out transient tasks ("open spotify", "search buses", "click button").
4. Recognizes explicit remember/forget commands.
5. Resolves deduplication and contradiction semantics with lifecycle states.
"""

from __future__ import annotations

import re
from typing import Optional, List, Dict, Any, Tuple

from logs.logger import logger
from memory.models import (
    MemoryItem,
    MemoryType,
    MemoryStatus,
    SensitivityLevel,
    MemoryPolicyDecision,
)
from memory.storage.sqlite_store import AuthoritativeMemoryStore, get_memory_store


# Regex patterns identifying secrets and credentials that must NEVER be persisted or embedded
SECRET_PATTERNS = [
    re.compile(r"(?i)(?:api[_-]?key|secret|token|password|auth|bearer)\s*[:=]\s*['\"]?([a-zA-Z0-9_\-\.]{12,})['\"]?"),
    re.compile(r"sk-[a-zA-Z0-9]{20,}"),
    re.compile(r"ghp_[a-zA-Z0-9]{20,}"),
    re.compile(r"AIza[0-9A-Za-z-_]{35}"),
    re.compile(r"-----BEGIN (?:RSA )?PRIVATE KEY-----"),
    re.compile(r"bearer\s+[a-zA-Z0-9_\-\.]{20,}", re.IGNORECASE),
]

# Patterns for transient operational commands or temporary scheduling state that must NOT become long-term memory
TRANSIENT_COMMAND_PATTERNS = [
    re.compile(r"^(?:open|launch|start|run|close|quit|stop)\s+(?:spotify|chrome|youtube|whatsapp|browser|notepad|app)", re.IGNORECASE),
    re.compile(r"^(?:search|find|lookup|google)\s+(?:for\s+)?(?:buses|trains|flights|weather|tomorrow|today|tickets)", re.IGNORECASE),
    re.compile(r"^(?:play|pause|resume|skip|next|mute|unmute)", re.IGNORECASE),
    re.compile(r"^(?:scroll|click|type|press|navigate|zoom)", re.IGNORECASE),
    re.compile(r"^(?:yes|no|ok|okay|cancel|confirm|proceed|continue|tomorrow|today|now)$", re.IGNORECASE),
]

TEMPORARY_FACT_PATTERNS = [
    re.compile(r"\b(?:for\s+today|right\s+now|at\s+\d{1,2}(?::\d{2})?\s*(?:am|pm)\s+today|only\s+for\s+this\s+session|temporarily|just\s+for\s+now|this\s+time\s+only|for\s+this\s+task|until\s+(?:tonight|tomorrow)|for\s+the\s+next\s+\d+\s+(?:min|hour))\b", re.IGNORECASE),
    re.compile(r"^(?:i\s+am|i'm)\s+(?:free|busy|available|on\s+a\s+call|eating|waiting)\b", re.IGNORECASE),
]

HYPOTHETICAL_PATTERNS = [
    re.compile(r"^(?:what\s+if|suppose|imagine|pretend|hypothetically|if\s+i\s+(?:preferred|had|liked|used|were|was))\b", re.IGNORECASE),
]

FAILED_PROCEDURE_PATTERNS = [
    re.compile(r"\b(?:failed\s+to\s+execute|tool\s+execution\s+failed|unverified\s+strategy|action\s+crashed|outcome_unknown)\b", re.IGNORECASE),
]

# Patterns for explicit remember or correction commands
REMEMBER_PREFIXES = [
    re.compile(r"^(?:please\s+)?remember\s+(?:that\s+)?(.*)", re.IGNORECASE),
    re.compile(r"^(?:actually[,\s]+|correction:\s*)(?:please\s+)?(.*)", re.IGNORECASE),
    re.compile(r"^(?:please\s+)?keep\s+in\s+mind\s+(?:that\s+)?(.*)", re.IGNORECASE),
    re.compile(r"^(?:please\s+)?note\s+(?:that\s+)?(.*)", re.IGNORECASE),
    re.compile(r"^(.+?)[.,;!\s]+(?:please\s+)?remember\s+(?:that|this|it)\.?\s*$", re.IGNORECASE),
]

_SLOT_ALIASES = {
    "lang": "programming_language",
    "language": "programming_language",
    "coding language": "programming_language",
    "coding lang": "programming_language",
    "programming language": "programming_language",
    "program language": "programming_language",
    "programing language": "programming_language",
    "programming lang": "programming_language",
    "preferred language": "programming_language",
    "dev language": "programming_language",
    "programming": "programming_language",
    "coding": "programming_language",
    "code editor": "editor",
    "text editor": "editor",
    "dev env": "editor",
    "development environment": "editor",
    "ide": "editor",
    "editor": "editor",
    "explanation": "response_style",
    "explanations": "response_style",
    "response style": "response_style",
    "answer style": "response_style",
    "answers": "response_style",
    "writing style": "response_style",
    "communication style": "response_style",
    "theme": "ui.theme",
    "color theme": "ui.theme",
    "beverage": "beverage",
    "drink": "beverage",
    "name": "user.name",
    "user name": "user.name",
    "project": "user.project",
    "main project": "user.project",
    "primary project": "user.project",
}

_VALUE_TO_CATEGORY: Dict[str, Tuple[str, str]] = {
    "python": ("programming_language", "Python"),
    "rust": ("programming_language", "Rust"),
    "java": ("programming_language", "Java"),
    "javascript": ("programming_language", "JavaScript"),
    "typescript": ("programming_language", "TypeScript"),
    "c++": ("programming_language", "C++"),
    "cpp": ("programming_language", "C++"),
    "c#": ("programming_language", "C#"),
    "csharp": ("programming_language", "C#"),
    "go": ("programming_language", "Go"),
    "golang": ("programming_language", "Go"),
    "kotlin": ("programming_language", "Kotlin"),
    "swift": ("programming_language", "Swift"),
    "ruby": ("programming_language", "Ruby"),
    "php": ("programming_language", "PHP"),
    "vs code": ("editor", "VS Code"),
    "vscode": ("editor", "VS Code"),
    "visual studio code": ("editor", "VS Code"),
    "antigravity": ("editor", "Antigravity IDE"),
    "antigravity ide": ("editor", "Antigravity IDE"),
    "anti-gravity ide": ("editor", "Antigravity IDE"),
    "anti gravity ide": ("editor", "Antigravity IDE"),
    "cursor": ("editor", "Cursor"),
    "vim": ("editor", "Vim"),
    "neovim": ("editor", "Neovim"),
    "emacs": ("editor", "Emacs"),
    "pycharm": ("editor", "PyCharm"),
    "intellij": ("editor", "IntelliJ"),
    "sublime": ("editor", "Sublime Text"),
    "sublime text": ("editor", "Sublime Text"),
    "notepad": ("editor", "Notepad"),
    "zed": ("editor", "Zed"),
    "dark": ("ui.theme", "dark"),
    "dark mode": ("ui.theme", "dark"),
    "dark theme": ("ui.theme", "dark"),
    "light": ("ui.theme", "light"),
    "light mode": ("ui.theme", "light"),
    "light theme": ("ui.theme", "light"),
    "concise": ("response_style", "concise answers"),
    "concise answers": ("response_style", "concise answers"),
    "concise explanations": ("response_style", "concise explanations"),
    "concise responses": ("response_style", "concise responses"),
    "brief": ("response_style", "brief responses"),
    "brief answers": ("response_style", "brief answers"),
    "brief explanations": ("response_style", "brief explanations"),
    "short answers": ("response_style", "short answers"),
    "detailed": ("response_style", "detailed explanations"),
    "detailed answers": ("response_style", "detailed answers"),
    "detailed explanations": ("response_style", "detailed explanations"),
    "step by step": ("response_style", "step-by-step explanations"),
    "step-by-step": ("response_style", "step-by-step explanations"),
    "coffee": ("beverage", "coffee"),
    "tea": ("beverage", "tea"),
    "espresso": ("beverage", "espresso"),
    "green tea": ("beverage", "green tea"),
}


def slot_to_canonical_key(slot: str) -> str:
    """Maps a normalized slot name to its canonical persistent memory key."""
    norm = normalize_preference_slot(slot)
    if not norm:
        return ""
    return norm if "." in norm else f"preference.{norm}"


def infer_preference_slot_from_value(value: str) -> Optional[Tuple[str, str]]:
    """Infers (canonical_slot, canonical_display_value) when value unambiguously identifies category."""
    clean = " ".join((value or "").strip(" .\"'!?").split())
    if not clean:
        return None
    low = re.sub(r"\s+(?:now|please|right now|instead)$", "", clean.lower()).strip()
    if low in _VALUE_TO_CATEGORY:
        return _VALUE_TO_CATEGORY[low]
    # Check phrase containment for multi-word descriptions (e.g. 'concise answers', 'coding in python')
    for token, mapped in _VALUE_TO_CATEGORY.items():
        if re.search(rf"(?:^|\b){re.escape(token)}(?:\b|$)", low):
            return mapped[0], (clean if len(mapped[1].split()) > 1 else mapped[1])
    return None


def normalize_preference_slot(raw_slot: str) -> str:
    """Normalizes natural-language preference slot phrases into canonical keys."""
    raw_clean = re.sub(r"^preference\.", "", (raw_slot or "").strip(), flags=re.IGNORECASE)
    clean = re.sub(
        r"^(?:my\s+|the\s+|your\s+)?(?:preferred|favorite|favourite|default)\s+",
        "",
        raw_clean,
        flags=re.IGNORECASE,
    )
    clean = re.sub(r"^(?:my|the)\s+", "", clean, flags=re.IGNORECASE)
    clean = re.sub(r"\s+(?:preference|preferences)$", "", clean, flags=re.IGNORECASE).strip(" .?!,")
    low = re.sub(r"\s+", " ", clean.lower())
    if low in _SLOT_ALIASES:
        return _SLOT_ALIASES[low]
    return re.sub(r"\s+", "_", low)


def extract_value_and_category_from_preference(fragment: str) -> Tuple[str, str, bool]:
    """Splits '<value> for/as [my] <category>' cleanly without hardcoding known products.

    Returns ``(clean_value, normalized_slot, has_ambiguous_qualifier)``.
    If an ambiguous/truncated qualifier like 'rest for program' is found,
    ``normalized_slot`` is '' and ``has_ambiguous_qualifier`` is True.
    """
    clean = re.sub(
        r"\s+(?:now|instead|please|these\s+days)$",
        "",
        " ".join((fragment or "").strip(" .\"'!?").split()),
        flags=re.IGNORECASE,
    ).strip()
    if not clean:
        return "", "", False

    # Qualifier-only fragment with missing value (e.g. "for programming", "as my editor")
    m_qual_only = re.match(
        r"^(?:for|as|to|about)\s+(?:(my|the|a|an)\s+)?(?:(?:preferred|favorite|favourite|default)\s+)?([a-z][a-z0-9_ ]{1,40}?)(?:\s+preference)?$",
        clean,
        re.IGNORECASE,
    )
    if m_qual_only:
        has_poss_only = bool(m_qual_only.group(1))
        connector_only = clean.split(None, 1)[0].lower()
        cat_only_raw = re.sub(r"\s+", " ", m_qual_only.group(2).strip(" .\"'").lower())
        if cat_only_raw in ("program", "programing", "programs", "edit", "data", "stuff", "thing"):
            return "", "", True
        if cat_only_raw in _SLOT_ALIASES:
            return "", _SLOT_ALIASES[cat_only_raw], False
        if has_poss_only or connector_only in ("as", "for"):
            norm_cat_only = normalize_preference_slot(cat_only_raw)
            if norm_cat_only:
                return "", norm_cat_only, False
        return "", "", True

    m_qual = re.match(
        r"^(.+?)\s+(for|as)\s+(?:(my|the)\s+)?(?:(?:preferred|favorite|favourite|default)\s+)?([a-z][a-z0-9_ ]{1,32}?)(?:\s+preference)?$",
        clean,
        re.IGNORECASE,
    )
    if m_qual:
        val_part = m_qual.group(1).strip(" .\"'")
        connector = m_qual.group(2).lower()
        has_possessive = bool(m_qual.group(3))
        cat_raw = re.sub(r"\s+", " ", m_qual.group(4).strip(" .\"'").lower())

        # Truncated/ambiguous ASR qualifier (e.g. "for program" without "language"/"my")
        if cat_raw in ("program", "programing", "programs", "edit", "data", "stuff", "thing"):
            return clean, "", True

        if cat_raw in _SLOT_ALIASES:
            return val_part, _SLOT_ALIASES[cat_raw], False

        # Explicit possessive / role marker ("PostgreSQL for my database", "VS Code as my editor")
        if has_possessive or connector == "as":
            norm_cat = normalize_preference_slot(cat_raw)
            if norm_cat:
                return val_part, norm_cat, False

    return clean, "", False


def has_category_conflict(candidate_slot: str, utterance: str) -> bool:
    """Returns True if the utterance contains cues contradicting candidate_slot."""
    norm_slot = normalize_preference_slot(candidate_slot)
    if not norm_slot or not utterance:
        return False
    low = utterance.lower()

    if norm_slot == "editor":
        if re.search(r"\b(?:program|programming|programing|language|coding|compiler)\b", low):
            if not re.search(r"\b(?:editor|ide)\b", low):
                return True
    elif norm_slot == "programming_language":
        if re.search(r"\b(?:code\s+editor|text\s+editor|editor|ide)\b", low):
            if not re.search(r"\b(?:program|programming|language|coding)\b", low):
                return True

    # Detect explicit alternate category phrasing ("my X preference", "for my X", "for programming")
    _, utt_slot, has_ambig = extract_value_and_category_from_preference(utterance)
    if has_ambig:
        return True
    if utt_slot and normalize_preference_slot(utt_slot) != norm_slot:
        return True
    return False


def split_multi_remember_clauses(text: str) -> List[str]:
    """Splits compound 'remember X, remember Y' or 'remember X and remember Y' into clauses."""
    clean = " ".join((text or "").strip().split())
    if not clean:
        return []
    parts = re.split(
        r"\s*(?:[;,]\s*|\band\s+)(?=(?:please\s+)?(?:remember|keep\s+in\s+mind|note)\b)",
        clean,
        flags=re.IGNORECASE,
    )
    out = [p.strip(" ,;.") for p in parts if p and p.strip(" ,;.")]
    if len(out) > 1:
        discourse_prefixes = {"actually", "so", "well", "ok", "okay", "correction", "please", "hey", "hi"}
        if out[0].lower() in discourse_prefixes:
            return [clean.strip(" ,;.")]
    return out


def is_incomplete_or_malformed_memory_statement(text: str) -> Tuple[bool, str]:
    """Detects truncated or malformed preference/memory statements that must NOT trigger FACT writes or task planning."""
    clean = " ".join((text or "").strip().split())
    low = clean.lower().rstrip(".!?").strip()
    if not low:
        return False, ""

    # Incomplete preference update/write (e.g. "So update my prefer data to", "change my preferred editor to")
    if re.search(
        r"\b(?:update|change|switch|set|modify|edit|remember|save|store)\s+(?:my\s+)?(?:prefer\w*|favo[u]?rit\w*|preference\w*|memory)\b",
        low,
    ):
        # Must contain an assignment connector with a meaningful non-dangling RHS
        if re.search(r"\b(?:is|are|to|as|for)\s*$", low):
            return True, "INCOMPLETE_PREFERENCE_TARGET"
        # "prefer data to <nothing>" or no assignment verb/copula at all ("remember my preferred editrix gs code")
        if not re.search(r"\b(?:is|are|to|as|for)\s+[a-z0-9]", low):
            return True, "MALFORMED_PREFERENCE_STATEMENT"

    # Ends with dangling preposition/copula/article in any preference-like phrase
    if re.search(r"\b(?:prefer\w*|favo[u]?rit\w*|remember)\b", low) and re.search(
        r"\b(?:is|are|to|for|as|at|in|on|of|with|my|the|a|an)$",
        low,
    ):
        return True, "INCOMPLETE_MEMORY_FRAGMENT"

    # Qualifier-only preference phrase lacking value ("actually I prefer for programming", "I prefer as my editor")
    if re.match(
        r"^(?:(?:so|well|and|then|ok|okay)[,\s]+)*(?:actually[,\s]+|correction[:,\s]+)?(?:i\s+(?:usually\s+|generally\s+|always\s+)?)?(?:prefer|like|use|want)\s+(?:for|as|to|in|on|about)\s+(?:(?:my|the|a|an)\s+)?(?:(?:preferred|favorite|favourite|default)\s+)?[a-z][a-z0-9_ ]{1,40}$",
        low,
    ):
        return True, "MISSING_PREFERENCE_VALUE"

    return False, ""


_INVALID_VALUE_TOKENS = frozenset({
    "it", "that", "this", "them", "those", "these", "one",
    "something", "anything", "everything", "nothing", "none", "null", "unknown", "na", "n/a",
    "yes", "yeah", "yep", "no", "nope", "ok", "okay", "sure", "maybe",
    "please", "now", "instead", "actually", "correction",
    "dot", "period", "comma", "colon", "semicolon", "hyphen", "dash", "slash",
    "uh", "um", "er", "ah", "hmm", "huh", "mhm",
    "category", "preference", "preferences", "value", "thing", "stuff",
})

_CATEGORY_ECHO_PHRASES = frozenset({
    "programming language", "program language", "coding language",
    "preferred programming language", "preferred language", "preferred editor",
    "favorite programming language", "favorite editor", "code editor", "text editor",
    "editor", "ide", "language", "programming", "coding", "preference", "preferences",
    "category", "value",
})


def is_ambiguous_or_malformed_clarification_value(
    value: str,
    candidate_slot: str = "",
) -> Tuple[bool, str]:
    """Rejects bare noise/punctuation tokens or echoed slot phrases without guessing."""
    clean = " ".join((value or "").strip(" .\"'!?").split())
    if not clean or not re.search(r"[a-zA-Z0-9]", clean):
        return True, "EMPTY_OR_NON_ALPHANUMERIC_VALUE"

    low = clean.lower()
    words = low.split()
    if low in _INVALID_VALUE_TOKENS:
        return True, "INVALID_PLACEHOLDER_OR_NOISE_VALUE"

    # Reject repeated slot-word ASR garble like "programming language dot language"
    if len(words) >= 3:
        for alias in sorted(_SLOT_ALIASES.keys(), key=len, reverse=True):
            if low.startswith(alias + " ") and not re.search(r"\b(?:is|are|to|for|as|equals)\b|[:=]", low):
                rem = low[len(alias):].strip()
                rem_words = rem.split()
                if any(w in _INVALID_VALUE_TOKENS for w in rem_words) or any(w in alias.split() for w in rem_words):
                    return True, "MALFORMED_CATEGORY_ECHO_VALUE"

    return False, ""


def validate_memory_mutation_fields(
    *,
    operation: str = "UPDATE",
    slot: str = "",
    value: str = "",
    raw_statement: str = "",
    memory_type: Optional[MemoryType] = None,
    allow_unkeyed_fact: bool = True,
) -> Tuple[bool, str, str, str]:
    """Common pre-commit validation boundary for ALL memory writes/updates.

    Returns ``(is_valid, reason, normalized_slot_or_key, clean_value)``.
    Enforces independent evidence for BOTH category/slot and concrete value
    before any durable mutation is planned, resolved, or committed.
    """
    norm_op = str(operation or "UPDATE").strip().upper()
    if norm_op not in ("REMEMBER", "UPDATE"):
        return True, "", slot, value

    clean_raw = " ".join((raw_statement or "").strip().split())
    clean_val = re.sub(
        r",?\s*(?:now|instead|please|these\s+days)$",
        "",
        " ".join((value or "").strip(" .\"'").split()),
        flags=re.IGNORECASE,
    ).strip()
    norm_slot = normalize_preference_slot(slot) if slot else ""

    if clean_raw:
        is_inc, inc_reason = is_incomplete_or_malformed_memory_statement(clean_raw)
        if is_inc:
            return False, inc_reason or "INCOMPLETE_MEMORY_STATEMENT", norm_slot, ""

    if not clean_val or not re.search(r"[a-zA-Z0-9]", clean_val):
        return False, "MISSING_MEMORY_VALUE", norm_slot, ""

    low_val = clean_val.lower()
    if clean_val.endswith("?") or re.match(
        r"^(?:what|which|who|when|where|why|how|do\s+you|can\s+you|could\s+you|is\s+my|are\s+my)\b",
        low_val,
    ):
        return False, "QUESTION_NOT_A_VALID_VALUE", norm_slot, ""

    is_noise, noise_reason = is_ambiguous_or_malformed_clarification_value(clean_val, norm_slot)
    if is_noise:
        return False, noise_reason, norm_slot, ""

    # Reject dangling/qualifier-only fragments passed as a value ("for programming", "as my editor", "to")
    if re.match(r"^(?:for|as|to|about|with|of|in|on|at)\s+(?:my|the|a|an)?\s*[a-z]", low_val):
        q_val, q_slot, q_ambig = extract_value_and_category_from_preference(clean_val)
        if q_ambig or not q_val:
            return False, "QUALIFIER_ONLY_VALUE_REJECTED", norm_slot or q_slot, ""
        # Even if a preposition phrase wasn't recognized as a slot alias (e.g. "for coding"), reject bare "for/as/to <x>"
        return False, "PREPOSITIONAL_FRAGMENT_NOT_A_VALUE", norm_slot, ""

    q_v, q_s, q_a = extract_value_and_category_from_preference(clean_val)
    if q_a or not q_v:
        return False, "AMBIGUOUS_VALUE_QUALIFIER", norm_slot or q_s, ""
    if q_s and norm_slot and normalize_preference_slot(q_s) != norm_slot:
        return False, "CONFLICTING_CATEGORY_EVIDENCE", norm_slot, ""

    if re.search(r"\b(?:is|are|to|for|as|at|in|on|of|with|my|the|a|an)$", low_val):
        return False, "INCOMPLETE_TRAILING_TOKEN_VALUE", norm_slot, ""

    if low_val in _CATEGORY_ECHO_PHRASES or (norm_slot and normalize_preference_slot(clean_val) == norm_slot and len(clean_val.split()) <= 3 and low_val in _SLOT_ALIASES):
        return False, "CATEGORY_NAME_NOT_A_VALUE", norm_slot, ""

    is_pref = (memory_type == MemoryType.PREFERENCE) or bool(norm_slot)
    if is_pref:
        if not norm_slot:
            return False, "AMBIGUOUS_PREFERENCE_CATEGORY", "", clean_val
        if clean_raw and has_category_conflict(norm_slot, clean_raw):
            return False, "CONFLICTING_CATEGORY_EVIDENCE", norm_slot, clean_val
        if has_category_conflict(norm_slot, clean_val):
            return False, "CONFLICTING_CATEGORY_EVIDENCE", norm_slot, clean_val
    elif not allow_unkeyed_fact:
        return False, "MISSING_MEMORY_CATEGORY", "", clean_val

    return True, "", norm_slot, clean_val


def _is_well_formed_unkeyed_fact(statement: str) -> Tuple[bool, str]:
    """Validates unkeyed generic MemoryType.FACT statements to block malformed/noisy preference fallback."""
    clean = " ".join((statement or "").strip().rstrip(".!?").split())
    low = clean.lower()
    if not clean:
        return False, "EMPTY_FACT"

    # Never allow unresolved preference vocabulary ("prefer", "preferred", "favorite", "preference") into FACT
    if re.search(r"\b(?:prefer|preferred|preference|preferences|favorite|favourite)\b", low):
        return False, "MALFORMED_PREFERENCE_STATEMENT"

    # Never allow unsplit secondary memory command clauses inside a single FACT
    if re.search(r"[,;]\s*(?:please\s+)?(?:remember|forget|update|change)\b", low) or re.search(
        r"\bremember\b",
        low,
    ):
        return False, "MULTI_STATEMENT_REQUIRES_SPLIT_OR_CLARIFICATION"

    # Reject incomplete trailing copulas/prepositions/articles
    if re.search(r"\b(?:is|are|was|were|to|for|as|at|in|on|of|with|the|a|an|my|your|that)$", low):
        return False, "INCOMPLETE_MEMORY_FRAGMENT"

    # Require substantive multi-word fact with an explicit predicate/relation or assignment
    words = re.findall(r"[a-zA-Z0-9]+", low)
    if len(words) < 3:
        return False, "INSUFFICIENT_FACT_CONTENT"

    has_predicate = bool(
        re.search(
            r"\b(?:is|are|was|were|am|has|have|had|uses|use|runs|run|lives|live|works|work|likes|like|loves|love|needs|need|prefers|starts|ends|contains|located|born|called|named|equals)\b|[=:]",
            low,
        )
    )
    if not has_predicate:
        return False, "UNRESOLVED_FACT_PREDICATE"

    return True, ""


def parse_multi_target_recall_slots(raw_phrase: str) -> List[Tuple[str, str]]:
    """Parses conjunction-separated recall targets into ordered, deduplicated (norm_slot, raw_slot) pairs."""
    text = " ".join((raw_phrase or "").strip(" .?!").split())
    if not text:
        return []
    parts = re.split(r"\s*(?:,|&|\band\b|\bas\s+well\s+as\b|\bplus\b)\s*", text, flags=re.IGNORECASE)
    results: List[Tuple[str, str]] = []
    seen: set = set()
    for part in parts:
        raw_p = part.strip(" .?!,")
        while True:
            stripped = re.sub(
                r"^(?:both|either|all\s+of|all|my|the|which|what|preferred|favorite|favourite|default)\s+",
                "",
                raw_p,
                flags=re.IGNORECASE,
            ).strip()
            if stripped == raw_p:
                break
            raw_p = stripped
        if not raw_p:
            continue
        norm_p = normalize_preference_slot(raw_p)
        if norm_p and norm_p not in seen:
            seen.add(norm_p)
            results.append((norm_p, raw_p))
        if len(results) >= 6:
            break
    return results

# Patterns for explicit forget commands
FORGET_PREFIXES = [
    re.compile(r"^(?:please\s+)?forget\s+(?:that\s+|about\s+|what\s+i\s+told\s+you\s+about\s+)?(.*)", re.IGNORECASE),
    re.compile(r"^(?:please\s+)?delete\s+memory\s+(?:about\s+)?(.*)", re.IGNORECASE),
    re.compile(r"^(?:please\s+)?erase\s+(?:that\s+|memory\s+about\s+)?(.*)", re.IGNORECASE),
]


class MemoryPolicy:
    """
    Authoritative memory policy evaluator.
    Decides write paths, sanitization, and lifecycle transitions.
    """

    def __init__(self, store: Optional[AuthoritativeMemoryStore] = None) -> None:
        self.store = store or get_memory_store()

    def sanitize(self, text: str) -> Tuple[str, bool]:
        """
        Sanitizes text by checking for secrets.
        Returns (sanitized_text, contains_secret_bool).
        """
        if not text:
            return "", False

        sanitized = text
        found_secret = False

        for pat in SECRET_PATTERNS:
            if pat.search(sanitized):
                found_secret = True
                sanitized = pat.sub("[REDACTED_SECRET]", sanitized)

        return sanitized, found_secret

    def is_transient_command(self, text: str) -> bool:
        """Determines if the text is a transient action that shouldn't persist."""
        clean = (text or "").strip()
        for pat in TRANSIENT_COMMAND_PATTERNS:
            if pat.search(clean):
                return True
        return False

    def is_temporary_fact(self, text: str) -> bool:
        """Determines if the text describes ephemeral same-day status rather than durable preference/fact."""
        clean = (text or "").strip()
        for pat in TEMPORARY_FACT_PATTERNS:
            if pat.search(clean):
                return True
        return False

    def is_failed_procedure(self, text: str) -> bool:
        """Determines if the text describes an unverified or failed task procedure."""
        clean = (text or "").strip()
        for pat in FAILED_PROCEDURE_PATTERNS:
            if pat.search(clean):
                return True
        return False

    def is_hypothetical_or_assistant_claim(self, text: str) -> bool:
        """Detects hypothetical or speculative phrasing that must not become user preference."""
        clean = (text or "").strip()
        for pat in HYPOTHETICAL_PATTERNS:
            if pat.search(clean):
                return True
        return False

    def parse_explicit_remember(self, text: str) -> Optional[str]:
        """Extracts candidate memory payload from explicit remember statements."""
        clean = (text or "").strip()
        for pat in REMEMBER_PREFIXES:
            m = pat.match(clean)
            if m:
                extracted = m.group(1).strip()
                if extracted:
                    return extracted
        return None

    def parse_explicit_forget(self, text: str) -> Optional[str]:
        """Extracts candidate target from explicit forget statements."""
        clean = (text or "").strip()
        for pat in FORGET_PREFIXES:
            m = pat.match(clean)
            if m:
                extracted = m.group(1).strip()
                if extracted:
                    return extracted
        return None

    def _infer_key_and_type(self, statement: str, slot_hint: str = "") -> Tuple[str, str, MemoryType]:
        """Infers structured key, normalized value, and MemoryType from natural language."""
        raw_stmt = statement.strip().rstrip(".!")
        stmt = raw_stmt.lower()

        # User name facts ("My name is X")
        m_name = re.match(r"^(?:that\s+)?my\s+name\s+is\s+([a-z][a-z\s'\-]{0,48})$", raw_stmt, re.IGNORECASE)
        if m_name:
            val = m_name.group(1).strip(" .\"'")
            if val:
                return "user.name", val.title(), MemoryType.FACT

        # Theme / UI Preferences
        if "dark mode" in stmt or "dark theme" in stmt:
            return "ui.theme", "dark", MemoryType.PREFERENCE
        if "light mode" in stmt or "light theme" in stmt:
            return "ui.theme", "light", MemoryType.PREFERENCE

        # Change / Update slot phrasing: "change/update my preferred <slot> to <val>"
        m_chg = re.search(
            r"(?:change|update|switch|set)\s+(?:my\s+)?(?:(?:preferred|favorite|favourite|default)\s+)?([a-z][a-z0-9_ ]{1,30}?)(?:\s+preference)?\s+to\s+(.+)",
            raw_stmt,
            re.IGNORECASE,
        )
        if m_chg:
            norm_slot = normalize_preference_slot(m_chg.group(1))
            val = m_chg.group(2).strip(" .\"'")
            if norm_slot and val:
                key = norm_slot if "." in norm_slot else f"preference.{norm_slot}"
                return key, val, MemoryType.PREFERENCE

        # Generic 'my preferred <slot> is/to <value>' / 'my favorite <slot> is <value>'
        m_pref_slot = re.search(
            r"(?:my\s+)?(?:preferred|favorite|favourite|default)\s+([a-z][a-z0-9_ ]{1,30}?)(?:\s+preference)?\s+(?:is|to)\s+(.+)",
            raw_stmt,
            re.IGNORECASE,
        )
        if m_pref_slot:
            norm_slot = normalize_preference_slot(m_pref_slot.group(1))
            val = m_pref_slot.group(2).strip(" .\"'")
            if norm_slot and val:
                key = norm_slot if "." in norm_slot else f"preference.{norm_slot}"
                return key, val, MemoryType.PREFERENCE

        # Explicit '<slot> preference is <value>' / 'my <slot> preference is <value>'
        m_pref_noun = re.match(
            r"^(?:that\s+)?(?:my\s+)?([a-z][a-z0-9_ ]{1,30}?)\s+preference\s+(?:is|to)\s+(.+)$",
            raw_stmt,
            re.IGNORECASE,
        )
        if m_pref_noun:
            norm_slot = normalize_preference_slot(m_pref_noun.group(1))
            val = m_pref_noun.group(2).strip(" .\"'")
            if norm_slot and val:
                key = norm_slot if "." in norm_slot else f"preference.{norm_slot}"
                return key, val, MemoryType.PREFERENCE

        # Explicit known-slot phrasing without "preferred/favorite": "my programming language is X"
        m_known_slot = re.match(
            r"^(?:that\s+)?my\s+([a-z][a-z0-9_ ]{1,30}?)(?:\s+preference)?\s+is\s+(.+)$",
            raw_stmt,
            re.IGNORECASE,
        )
        if m_known_slot:
            raw_slot = m_known_slot.group(1).strip().lower()
            if raw_slot in _SLOT_ALIASES:
                norm_slot = _SLOT_ALIASES[raw_slot]
                val = m_known_slot.group(2).strip(" .\"'")
                if norm_slot and val:
                    key = norm_slot if "." in norm_slot else f"preference.{norm_slot}"
                    return key, val, MemoryType.PREFERENCE

        # Style / Response preferences ("I prefer concise explanations", "I like concise answers")
        m_style = re.search(
            r"\bi\s+(?:usually\s+|generally\s+|always\s+)?(?:prefer|like|want)\s+((?:concise|brief|short|detailed|thorough|step[- ]by[- ]step)\s+[a-z ]+)",
            raw_stmt,
            re.IGNORECASE,
        )
        if m_style:
            val = re.sub(r"\s+now$", "", m_style.group(1).strip(" .\"'"), flags=re.IGNORECASE).strip()
            return "preference.response_style", val, MemoryType.PREFERENCE

        # Generic implicit preference: "I prefer X", "I prefer X for <category>", "I like coding in X", "I usually use X"
        m_ipref = re.match(
            r"^(?:that\s+)?i\s+(?:generally\s+|usually\s+|always\s+)?(?:prefer(?:\s+using|\s+coding\s+in)?|like\s+(?:using|coding\s+in)|use)\s+(.+)$",
            raw_stmt,
            re.IGNORECASE,
        )
        if not m_ipref:
            m_ipref = re.match(r"^(?:that\s+)?i\s+like\s+(.+)$", raw_stmt, re.IGNORECASE)
        if m_ipref:
            raw_rhs = re.sub(r"\s+(?:now|instead|these\s+days)$", "", m_ipref.group(1).strip(" .\"'"), flags=re.IGNORECASE).strip()
            val, explicit_cat, has_ambig = extract_value_and_category_from_preference(raw_rhs)
            if has_ambig:
                return "", val, MemoryType.PREFERENCE
            if explicit_cat:
                if slot_hint and normalize_preference_slot(slot_hint) != explicit_cat:
                    return "", val, MemoryType.PREFERENCE
                cat_key = explicit_cat if "." in explicit_cat else f"preference.{explicit_cat}"
                return cat_key, val, MemoryType.PREFERENCE
            if slot_hint:
                if has_category_conflict(slot_hint, raw_stmt):
                    return "", val, MemoryType.PREFERENCE
                hint_key = slot_to_canonical_key(slot_hint)
                if hint_key:
                    return hint_key, val, MemoryType.PREFERENCE
            inferred = infer_preference_slot_from_value(val)
            if inferred is not None:
                inferred_slot, canon_val = inferred
                key = inferred_slot if "." in inferred_slot else f"preference.{inferred_slot}"
                return key, canon_val, MemoryType.PREFERENCE
            # Do NOT turn value into a fake category like preference.<value>
            return "", val, MemoryType.PREFERENCE

        # Project Facts
        if "main project" in stmt or "primary project" in stmt or "project is" in stmt:
            match = re.search(r"(?:project\s+(?:is|named)\s+)([\w\-\.]+)", stmt)
            val = match.group(1).strip().rstrip(".") if match else statement
            return "user.project", val.title(), MemoryType.PROJECT_FACT

        # Food / Drink Preferences
        if "prefer coffee" in stmt or "like coffee" in stmt:
            return "preference.beverage", "coffee", MemoryType.PREFERENCE
        if "prefer tea" in stmt or "like tea" in stmt:
            return "preference.beverage", "tea", MemoryType.PREFERENCE

        # Music Preferences
        if "music" in stmt or "songs" in stmt:
            return "preference.music", statement, MemoryType.PREFERENCE

        # Anaphoric update phrasing ("make it X", "change it to X", "switch that to X") -> requires slot_hint
        m_anaph = re.match(
            r"^(?:change|update|switch|set|make)\s+(?:it|that)\s+(?:to\s+)?(.+)$",
            raw_stmt,
            re.IGNORECASE,
        )
        if m_anaph:
            raw_v = re.sub(r"\s+(?:now|instead)$", "", m_anaph.group(1).strip(" .\"'"), flags=re.IGNORECASE).strip()
            if slot_hint and raw_v and not has_category_conflict(slot_hint, raw_stmt):
                hint_key = slot_to_canonical_key(slot_hint)
                if hint_key:
                    return hint_key, raw_v, MemoryType.PREFERENCE
            return "", raw_v, MemoryType.PREFERENCE

        if slot_hint:
            if has_category_conflict(slot_hint, raw_stmt):
                return "", raw_stmt, MemoryType.PREFERENCE
            hint_key = slot_to_canonical_key(slot_hint)
            if hint_key:
                return hint_key, raw_stmt, MemoryType.PREFERENCE

        # Generic Fact
        return "", statement, MemoryType.FACT

    def evaluate_input(
        self,
        text: str,
        user_id: str = "default_user",
        slot_hint: str = "",
    ) -> MemoryPolicyDecision:
        """
        Evaluates input text to determine if it should be persisted, rejected, or ignored.
        """
        if not text or not text.strip():
            return MemoryPolicyDecision(
                should_persist=False,
                action="IGNORE",
                reason="EMPTY_INPUT"
            )

        clean = text.strip()

        # 1. Security Check: Reject secrets
        sanitized_text, has_secret = self.sanitize(clean)
        if has_secret:
            logger.warning("[MemoryPolicy] Rejected memory write: detected credentials/secret pattern.")
            return MemoryPolicyDecision(
                should_persist=False,
                action="REJECT",
                sanitized_content="",
                reason="SENSITIVE_DATA_REJECTED"
            )

        # 2. Failed / Unverified Procedure Guard
        if self.is_failed_procedure(clean):
            return MemoryPolicyDecision(
                should_persist=False,
                action="REJECT",
                sanitized_content="",
                reason="FAILED_OR_UNVERIFIED_PROCEDURE_REJECTED",
            )

        # 2b. Hypothetical Guard
        if self.is_hypothetical_or_assistant_claim(clean):
            return MemoryPolicyDecision(
                should_persist=False,
                action="IGNORE",
                reason="HYPOTHETICAL_STATEMENT_IGNORED",
            )

        # 3. Transient Action Filter
        if self.is_transient_command(clean):
            return MemoryPolicyDecision(
                should_persist=False,
                action="IGNORE",
                reason="TRANSIENT_TASK_COMMAND"
            )

        # 4. Explicit Remember / Correction
        remember_payload = self.parse_explicit_remember(clean)
        is_explicit = remember_payload is not None
        target_statement = remember_payload if is_explicit else clean

        # Reject transient temporary scheduling / session remarks even with explicit remember
        if self.is_temporary_fact(target_statement) or self.is_temporary_fact(clean):
            return MemoryPolicyDecision(
                should_persist=False,
                action="IGNORE",
                reason="TRANSIENT_TEMPORARY_FACT",
            )

        # Also detect preference language even without explicit "remember"
        is_implicit_pref = (
            bool(slot_hint)
            or any(
                k in target_statement.lower()
                for k in ["i prefer ", "i like ", "i use ", "my favorite ", "my preferred ", "i like using ", "i like coding in "]
            )
            or any(f"my {alias} is " in target_statement.lower() for alias in _SLOT_ALIASES)
        )

        if not (is_explicit or is_implicit_pref):
            # Not a long-term memory candidate
            return MemoryPolicyDecision(
                should_persist=False,
                action="IGNORE",
                reason="NOT_PERSISTENT_MEMORY_CANDIDATE"
            )

        # Multi-statement compound remember/update ("Remember X, remember Y") must be split safely
        clauses = split_multi_remember_clauses(clean)
        if len(clauses) > 1:
            return MemoryPolicyDecision(
                should_persist=False,
                memory_type=MemoryType.PREFERENCE,
                action="CLARIFY",
                sanitized_content=clean,
                reason="MULTI_STATEMENT_REQUIRES_SPLIT_OR_CLARIFICATION",
            )

        # Reject malformed/incomplete preference fragments BEFORE generic FACT fallback
        is_malformed, mal_reason = is_incomplete_or_malformed_memory_statement(target_statement)
        if is_malformed:
            return MemoryPolicyDecision(
                should_persist=False,
                memory_type=MemoryType.PREFERENCE,
                action="CLARIFY",
                sanitized_content=target_statement,
                reason=mal_reason or "MALFORMED_PREFERENCE_STATEMENT",
            )

        # Infer key, value, and memory type
        key, val, mem_type = self._infer_key_and_type(target_statement, slot_hint=slot_hint)

        # Enforce single common pre-commit validation boundary before ANY write decision
        if mem_type == MemoryType.PREFERENCE and not key:
            conflict = bool(slot_hint and has_category_conflict(slot_hint, target_statement))
            return MemoryPolicyDecision(
                should_persist=False,
                memory_type=MemoryType.PREFERENCE,
                action="CLARIFY",
                key="",
                value=val,
                sanitized_content=target_statement,
                reason="CONFLICTING_CATEGORY_EVIDENCE" if conflict else "AMBIGUOUS_PREFERENCE_CATEGORY",
            )

        if mem_type == MemoryType.FACT and not key:
            fact_ok, fact_reason = _is_well_formed_unkeyed_fact(target_statement)
            if not fact_ok:
                return MemoryPolicyDecision(
                    should_persist=False,
                    memory_type=MemoryType.PREFERENCE if "PREFERENCE" in fact_reason else MemoryType.FACT,
                    action="CLARIFY",
                    key="",
                    value="",
                    sanitized_content=target_statement,
                    reason=fact_reason,
                )

        if key or mem_type == MemoryType.PREFERENCE:
            is_valid_mut, val_err_reason, _, clean_valid_val = validate_memory_mutation_fields(
                operation="UPDATE",
                slot=key or slot_hint,
                value=val,
                raw_statement=target_statement,
                memory_type=mem_type,
                allow_unkeyed_fact=(mem_type == MemoryType.FACT and not key),
            )
            if not is_valid_mut:
                return MemoryPolicyDecision(
                    should_persist=False,
                    memory_type=mem_type,
                    action="CLARIFY",
                    key=key if val_err_reason == "CONFLICTING_CATEGORY_EVIDENCE" else "",
                    value="",
                    sanitized_content=target_statement,
                    reason=val_err_reason,
                )
            val = clean_valid_val

        # 4. Deduplication & Contradiction Resolution against Authoritative Store
        if key:
            existing = self.store.get_by_key(key=key, memory_type=mem_type, user_id=user_id)
            if existing:
                # Compare values
                if existing.value.lower() == val.lower():
                    # Exact duplicate -> Update access or ignore
                    return MemoryPolicyDecision(
                        should_persist=False,
                        memory_type=mem_type,
                        action="IGNORE",
                        key=key,
                        value=val,
                        sanitized_content=target_statement,
                        reason="EXACT_DUPLICATE_EXISTS",
                        existing_memory_id=existing.memory_id,
                    )
                else:
                    # Contradiction: New value for same key -> SUPERSEDE old memory
                    return MemoryPolicyDecision(
                        should_persist=True,
                        memory_type=mem_type,
                        action="SUPERSEDE",
                        key=key,
                        value=val,
                        sanitized_content=target_statement,
                        confidence=1.0,
                        importance=7.0 if is_explicit else 5.0,
                        reason=f"CONTRADICTION_SUPERSEDE_KEY({key})",
                        existing_memory_id=existing.memory_id,
                    )

        # New memory candidate
        return MemoryPolicyDecision(
            should_persist=True,
            memory_type=mem_type,
            action="CREATE",
            key=key,
            value=val,
            sanitized_content=target_statement,
            confidence=1.0 if is_explicit else 0.85,
            importance=8.0 if is_explicit else 5.0,
            reason="EXPLICIT_REMEMBER" if is_explicit else "IMPLICIT_PREFERENCE",
        )


def get_memory_policy() -> MemoryPolicy:
    return MemoryPolicy()
