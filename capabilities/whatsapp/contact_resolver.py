import re
import unicodedata
from dataclasses import dataclass, field
from enum import Enum
from typing import Optional, List, Dict, Any, Tuple
from difflib import SequenceMatcher
from logs.logger import logger


def normalize_name(name: str) -> str:
    """
    Canonical contact normalization:
    - Applying Unicode NFKD decomposition.
    - Stripping emojis, symbols, punctuation, and decorative characters.
    - Converting to lowercase.
    - Normalizing whitespace to single spaces.
    
    Retains alphanumeric characters and single spaces.
    Never replaces the actual display name.
    """
    if not name:
        return ""
    # Unicode NFKD normalization to separate base characters from diacritics
    nfkd_form = unicodedata.normalize("NFKD", str(name))
    cleaned = ""
    for char in nfkd_form:
        cat = unicodedata.category(char)
        # Filter out symbols (So, Sc, Sk, Sm), punctuation (P*), marks (M*), non-spacing marks (Mn)
        if not (cat.startswith("S") or cat.startswith("P") or cat.startswith("M")):
            cleaned += char

    # Remove remaining punctuation/special chars via regex fallback
    cleaned = re.sub(r'[^\w\s]', '', cleaned, flags=re.UNICODE)
    # Remove underscores
    cleaned = cleaned.replace('_', ' ')
    # Collapse multiple spaces and strip
    cleaned = re.sub(r'\s+', ' ', cleaned).strip().lower()
    return cleaned


def normalize_phone(phone: str, default_country_code: str = "91") -> str:
    """
    Normalizes phone numbers to digits only, handling international prefixes.
    """
    if not phone:
        return ""
    digits = re.sub(r'\D', '', str(phone))
    if not digits:
        return ""
    # If 10 digits (e.g. Indian mobile number without country code), prepend default country code
    if len(digits) == 10:
        return f"{default_country_code}{digits}"
    # If 11 digits starting with 0, strip 0 and prepend country code
    if len(digits) == 11 and digits.startswith("0"):
        return f"{default_country_code}{digits[1:]}"
    return digits


def mask_phone(phone: Optional[str]) -> str:
    """Masks phone numbers for privacy in logs: e.g. +91******1234."""
    if not phone:
        return "<none>"
    digits = re.sub(r'\D', '', str(phone))
    if len(digits) <= 4:
        return "****"
    prefix = phone[:3] if str(phone).startswith("+") else ""
    last4 = digits[-4:]
    return f"{prefix}******{last4}"


class WhatsAppResultType(str, Enum):
    DIRECT_CHAT = "DIRECT_CHAT"
    CONTACT = "CONTACT"
    GROUP = "GROUP"
    MESSAGE = "MESSAGE"
    FILE = "FILE"
    UNKNOWN = "UNKNOWN"

    # Backward compatibility aliases
    CHAT = "DIRECT_CHAT"
    GROUP_MEMBER_REFERENCE = "GROUP"


@dataclass
class WhatsAppSearchResult:
    """
    Explicit internal representation of a WhatsApp UI search result row.
    Decouples raw UI search result rows from contact identities.
    """
    result_type: WhatsAppResultType
    text: str = ""
    normalized_text: str = ""
    raw_text: str = ""
    primary_text: str = ""
    secondary_text: str = ""
    display_name: str = ""
    normalized_display_name: str = ""
    extracted_contact_name: str = ""
    group_name: str = ""
    snippet: str = ""
    confidence: float = 1.0
    source_section: str = ""
    is_person_candidate: bool = False
    is_group_candidate: bool = False
    is_message_candidate: bool = False
    is_file_candidate: bool = False
    source: str = "UI_SEARCH"
    ui_element: Optional[Any] = None
    selectable: bool = True
    metadata: Dict[str, Any] = field(default_factory=dict)

    def __post_init__(self):
        if not self.raw_text and self.text:
            self.raw_text = self.text
        elif not self.text and self.raw_text:
            self.text = self.raw_text
        if not self.normalized_text and self.text:
            self.normalized_text = normalize_name(self.text)
        if not self.display_name and self.extracted_contact_name:
            self.display_name = self.extracted_contact_name
        elif not self.display_name and self.primary_text:
            self.display_name = self.primary_text
        if not self.normalized_display_name and self.display_name:
            self.normalized_display_name = normalize_name(self.display_name)
        if not self.snippet and self.secondary_text:
            self.snippet = self.secondary_text

        # Determine boolean candidate flags strictly from result_type
        self.is_person_candidate = (self.result_type in (WhatsAppResultType.DIRECT_CHAT, WhatsAppResultType.CONTACT))
        self.is_group_candidate = (self.result_type == WhatsAppResultType.GROUP)
        self.is_message_candidate = (self.result_type == WhatsAppResultType.MESSAGE)
        self.is_file_candidate = (self.result_type == WhatsAppResultType.FILE)


class RecipientType(str, Enum):
    CONTACT = "CONTACT"
    GROUP = "GROUP"


@dataclass
class ResolvedWhatsAppRecipient:
    """
    Authoritative structured representation of a resolved WhatsApp recipient.
    Encapsulates recipient type (CONTACT vs GROUP), matching confidence,
    provenance, and ambiguity state.
    """
    name: str
    recipient_type: str = "CONTACT"  # "CONTACT" | "GROUP"
    is_group: bool = False
    display_name: str = ""
    identifier: Optional[str] = None
    confidence: float = 1.0
    source: str = "WHATSAPP_SEARCH"
    phone: Optional[str] = None
    phone_verified: bool = False
    status: str = "RESOLVED"  # "RESOLVED" | "AMBIGUOUS_CONTACT" | "NOT_FOUND"
    candidates: List[Any] = field(default_factory=list)
    clarification_question: Optional[str] = None
    group_jid: Optional[str] = None
    participant_count: Optional[int] = None

    def __post_init__(self):
        if not self.display_name and self.name:
            self.display_name = self.name
        elif not self.name and self.display_name:
            self.name = self.display_name
        if self.recipient_type == "GROUP":
            self.is_group = True
        elif self.is_group:
            self.recipient_type = "GROUP"

    @property
    def phone_number(self) -> Optional[str]:
        return self.phone

    @phone_number.setter
    def phone_number(self, value: Optional[str]) -> None:
        self.phone = value

    @property
    def phone_source(self) -> str:
        return getattr(self, "source", "WHATSAPP_SEARCH")

    @property
    def normalized_name(self) -> str:
        return normalize_name(self.display_name or self.name)


@dataclass
class RecipientIdentity:
    """
    Structured model decoupling recipient identity from display name and raw phone.
    Authoritative identity for WhatsApp UI actions when phone is not provided.
    """
    query_name: str
    resolved_display_name: str
    result_type: WhatsAppResultType
    phone: Optional[str] = None
    phone_source: str = "WHATSAPP_UI"
    phone_verified: bool = False
    resolution_source: str = "WHATSAPP_UI"
    confidence: str = "HIGH"


@dataclass
class ContactIdentity:
    """
    Rich contact identity container decoupling display name from unique identity.
    Includes full provenance: phone_source, phone_verified, identity_status, and evidence tracking.
    Multiple WhatsAppSearchResult rows map to ONE ContactIdentity.
    """
    display_name: str
    normalized_name: str = ""
    contact_id: Optional[str] = None
    phone_number: Optional[str] = None
    chat_id: Optional[str] = None
    aliases: List[str] = field(default_factory=list)
    phone_source: str = "UNKNOWN"       # "WHATSAPP_VERIFIED", "USER_PROVIDED", "IMPORTED", "LOCAL_CACHE", "DEMO", "UNKNOWN"
    phone_verified: bool = False
    identity_status: str = "SEARCH_CANDIDATE" # "SEARCH_CANDIDATE", "NAME_MATCH", "FUZZY_CANDIDATE", "IDENTITY_VERIFIED", "IDENTITY_UNVERIFIED", "AMBIGUOUS"
    evidence_sources: List[str] = field(default_factory=list)
    evidence_count: int = 1
    best_match_score: float = 0.0
    search_results: List[WhatsAppSearchResult] = field(default_factory=list)
    is_group: bool = False
    has_direct_chat: bool = True
    target_type: str = "CONTACT"
    recipient_type: str = "CONTACT"

    def __post_init__(self):
        if not self.normalized_name and self.display_name:
            self.normalized_name = normalize_name(self.display_name)
        if not self.contact_id:
            self.contact_id = f"cid_{self.normalized_name}"
        if self.phone_number:
            self.phone_number = normalize_phone(self.phone_number)
        if self.is_group:
            self.recipient_type = "GROUP"
            self.target_type = "GROUP"

    def to_dict(self) -> Dict[str, Any]:
        return {
            "display_name": self.display_name,
            "normalized_name": self.normalized_name,
            "phone": mask_phone(self.phone_number),
            "phone_source": self.phone_source,
            "identity_status": self.identity_status,
            "phone_verified": self.phone_verified,
            "evidence_count": self.evidence_count,
            "evidence_sources": self.evidence_sources,
            "is_group": self.is_group,
            "has_direct_chat": self.has_direct_chat,
            "recipient_type": self.recipient_type,
        }


# Semantic alias
WhatsAppContactIdentity = ContactIdentity


def extract_contact_name_from_item(text: str) -> str:
    """Extracts clean display name from WhatsApp item string."""
    if not text:
        return ""
    # Strip timestamp patterns including days of week (e.g. Tuesday, Friday, 10:45 AM, Yesterday, 12/03/2026, 12 Mar)
    day_or_time_pat = r'\s+(?:(?:\d{1,2}:\d{2}\s*(?:am|pm|AM|PM)?)|Yesterday|Today|Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday|\d{1,2}/\d{1,2}/\d{4}|\d{1,2}\s+[A-Za-z]{3}\b)\b.*$'
    cleaned = re.sub(day_or_time_pat, '', text, flags=re.IGNORECASE).strip()
    # Strip leading AND trailing unread message counters (e.g. "1 unread message Suhas Naik", "2 unread messages", "(2)")
    cleaned = re.sub(r'^\s*\d+\s+unread(?:\s+messages?)?\s+', '', cleaned, flags=re.IGNORECASE).strip()
    cleaned = re.sub(r'\s*\b\d+\s+unread(?:\s+messages?)?\b.*$', '', cleaned, flags=re.IGNORECASE).strip()
    cleaned = re.sub(r'\s*\(\d+\)$', '', cleaned).strip()
    # Strip status / message preview prefixes
    cleaned = re.sub(r'^(?:Draft:\s*|Typing\.\.\.\s*|Online\s*)', '', cleaned, flags=re.IGNORECASE).strip()
    return cleaned if cleaned else text.strip()


def classify_search_result(
    raw_text: str,
    secondary_text: str = "",
    section: str = "",
    ui_element: Optional[Any] = None,
    source: str = "UI_SEARCH"
) -> WhatsAppSearchResult:
    """
    Classifies a raw WhatsApp search result row into a structured WhatsAppSearchResult.
    Recognizes DIRECT_CHAT, CONTACT, GROUP, MESSAGE, FILE, or UNKNOWN.
    Enforces: Search Result != Contact. Group snippets and file metadata are never person candidates.
    """
    raw = (raw_text or "").strip()
    sec = (secondary_text or "").strip()
    sec_name = (section or "").strip()

    # Split lines if raw_text contains multiple lines
    lines = [line.strip() for line in raw.splitlines() if line.strip()]
    if len(lines) >= 2:
        primary = lines[0]
        if not sec:
            sec = " ".join(lines[1:])
    elif len(lines) == 1:
        # Check if single line has embedded timestamp dividing name and content:
        # e.g. "Rishi BIT 11:55 am Okay"
        # or "Lingesaaa 🏋️ Tuesday Exam Registration Receipt..."
        day_time_pat = r'\s+\b(Yesterday|Today|Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday|\d{1,2}:\d{2}\s*(?:am|pm|AM|PM)?|\d{1,2}/\d{1,2}/\d{4})\b\s*(.*)$'
        m = re.search(day_time_pat, lines[0], re.IGNORECASE)
        if m:
            primary = lines[0][:m.start()].strip()
            if not sec:
                sec = f"{m.group(1)} {m.group(2)}".strip()
        else:
            primary = lines[0]
    else:
        primary = ""

    # Secondary text from UI element if not given
    if not sec and ui_element:
        elem_val = getattr(ui_element, "Value", "") or getattr(ui_element, "CurrentValue", "")
        if elem_val and elem_val != primary:
            sec = elem_val.strip()

    # 1. FILE / DOCUMENT detection (Crucial: Section 9 & 24)
    file_patterns = [
        r'\.pdf\b', r'\bpdf\b', r'\.docx?\b', r'\.xlsx?\b', r'\.pptx?\b', r'\.txt\b',
        r'\b\d+\s+pages?\b', r'•\s*\d+\s*page', r'\bdocument\b', r'\breceipt\b'
    ]
    is_file = (
        sec_name in ("Files", "Documents")
        or any(re.search(pat, raw, re.IGNORECASE) for pat in file_patterns)
        or any(re.search(pat, sec, re.IGNORECASE) for pat in file_patterns)
    )
    if is_file and sec_name not in ("Chats", "Contacts", "Messages"):
        return WhatsAppSearchResult(
            result_type=WhatsAppResultType.FILE,
            raw_text=raw,
            primary_text=primary,
            secondary_text=sec,
            display_name=primary,
            normalized_display_name=normalize_name(primary),
            snippet=sec,
            source_section=sec_name or "Files",
            source=source,
            ui_element=ui_element,
            confidence=0.85,
            metadata={"is_file": True, "section": sec_name}
        )

    # 2. GROUP detection (Crucial: Section 8 & 24)
    # WhatsApp search shows "Groups in common" section, or group indicators.
    # Group membership snippets like "Rishi BIT is also in this group" MUST NOT create a person candidate!
    group_ref_patterns = [
        r'(?:is also in this group|is in this group|also in this group)',
    ]
    has_group_membership_snippet = any(re.search(pat, sec, re.IGNORECASE) or re.search(pat, raw, re.IGNORECASE) for pat in group_ref_patterns)

    group_indicators = ("batch", "group", "class", "alumni", "team", "department", "'28", "’28", "ai&ml", "aiml", "boys", "chat", "workshop", "pe", "sem", "uhv", "cohort")
    is_group = (
        sec_name in ("Groups", "Groups in common")
        or has_group_membership_snippet
        or (primary and any((w in primary.lower().split() if len(w) <= 3 else w in primary.lower()) for w in group_indicators))
    )


    if is_group and sec_name != "Contacts":
        return WhatsAppSearchResult(
            result_type=WhatsAppResultType.GROUP,
            raw_text=raw,
            primary_text=primary,
            secondary_text=sec,
            display_name=primary,
            normalized_display_name=normalize_name(primary),
            group_name=primary,
            snippet=sec,
            source_section=sec_name or "Groups in common",
            source=source,
            ui_element=ui_element,
            confidence=0.90,
            metadata={"is_group": True, "section": sec_name}
        )

    # 3. MESSAGE result type (Section 7, 24)
    if sec_name == "Messages":
        return WhatsAppSearchResult(
            result_type=WhatsAppResultType.MESSAGE,
            raw_text=raw,
            primary_text=primary,
            secondary_text=sec,
            display_name=primary,
            normalized_display_name=normalize_name(primary),
            snippet=sec,
            source_section=sec_name,
            source=source,
            ui_element=ui_element,
            confidence=0.80,
            metadata={"section": sec_name}
        )

    # Clean primary for person contact / direct chat
    clean_primary = extract_contact_name_from_item(primary)

    # 4. CHAT / CONTACT by section (Section 4 & 5)
    if sec_name in ("Chats", "Recent"):
        return WhatsAppSearchResult(
            result_type=WhatsAppResultType.DIRECT_CHAT,
            raw_text=raw,
            primary_text=clean_primary,
            secondary_text=sec,
            display_name=clean_primary,
            normalized_display_name=normalize_name(clean_primary),
            extracted_contact_name=clean_primary,
            snippet=sec,
            source_section=sec_name,
            source=source,
            ui_element=ui_element,
            confidence=1.0,
            metadata={"section": sec_name}
        )

    if sec_name in ("Contacts",):
        return WhatsAppSearchResult(
            result_type=WhatsAppResultType.CONTACT,
            raw_text=raw,
            primary_text=clean_primary,
            secondary_text=sec,
            display_name=clean_primary,
            normalized_display_name=normalize_name(clean_primary),
            extracted_contact_name=clean_primary,
            snippet=sec,
            source_section=sec_name,
            source=source,
            ui_element=ui_element,
            confidence=1.0,
            metadata={"section": sec_name}
        )

    # 5. Fallback classification if section header wasn't captured
    if clean_primary:
        # Check if secondary text indicates a file
        if any(re.search(pat, sec, re.IGNORECASE) for pat in file_patterns):
            return WhatsAppSearchResult(
                result_type=WhatsAppResultType.FILE,
                raw_text=raw,
                primary_text=clean_primary,
                secondary_text=sec,
                display_name=clean_primary,
                normalized_display_name=normalize_name(clean_primary),
                snippet=sec,
                source_section="Files",
                source=source,
                ui_element=ui_element,
                confidence=0.80
            )

        res_type = WhatsAppResultType.DIRECT_CHAT if sec else WhatsAppResultType.CONTACT
        return WhatsAppSearchResult(
            result_type=res_type,
            raw_text=raw,
            primary_text=clean_primary,
            secondary_text=sec,
            display_name=clean_primary,
            normalized_display_name=normalize_name(clean_primary),
            extracted_contact_name=clean_primary,
            snippet=sec,
            source_section="Chats" if res_type == WhatsAppResultType.DIRECT_CHAT else "Contacts",
            source=source,
            ui_element=ui_element,
            confidence=0.95
        )

    return WhatsAppSearchResult(
        result_type=WhatsAppResultType.UNKNOWN,
        raw_text=raw,
        primary_text=primary,
        secondary_text=sec,
        display_name=primary,
        normalized_display_name=normalize_name(primary),
        source_section=sec_name,
        source=source,
        ui_element=ui_element,
        confidence=0.1
    )


def aggregate_search_results_into_identities(
    results: List[WhatsAppSearchResult],
    target_type: str = "ANY"
) -> Tuple[List[ContactIdentity], Dict[str, Any]]:
    """
    Collapses multiple WhatsAppSearchResult objects into unique ContactIdentity instances.
    Enforces: SEARCH RESULT ROW != CONTACT IDENTITY.
    Ambiguity is determined solely by the number of unique contact/recipient identities.
    Preserves type=GROUP results unless explicitly filtering for PERSON/PHONE_NUMBER.
    Keeps person and group candidates distinct.

    Returns:
        (unique_identities: List[ContactIdentity], candidate_ui_map: Dict[str, Any])
    """
    # Group by (norm_name, is_group, phone_key) to ensure same name with different entity types or phones stay distinct
    identity_groups: List[Tuple[str, bool, Optional[str], List[WhatsAppSearchResult]]] = []
    candidate_ui_map: Dict[str, Any] = {}

    for res in results:
        # If target_type is PERSON or PHONE_NUMBER, strictly only consider person candidates
        if target_type in ("PERSON", "PHONE_NUMBER") and not getattr(res, "is_person_candidate", False):
            continue
        # If target_type is GROUP, only consider GROUP rows
        if target_type == "GROUP" and not getattr(res, "is_group_candidate", False):
            continue
        # Non-recipient candidates (MESSAGE, FILE, UNKNOWN) are not direct conversation targets
        if not getattr(res, "is_person_candidate", False) and not getattr(res, "is_group_candidate", False):
            continue

        norm_name = res.normalized_display_name or normalize_name(res.extracted_contact_name or res.display_name)
        if not norm_name:
            continue

        is_grp_res = getattr(res, "is_group_candidate", False)

        elem_phone = None
        if res.ui_element:
            raw_p = getattr(res.ui_element, "phone_number", None) or getattr(res.ui_element, "phone", None)
            if raw_p:
                elem_phone = normalize_phone(raw_p)

        # Find matching group: same norm_name, same is_group, and no conflicting phone
        matched_group = None
        for grp in identity_groups:
            g_name, g_is_grp, g_phone, g_list = grp
            if g_name == norm_name and g_is_grp == is_grp_res:
                if not elem_phone or not g_phone or elem_phone == g_phone:
                    matched_group = grp
                    break

        if matched_group is not None:
            g_name, g_is_grp, g_phone, g_list = matched_group
            g_list.append(res)
            # If group didn't have phone but this result has one, attach it
            if not g_phone and elem_phone:
                idx = identity_groups.index(matched_group)
                identity_groups[idx] = (g_name, g_is_grp, elem_phone, g_list)
        else:
            identity_groups.append((norm_name, is_grp_res, elem_phone, [res]))

    unique_identities: List[ContactIdentity] = []

    for norm_name, is_grp, g_phone, res_list in identity_groups:
        display_names = [r.display_name for r in res_list if r.display_name]
        best_display = max(display_names, key=len) if display_names else norm_name

        evidence_sources = [r.result_type.value for r in res_list]
        evidence_count = len(res_list)

        has_direct = any(r.result_type in (WhatsAppResultType.CONTACT, WhatsAppResultType.DIRECT_CHAT, WhatsAppResultType.CHAT) for r in res_list)
        is_pure_group = is_grp or any(r.result_type == WhatsAppResultType.GROUP for r in res_list)

        preferred_elem = None
        for r in res_list:
            if r.ui_element is not None:
                if is_pure_group and r.is_group_candidate:
                    preferred_elem = r.ui_element
                    break
                elif not is_pure_group and r.result_type in (WhatsAppResultType.DIRECT_CHAT, WhatsAppResultType.CHAT, WhatsAppResultType.CONTACT):
                    preferred_elem = r.ui_element
                    break
                elif preferred_elem is None:
                    preferred_elem = r.ui_element

        if preferred_elem is None:
            for r in res_list:
                if r.ui_element is not None:
                    preferred_elem = r.ui_element
                    break

        phone_num = g_phone
        phone_src = "WHATSAPP_SEARCH"
        phone_ver = True

        for r in res_list:
            if r.ui_element:
                p = getattr(r.ui_element, "phone_number", None) or getattr(r.ui_element, "phone", None)
                if p:
                    phone_num = normalize_phone(p)
                if hasattr(r.ui_element, "phone_source"):
                    phone_src = getattr(r.ui_element, "phone_source")
                if hasattr(r.ui_element, "phone_verified"):
                    phone_ver = getattr(r.ui_element, "phone_verified")

        ident = ContactIdentity(
            display_name=best_display,
            normalized_name=norm_name,
            phone_number=phone_num,
            phone_source=phone_src,
            phone_verified=phone_ver,
            evidence_sources=evidence_sources,
            evidence_count=evidence_count,
            search_results=res_list,
            is_group=is_pure_group,
            has_direct_chat=True if is_pure_group else has_direct,
            target_type="GROUP" if is_pure_group else "CONTACT",
            recipient_type="GROUP" if is_pure_group else "CONTACT",
        )
        ident.identity_status = "SEARCH_CANDIDATE"

        unique_identities.append(ident)
        if preferred_elem is not None:
            candidate_ui_map[best_display] = preferred_elem
            candidate_ui_map[norm_name] = preferred_elem
            candidate_ui_map[normalize_name(best_display)] = preferred_elem
            for r in res_list:
                if r.display_name:
                    candidate_ui_map[r.display_name] = preferred_elem

    return unique_identities, candidate_ui_map


class ResolutionStatus(str, Enum):
    EXACT = "EXACT"
    FUZZY_MATCH = "FUZZY_MATCH"
    RESOLVED = "RESOLVED"
    AMBIGUOUS = "AMBIGUOUS"
    NOT_FOUND = "NOT_FOUND"

    def __eq__(self, other):
        if self is other:
            return True
        val = other.value if isinstance(other, Enum) else str(other)
        if val == "RESOLVED":
            return self.value in ("EXACT", "FUZZY_MATCH", "RESOLVED")
        if self.value == "RESOLVED":
            return val in ("EXACT", "FUZZY_MATCH", "RESOLVED")
        return self.value == val


@dataclass
class ContactResolutionResult:
    """
    Structured result returned by the contact resolution engine.
    """
    status: ResolutionStatus
    query: str = ""
    contact_name: str = ""
    normalized_name: str = ""
    phone: Optional[str] = None
    score: float = 0.0
    confidence: str = "HIGH"
    alternatives: List[Dict[str, Any]] = field(default_factory=list)
    selected_contact: Optional[ContactIdentity] = None
    candidates: List[Tuple[ContactIdentity, float]] = field(default_factory=list)
    match_reason: str = ""
    clarification_question: Optional[str] = None
    requested_query: str = ""

    def __post_init__(self):
        if not self.query and self.requested_query:
            self.query = self.requested_query
        elif not self.requested_query and self.query:
            self.requested_query = self.query

        if self.selected_contact:
            if not self.contact_name:
                self.contact_name = self.selected_contact.display_name
            if not self.normalized_name:
                self.normalized_name = self.selected_contact.normalized_name
            if not self.phone and self.selected_contact.phone_number:
                self.phone = self.selected_contact.phone_number
        elif self.contact_name and not self.normalized_name:
            self.normalized_name = normalize_name(self.contact_name)

    @property
    def is_group(self) -> bool:
        if self.selected_contact and hasattr(self.selected_contact, "is_group"):
            return bool(self.selected_contact.is_group)
        return "group" in (self.contact_name or "").lower()


def _damerau_levenshtein_distance(s1: str, s2: str) -> int:
    """Calculates Damerau-Levenshtein distance (including adjacent transpositions)."""
    d: Dict[Tuple[int, int], int] = {}
    len1, len2 = len(s1), len(s2)
    for i in range(-1, len1 + 1):
        d[(i, -1)] = i + 1
    for j in range(-1, len2 + 1):
        d[(-1, j)] = j + 1

    for i in range(len1):
        for j in range(len2):
            cost = 0 if s1[i] == s2[j] else 1
            d[(i, j)] = min(
                d[(i - 1, j)] + 1,       # deletion
                d[(i, j - 1)] + 1,       # insertion
                d[(i - 1, j - 1)] + cost # substitution
            )
            if i > 0 and j > 0 and s1[i] == s2[j - 1] and s1[i - 1] == s2[j]:
                d[(i, j)] = min(d[(i, j)], d[(i - 2, j - 2)] + 1) # transposition
    return d[(len1 - 1, len2 - 1)]


def similarity_ratio(s1: str, s2: str) -> float:
    """Calculates similarity ratio between 0.0 and 1.0 using normalized edit distance."""
    if not s1 or not s2:
        return 1.0 if s1 == s2 else 0.0
    if s1 == s2:
        return 1.0
    max_l = max(len(s1), len(s2))
    dist = _damerau_levenshtein_distance(s1, s2)
    return max(0.0, 1.0 - (dist / max_l))


class WhatsAppContactResolver:
    """
    Deterministic & Bounded Fuzzy contact resolver for WhatsApp.
    Ensures zero tolerance for messaging the wrong or ambiguous contact.
    """

    MIN_SCORE_THRESHOLD: float = 50.0
    MIN_MARGIN_THRESHOLD: float = 15.0
    MIN_FUZZY_MARGIN_THRESHOLD: float = 20.0

    def resolve(
        self,
        requested_query: str,
        candidates: List[ContactIdentity],
        known_aliases: Optional[Dict[str, str]] = None,
        requested_phone: Optional[str] = None
    ) -> ContactResolutionResult:
        """
        Executes bounded deterministic and fuzzy contact resolution over candidate pool.
        Enforces SEARCH RESULT ROW != CONTACT IDENTITY.
        Ambiguity is strictly determined by the number of unique contact identities.
        """
        norm_query = normalize_name(requested_query)
        norm_requested_phone = normalize_phone(requested_phone) if requested_phone else ""
        known_aliases = known_aliases or {}

        target_type = getattr(candidates[0], "target_type", "CONTACT") if candidates else "CONTACT"

        logger.info(
            f"[WhatsAppResolver] Resolving query='{requested_query}' (norm='{norm_query}') "
            f"against {len(candidates)} raw candidate row(s)..."
        )

        if not candidates:
            logger.warning(f"[WhatsAppResolver] Candidate list is empty for query '{requested_query}'.")
            return ContactResolutionResult(
                status=ResolutionStatus.NOT_FOUND,
                query=requested_query,
                requested_query=requested_query,
                match_reason="No candidates discovered",
                confidence="LOW"
            )

        # 0. Deduplicate incoming candidates by (normalized_name, is_group) so UI row count != candidate identity count
        # Two candidates represent the same identity if their normalized names match, same entity type (person vs group),
        # AND they do not have conflicting phone numbers
        unique_candidates: List[ContactIdentity] = []
        for cand in candidates:
            # If resolving for a person contact, filter out pure group identities
            if target_type in ("PERSON", "PHONE_NUMBER") and getattr(cand, "is_group", False):
                continue
            # If resolving for a group, only consider group identities
            if target_type == "GROUP" and not getattr(cand, "is_group", False):
                continue

            k = cand.normalized_name or normalize_name(cand.display_name)
            if not k:
                continue

            cand_p = normalize_phone(getattr(cand, "phone_number", None) or getattr(cand, "phone", None) or "")
            cand_is_grp = bool(getattr(cand, "is_group", False))
            merged = False
            for existing in unique_candidates:
                exist_is_grp = bool(getattr(existing, "is_group", False))
                # Never collapse a person candidate and a group candidate
                if exist_is_grp != cand_is_grp:
                    continue

                exist_k = existing.normalized_name or normalize_name(existing.display_name)
                if exist_k == k:
                    exist_p = normalize_phone(getattr(existing, "phone_number", None) or getattr(existing, "phone", None) or "")
                    # If neither has phone, or both have same phone, or only one has phone -> merge!
                    if not cand_p or not exist_p or cand_p == exist_p:
                        existing.evidence_count = getattr(existing, "evidence_count", 1) + getattr(cand, "evidence_count", 1)
                        existing.evidence_sources = list(set(getattr(existing, "evidence_sources", []) + getattr(cand, "evidence_sources", [])))
                        if getattr(cand, "has_direct_chat", False):
                            existing.has_direct_chat = True
                        if len(cand.display_name) > len(existing.display_name):
                            existing.display_name = cand.display_name
                        if not exist_p and cand_p:
                            existing.phone_number = cand_p
                        if hasattr(existing, "search_results") and hasattr(cand, "search_results"):
                            existing.search_results.extend(cand.search_results)
                        merged = True
                        break

            if not merged:
                unique_candidates.append(cand)

        for c in unique_candidates:
            logger.info(
                f"[WHATSAPP][SEARCH][IDENTITY]\n"
                f"normalized='{c.normalized_name}'\n"
                f"evidence_count={c.evidence_count}"
            )

        if not unique_candidates:
            logger.warning(f"[WhatsAppResolver] No valid candidate identities after filtering for '{requested_query}'.")
            return ContactResolutionResult(
                status=ResolutionStatus.NOT_FOUND,
                query=requested_query,
                requested_query=requested_query,
                match_reason="No valid candidate identities found",
                confidence="LOW"
            )

        # 1. Alias lookup check
        alias_target_phone_or_name = None
        for alias_key, target in known_aliases.items():
            if normalize_name(alias_key) == norm_query:
                alias_target_phone_or_name = target
                break

        # 2. Score each unique candidate using multi-signal evaluation
        scored_candidates: List[Tuple[ContactIdentity, float, str, ResolutionStatus]] = []

        for cand in unique_candidates:
            score, reason, status = self._score_candidate(
                query=requested_query,
                norm_query=norm_query,
                requested_phone=norm_requested_phone,
                alias_target=alias_target_phone_or_name,
                candidate=cand
            )
            scored_candidates.append((cand, score, reason, status))

        # Sort candidates descending by score
        scored_candidates.sort(key=lambda x: x[1], reverse=True)

        # Filter out zero-score candidates
        positive_candidates = [(c, s, r, st) for c, s, r, st in scored_candidates if s > 0]

        alternatives = [
            {"name": c.display_name, "score": s, "reason": r, "status": st.value}
            for c, s, r, st in scored_candidates[:5]
        ]

        if not positive_candidates:
            logger.warning(f"[WhatsAppResolver] No candidate met minimal criteria for '{requested_query}'.")
            return ContactResolutionResult(
                status=ResolutionStatus.NOT_FOUND,
                query=requested_query,
                requested_query=requested_query,
                candidates=[(c, s) for c, s, _, _ in scored_candidates[:3]],
                alternatives=alternatives,
                match_reason="No matching identity signals",
                confidence="LOW"
            )

        best_cand, best_score, best_reason, best_status = positive_candidates[0]

        # 3. Check for multiple matching candidates (e.g. "Suhas" matches both "Suhas" and "Suhas Naik")
        query_tokens = norm_query.split()
        matching_cands = []
        for c, s, r, st in positive_candidates:
            c_norm = c.normalized_name
            c_tokens = c_norm.split()
            if (query_tokens and all(qt in c_tokens for qt in query_tokens)) or (norm_query == c_norm):
                if not any(mc.normalized_name == c.normalized_name for mc in matching_cands):
                    matching_cands.append(c)

        if len(matching_cands) > 1:
            candidate_names = [c.display_name for c in matching_cands[:5]]
            cand_list_str = "\n".join(f"{i+1}. {name}" for i, name in enumerate(candidate_names))
            question = (
                f'I found {len(matching_cands)} contacts matching "{requested_query}":\n'
                f"{cand_list_str}\n\n"
                f"Which one should I message?"
            )
            logger.warning(f"[WhatsAppResolver] Ambiguous contacts matching query '{requested_query}': {candidate_names}")
            return ContactResolutionResult(
                status=ResolutionStatus.AMBIGUOUS,
                query=requested_query,
                requested_query=requested_query,
                candidates=[(c, s) for c, s, _, _ in positive_candidates],
                alternatives=alternatives,
                match_reason=f"Multiple contacts matching query '{requested_query}'",
                score=best_score,
                confidence="LOW",
                clarification_question=question
            )

        # 3b. Check for distinct identities with identical top scores
        top_tier = [item for item in positive_candidates if item[1] == best_score]
        if len(top_tier) > 1:
            distinct_identities = set()
            for c, _, _, _ in top_tier:
                identity_key = (c.normalized_name, c.phone_number or id(c))
                distinct_identities.add(identity_key)

            if len(distinct_identities) > 1:
                candidate_names = [f"'{c.display_name}'" for c, _, _, _ in top_tier[:3]]
                question = (
                    f"I found multiple contacts matching '{requested_query}' ({', '.join(candidate_names)}). "
                    f"Which one would you like to message?"
                )
                logger.warning(f"[WhatsAppResolver] Ambiguous duplicate top candidates: {candidate_names}")
                return ContactResolutionResult(
                    status=ResolutionStatus.AMBIGUOUS,
                    query=requested_query,
                    requested_query=requested_query,
                    candidates=[(c, s) for c, s, _, _ in positive_candidates],
                    alternatives=alternatives,
                    match_reason=f"Multiple tied top candidates ({len(distinct_identities)})",
                    score=best_score,
                    confidence="LOW",
                    clarification_question=question
                )

        # 4. Check Margin & Dominance Delta between top 2 candidates
        margin = best_score
        if len(positive_candidates) > 1:
            second_cand, second_score, second_reason, _ = positive_candidates[1]
            score_delta = best_score - second_score
            margin = score_delta

            min_margin = self.MIN_MARGIN_THRESHOLD if best_score >= 85.0 else self.MIN_FUZZY_MARGIN_THRESHOLD
            if score_delta < min_margin and best_score < 95.0:
                c1_str = f"{best_cand.display_name}" + (f" ({best_cand.phone_number})" if best_cand.phone_number else "")
                c2_str = f"{second_cand.display_name}" + (f" ({second_cand.phone_number})" if second_cand.phone_number else "")
                question = (
                    f"I found two close contacts for '{requested_query}': {c1_str} or {c2_str}. "
                    f"Which one did you mean?"
                )
                logger.warning(
                    f"[WhatsAppResolver] Ambiguous candidate margin: '{best_cand.display_name}' ({best_score:.1f}) "
                    f"vs '{second_cand.display_name}' ({second_score:.1f}), delta={score_delta:.1f}"
                )
                return ContactResolutionResult(
                    status=ResolutionStatus.AMBIGUOUS,
                    query=requested_query,
                    requested_query=requested_query,
                    candidates=[(c, s) for c, s, _, _ in positive_candidates[:3]],
                    alternatives=alternatives,
                    match_reason=f"Score margin too small (delta={score_delta:.1f} < {min_margin})",
                    score=best_score,
                    confidence="MEDIUM" if best_score >= 60.0 else "LOW",
                    clarification_question=question
                )

        # 5. Check Absolute Confidence Threshold
        if best_score < self.MIN_SCORE_THRESHOLD:
            logger.warning(f"[WhatsAppResolver] Top candidate score {best_score:.1f} below threshold ({self.MIN_SCORE_THRESHOLD}).")
            return ContactResolutionResult(
                status=ResolutionStatus.NOT_FOUND,
                query=requested_query,
                requested_query=requested_query,
                candidates=[(c, s) for c, s, _, _ in positive_candidates[:3]],
                alternatives=alternatives,
                match_reason=f"Score {best_score:.1f} below minimum threshold",
                score=best_score,
                confidence="LOW"
            )

        # If the best match is a fuzzy match, record candidate but require user confirmation
        if best_status == ResolutionStatus.FUZZY_MATCH:
            question = (
                f"I couldn't find an exact match for '{requested_query}'. "
                f"Did you mean {best_cand.display_name}?"
            )
            logger.info(
                f"[WhatsAppResolver] Single dominant fuzzy match: requested='{requested_query}' "
                f"vs candidate='{best_cand.display_name}'. User confirmation required."
            )
            best_cand.identity_status = "FUZZY_CANDIDATE"
            return ContactResolutionResult(
                status=ResolutionStatus.FUZZY_MATCH,
                query=requested_query,
                requested_query=requested_query,
                selected_contact=best_cand,
                contact_name=best_cand.display_name,
                normalized_name=best_cand.normalized_name,
                candidates=[(c, s) for c, s, _, _ in positive_candidates],
                alternatives=alternatives,
                match_reason=f"Fuzzy candidate '{best_cand.display_name}' requires explicit user confirmation: {best_reason}",
                score=best_score,
                confidence="MEDIUM",
                clarification_question=question
            )

        # 6. Single dominant winner cleanly resolved (EXACT only)
        confidence_str = "HIGH" if best_score >= 80.0 else "MEDIUM"
        match_type = "EXACT"
        best_cand.identity_status = "NAME_MATCH"

        # Hard contract: Do NOT synthesize phone numbers for candidates unless explicitly USER_PROVIDED
        if not best_cand.phone_number and norm_requested_phone:
            if norm_requested_phone.isdigit() and len(norm_requested_phone) >= 10 and requested_query in (requested_phone, norm_requested_phone):
                best_cand.phone_number = norm_requested_phone
                best_cand.phone_source = "USER_PROVIDED"
                best_cand.phone_verified = True

        # Determine specific match_type string
        if "prefix" in best_reason.lower():
            match_type = "PREFIX"
        elif "token" in best_reason.lower():
            match_type = "PARTIAL_TOKEN"
        elif best_status == ResolutionStatus.EXACT:
            match_type = "EXACT"
        else:
            match_type = "FUZZY"

        cand_result_type = "GROUP" if getattr(best_cand, "is_group", False) else ("DIRECT_CHAT" if getattr(best_cand, "has_direct_chat", False) else "CONTACT")

        logger.info(
            f"[WHATSAPP][RESOLUTION]\n"
            f"query='{requested_query}'\n"
            f"raw_results={len(candidates)}\n"
            f"person_candidates={len(unique_candidates)}\n"
            f"matching_person_candidates={len(positive_candidates)}\n"
            f"selected='{best_cand.display_name}'\n"
            f"result_type={cand_result_type}\n"
            f"match_type={match_type}\n"
            f"confidence={confidence_str}"
        )

        logger.info(
            f"[WHATSAPP][RECIPIENT_RESOLUTION]\n"
            f"query='{requested_query}'\n"
            f"candidate='{best_cand.display_name}'\n"
            f"candidate_type={cand_result_type}\n"
            f"match_type={match_type}\n"
            f"confidence={confidence_str}\n"
            f"status=RESOLVED"
        )

        logger.info(
            f"[WHATSAPP][RECIPIENT]\n"
            f"display_name='{best_cand.display_name}'\n"
            f"recipient_type={'GROUP' if getattr(best_cand, 'is_group', False) else 'CONTACT'}\n"
            f"is_group={str(bool(getattr(best_cand, 'is_group', False))).lower()}"
        )

        return ContactResolutionResult(
            status=best_status,
            query=requested_query,
            requested_query=requested_query,
            selected_contact=best_cand,
            contact_name=best_cand.display_name,
            normalized_name=best_cand.normalized_name,
            phone=best_cand.phone_number,
            candidates=[(c, s) for c, s, _, _ in positive_candidates],
            alternatives=alternatives,
            match_reason=best_reason,
            score=best_score,
            confidence=confidence_str
        )

    def _score_candidate(
        self,
        query: str,
        norm_query: str,
        requested_phone: str,
        alias_target: Optional[str],
        candidate: ContactIdentity
    ) -> Tuple[float, str, ResolutionStatus]:
        """
        Calculates composite identity score and resolution classification.
        """
        if not norm_query and not requested_phone:
            return 0.0, "Empty query", ResolutionStatus.NOT_FOUND

        # Filter out pure group candidates ONLY when target is explicitly requested as PERSON
        if getattr(candidate, "is_group", False) and getattr(candidate, "target_type", "") == "PERSON":
            return 0.0, "Group candidate ignored for person recipient", ResolutionStatus.NOT_FOUND

        # If a candidate only has GROUP_MEMBER_REFERENCE without direct chat, it cannot be messaged directly as a person
        if not getattr(candidate, "has_direct_chat", True) and getattr(candidate, "evidence_sources", []) == ["GROUP_MEMBER_REFERENCE"]:
            return 0.0, "Group member reference only (no direct chat available)", ResolutionStatus.NOT_FOUND

        # Signal 1: Phone match (Strongest explicit identity signal)
        if requested_phone and candidate.phone_number:
            if requested_phone == candidate.phone_number:
                return 100.0, "Exact phone number match", ResolutionStatus.EXACT

        # Signal 2: Explicit User Alias match
        if alias_target:
            norm_alias_target = normalize_name(alias_target)
            norm_alias_phone = normalize_phone(alias_target)
            if (candidate.phone_number and norm_alias_phone == candidate.phone_number) or \
               (norm_alias_target and norm_alias_target == candidate.normalized_name):
                return 95.0, "Explicit user alias match", ResolutionStatus.EXACT

        # Signal 3: Candidate's own aliases
        for alias in candidate.aliases:
            if normalize_name(alias) == norm_query:
                return 90.0, "Contact alias match", ResolutionStatus.EXACT

        c_norm = candidate.normalized_name
        if not c_norm:
            return 0.0, "Empty candidate normalized name", ResolutionStatus.NOT_FOUND

        # Signal 4: Exact Normalized Name match
        if norm_query == c_norm:
            return 100.0, "Exact normalized name match", ResolutionStatus.EXACT

        # Signal 4b: Normalized Prefix / Display Truncation match
        # Handles WhatsApp UI display ellipses (e.g. 'GAAND CHAT... 📉' for 'gaand chat', or truncated display names)
        if len(norm_query) >= 3 and len(c_norm) >= 3:
            if c_norm.startswith(norm_query) or norm_query.startswith(c_norm):
                return 98.0, "Normalized prefix match", ResolutionStatus.EXACT

        query_tokens = norm_query.split()
        cand_tokens = c_norm.split()

        # Signal 5: Exact Token match (P0.4 Partial Name Resolution: e.g. "rishi" in "Rishi BIT")
        # When all query tokens exist as discrete tokens in candidate name
        if query_tokens and all(qt in cand_tokens for qt in query_tokens):
            if getattr(candidate, "has_direct_chat", False):
                return 92.0, "Exact token match (direct chat)", ResolutionStatus.EXACT
            return 88.0, "Exact token match", ResolutionStatus.EXACT

        # Signal 6: Typo / Character elongation check (e.g. Lingesa vs Lingesaaa 🏋️)
        if len(norm_query) >= 3 and len(c_norm) >= 3:
            dist = _damerau_levenshtein_distance(norm_query, c_norm)
            if dist == 1:
                return 75.0, "Single typo / character elongation (dist=1)", ResolutionStatus.FUZZY_MATCH
            elif dist == 2 and abs(len(norm_query) - len(c_norm)) <= 2:
                return 70.0, "Minor typo / character elongation (dist=2)", ResolutionStatus.FUZZY_MATCH

        # Signal 7: Prefix Token / Candidate starts with query match
        if len(norm_query) >= 3 and c_norm.startswith(norm_query):
            return 85.0, "Candidate starts with query", ResolutionStatus.FUZZY_MATCH
        if any(len(qt) >= 3 and len(ct) >= 3 and ct.startswith(qt) for qt in query_tokens for ct in cand_tokens):
            return 70.0, "Prefix token match", ResolutionStatus.FUZZY_MATCH

        # Signal 8: Exact Word Set / Full Name Subset match
        query_words = set(query_tokens)
        cand_words = set(cand_tokens)

        if query_words and cand_words:
            if query_words == cand_words:
                return 88.0, "Exact word set match", ResolutionStatus.EXACT
            if query_words.issubset(cand_words):
                return 82.0, "Query words subset of candidate", ResolutionStatus.EXACT
            if cand_words.issubset(query_words):
                return 78.0, "Candidate words subset of query", ResolutionStatus.EXACT

        # Signal 9: Substring matches
        if len(c_norm) >= 3 and len(norm_query) >= 3 and norm_query.startswith(c_norm):
            return 70.0, "Query starts with candidate", ResolutionStatus.FUZZY_MATCH
        if len(norm_query) >= 3 and norm_query in c_norm:
            return 65.0, "Query substring of candidate", ResolutionStatus.FUZZY_MATCH

        # Signal 10: High Fuzzy Sequence Similarity (SequenceMatcher ratio)
        ratio = SequenceMatcher(None, norm_query, c_norm).ratio()
        if ratio >= 0.85:
            return 60.0, f"High fuzzy similarity ({ratio:.2f})", ResolutionStatus.FUZZY_MATCH
        elif ratio >= 0.75:
            return 45.0, f"Moderate fuzzy similarity ({ratio:.2f})", ResolutionStatus.FUZZY_MATCH

        return 0.0, "No match", ResolutionStatus.NOT_FOUND

    def to_resolved_recipient(self, query: str, res: ContactResolutionResult) -> ResolvedWhatsAppRecipient:
        """Converts internal ContactResolutionResult to authoritative ResolvedWhatsAppRecipient."""
        if res.status == ResolutionStatus.AMBIGUOUS:
            cand_names = [
                c[0].display_name if isinstance(c, tuple) else getattr(c, "display_name", str(c))
                for c in res.candidates
            ]
            unique_cand_names = []
            for n in cand_names:
                if n not in unique_cand_names:
                    unique_cand_names.append(n)
            return ResolvedWhatsAppRecipient(
                name=query,
                status="AMBIGUOUS_CONTACT",
                candidates=unique_cand_names,
                clarification_question=res.clarification_question,
                confidence=0.0
            )
        elif res.status == ResolutionStatus.NOT_FOUND or not res.selected_contact:
            return ResolvedWhatsAppRecipient(
                name=query,
                status="NOT_FOUND",
                confidence=0.0
            )
        else:
            c = res.selected_contact
            is_grp = bool(
                getattr(c, "is_group", False)
                or getattr(c, "target_type", "") == "GROUP"
                or getattr(c, "recipient_type", "") == "GROUP"
                or any(w in c.display_name.lower().split() for w in ("group", "team", "batch", "class", "family"))
            )
            rec_type = "GROUP" if is_grp else "CONTACT"
            return ResolvedWhatsAppRecipient(
                name=c.display_name,
                display_name=c.display_name,
                recipient_type=rec_type,
                is_group=is_grp,
                identifier=c.contact_id,
                confidence=(res.score / 100.0) if res.score else 1.0,
                source="WHATSAPP_SEARCH",
                phone=c.phone_number,
                phone_verified=c.phone_verified,
                status="RESOLVED"
            )


# Canonical alias for generic WhatsApp recipient resolution
WhatsAppRecipientResolver = WhatsAppContactResolver


def check_recipient_integrity(
    requested_name: Optional[str],
    requested_phone: Optional[str],
    actual_name: Optional[str],
    actual_phone: Optional[str] = None,
    known_aliases: Optional[Dict[str, str]] = None
) -> Tuple[bool, str]:
    """
    Enforces the Hard Recipient Integrity Invariant:
    requested_identity == resolved_identity == selected_identity == verified_identity.

    Validates that actual recipient strictly matches requested recipient.
    Zero tolerance for recipient substitution (e.g. 'rishi' -> 'Rakshita H R').
    """
    # 1. Missing requested identity check
    req_name_clean = (requested_name or "").strip()
    req_phone_clean = (requested_phone or "").strip()
    if not req_name_clean and not req_phone_clean:
        return False, "Missing requested recipient identity (both name and phone are empty/None)"

    # 2. Conflicting phone numbers check (if both provided)
    norm_req_phone = normalize_phone(req_phone_clean) if req_phone_clean else ""
    norm_act_phone = normalize_phone(actual_phone) if actual_phone else ""
    if norm_req_phone and norm_act_phone:
        if norm_req_phone != norm_act_phone:
            return False, f"Phone mismatch: requested={mask_phone(norm_req_phone)} vs actual={mask_phone(norm_act_phone)}"
        return True, "Phone number match"

    # If only requested_phone was provided, validate phone match
    if norm_req_phone and not req_name_clean:
        if norm_act_phone and norm_req_phone == norm_act_phone:
            return True, "Phone number match"
        return False, f"Requested phone {mask_phone(norm_req_phone)} does not match actual {mask_phone(norm_act_phone)}"

    # 3. Name validation
    req_norm = normalize_name(req_name_clean)
    act_norm = normalize_name(actual_name or "")

    if not req_norm:
        return False, "Empty requested recipient name"
    if not act_norm:
        return False, "Empty actual recipient name"

    # Explicit user alias match
    known_aliases = known_aliases or {}
    for alias_k, target in known_aliases.items():
        if normalize_name(alias_k) == req_norm and normalize_name(target) == act_norm:
            return True, "User alias match"

    # Exact normalized name match (e.g. "rishi" == "Rishi", "Rishi!" == "rishi")
    if req_norm == act_norm:
        return True, "Exact normalized name match"

    req_tokens = req_norm.split()
    act_tokens = act_norm.split()

    # All requested tokens exist as discrete tokens in actual name
    # e.g., requested "rishi" in actual "Rishi BIT", "Rishi Kumar", "Dr. Rishi"
    # or requested "family" in actual "Family Group"
    if req_tokens and all(qt in act_tokens for qt in req_tokens):
        return True, "Query tokens discrete subset of actual recipient name"

    # All actual tokens exist in requested name
    # e.g., requested "Rishi Kumar", actual "Rishi"
    if act_tokens and all(ct in req_tokens for ct in act_tokens):
        return True, "Actual recipient tokens discrete subset of requested name"

    # Prefix / display truncation match (e.g. WhatsApp display truncation with '...' or emoji)
    if len(req_norm) >= 4 and len(act_norm) >= 4:
        if req_norm.startswith(act_norm) or act_norm.startswith(req_norm):
            return True, "Prefix truncation match"

    # Bounded single typo and character elongation tolerance ONLY when lengths are similar (e.g. "Lingesa" vs "Lingesaaa 🏋️")
    if len(req_norm) >= 4 and len(act_norm) >= 4 and abs(len(req_norm) - len(act_norm)) <= 2:
        collapse_req = re.sub(r'(.)\1+', r'\1', req_norm)
        collapse_act = re.sub(r'(.)\1+', r'\1', act_norm)
        if collapse_req == collapse_act:
            return True, "Character elongation match"

        dist = _damerau_levenshtein_distance(req_norm, act_norm)
        if dist == 1:
            return True, "Minor single typo match"

    return False, f"RECIPIENT_MISMATCH: requested '{requested_name}' does not match actual '{actual_name}'"


def is_valid_contact_name(text: str) -> bool:
    """Validates whether an input string is a plausible person or entity contact name."""
    if not text:
        return False
    clean = text.strip().strip("\"'").rstrip(".!?")
    if not clean:
        return False
    words = clean.split()
    if len(words) > 4:
        return False
    action_verbs = {
        "open", "launch", "start", "play", "search", "close", "browse", "run",
        "switch", "calculate", "show", "create", "delete", "give", "make", "find",
        "set", "get", "turn", "read", "write", "check", "listen", "volume", "mute",
        "lock", "shut", "quit", "exit", "help", "what", "where", "how", "why", "when",
    }
    lower_words = [w.lower().rstrip(".,!?") for w in words]
    if any(w in action_verbs for w in lower_words):
        return False
    lower_full = clean.lower()
    from contracts.capability import CONFIRMATION_TOKENS

    if lower_full in CONFIRMATION_TOKENS or any(w in CONFIRMATION_TOKENS for w in lower_words):
        return False
    conversational_phrases = {
        "i don't know", "never mind", "good one", "round out", "what's up",
        "how are you", "nothing", "nothing much", "yes please", "no thanks",
        "new request", "new task", "different request", "start over",
        "start a new request", "forget it", "nevermind", "abandon",
    }
    if lower_full in conversational_phrases or any(
        lower_full.startswith(p) for p in ("new request", "start over", "never mind")
    ):
        return False
    if not re.match(r"^[A-Za-z0-9\.\'\-\s]+$", clean):
        return False
    return True


