"""
In-memory ContactIndex for ultra-fast, deterministic staged contact resolution.
Decouples contact lookup from expensive WhatsApp UI enumeration.
"""

from __future__ import annotations

import re
import threading
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from typing import Optional, List, Dict, Tuple, Any

from logs.logger import logger
from capabilities.whatsapp.contact_resolver import (
    normalize_name,
    normalize_phone,
    _damerau_levenshtein_distance,
)


@dataclass
class IndexedContact:
    display_name: str
    normalized_name: str
    tokens: List[str]
    aliases: List[str] = field(default_factory=list)
    phone: Optional[str] = None
    normalized_phone: Optional[str] = None
    phone_verified: bool = False
    source: str = "local_cache"


_CONTACTS_DB_LOADER = None


def register_contacts_db_loader(loader) -> None:
    global _CONTACTS_DB_LOADER
    _CONTACTS_DB_LOADER = loader


class ContactIndex:
    """
    Local in-memory index for contacts.
    Provides multi-stage deterministic and bounded fuzzy contact resolution.
    """

    MIN_SCORE_THRESHOLD: float = 50.0
    MIN_MARGIN_THRESHOLD: float = 15.0
    MIN_FUZZY_MARGIN_THRESHOLD: float = 20.0

    def __init__(self) -> None:
        self._contacts: Dict[str, IndexedContact] = {}
        self._lock = threading.RLock()

    def add(
        self,
        display_name: str,
        phone: Optional[str] = None,
        aliases: Optional[List[str]] = None,
        phone_verified: bool = False,
        source: str = "local_cache",
    ) -> IndexedContact:
        norm_name = normalize_name(display_name)
        norm_phone = normalize_phone(phone) if phone else None
        aliases_list = aliases or []
        tokens = norm_name.split()

        contact = IndexedContact(
            display_name=display_name,
            normalized_name=norm_name,
            tokens=tokens,
            aliases=aliases_list,
            phone=phone,
            normalized_phone=norm_phone,
            phone_verified=phone_verified,
            source=source,
        )

        with self._lock:
            # Primary key: normalized phone if available, else normalized name
            key = norm_phone if norm_phone else norm_name
            self._contacts[key] = contact
            # Also index by normalized name
            if norm_name:
                self._contacts[f"name_{norm_name}"] = contact

        return contact

    def remove(self, phone_or_name: str) -> bool:
        norm_phone = normalize_phone(phone_or_name)
        norm_name = normalize_name(phone_or_name)
        with self._lock:
            removed = False
            for k in list(self._contacts.keys()):
                if k in (norm_phone, norm_name, f"name_{norm_name}"):
                    del self._contacts[k]
                    removed = True
            return removed

    def clear(self) -> None:
        with self._lock:
            self._contacts.clear()

    def all(self) -> List[IndexedContact]:
        with self._lock:
            unique_contacts = []
            seen_ids = set()
            for c in self._contacts.values():
                cid = c.normalized_phone or c.normalized_name
                if cid not in seen_ids:
                    seen_ids.add(cid)
                    unique_contacts.append(c)
            return unique_contacts

    def get_all_unique(self) -> List[IndexedContact]:
        return self.all()

    def refresh_from_db(self) -> None:
        """Refreshes the in-memory index from SQLite ContactDB."""
        try:
            if _CONTACTS_DB_LOADER is None:
                return
            db = _CONTACTS_DB_LOADER()
            db_contacts = db.all()
            for c in db_contacts:
                self.add(c.name, c.phone, c.aliases, phone_verified=c.phone_verified, source=c.source)
            logger.info(f"[ContactIndex] Refreshed index from DB: {len(db_contacts)} contact(s) loaded.")
        except Exception as exc:
            logger.warning(f"[ContactIndex] Failed to refresh from DB: {exc}")

    def refresh_from_ui_async(self, candidates: List[Any]) -> None:
        """Background non-blocking update of contact index from WhatsApp UI discoveries."""
        def _bg_update():
            for cand in candidates:
                d_name = getattr(cand, "display_name", None) or getattr(cand, "name", None) or str(cand)
                phone = getattr(cand, "phone_number", None) or getattr(cand, "phone", None)
                p_ver = getattr(cand, "phone_verified", False)
                p_src = getattr(cand, "phone_source", "WHATSAPP_VERIFIED" if phone else "LOCAL_CACHE")
                if d_name:
                    self.add(d_name, phone=phone, phone_verified=p_ver, source=p_src)
            logger.info(f"[ContactIndex] Background refresh added {len(candidates)} UI candidate(s).")

        t = threading.Thread(target=_bg_update, daemon=True, name="ContactIndexBGRefresh")
        t.start()

    def resolve(self, query: str) -> Tuple[str, Optional[IndexedContact], List[IndexedContact]]:
        """
        Staged deterministic contact resolution:
        1. normalize
        2. exact match
        3. prefix match
        4. token match
        5. controlled fuzzy match
        6. confidence threshold
        7. unique candidate check
        """
        if not query or not query.strip():
            return "UNKNOWN_CONTACT", None, []

        clean_q = query.strip()
        norm_q = normalize_name(clean_q)

        # Phone check
        is_phone = (clean_q.startswith("+") and clean_q[1:].isdigit()) or (clean_q.isdigit() and len(clean_q) >= 10)
        norm_phone_q = normalize_phone(clean_q) if is_phone else ""

        all_contacts = self.get_all_unique()
        if not all_contacts:
            self.refresh_from_db()
            all_contacts = self.get_all_unique()

        if is_phone and norm_phone_q:
            for c in all_contacts:
                if c.normalized_phone == norm_phone_q:
                    return "RESOLVED", c, [c]
            synthetic = IndexedContact(
                display_name=clean_q,
                normalized_name=norm_q,
                tokens=[norm_q],
                phone=clean_q,
                normalized_phone=norm_phone_q,
            )
            return "RESOLVED", synthetic, [synthetic]

        scored_candidates: List[Tuple[IndexedContact, float, str]] = []
        query_tokens = set(norm_q.split())

        for cand in all_contacts:
            score = 0.0
            reason = "no_match"
            c_norm = cand.normalized_name
            cand_tokens = set(cand.tokens)

            # Check aliases first
            alias_match = False
            for alias in cand.aliases:
                norm_alias = normalize_name(alias)
                if norm_alias == norm_q:
                    score = 95.0
                    reason = "alias_exact"
                    alias_match = True
                    break
                elif norm_alias.startswith(norm_q) or norm_q.startswith(norm_alias):
                    score = max(score, 78.0)
                    reason = "alias_prefix"
                    alias_match = True

            if not alias_match:
                # Stage 2: Exact Match
                if c_norm == norm_q:
                    score = 100.0
                    reason = "exact_name"
                # Stage 3: Prefix Match
                elif c_norm.startswith(norm_q):
                    score = 80.0
                    reason = "prefix_candidate"
                elif norm_q.startswith(c_norm):
                    score = 75.0
                    reason = "prefix_query"
                # Stage 4: Token Match
                elif query_tokens and cand_tokens and query_tokens == cand_tokens:
                    score = 88.0
                    reason = "exact_token_set"
                elif query_tokens and cand_tokens and query_tokens.issubset(cand_tokens):
                    score = 82.0
                    reason = "query_tokens_subset"
                elif query_tokens and cand_tokens and cand_tokens.issubset(query_tokens):
                    score = 78.0
                    reason = "cand_tokens_subset"
                # Stage 5: Controlled Fuzzy Match
                else:
                    dist = _damerau_levenshtein_distance(norm_q, c_norm)
                    if dist == 1:
                        score = 75.0
                        reason = "fuzzy_dist_1"
                    elif dist == 2 and abs(len(norm_q) - len(c_norm)) <= 1:
                        score = 60.0
                        reason = "fuzzy_dist_2"
                    else:
                        ratio = SequenceMatcher(None, norm_q, c_norm).ratio()
                        if ratio >= 0.85:
                            score = 60.0
                            reason = f"fuzzy_ratio_{ratio:.2f}"
                        elif ratio >= 0.75:
                            score = 45.0
                            reason = f"fuzzy_ratio_{ratio:.2f}"

            if score > 0:
                scored_candidates.append((cand, score, reason))

        # Sort descending by score
        scored_candidates.sort(key=lambda x: x[1], reverse=True)

        if not scored_candidates:
            return "UNKNOWN_CONTACT", None, []

        best_cand, best_score, best_reason = scored_candidates[0]

        # Stage 6: Confidence threshold check
        if best_score < self.MIN_SCORE_THRESHOLD:
            return "UNKNOWN_CONTACT", None, [c for c, _, _ in scored_candidates]

        # Stage 7: Unique candidate check & ambiguity margin
        tied_or_close = [c for c, s, _ in scored_candidates if s == best_score]
        if len(tied_or_close) > 1:
            return "AMBIGUOUS_CONTACT", None, tied_or_close

        if len(scored_candidates) > 1:
            second_cand, second_score, _ = scored_candidates[1]
            delta = best_score - second_score
            min_margin = self.MIN_MARGIN_THRESHOLD if best_score >= 85.0 else self.MIN_FUZZY_MARGIN_THRESHOLD
            if delta < min_margin and best_score < 95.0:
                return "AMBIGUOUS_CONTACT", None, [best_cand, second_cand]

        return "RESOLVED", best_cand, [best_cand]


_global_contact_index: Optional[ContactIndex] = None


def get_contact_index() -> ContactIndex:
    global _global_contact_index
    if _global_contact_index is None:
        _global_contact_index = ContactIndex()
        _global_contact_index.refresh_from_db()
    return _global_contact_index
