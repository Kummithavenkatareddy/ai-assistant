"""
Structured Slot Types and Slot Validators for Sam.

Provides deterministic typing, validation, and normalization for task slots
(e.g., DATE, TIME, LOCATION, CONTACT, APPLICATION, CONFIRMATION, TEXT, NUMBER).
Prevents LLM drift by converting natural language values (e.g. "September 28th",
"Tomorrow", "7 PM") into authoritative, structured representations (e.g. "2026-09-28").
"""

import re
from datetime import datetime, timedelta
from enum import Enum
from typing import Optional, Dict, Any, Tuple, List, Union


class SlotType(str, Enum):
    CONTACT = "CONTACT"
    MESSAGE_TEXT = "MESSAGE_TEXT"
    TRACK_QUERY = "TRACK_QUERY"
    APPLICATION = "APPLICATION"
    URL = "URL"
    SEARCH_QUERY = "SEARCH_QUERY"
    CONFIRMATION = "CONFIRMATION"
    DATE = "DATE"
    TIME = "TIME"
    LOCATION = "LOCATION"
    NUMBER = "NUMBER"
    TEXT = "TEXT"
    FEEDBACK = "FEEDBACK"
    OTHER = "OTHER"
    CUSTOM = "CUSTOM"


# Month mapping for lexical date extraction
MONTH_MAP = {
    "january": 1, "jan": 1,
    "february": 2, "feb": 2,
    "march": 3, "mar": 3,
    "april": 4, "apr": 4,
    "may": 5,
    "june": 6, "jun": 6,
    "july": 7, "jul": 7,
    "august": 8, "aug": 8,
    "september": 9, "sept": 9, "sep": 9,
    "october": 10, "oct": 10,
    "november": 11, "nov": 11,
    "december": 12, "dec": 12,
}

WEEKDAYS_MAP = {
    "monday": 0, "mon": 0,
    "tuesday": 1, "tue": 1, "tues": 1,
    "wednesday": 2, "wed": 2,
    "thursday": 3, "thu": 3, "thur": 3, "thurs": 3,
    "friday": 4, "fri": 4,
    "saturday": 5, "sat": 5,
    "sunday": 6, "sun": 6,
}

KNOWN_APPLICATIONS = {
    "spotify": "spotify",
    "chrome": "chrome",
    "browser": "chrome",
    "google chrome": "chrome",
    "whatsapp": "whatsapp",
    "vscode": "vscode",
    "code": "vscode",
    "visual studio code": "vscode",
    "notepad": "notepad",
    "calculator": "calculator",
    "calc": "calculator",
    "word": "word",
    "ms word": "word",
    "excel": "excel",
    "ms excel": "excel",
    "powerpoint": "powerpoint",
    "ppt": "powerpoint",
    "paint": "paint",
    "file explorer": "file_explorer",
    "explorer": "file_explorer",
    "slack": "slack",
    "teams": "teams",
    "telegram": "telegram",
    "youtube": "youtube",
    "github": "github",
}


def parse_date(
    text: str,
    base_date: Optional[datetime] = None
) -> Optional[Tuple[str, str]]:
    """
    Extracts and normalizes a date from user utterance.
    
    Returns:
        (iso_date_str 'YYYY-MM-DD', raw_extracted_segment) or None
    """
    if not text or not text.strip():
        return None

    clean = text.strip().rstrip(".!?")
    lower = clean.lower()
    ref_dt = base_date or datetime.now()
    ref_year = ref_dt.year
    ref_month = ref_dt.month
    ref_day = ref_dt.day

    # 1. ISO format direct match: YYYY-MM-DD
    m_iso = re.search(r'\b(20\d{2})-(0[1-9]|1[0-2])-([0-2][0-9]|3[01])\b', lower)
    if m_iso:
        y, m, d = int(m_iso.group(1)), int(m_iso.group(2)), int(m_iso.group(3))
        try:
            target = datetime(y, m, d)
            return target.strftime("%Y-%m-%d"), m_iso.group(0)
        except ValueError:
            pass

    # 2. Relative dates: "today", "tomorrow", "day after tomorrow", "yesterday", "tonight"
    if re.search(r'\b(?:day after tomorrow)\b', lower):
        target = ref_dt + timedelta(days=2)
        return target.strftime("%Y-%m-%d"), "day after tomorrow"

    if re.search(r'\b(?:tomorrow|tmrw)\b', lower):
        target = ref_dt + timedelta(days=1)
        return target.strftime("%Y-%m-%d"), "tomorrow"

    if re.search(r'\b(?:today|tonight)\b', lower):
        return ref_dt.strftime("%Y-%m-%d"), "today"

    if re.search(r'\b(?:yesterday)\b', lower):
        target = ref_dt - timedelta(days=1)
        return target.strftime("%Y-%m-%d"), "yesterday"

    # 3. Relative weekday: "this friday", "next monday", "coming sunday"
    m_wk = re.search(r'\b(?:this|next|coming)?\s*(monday|tuesday|wednesday|thursday|friday|saturday|sunday|mon|tue|wed|thu|fri|sat|sun)\b', lower)
    if m_wk and not any(kw in lower for kw in MONTH_MAP.keys()):
        day_str = m_wk.group(1)
        target_weekday = WEEKDAYS_MAP.get(day_str)
        if target_weekday is not None:
            current_weekday = ref_dt.weekday()
            days_ahead = (target_weekday - current_weekday) % 7
            if days_ahead == 0:
                days_ahead = 7
            if "next" in lower and days_ahead <= 7:
                days_ahead += 7
            target = ref_dt + timedelta(days=days_ahead)
            return target.strftime("%Y-%m-%d"), m_wk.group(0)

    # 4. Lexical Month + Day: e.g. "September 28th", "Sep 28", "28th September", "28 September 2026"
    month_names_pat = "|".join(sorted(MONTH_MAP.keys(), key=lambda x: -len(x)))
    
    # Pattern A: Month Day [Year] (e.g. "September 28th", "Sep 28, 2026", "Sept 28")
    pat_month_day = re.compile(
        rf'\b({month_names_pat})\s+([0-3]?[0-9])(?:st|nd|rd|th)?(?:\s*,?\s*(20\d{{2}}))?\b',
        re.IGNORECASE
    )
    m_md = pat_month_day.search(lower)
    if m_md:
        month_str = m_md.group(1).lower()
        day_val = int(m_md.group(2))
        year_val = int(m_md.group(3)) if m_md.group(3) else ref_year
        month_val = MONTH_MAP.get(month_str)
        if month_val and 1 <= day_val <= 31:
            try:
                # If target date in the current year is in the past by > 60 days and no year was specified,
                # roll over to next year
                target = datetime(year_val, month_val, day_val)
                if not m_md.group(3) and target < ref_dt - timedelta(days=60):
                    target = datetime(year_val + 1, month_val, day_val)
                return target.strftime("%Y-%m-%d"), m_md.group(0)
            except ValueError:
                pass

    # Pattern B: Day Month [Year] (e.g. "28th of September", "28 September", "28th Sept 2026")
    pat_day_month = re.compile(
        rf'\b([0-3]?[0-9])(?:st|nd|rd|th)?(?:\s+of)?\s+({month_names_pat})(?:\s*,?\s*(20\d{{2}}))?\b',
        re.IGNORECASE
    )
    m_dm = pat_day_month.search(lower)
    if m_dm:
        day_val = int(m_dm.group(1))
        month_str = m_dm.group(2).lower()
        year_val = int(m_dm.group(3)) if m_dm.group(3) else ref_year
        month_val = MONTH_MAP.get(month_str)
        if month_val and 1 <= day_val <= 31:
            try:
                target = datetime(year_val, month_val, day_val)
                if not m_dm.group(3) and target < ref_dt - timedelta(days=60):
                    target = datetime(year_val + 1, month_val, day_val)
                return target.strftime("%Y-%m-%d"), m_dm.group(0)
            except ValueError:
                pass

    # 5. Standalone Day ordinal (e.g. "the 29th", "29th", "30th", "What about the 29th?", "Actually make it 30th")
    pat_ordinal = re.compile(r'\b(?:the\s+)?([1-9]|[12][0-9]|3[01])(?:st|nd|rd|th)\b', re.IGNORECASE)
    m_ord = pat_ordinal.search(lower)
    if m_ord:
        day_val = int(m_ord.group(1))
        try:
            target = datetime(ref_year, ref_month, day_val)
            # If day already passed this month by > 2 days, use next month
            if target < ref_dt - timedelta(days=2):
                next_month = ref_month + 1 if ref_month < 12 else 1
                next_year = ref_year if ref_month < 12 else ref_year + 1
                target = datetime(next_year, next_month, day_val)
            return target.strftime("%Y-%m-%d"), m_ord.group(0)
        except ValueError:
            pass

    # 6. Slash / Dot numeric dates: DD/MM/YYYY or MM/DD/YYYY or DD-MM-YYYY
    m_num = re.search(r'\b([0-3]?[0-9])[/\-\.]([0-1]?[0-9])[/\-\.](20\d{2})\b', lower)
    if m_num:
        p1, p2, yr = int(m_num.group(1)), int(m_num.group(2)), int(m_num.group(3))
        # Ambiguity resolution: if p1 > 12 -> DD/MM/YYYY, else try DD/MM/YYYY first then MM/DD
        if p1 > 12:
            d, m, y = p1, p2, yr
        elif p2 > 12:
            m, d, y = p1, p2, yr
        else:
            d, m, y = p1, p2, yr
        try:
            target = datetime(y, m, d)
            return target.strftime("%Y-%m-%d"), m_num.group(0)
        except ValueError:
            pass

    return None


def parse_time(text: str) -> Optional[Tuple[str, str]]:
    """
    Extracts and normalizes a time of day from user utterance.
    
    Returns:
        (normalized_time_str 'HH:MM' or 'HH:MM AM/PM', raw_extracted_segment) or None
    """
    if not text:
        return None

    clean = text.strip()
    lower = clean.lower()

    # Pattern: "7 PM", "7:30 am", "19:00", "7pm", "at 7:30 pm"
    m_time = re.search(r'\b(?:at\s+)?([0-1]?[0-9]|2[0-3])(?::([0-5][0-9]))?\s*(am|pm)?\b', lower)
    if m_time:
        hr_str, min_str, mer = m_time.group(1), m_time.group(2) or "00", m_time.group(3)
        hr = int(hr_str)
        minute = int(min_str)
        if mer:
            if mer == "pm" and hr < 12:
                hr += 12
            elif mer == "am" and hr == 12:
                hr = 0
            norm_str = f"{hr:02d}:{minute:02d}"
            return norm_str, m_time.group(0).strip()
        elif m_time.group(2) is not None:  # explicit HH:MM
            norm_str = f"{hr:02d}:{minute:02d}"
            return norm_str, m_time.group(0).strip()

    # Named time periods
    periods = {
        "morning": "09:00",
        "afternoon": "14:00",
        "evening": "18:00",
        "night": "21:00",
        "noon": "12:00",
        "midnight": "00:00",
    }
    for p_name, p_val in periods.items():
        if re.search(rf'\b(?:in\s+the\s+|at\s+)?{p_name}\b', lower):
            return p_val, p_name

    return None


def parse_location(text: str) -> Optional[Tuple[str, str]]:
    """
    Extracts and validates a location/city name.
    """
    if not text:
        return None

    clean = text.strip().strip("\"'").rstrip(".!?")
    if not clean:
        return None

    # Filter out obvious commands or noise
    lower = clean.lower()
    command_verbs = ("open", "launch", "play", "start", "search", "cancel", "stop", "never mind", "send", "message")
    if any(lower.startswith(v) for v in command_verbs):
        return None

    # Clean leading prepositions: "to Nellore", "from Bangalore", "in Hyderabad"
    m_prep = re.match(r'^(?:to|from|in|at|for)\s+([A-Za-z0-9_\s\.\-]+)$', clean, re.IGNORECASE)
    cand = m_prep.group(1).strip() if m_prep else clean

    # City/location sanity check
    if len(cand) >= 2 and re.match(r'^[A-Za-z\s\.\-]+$', cand):
        # Capitalize nicely
        norm_loc = " ".join(word.capitalize() for word in cand.split())
        return norm_loc, clean

    return None


def parse_contact(text: str) -> Optional[Tuple[str, str]]:
    """
    Extracts and validates a contact name from user input.
    Applies deterministic entity extraction, exact ContactDB lookup,
    candidate ranking, and valid name fallback.
    """
    if not text:
        return None

    from orchestration.orchestrator import is_valid_contact_name
    from interaction.pending.confirmation_manager import is_confirmation_token, CONFIRMATION_TOKENS
    clean = text.strip().strip("\"'").rstrip(".!?")
    if not clean:
        return None

    # Handle prefixes: "I want to send this to Rahul", "Send it to Rahul", "Rahul", "Contact Rahul", "to Rahul"
    m_pref = re.match(
        r'^(?:i\s+want\s+to\s+send\s+(?:it|this)?\s+to|send\s+(?:it|this)?\s+to|send\s+to|send\s+message\s+to|send\s+it|send|to|contact|message)\s+([A-Za-z0-9_\s\.\-]+)$',
        clean,
        re.IGNORECASE
    )
    cand = m_pref.group(1).strip() if m_pref else clean

    # Safety Invariant: confirmation-only tokens must NEVER be parsed as contacts
    if is_confirmation_token(cand) or cand.lower().strip() in CONFIRMATION_TOKENS:
        return None

    # 1. Deterministic ContactsDB lookup first (exact match)
    try:
        from capabilities.whatsapp.contacts_db import get_db
        db = get_db()
        exact = db.get_by_name(cand)
        if exact:
            return exact.name, clean
        
        # 2. Candidate resolution
        cands = db.find_candidates(cand)
        if len(cands) == 1:
            return cands[0].name, clean
        elif len(cands) > 1:
            # Multiple matches - return normalized cand name for disambiguation
            return cand, clean
    except Exception:
        pass

    # 3. Fallback to valid contact name rule
    if is_valid_contact_name(cand):
        return cand, clean

    return None


def parse_application(text: str) -> Optional[Tuple[str, str]]:
    """
    Extracts and normalizes an application name.
    """
    if not text:
        return None

    clean = text.strip().lower().rstrip(".!?")
    for app_alias, norm_app in KNOWN_APPLICATIONS.items():
        if clean == app_alias or clean.endswith(f" {app_alias}") or clean.startswith(f"{app_alias} "):
            return norm_app, clean

    return None


def parse_confirmation(text: str) -> Optional[Tuple[bool, str]]:
    """
    Extracts affirmative or negative confirmation.
    """
    if not text:
        return None

    clean = text.strip().lower().rstrip(".!?")
    affirmatives = ("yes", "yeah", "yep", "sure", "correct", "right", "confirm", "send it", "ok", "okay", "do it", "proceed", "go ahead")
    negatives = ("no", "nope", "cancel", "don't", "abort", "never mind", "stop", "forget it", "no don't")

    if clean in affirmatives or any(clean.startswith(a) for a in affirmatives):
        return True, clean
    if clean in negatives or any(clean.startswith(n) for n in negatives):
        return False, clean

    return None


class SlotValidator:
    """Central validator and normalizer for structured task slots."""

    @classmethod
    def validate_and_normalize(
        cls,
        text: str,
        slot_type: Union[SlotType, str],
        base_date: Optional[datetime] = None,
        context: Optional[Dict[str, Any]] = None
    ) -> Tuple[bool, Any, Optional[str]]:
        """
        Validates whether `text` can satisfy `slot_type` and returns normalized structured value.
        
        Returns:
            (is_valid, normalized_value, matched_slot_type_str)
        """
        if not text or not text.strip():
            return False, None, None

        type_str = slot_type.value if isinstance(slot_type, SlotType) else str(slot_type).upper()

        if type_str in ("DATE", "TRAVEL_DATE", "DEPARTURE_DATE", "RETURN_DATE", "EVENT_DATE"):
            res = parse_date(text, base_date=base_date)
            if res:
                iso_val, raw_seg = res
                return True, iso_val, "DATE"
            return False, None, None

        elif type_str in ("TIME", "TRAVEL_TIME", "DEPARTURE_TIME", "EVENT_TIME"):
            res = parse_time(text)
            if res:
                norm_time, raw_seg = res
                return True, norm_time, "TIME"
            return False, None, None

        elif type_str in ("LOCATION", "ORIGIN", "DESTINATION", "CITY", "PLACE"):
            res = parse_location(text)
            if res:
                norm_loc, raw_seg = res
                return True, norm_loc, "LOCATION"
            return False, None, None

        elif type_str in ("CONTACT", "RECIPIENT", "PERSON"):
            res = parse_contact(text)
            if res:
                norm_contact, raw_seg = res
                return True, norm_contact, "CONTACT"
            return False, None, None

        elif type_str in ("APPLICATION", "APP", "PLATFORM"):
            res = parse_application(text)
            if res:
                norm_app, raw_seg = res
                return True, norm_app, "APPLICATION"
            return False, None, None

        elif type_str in ("CONFIRMATION", "CONFIRM", "BOOLEAN"):
            res = parse_confirmation(text)
            if res is not None:
                is_yes, raw_seg = res
                return True, is_yes, "CONFIRMATION"
            return False, None, None

        elif type_str in ("NUMBER", "COUNT", "INTEGER", "AMOUNT"):
            clean = text.strip().lower()
            word_to_num = {
                "zero": 0, "one": 1, "two": 2, "three": 3, "four": 4,
                "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9,
                "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13,
                "fourteen": 14, "fifteen": 15, "sixteen": 16, "seventeen": 17,
                "eighteen": 18, "nineteen": 19, "twenty": 20,
                "first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5,
            }
            if clean in word_to_num:
                return True, word_to_num[clean], "NUMBER"
            try:
                num = int(clean)
                return True, num, "NUMBER"
            except ValueError:
                try:
                    num_f = float(clean)
                    return True, num_f, "NUMBER"
                except ValueError:
                    return False, None, None

        elif type_str in ("TRACK_QUERY", "SONG_NAME", "TRACK", "MUSIC"):
            clean = text.strip().strip("\"'")
            clean_q = re.sub(r'^(?:play\s+)?(?:the\s+)?(?:song\s+)?', '', clean, flags=re.IGNORECASE).strip()
            if clean_q:
                return True, clean_q, "TRACK_QUERY"
            return False, None, None

        elif type_str in ("URL", "LINK", "WEBSITE"):
            clean = text.strip().strip("\"'")
            if re.match(r'^(https?://|[a-zA-Z0-9_\-]+\.[a-zA-Z]{2,})', clean):
                return True, clean, "URL"
            return False, None, None

        elif type_str in ("SEARCH_QUERY", "QUERY"):
            clean = text.strip().strip("\"'")
            clean_q = re.sub(r'^(?:search\s+(?:for\s+)?|find\s+)', '', clean, flags=re.IGNORECASE).strip()
            if clean_q:
                return True, clean_q, "SEARCH_QUERY"
            return False, None, None

        elif type_str in ("TEXT", "MESSAGE", "MESSAGE_TEXT", "BODY", "CUSTOM", "OTHER"):
            clean = text.strip().strip("\"'")
            if type_str in ("MESSAGE", "MESSAGE_TEXT"):
                # Strip conversational prefixes if user said "tell him/her/them that ...", "saying that ...", "that ..."
                m_pref = re.match(
                    r'^(?:tell\s+(?:him|her|them|sam)?\s*(?:that)?|say(?:ing)?\s*(?:that)?|send\s*(?:that)?|that\s+)\s*(.+)$',
                    clean,
                    re.IGNORECASE
                )
                if m_pref and len(m_pref.group(1).strip()) > 0:
                    clean = m_pref.group(1).strip()
            if clean:
                ret_type = "MESSAGE_TEXT" if type_str in ("MESSAGE", "MESSAGE_TEXT") else "TEXT"
                return True, clean, ret_type
            return False, None, None

        return False, None, None

    @classmethod
    def infer_slot_type(cls, slot_name: str) -> SlotType:
        """Infers appropriate SlotType from a slot name."""
        s = (slot_name or "").lower().strip()
        if "date" in s or s in ("when", "day"):
            return SlotType.DATE
        if "time" in s or s in ("hour", "schedule"):
            return SlotType.TIME
        if s in ("origin", "destination", "from", "to", "city", "location", "place"):
            return SlotType.LOCATION
        if s in ("contact", "recipient", "person", "who", "target_user", "to_user"):
            return SlotType.CONTACT
        if s in ("platform", "application", "app"):
            return SlotType.APPLICATION
        if s in ("confirmation", "confirm", "confirmed"):
            return SlotType.CONFIRMATION
        if s in ("count", "number", "amount", "quantity"):
            return SlotType.NUMBER
        if s in ("message", "message_text", "msg", "body", "text_message"):
            return SlotType.MESSAGE_TEXT
        if s in ("track", "song", "track_query", "music", "song_name"):
            return SlotType.TRACK_QUERY
        if s in ("url", "link", "website"):
            return SlotType.URL
        if s in ("query", "search_query", "search"):
            return SlotType.SEARCH_QUERY
        return SlotType.TEXT
