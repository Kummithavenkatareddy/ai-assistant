"""
Browser Task Planner for sam Phase 2.
Translates user natural language into structured BrowserTask objects
without invoking LLMs for standard, deterministic browser commands.
"""

from __future__ import annotations

import re
from typing import Optional, Dict, Any
from logs.logger import logger
from capabilities.browser.state import BrowserTask, BrowserTaskType, BrowserTaskLifecycleState
from capabilities.browser.adapters.registry import WebsiteAdapterRegistry


class BrowserTaskPlanner:
    """Classifies user intent into structured BrowserTask commands."""

    def __init__(self) -> None:
        self.registry = WebsiteAdapterRegistry()

    def plan_task(self, text: str) -> Optional[BrowserTask]:
        """
        Parses text into a structured BrowserTask.
        Deterministic fast path adhering to Sections 3, 9, and 29.
        """
        if not text or not text.strip():
            return None

        clean = " ".join(text.strip().split())
        clean_lower = clean.lower()

        # 1. Multi-step bus search workflow:
        # e.g. "show me buses available from bangalore to udayagiri on 26 september in abhibus"
        # e.g. "buses from bangalore to hyderabad tomorrow"
        bus_match = re.search(
            r'^(?:show\s+me\s+|find\s+|search\s+|get\s+)?(?:available\s+)?buses\s+(?:available\s+)?from\s+(.+?)\s+to\s+(.+?)(?:\s+(?:on|for)\s+(.+?))?(?:\s+(?:in|on)\s+(abhibus|redbus))?$',
            clean_lower
        )
        if bus_match:
            raw_origin = bus_match.group(1).strip()
            raw_dest = bus_match.group(2).strip()
            raw_date = bus_match.group(3).strip() if bus_match.group(3) else ""
            site = bus_match.group(4).strip() if bus_match.group(4) else "abhibus"

            # Clean any trailing "in abhibus" if caught in raw_date
            if " in " in raw_date:
                parts = raw_date.split(" in ")
                raw_date = parts[0].strip()
                if "abhibus" in parts[1]:
                    site = "abhibus"
                elif "redbus" in parts[1]:
                    site = "redbus"

            # Check if destination ends with a date keyword if not separated by on/for
            if not raw_date:
                date_keywords = [
                    "day after tomorrow", "tomorrow", "today", "tonight",
                    "this monday", "this tuesday", "this wednesday", "this thursday", "this friday", "this saturday", "this sunday",
                    "next monday", "next tuesday", "next wednesday", "next thursday", "next friday", "next saturday", "next sunday"
                ]
                for kw in date_keywords:
                    if raw_dest.endswith(" " + kw):
                        raw_date = kw
                        raw_dest = raw_dest[:-len(kw)].strip()
                        break

            if not raw_date:
                raw_date = "today"

            logger.info(f"[BROWSER][PLANNER] Structured Task: BUS_SEARCH site={site} origin='{raw_origin}' dest='{raw_dest}' date='{raw_date}'")
            return BrowserTask(
                task_type=BrowserTaskType.SEARCH_SITE,
                target_site=site,
                query=f"buses from {raw_origin} to {raw_dest}",
                parameters={
                    "workflow": "bus_search",
                    "origin": raw_origin,
                    "destination": raw_dest,
                    "travel_date": raw_date,
                    "site": site
                },
                state=BrowserTaskLifecycleState.CLASSIFIED,
                raw_prompt=clean
            )

        # 2. Section navigation:
        # e.g. "navigate me to profile settings in github"
        # e.g. "open profile settings in github"
        # e.g. "go to settings in github"
        section_match = re.search(
            r'^(?:navigate\s+(?:me\s+)?to|open|go\s+to)\s+(.+?)\s+(?:in|on)\s+(github|youtube|amazon|settings)$',
            clean_lower
        )
        if section_match:
            section = section_match.group(1).strip()
            site = section_match.group(2).strip()
            logger.info(f"[BROWSER][PLANNER] Structured Task: NAVIGATE_SECTION site={site} section='{section}'")
            return BrowserTask(
                task_type=BrowserTaskType.NAVIGATE_SECTION,
                target_site=site,
                destination_section=section,
                parameters={"section": section, "site": site},
                state=BrowserTaskLifecycleState.CLASSIFIED,
                raw_prompt=clean
            )

        # 3. GitHub repository open/search:
        # e.g. "open tenforty repository"
        # e.g. "open tenforty repo on github"
        # e.g. "search github for tenforty repository"
        repo_match = re.search(
            r'^(?:open|search|find)\s+(.+?)\s+(?:repository|repo)(?:\s+(?:on|in)\s+github)?$',
            clean_lower
        )
        if repo_match:
            repo_query = repo_match.group(1).strip()
            logger.info(f"[BROWSER][PLANNER] Structured Task: GITHUB_REPO query='{repo_query}'")
            return BrowserTask(
                task_type=BrowserTaskType.SEARCH_SITE,
                target_site="github",
                query=repo_query,
                parameters={
                    "workflow": "repository_search",
                    "repository": repo_query,
                    "expected": "repository",
                    "site": "github"
                },
                state=BrowserTaskLifecycleState.CLASSIFIED,
                raw_prompt=clean
            )

        # 4. Specific Site Search:
        # e.g. "search youtube for python backend tutorials"
        # e.g. "search github for ai-assistant"
        search_site_match = re.search(
            r'^(?:search|look\s*up|find)\s+([a-zA-Z0-9_+\s.-]+?)\s+for\s+(.+)$',
            clean_lower
        )
        if search_site_match:
            site_raw = search_site_match.group(1).strip()
            query = search_site_match.group(2).strip()
            site_id, conf = self.registry.resolve_website(site_raw)
            if site_id and conf >= 0.7:
                logger.info(f"[BROWSER][PLANNER] Structured Task: SEARCH_SITE site={site_id} query='{query}'")
                return BrowserTask(
                    task_type=BrowserTaskType.SEARCH_SITE,
                    target_site=site_id,
                    query=query,
                    parameters={"query": query, "site": site_id},
                    state=BrowserTaskLifecycleState.CLASSIFIED,
                    raw_prompt=clean
                )

        # e.g. "search for python tutorials on youtube"
        # e.g. "search python tutorials in youtube"
        search_on_site_match = re.search(
            r'^(?:search|look\s*up|find)\s+(?:for\s+)?(.+?)\s+(?:on|in)\s+([a-zA-Z0-9_+\s.-]+)$',
            clean_lower
        )
        if search_on_site_match:
            query = search_on_site_match.group(1).strip()
            site_raw = search_on_site_match.group(2).strip()
            site_id, conf = self.registry.resolve_website(site_raw)
            if site_id and conf >= 0.7:
                logger.info(f"[BROWSER][PLANNER] Structured Task: SEARCH_SITE site={site_id} query='{query}'")
                return BrowserTask(
                    task_type=BrowserTaskType.SEARCH_SITE,
                    target_site=site_id,
                    query=query,
                    parameters={"query": query, "site": site_id},
                    state=BrowserTaskLifecycleState.CLASSIFIED,
                    raw_prompt=clean
                )

        # 5. Generic Web Search:
        # e.g. "search the web for ..."
        # e.g. "search google for ..."
        web_search_match = re.search(
            r'^(?:search\s+the\s+web\s+for|search\s+web\s+for|google)\s+(.+)$',
            clean_lower
        )
        if web_search_match:
            query = web_search_match.group(1).strip()
            logger.info(f"[BROWSER][PLANNER] Structured Task: SEARCH_WEB query='{query}'")
            return BrowserTask(
                task_type=BrowserTaskType.SEARCH_WEB,
                target_site="google",
                query=query,
                parameters={"query": query, "engine": "google"},
                state=BrowserTaskLifecycleState.CLASSIFIED,
                raw_prompt=clean
            )

        # 6. Open Website:
        # e.g. "open youtube", "open github", "launch prime"
        open_match = re.search(
            r'^(?:open|launch|start|go\s+to|navigate\s+to)\s+(.+)$',
            clean_lower
        )
        if open_match:
            target = open_match.group(1).strip()
            site_id, conf = self.registry.resolve_website(target)
            if site_id and conf >= 0.7:
                logger.info(f"[BROWSER][PLANNER] Structured Task: OPEN_WEBSITE site={site_id}")
                return BrowserTask(
                    task_type=BrowserTaskType.OPEN_WEBSITE,
                    target_site=site_id,
                    parameters={"target": target, "site": site_id},
                    state=BrowserTaskLifecycleState.CLASSIFIED,
                    raw_prompt=clean
                )
            if "." in target or target.startswith("http"):
                logger.info(f"[BROWSER][PLANNER] Structured Task: NAVIGATE_URL url='{target}'")
                return BrowserTask(
                    task_type=BrowserTaskType.NAVIGATE_URL,
                    url=target,
                    parameters={"url": target},
                    state=BrowserTaskLifecycleState.CLASSIFIED,
                    raw_prompt=clean
                )

        return None
