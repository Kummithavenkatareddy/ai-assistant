"""
Deterministic Date and City Normalization for Buddy P1.0.

Provides reliable calendar arithmetic and entity normalization in the
user's local timezone without relying on LLM hallucination for dates.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta
from typing import Tuple, Optional, Dict, Any
from logs.logger import logger


# Common city aliases in India mapped to standard booking names
_CITY_ALIASES: Dict[str, str] = {
    "bangalore": "Bengaluru",
    "bengaluru": "Bengaluru",
    "blr": "Bengaluru",
    "bombay": "Mumbai",
    "mumbai": "Mumbai",
    "bom": "Mumbai",
    "calcutta": "Kolkata",
    "kolkata": "Kolkata",
    "ccu": "Kolkata",
    "madras": "Chennai",
    "chennai": "Chennai",
    "maa": "Chennai",
    "hyderabad": "Hyderabad",
    "secunderabad": "Hyderabad",
    "hyd": "Hyderabad",
    "delhi": "Delhi",
    "new delhi": "Delhi",
    "ncr": "Delhi",
    "del": "Delhi",
    "pune": "Pune",
    "poona": "Pune",
    "pnq": "Pune",
    "ahmedabad": "Ahmedabad",
    "amd": "Ahmedabad",
    "cochin": "Kochi",
    "kochi": "Kochi",
    "cok": "Kochi",
    "goa": "Goa",
    "jaipur": "Jaipur",
    "chandigarh": "Chandigarh",
    "lucknow": "Lucknow",
    "visakhapatnam": "Visakhapatnam",
    "vizag": "Visakhapatnam",
    "vijayawada": "Vijayawada",
    "tirupati": "Tirupati",
    "mysore": "Mysuru",
    "mysuru": "Mysuru",
    "coimbatore": "Coimbatore",
}

_DAY_OF_WEEK: Dict[str, int] = {
    "monday": 0,
    "tuesday": 1,
    "wednesday": 2,
    "thursday": 3,
    "friday": 4,
    "saturday": 5,
    "sunday": 6,
}


def normalize_city(raw_city: str) -> Tuple[str, bool]:
    """
    Normalizes city name.
    Returns:
        (canonical_city_name, is_ambiguous)
    """
    if not raw_city or not raw_city.strip():
        return "", False

    cleaned = raw_city.strip().lower()
    cleaned = re.sub(r'^(?:from|to|in|at)\s+', '', cleaned)

    if cleaned in _CITY_ALIASES:
        return _CITY_ALIASES[cleaned], False

    # Ambiguity checks
    if cleaned in ("city", "town", "station", "stop"):
        return "", True

    # Title-case fallback if not in alias map
    return cleaned.title(), False


def normalize_city_name(raw_city: str) -> str:
    """Returns canonical city name string."""
    city, _ = normalize_city(raw_city)
    return city


def normalize_date(text: str, reference_date: Optional[datetime] = None) -> str:
    """
    Normalizes a relative or natural language date string into ISO 'YYYY-MM-DD'.
    Uses local system datetime as reference if not explicitly passed.
    """
    res = parse_datetime_details(text, reference_date)
    return res["date"]


def parse_datetime_details(
    text: str, reference_date: Optional[datetime] = None
) -> Dict[str, Any]:
    """
    Parses natural language date and time into a structured dict:
    {
        "date": "YYYY-MM-DD",
        "time": "HH:MM" or None,
        "is_relative": bool,
        "raw": str,
        "ambiguous": bool,
        "timezone": str
    }
    """
    now = reference_date or datetime.now()
    now_date = now.date()

    if not text or not text.strip():
        return {
            "date": now_date.isoformat(),
            "time": None,
            "is_relative": True,
            "raw": "",
            "ambiguous": False,
            "timezone": str(now.astimezone().tzinfo) if now.tzinfo else "local"
        }

    raw = text.strip().lower()

    # Direct ISO format check
    iso_match = re.match(r'^\d{4}-\d{2}-\d{2}$', raw)
    if iso_match:
        return {
            "date": raw,
            "time": None,
            "is_relative": False,
            "raw": text,
            "ambiguous": False,
            "timezone": "local"
        }

    target_date = now_date
    target_time = None
    is_relative = True
    ambiguous = False

    # Time extraction: e.g. "8 pm", "8:30 pm", "20:00", "tonight", "morning"
    time_match = re.search(r'(\d{1,2})(?::(\d{2}))?\s*(am|pm)', raw)
    if time_match:
        hour = int(time_match.group(1))
        minute = int(time_match.group(2) or 0)
        meridiem = time_match.group(3)
        if meridiem == "pm" and hour < 12:
            hour += 12
        elif meridiem == "am" and hour == 12:
            hour = 0
        target_time = f"{hour:02d}:{minute:02d}"

    if "tonight" in raw:
        target_date = now_date
        target_time = target_time or "20:00"
    elif "today" in raw:
        target_date = now_date
    elif "day after tomorrow" in raw:
        target_date = now_date + timedelta(days=2)
    elif "tomorrow" in raw:
        target_date = now_date + timedelta(days=1)
        if "morning" in raw:
            target_time = target_time or "09:00"
        elif "evening" in raw:
            target_time = target_time or "18:00"
        elif "night" in raw:
            target_time = target_time or "21:00"
    else:
        # Check day-of-week: "this friday", "next monday", "friday"
        found_day = False
        for day_name, target_weekday in _DAY_OF_WEEK.items():
            if day_name in raw:
                current_weekday = now_date.weekday()
                days_ahead = (target_weekday - current_weekday) % 7
                if days_ahead == 0 and "next" in raw:
                    days_ahead = 7
                elif "next" in raw and days_ahead > 0:
                    days_ahead += 7
                elif days_ahead == 0 and ("today" not in raw and "this" not in raw):
                    days_ahead = 7  # referring to upcoming day
                target_date = now_date + timedelta(days=days_ahead)
                found_day = True
                break

        if not found_day:
            _MONTH_MAP = {
                "january": 1, "jan": 1, "february": 2, "feb": 2, "march": 3, "mar": 3,
                "april": 4, "apr": 4, "may": 5, "june": 6, "jun": 6, "july": 7, "jul": 7,
                "august": 8, "aug": 8, "september": 9, "sep": 9, "sept": 9, "october": 10, "oct": 10,
                "november": 11, "nov": 11, "december": 12, "dec": 12
            }
            # Check natural month formats: "26 september", "26th september 2026", "september 26"
            nat_match1 = re.search(r'(\d{1,2})(?:st|nd|rd|th)?\s+(?:of\s+)?([a-z]+)(?:\s+(\d{4}))?', raw)
            nat_match2 = re.search(r'([a-z]+)\s+(\d{1,2})(?:st|nd|rd|th)?(?:\s+(\d{4}))?', raw)

            if nat_match1 and nat_match1.group(2) in _MONTH_MAP:
                day = int(nat_match1.group(1))
                month = _MONTH_MAP[nat_match1.group(2)]
                year = int(nat_match1.group(3)) if nat_match1.group(3) else now_date.year
                try:
                    target_date = datetime(year, month, day).date()
                    is_relative = False
                    if target_date < now_date and not nat_match1.group(3):
                        # Date has passed this year
                        ambiguous = True
                except ValueError:
                    ambiguous = True
            elif nat_match2 and nat_match2.group(1) in _MONTH_MAP:
                day = int(nat_match2.group(2))
                month = _MONTH_MAP[nat_match2.group(1)]
                year = int(nat_match2.group(3)) if nat_match2.group(3) else now_date.year
                try:
                    target_date = datetime(year, month, day).date()
                    is_relative = False
                    if target_date < now_date and not nat_match2.group(3):
                        ambiguous = True
                except ValueError:
                    ambiguous = True
            else:
                # Check DD/MM or DD-MM format
                dmy_match = re.search(r'(\d{1,2})[/-](\d{1,2})(?:[/-](\d{2,4}))?', raw)
                if dmy_match:
                    day = int(dmy_match.group(1))
                    month = int(dmy_match.group(2))
                    year = int(dmy_match.group(3)) if dmy_match.group(3) else now_date.year
                    if year < 100:
                        year += 2000
                    try:
                        target_date = datetime(year, month, day).date()
                        is_relative = False
                    except ValueError:
                        ambiguous = True
                else:
                    ambiguous = True

    return {
        "date": target_date.isoformat(),
        "time": target_time,
        "is_relative": is_relative,
        "raw": text,
        "ambiguous": ambiguous,
        "timezone": "local"
    }
