"""
Structured Browser Intent for sam P1.0.

Provides normalized representations of user browser intentions without
relying on heavy LLM inference for standard navigation, streaming, and booking tasks.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import Enum
from typing import Optional, Dict, Any, Tuple
from logs.logger import logger


class BrowserAction(str, Enum):
    OPEN_WEBSITE = "OPEN_WEBSITE"
    SEARCH = "SEARCH"
    PLAY = "PLAY"
    SEARCH_MOVIE = "SEARCH_MOVIE"
    SEARCH_BUS = "SEARCH_BUS"
    SEARCH_TRAIN = "SEARCH_TRAIN"
    SEARCH_REPO = "SEARCH_REPO"
    NAVIGATE_SECTION = "NAVIGATE_SECTION"
    NAVIGATE = "NAVIGATE"
    SWITCH_TAB = "SWITCH_TAB"
    CLOSE_TAB = "CLOSE_TAB"


@dataclass
class BrowserIntent:
    action: str
    site: str
    url: Optional[str] = None
    query: Optional[str] = None
    origin: Optional[str] = None
    destination: Optional[str] = None
    travel_date: Optional[str] = None
    city: Optional[str] = None
    channel: Optional[str] = None
    parameters: Dict[str, Any] = field(default_factory=dict)
    confidence: float = 1.0
    raw_text: str = ""
    ambiguous: bool = False

    def to_dict(self) -> Dict[str, Any]:
        return {
            "action": self.action,
            "site": self.site,
            "url": self.url,
            "query": self.query,
            "origin": self.origin,
            "destination": self.destination,
            "travel_date": self.travel_date,
            "city": self.city,
            "channel": self.channel,
            "parameters": self.parameters,
            "confidence": self.confidence,
            "raw_text": self.raw_text,
            "ambiguous": self.ambiguous,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> BrowserIntent:
        return cls(
            action=data.get("action", BrowserAction.OPEN_WEBSITE.value),
            site=data.get("site", "generic"),
            url=data.get("url"),
            query=data.get("query"),
            origin=data.get("origin"),
            destination=data.get("destination"),
            travel_date=data.get("travel_date"),
            city=data.get("city"),
            channel=data.get("channel"),
            parameters=data.get("parameters", {}),
            confidence=data.get("confidence", 1.0),
            raw_text=data.get("raw_text", ""),
            ambiguous=data.get("ambiguous", False),
        )


def parse_browser_intent(text: str) -> Optional[BrowserIntent]:
    """
    Parses natural language user commands into structured BrowserIntent.
    Deterministic fast-path with support for aliases, relative dates, and city normalization.
    """
    if not text or not text.strip():
        return None

    clean = " ".join(text.strip().split())
    clean_lower = clean.lower()

    # Circular import safety
    from capabilities.browser.website_resolver import resolve_website
    from capabilities.browser.date_normalizer import normalize_date, normalize_city
    from orchestration.planning.browser_planner import BrowserTaskPlanner
    from capabilities.browser.state import BrowserTaskType

    # 0. Check high-level BrowserTaskPlanner first for structured tasks
    try:
        planner = BrowserTaskPlanner()
        task = planner.plan_task(clean)
        if task:
            if task.parameters.get("workflow") == "bus_search":
                raw_origin = task.parameters.get("origin", "")
                raw_dest = task.parameters.get("destination", "")
                raw_date = task.parameters.get("travel_date", "today")
                site = task.parameters.get("site", "abhibus")
                norm_origin, origin_ambig = normalize_city(raw_origin)
                norm_dest, dest_ambig = normalize_city(raw_dest)
                date_str = normalize_date(raw_date)

                logger.info(f"[BROWSER][INTENT] action=SEARCH_BUS site={site} origin='{norm_origin}' destination='{norm_dest}' date='{date_str}'")
                return BrowserIntent(
                    action=BrowserAction.SEARCH_BUS.value,
                    site=site,
                    origin=norm_origin,
                    destination=norm_dest,
                    travel_date=date_str,
                    confidence=0.95,
                    raw_text=clean,
                    ambiguous=(origin_ambig or dest_ambig),
                    parameters={
                        "origin": norm_origin,
                        "destination": norm_dest,
                        "travel_date": date_str,
                        "site": site
                    }
                )
            elif task.parameters.get("workflow") == "repository_search":
                repo_query = task.query or task.parameters.get("repository", "")
                logger.info(f"[BROWSER][INTENT] action=SEARCH_REPO site=github query='{repo_query}'")
                return BrowserIntent(
                    action=BrowserAction.SEARCH_REPO.value,
                    site="github",
                    query=repo_query,
                    confidence=0.95,
                    raw_text=clean,
                    parameters={"repository": repo_query, "site": "github"}
                )
            elif task.task_type == BrowserTaskType.NAVIGATE_SECTION:
                section = task.destination_section or task.parameters.get("section", "")
                logger.info(f"[BROWSER][INTENT] action=NAVIGATE_SECTION site={task.target_site} section='{section}'")
                return BrowserIntent(
                    action=BrowserAction.NAVIGATE_SECTION.value,
                    site=task.target_site,
                    confidence=0.95,
                    raw_text=clean,
                    parameters={"section": section, "site": task.target_site}
                )
    except Exception as e:
        logger.debug(f"[BrowserIntent] BrowserTaskPlanner pre-check error: {e}")

    # 1. Bus booking patterns: "find buses from <origin> to <destination> [date]"
    # e.g. "find buses from Bangalore to Hyderabad tomorrow"
    # e.g. "show buses from Bangalore to Chennai"
    # e.g. "buses to Hyderabad tonight"
    bus_match = re.search(
        r'^(?:find|show|search|get|book)?\s*(?:for\s+)?buses\s+(?:from\s+(.+?)\s+)?to\s+(.+?)(?:\s+(tomorrow|today|tonight|day after tomorrow|this \w+|next \w+|\d{4}-\d{2}-\d{2}))?$',
        clean_lower
    )
    if bus_match:
        raw_origin = bus_match.group(1) or ""
        raw_dest_and_date = bus_match.group(2) or ""
        date_hint = bus_match.group(3) or ""

        # Further partition destination and possible date if date_hint wasn't separated
        raw_dest = raw_dest_and_date
        if not date_hint:
            for kw in [" tomorrow", " today", " tonight", " day after tomorrow"]:
                if raw_dest.endswith(kw):
                    date_hint = kw.strip()
                    raw_dest = raw_dest[:-len(kw)].strip()
                    break

        norm_origin, origin_ambig = normalize_city(raw_origin.strip())
        norm_dest, dest_ambig = normalize_city(raw_dest.strip())
        date_str = normalize_date(date_hint) if date_hint else normalize_date("today")

        site = "abhibus"
        if "redbus" in clean_lower:
            site = "redbus"

        logger.info(f"[BROWSER][INTENT] action=SEARCH_BUS site={site} origin='{norm_origin}' destination='{norm_dest}' date='{date_str}'")
        return BrowserIntent(
            action=BrowserAction.SEARCH_BUS.value,
            site=site,
            origin=norm_origin,
            destination=norm_dest,
            travel_date=date_str,
            confidence=0.95,
            raw_text=clean,
            ambiguous=(origin_ambig or dest_ambig),
            parameters={
                "origin": norm_origin,
                "destination": norm_dest,
                "travel_date": date_str
            }
        )

    # 2. Movie booking patterns: "find <movie> tickets [on bookmyshow] [in <city>]"
    # e.g. "find Avatar on BookMyShow"
    # e.g. "find Avatar in Bangalore"
    # e.g. "show movies playing near me"
    # e.g. "show today's movie shows"
    movie_match = re.search(
        r'^(?:find|show|search|get)\s+(?:for\s+)?(.+?)\s+(?:tickets\s+)?(?:on\s+bookmyshow|on\s+bms)(?:\s+in\s+(.+))?$',
        clean_lower
    )
    if not movie_match:
        movie_match = re.search(
            r'^(?:find|search)\s+(?:movie\s+)?(.+?)\s+on\s+bookmyshow(?:\s+in\s+(.+))?$',
            clean_lower
        )
    if not movie_match and ("bookmyshow" in clean_lower or "bms" in clean_lower):
        movie_match = re.search(
            r'^(?:find|show|search)\s+(?:movie\s+)?(.+?)(?:\s+in\s+([a-zA-Z\s]+))?(?:\s+on\s+bookmyshow|\s+on\s+bms)?$',
            clean_lower
        )

    if movie_match:
        movie_name = movie_match.group(1).strip()
        raw_city = movie_match.group(2) or ""
        # Clean out "tickets" if still present
        movie_name = re.sub(r'\s+tickets$', '', movie_name).strip()
        norm_city, city_ambig = normalize_city(raw_city) if raw_city else ("", False)

        logger.info(f"[BROWSER][INTENT] action=SEARCH_MOVIE site=bookmyshow query='{movie_name}' city='{norm_city}'")
        return BrowserIntent(
            action=BrowserAction.SEARCH_MOVIE.value,
            site="bookmyshow",
            query=movie_name,
            city=norm_city,
            confidence=0.95,
            raw_text=clean,
            ambiguous=city_ambig,
            parameters={"query": movie_name, "city": norm_city}
        )

    # 3. YouTube Play pattern: "play <query> [by <channel>] on youtube" or "play <query> on youtube"
    play_match = re.search(
        r'^(?:play)\s+(.+?)(?:\s+by\s+(.+?))?\s+(?:on|in)\s+(?:youtube|yt)$',
        clean_lower
    )
    if play_match:
        query_title = play_match.group(1).strip()
        channel_name = play_match.group(2).strip() if play_match.group(2) else None
        logger.info(f"[BROWSER][INTENT] action=PLAY site=youtube query='{query_title}' channel='{channel_name}'")
        return BrowserIntent(
            action=BrowserAction.PLAY.value,
            site="youtube",
            query=query_title,
            channel=channel_name,
            confidence=0.95,
            raw_text=clean,
            parameters={"query": query_title, "channel": channel_name}
        )

    # 4. Specific Search patterns:
    # "search <query> on <site>" or "search for <query> on <site>"
    search_on_match = re.search(
        r'^(?:search|look\s*up|find)\s+(?:for\s+)?(.+?)\s+(?:on|in)\s+([a-zA-Z0-9_+\s.-]+)$',
        clean_lower
    )
    if search_on_match:
        query = search_on_match.group(1).strip()
        site_raw = search_on_match.group(2).strip()
        site_key, conf = resolve_website(site_raw)
        logger.info(f"[BROWSER][INTENT] action=SEARCH site={site_key} query='{query}'")
        return BrowserIntent(
            action=BrowserAction.SEARCH.value,
            site=site_key,
            query=query,
            confidence=conf,
            raw_text=clean,
            parameters={"query": query, "site": site_key}
        )

    # "search <site> for <query>"
    search_site_for_match = re.search(
        r'^(?:search)\s+([a-zA-Z0-9_+\s.-]+?)\s+for\s+(.+)$',
        clean_lower
    )
    if search_site_for_match:
        site_raw = search_site_for_match.group(1).strip()
        query = search_site_for_match.group(2).strip()
        site_key, conf = resolve_website(site_raw)
        logger.info(f"[BROWSER][INTENT] action=SEARCH site={site_key} query='{query}'")
        return BrowserIntent(
            action=BrowserAction.SEARCH.value,
            site=site_key,
            query=query,
            confidence=conf,
            raw_text=clean,
            parameters={"query": query, "site": site_key}
        )

    # 5. Open Website patterns: "open <site>", "go to <site>", "navigate to <site>"
    open_match = re.search(
        r'^(?:open|go\s+to|navigate\s+to|launch|start)\s+(.+)$',
        clean_lower
    )
    if open_match:
        target = open_match.group(1).strip()
        site_key, conf = resolve_website(target)
        if conf >= 0.7 or "." in target or target.startswith("http"):
            logger.info(f"[BROWSER][INTENT] action=OPEN_WEBSITE site={site_key} target='{target}'")
            return BrowserIntent(
                action=BrowserAction.OPEN_WEBSITE.value,
                site=site_key,
                url=target if (target.startswith("http") or "." in target) else None,
                confidence=conf,
                raw_text=clean,
                parameters={"target": target, "site": site_key}
            )

    return None
