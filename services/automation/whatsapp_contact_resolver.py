import re
import unicodedata
from dataclasses import dataclass, field
from enum import Enum
from typing import Optional, List, Dict, Any, Tuple
from difflib import SequenceMatcher
from logs.logger import logger


def normalize_name(name: str) -> str:
    """
    Normalizes a contact name by:
    - Applying Unicode NFKD decomposition.
    - Stripping emojis, symbols, punctuation, and decorative characters.
    - Converting to lowercase.
    - Stripping extraneous whitespace.
    
    Retains alphanumeric characters and single spaces.
    """
    if not name:
        return ""
    # Unicode NFKD normalization to separate base characters from diacritics
    nfkd_form = unicodedata.normalize("NFKD", str(name))
    # Strip emojis and non-alphanumeric characters except whitespace
    # Keep unicode word characters and spaces
    cleaned = ""
    for char in nfkd_form:
        cat = unicodedata.category(char)
        # Filter out symbols (So), punctuation (P*), marks (M*), non-spacing marks (Mn)
        if not (cat.startswith("S") or cat.startswith("P") or cat.startswith("M")):
            cleaned += char
            
    # Remove remaining punctuation/special chars via regex fallback
    cleaned = re.sub(r'[^\w\s]', '', cleaned, flags=re.UNICODE)
    # Collapse multiple spaces and strip
    cleaned = re.sub(r'\s+', ' ', cleaned).strip().lower()
    return cleaned


def normalize_phone(phone: str, default_country_code: str = "91") -> str:
    """
    Normalizes phone numbers to digits only, handling international prefixes.
    For example:
      "+91 98765 43210" -> "919876543210"
      "09876543210"     -> "919876543210"
      "9876543210"      -> "919876543210"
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


@dataclass
class ContactIdentity:
    """
    Rich contact identity container decoupling display name from unique identity.
    """
    display_name: str
    normalized_name: str = ""
    contact_id: Optional[str] = None
    phone_number: Optional[str] = None
    chat_id: Optional[str] = None
    aliases: List[str] = field(default_factory=list)

    def __post_init__(self):
        if not self.normalized_name and self.display_name:
            self.normalized_name = normalize_name(self.display_name)
        if self.phone_number:
            self.phone_number = normalize_phone(self.phone_number)


class ResolutionStatus(Enum):
    RESOLVED = "RESOLVED"
    AMBIGUOUS = "AMBIGUOUS"
    NOT_FOUND = "NOT_FOUND"


@dataclass
class ContactResolutionResult:
    """
    Structured result returned by the contact resolution engine.
    """
    status: ResolutionStatus
    requested_query: str
    selected_contact: Optional[ContactIdentity] = None
    candidates: List[Tuple[ContactIdentity, float]] = field(default_factory=list) # List of (candidate, score)
    match_reason: str = ""
    confidence: float = 0.0
    clarification_question: Optional[str] = None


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


class WhatsAppContactResolver:
    """
    Identity-safe 2-phase contact resolver for WhatsApp.
    Ensures zero tolerance for messaging the wrong/ambiguous contact.
    """

    def resolve(
        self,
        requested_query: str,
        candidates: List[ContactIdentity],
        known_aliases: Optional[Dict[str, str]] = None,
        requested_phone: Optional[str] = None
    ) -> ContactResolutionResult:
        """
        Executes Phase B Identity Resolution over candidate pool.
        """
        norm_query = normalize_name(requested_query)
        norm_requested_phone = normalize_phone(requested_phone) if requested_phone else ""
        known_aliases = known_aliases or {}

        logger.info(
            f"[WhatsAppResolver] Resolving query='{requested_query}' (norm='{norm_query}') "
            f"against {len(candidates)} candidate(s)..."
        )

        if not candidates:
            logger.warning(f"[WhatsAppResolver] Candidate list is empty for query '{requested_query}'.")
            return ContactResolutionResult(
                status=ResolutionStatus.NOT_FOUND,
                requested_query=requested_query,
                match_reason="No candidates discovered"
            )

        # 1. Alias lookup check
        alias_target_phone_or_name = None
        for alias_key, target in known_aliases.items():
            if normalize_name(alias_key) == norm_query:
                alias_target_phone_or_name = target
                break

        # 2. Score each candidate using multi-signal evaluation
        scored_candidates: List[Tuple[ContactIdentity, float, str]] = []

        for cand in candidates:
            score, reason = self._score_candidate(
                query=requested_query,
                norm_query=norm_query,
                requested_phone=norm_requested_phone,
                alias_target=alias_target_phone_or_name,
                candidate=cand
            )
            scored_candidates.append((cand, score, reason))

        # Sort candidates descending by score
        scored_candidates.sort(key=lambda x: x[1], reverse=True)

        # Filter out zero-score candidates
        positive_candidates = [(c, s, r) for c, s, r in scored_candidates if s > 0]

        if not positive_candidates:
            logger.warning(f"[WhatsAppResolver] No candidate met minimal criteria for '{requested_query}'.")
            return ContactResolutionResult(
                status=ResolutionStatus.NOT_FOUND,
                requested_query=requested_query,
                candidates=[(c, s) for c, s, _ in scored_candidates[:3]],
                match_reason="No matching identity signals"
            )

        best_cand, best_score, best_reason = positive_candidates[0]
        
        # 3. Check for Duplicate Names with identical scores
        top_tier = [item for item in positive_candidates if item[1] == best_score]
        if len(top_tier) > 1:
            # Check if candidates are actually different identities (different phone or contact_id)
            distinct_identities = set()
            for c, _, _ in top_tier:
                identity_key = c.contact_id or c.phone_number or c.normalized_name
                distinct_identities.add(identity_key)
                
            if len(distinct_identities) > 1 or len(top_tier) > 1:
                # Same normalized name or tied top score among multiple candidates -> AMBIGUOUS
                candidate_names = [f"'{c.display_name}'" for c, _, _ in top_tier[:3]]
                question = (
                    f"I found multiple contacts matching '{requested_query}' ({', '.join(candidate_names)}). "
                    f"Which one would you like to message?"
                )
                logger.warning(f"[WhatsAppResolver] Ambiguous duplicate top candidates: {candidate_names}")
                return ContactResolutionResult(
                    status=ResolutionStatus.AMBIGUOUS,
                    requested_query=requested_query,
                    candidates=[(c, s) for c, s, _ in positive_candidates],
                    match_reason=f"Multiple tied top candidates ({len(top_tier)})",
                    confidence=best_score,
                    clarification_question=question
                )

        # 4. Check Margin & Dominance Delta between top 2 candidates
        if len(positive_candidates) > 1:
            second_cand, second_score, second_reason = positive_candidates[1]
            score_delta = best_score - second_score
            
            # If top score is fuzzy/typo-based or margin is small, flag as ambiguous
            min_margin = 15.0 if best_score >= 70.0 else 25.0
            if score_delta < min_margin and best_score < 85.0:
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
                    requested_query=requested_query,
                    candidates=[(c, s) for c, s, _ in positive_candidates[:3]],
                    match_reason=f"Score margin too small (delta={score_delta:.1f})",
                    confidence=best_score,
                    clarification_question=question
                )

        # 5. Check Absolute Confidence Threshold
        if best_score < 45.0:
            logger.warning(f"[WhatsAppResolver] Top candidate score {best_score:.1f} below threshold (45.0).")
            return ContactResolutionResult(
                status=ResolutionStatus.NOT_FOUND,
                requested_query=requested_query,
                candidates=[(c, s) for c, s, _ in positive_candidates[:3]],
                match_reason=f"Confidence {best_score:.1f} below minimum threshold",
                confidence=best_score
            )

        # 6. Single dominant winner cleanly resolved!
        logger.info(
            f"[WhatsAppResolver] Successfully resolved '{requested_query}' => "
            f"'{best_cand.display_name}' (norm='{best_cand.normalized_name}') "
            f"score={best_score:.1f} via reason='{best_reason}'"
        )
        return ContactResolutionResult(
            status=ResolutionStatus.RESOLVED,
            requested_query=requested_query,
            selected_contact=best_cand,
            candidates=[(c, s) for c, s, _ in positive_candidates],
            match_reason=best_reason,
            confidence=best_score
        )

    def _score_candidate(
        self,
        query: str,
        norm_query: str,
        requested_phone: str,
        alias_target: Optional[str],
        candidate: ContactIdentity
    ) -> Tuple[float, str]:
        """
        Calculates a composite identity score using independent weighted signals:
          - Stable ID match: +100
          - Exact Phone match: +90
          - User Alias match: +85
          - Exact Normalized Name: +70
          - Full Name Subset: +50
          - Dominant Typo Correction: +35
          - Weak Fuzzy Match: +10..20
        """
        if not norm_query and not requested_phone:
            return 0.0, "Empty query"

        # Signal 1: Phone match (Strongest explicit identity signal)
        if requested_phone and candidate.phone_number:
            if requested_phone == candidate.phone_number:
                return 90.0, "Exact phone number match"

        # Signal 2: Explicit User Alias match
        if alias_target:
            norm_alias_target = normalize_name(alias_target)
            norm_alias_phone = normalize_phone(alias_target)
            if (candidate.phone_number and norm_alias_phone == candidate.phone_number) or \
               (norm_alias_target and norm_alias_target == candidate.normalized_name):
                return 85.0, "Explicit user alias match"

        # Signal 3: Check candidate's own aliases
        for alias in candidate.aliases:
            if normalize_name(alias) == norm_query:
                return 80.0, "Contact alias match"

        c_norm = candidate.normalized_name
        if not c_norm:
            return 0.0, "Empty candidate normalized name"

        # Signal 4: Exact Normalized Name match
        if norm_query == c_norm:
            return 70.0, "Exact normalized name match"

        # Signal 5: Full Name Contains / Subset match
        # E.g. query "rahul kumar" matches candidate "rahul kumar" or candidate "rahul" vs "rahul kumar"
        query_words = set(norm_query.split())
        cand_words = set(c_norm.split())

        if query_words and cand_words:
            if query_words == cand_words:
                return 68.0, "Exact word set match"
            
            if query_words.issubset(cand_words):
                return 50.0, "Query words subset of candidate"
            if cand_words.issubset(query_words):
                return 48.0, "Candidate words subset of query"

        # Signal 6: Typo Correction (Damerau-Levenshtein Edit Distance)
        if len(norm_query) >= 4 and len(c_norm) >= 4:
            dist = _damerau_levenshtein_distance(norm_query, c_norm)
            if dist == 1:
                return 55.0, "Single typo correction (dist=1)"
            elif dist == 2 and abs(len(norm_query) - len(c_norm)) <= 1:
                return 45.0, "Minor typo correction (dist=2)"

        # Signal 7: Weak Fuzzy Match (SequenceMatcher ratio)
        ratio = SequenceMatcher(None, norm_query, c_norm).ratio()
        if ratio >= 0.85:
            return 20.0, f"High fuzzy similarity ({ratio:.2f})"
        elif ratio >= 0.75:
            return 10.0, f"Moderate fuzzy similarity ({ratio:.2f})"

        return 0.0, "No match"
