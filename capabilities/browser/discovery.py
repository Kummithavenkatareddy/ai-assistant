"""
Generic Platform Discovery and Website Verification Layer for SAM V2.
capabilities/browser/discovery.py

Dynamically discovers official websites for human-requested platforms through
search engine queries and semantic observation instead of static hardcoded URL registries.

Architectural Flow:
User Goal -> Platform Name -> Search Engine -> BrowserObservation ->
Candidate Extraction & Ad Rejection -> Best Candidate Selection ->
Open Website -> Verification (VERIFIED, NOT_MATCHED, AMBIGUOUS, BLOCKED, REDIRECTED) ->
Handoff to BrowserTaskManager.
"""

from __future__ import annotations

import re
import urllib.parse
from dataclasses import dataclass, field
from enum import Enum
from typing import Optional, List, Dict, Any, Tuple

from logs.logger import logger
from contracts.browser import BrowserObservation, BrowserTaskResult
from capabilities.browser.drivers.dom_analyzer import DOMAnalyzer, get_dom_analyzer


class VerificationStatusEnum(str, Enum):
    """Structured result of website identity verification."""
    VERIFIED = "VERIFIED"
    NOT_MATCHED = "NOT_MATCHED"
    AMBIGUOUS = "AMBIGUOUS"
    BLOCKED = "BLOCKED"
    REDIRECTED = "REDIRECTED"


@dataclass
class PlatformCandidate:
    """Semantic representation of a discovered search result candidate."""
    title: str
    url: str
    domain: str
    snippet: str
    position: int
    is_ad: bool = False
    score: float = 0.0
    element_id: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "title": self.title,
            "url": self.url,
            "domain": self.domain,
            "snippet": self.snippet,
            "position": self.position,
            "is_ad": self.is_ad,
            "score": self.score,
            "element_id": self.element_id,
        }


@dataclass
class PlatformDiscoveryResult:
    """Structured output of the platform discovery process."""
    status: VerificationStatusEnum
    platform_name: str
    url: str = ""
    domain: str = ""
    title: str = ""
    confidence: float = 0.0
    reason: str = ""
    candidate_chosen: Optional[PlatformCandidate] = None
    all_candidates: List[PlatformCandidate] = field(default_factory=list)

    @property
    def is_verified(self) -> bool:
        return self.status == VerificationStatusEnum.VERIFIED


class PlatformDiscovery:
    """
    Generic, website-independent platform discovery engine.
    Discovers, ranks, selects, and verifies destination platforms dynamically.
    Contains NO static mappings from platform name to URL.
    """

    def __init__(self, dom_analyzer: Optional[DOMAnalyzer] = None) -> None:
        self.dom_analyzer = dom_analyzer or get_dom_analyzer()

    @staticmethod
    def is_explicit_url(text: str) -> bool:
        """Determines if the given input is already an explicit URL or domain."""
        t = text.strip()
        if t.startswith(("http://", "https://", "file://", "about:")):
            return True
        # Check domain pattern like example.com or www.example.com
        if re.match(r"^(?:www\.)?[a-zA-Z0-9-]+\.(?:com|org|in|net|edu|gov|io|co|ai)(?:/.*)?$", t, re.IGNORECASE):
            return True
        return False

    @staticmethod
    def extract_domain(url: str) -> str:
        """Extracts clean domain from URL."""
        if not url:
            return ""
        clean = url.strip()
        if "://" not in clean:
            clean = "https://" + clean
        try:
            parsed = urllib.parse.urlparse(clean)
            netloc = parsed.netloc.lower()
            if netloc.startswith("www."):
                netloc = netloc[4:]
            return netloc
        except Exception:
            return ""

    def build_search_url(self, platform_name: str, search_engine_base: str = "https://www.google.com/search") -> str:
        """Constructs search engine query URL for the requested platform."""
        query = urllib.parse.quote_plus(platform_name.strip())
        return f"{search_engine_base}?q={query}"

    def extract_candidates(self, obs: BrowserObservation) -> List[PlatformCandidate]:
        """
        Extracts semantic candidates from a search engine result page observation.
        Identifies titles, links, snippets, position, and flags advertisements.
        """
        candidates: List[PlatformCandidate] = []
        pos = 1

        # 1. Inspect links from SemanticDOM
        seen_urls = set()
        for el in obs.interactive_elements:
            if el.role not in ("link", "heading") and el.tag != "a":
                continue
            href = el.href or el.attributes.get("href", "")
            if not href or not href.startswith(("http://", "https://")):
                continue

            # Skip internal search engine links
            if any(eng in href for eng in ("google.com/search", "google.com/url?q=http", "bing.com/search")):
                # Check for Google redirect wrapper
                m_q = re.search(r"url\?q=(https?://[^&]+)", href)
                if m_q:
                    href = urllib.parse.unquote(m_q.group(1))
                else:
                    continue

            dom_clean = self.extract_domain(href)
            if not dom_clean or any(ign in dom_clean for ign in ("google.", "bing.", "duckduckgo.", "youtube.com/results")):
                continue

            if href in seen_urls:
                continue
            seen_urls.add(href)

            text = el.text or el.name or el.label or ""
            if len(text) < 3:
                continue

            # Ad detection
            is_ad = bool(
                "ad" in el.attributes.get("class", "").lower()
                or "sponsored" in el.attributes.get("class", "").lower()
                or "sponsored" in text.lower()
                or "googleads" in href.lower()
                or "adurl" in href.lower()
                or el.attributes.get("data-text-ad")
            )

            snippet = el.attributes.get("title", "") or ""

            candidates.append(PlatformCandidate(
                title=text.strip(),
                url=href.strip(),
                domain=dom_clean,
                snippet=snippet.strip(),
                position=pos,
                is_ad=is_ad,
                element_id=el.element_id,
            ))
            pos += 1

        # 2. Scan raw HTML organic links when SERP truncated candidates (<a href> containing <h3> or result blocks)
        if not candidates and search_html:
            try:
                from bs4 import BeautifulSoup  # type: ignore
                soup = BeautifulSoup(search_html, "html.parser")
                for a_tag in soup.find_all("a", href=True):
                    href = str(a_tag.get("href") or "").strip()
                    m_q = re.search(r"url\?q=(https?://[^&]+)", href)
                    if m_q:
                        href = urllib.parse.unquote(m_q.group(1))
                    if not href.startswith(("http://", "https://")):
                        continue
                    dom_clean = self.extract_domain(href)
                    if not dom_clean or any(ign in dom_clean for ign in ("google.", "bing.", "duckduckgo.", "youtube.com/results")):
                        continue
                    if href in seen_urls:
                        continue
                    seen_urls.add(href)
                    h3 = a_tag.find("h3")
                    title = " ".join((h3.get_text(" ", strip=True) if h3 else a_tag.get_text(" ", strip=True)).split())
                    if len(title) >= 3:
                        candidates.append(PlatformCandidate(
                            title=title[:120],
                            url=href,
                            domain=dom_clean,
                            snippet="",
                            position=pos,
                            is_ad=False,
                        ))
                        pos += 1
            except Exception:
                pass

        # 3. Also inspect structured records if available
        if not candidates and obs.semantic_dom:
            structured = self.dom_analyzer.extract_structured_data(obs.visible_text_summary)
            for rec in structured.get("records", []):
                title = rec.get("title", "")
                link = rec.get("link", "")
                if link and title:
                    candidates.append(PlatformCandidate(
                        title=title,
                        url=link,
                        domain=self.extract_domain(link),
                        snippet=rec.get("snippet", ""),
                        position=pos,
                        is_ad=False,
                    ))
                    pos += 1

        return candidates

    def score_candidate(self, candidate: PlatformCandidate, platform_name: str) -> float:
        """
        Scores a candidate against the requested platform name.
        Penalizes ads, forum discussions, and third-party news aggregators.
        Rewards direct root domains and official brand titles.
        """
        score = 0.0
        p_clean = re.sub(r"[^a-zA-Z0-9]", "", platform_name).lower()
        domain_clean = re.sub(r"[^a-zA-Z0-9]", "", candidate.domain).lower()
        title_lower = candidate.title.lower()

        # Reject or heavily penalize advertisements
        if candidate.is_ad:
            score -= 100.0
            return score

        # Strong domain match: platform name inside domain
        if p_clean and p_clean in domain_clean:
            score += 50.0
            # Root domain bonus (e.g. bookmyshow.com vs blog.bookmyshow.com)
            parts = candidate.domain.split(".")
            if len(parts) <= 3:
                score += 15.0

        # Exact title match
        if platform_name.lower() in title_lower:
            score += 25.0
            if title_lower.startswith(platform_name.lower()):
                score += 10.0

        # Official branding indicators
        if any(w in title_lower for w in ("official site", "official website", "welcome to", "home")):
            score += 5.0

        # Penalize non-platform destinations (Wikipedia, Quora, Reddit, news)
        if any(ign in candidate.domain for ign in ("wikipedia.org", "quora.com", "reddit.com", "twitter.com", "facebook.com")):
            score -= 30.0

        # Penalize question/forum titles ("is ... safe", "reviews of ...")
        if any(w in title_lower for w in ("review", "scam", "down?", "alternatives", "vs", "wiki")):
            score -= 20.0

        # Position preference (earlier positions get small boost if organic)
        score += max(0.0, 5.0 - (candidate.position * 0.5))

        return score

    def select_best_candidate(
        self,
        candidates: List[PlatformCandidate],
        platform_name: str
    ) -> Optional[PlatformCandidate]:
        """Evaluates and ranks all candidates; returns the best non-ad match."""
        if not candidates:
            return None

        scored: List[Tuple[float, PlatformCandidate]] = []
        for cand in candidates:
            sc = self.score_candidate(cand, platform_name)
            cand.score = sc
            scored.append((sc, cand))

        scored.sort(key=lambda x: x[0], reverse=True)
        best_score, best_cand = scored[0]

        if best_score > 0 and not best_cand.is_ad:
            return best_cand
        return None

    def verify_destination(
        self,
        obs: BrowserObservation,
        platform_name: str,
        expected_candidate: Optional[PlatformCandidate] = None
    ) -> Tuple[VerificationStatusEnum, float, str]:
        """
        Verifies that the currently open page actually matches the requested platform.
        Returns: (status, confidence, reason)
        """
        # 1. Check for access blocks or bot challenges
        err_lower = (obs.title + " " + obs.visible_text_summary).lower()
        if any(b in err_lower for b in ("access denied", "blocked", "captcha", "security check", "403 forbidden", "error 404")):
            return (VerificationStatusEnum.BLOCKED, 0.0, "Destination page blocked or encountered CAPTCHA")

        p_clean = re.sub(r"[^a-zA-Z0-9]", "", platform_name).lower()
        domain_clean = re.sub(r"[^a-zA-Z0-9]", "", self.extract_domain(obs.url)).lower()
        title_lower = obs.title.lower()
        summary_lower = obs.visible_text_summary.lower()

        # Check for unexpected redirect away from expected domain
        if expected_candidate and expected_candidate.domain:
            exp_dom = expected_candidate.domain.lower()
            curr_dom = self.extract_domain(obs.url)
            if exp_dom not in curr_dom and curr_dom not in exp_dom:
                # Redirected to completely different domain
                if p_clean not in curr_dom:
                    return (
                        VerificationStatusEnum.REDIRECTED,
                        0.2,
                        f"Redirected from '{exp_dom}' to unexpected domain '{curr_dom}'"
                    )

        # 2. Check domain confirmation
        domain_match = p_clean in domain_clean if p_clean else False
        title_match = platform_name.lower() in title_lower
        content_match = platform_name.lower() in summary_lower

        if domain_match and (title_match or content_match):
            return (VerificationStatusEnum.VERIFIED, 0.98, f"Destination confirmed for '{platform_name}' by domain and title/content")

        if domain_match:
            return (VerificationStatusEnum.VERIFIED, 0.90, f"Destination confirmed for '{platform_name}' by domain match '{obs.url}'")

        if title_match and content_match:
            return (VerificationStatusEnum.VERIFIED, 0.85, f"Destination verified by title and page content for '{platform_name}'")

        # Ambiguous check
        if title_match or content_match:
            return (VerificationStatusEnum.AMBIGUOUS, 0.50, f"Ambiguous destination: title/content mention '{platform_name}' but domain is '{domain_clean}'")

        return (VerificationStatusEnum.NOT_MATCHED, 0.0, f"Destination does not match requested platform '{platform_name}' (on '{obs.url}')")

    def discover(
        self,
        platform_name: str,
        engine: Optional[Any] = None,
    ) -> PlatformDiscoveryResult:
        """
        Full dynamic discovery pipeline:
        1. Explicit URL check -> direct navigation.
        2. Search engine query -> candidate extraction.
        3. Ad rejection & ranking -> candidate selection.
        4. Open candidate -> verify destination.
        5. Return verified result.
        """
        clean_input = platform_name.strip()
        if not clean_input:
            return PlatformDiscoveryResult(
                status=VerificationStatusEnum.NOT_MATCHED,
                platform_name="",
                reason="Empty platform name provided",
            )

        # Step 1: Explicit URL input
        if self.is_explicit_url(clean_input):
            target_url = clean_input
            if not target_url.startswith(("http://", "https://")):
                target_url = "https://" + target_url

            logger.info(f"[PLATFORM_DISCOVERY] Explicit URL provided: {target_url}. Navigating directly.")
            if engine and hasattr(engine, "navigate"):
                engine.navigate(target_url)
            html, url, title = self._get_engine_content(engine)
            obs = self.dom_analyzer.analyze_observation(html, url=url or target_url, title=title)

            v_status, conf, reason = self.verify_destination(obs, clean_input)
            if v_status == VerificationStatusEnum.BLOCKED:
                return PlatformDiscoveryResult(
                    status=v_status,
                    platform_name=clean_input,
                    url=obs.url,
                    domain=self.extract_domain(obs.url),
                    title=obs.title,
                    confidence=conf,
                    reason=reason,
                )

            return PlatformDiscoveryResult(
                status=VerificationStatusEnum.VERIFIED,
                platform_name=clean_input,
                url=obs.url,
                domain=self.extract_domain(obs.url),
                title=obs.title,
                confidence=1.0,
                reason="Explicit URL verified directly",
            )

        # Step 2: Search Engine Query
        search_url = self.build_search_url(clean_input)
        logger.info(f"[PLATFORM_DISCOVERY] Querying search engine for platform '{clean_input}': {search_url}")

        if engine and hasattr(engine, "navigate"):
            engine.navigate(search_url)

        search_html, search_url_actual, search_title = self._get_engine_content(engine)
        search_obs = self.dom_analyzer.analyze_observation(search_html, url=search_url_actual, title=search_title)

        # Step 3: Extract candidates
        candidates = self.extract_candidates(search_obs)
        logger.info(f"[PLATFORM_DISCOVERY] Extracted {len(candidates)} search candidates for '{clean_input}'")

        if not candidates:
            return PlatformDiscoveryResult(
                status=VerificationStatusEnum.NOT_MATCHED,
                platform_name=clean_input,
                reason="No search candidates found on search engine page",
            )

        # Step 4: Ad Rejection & Candidate Selection
        chosen = self.select_best_candidate(candidates, clean_input)
        if not chosen:
            return PlatformDiscoveryResult(
                status=VerificationStatusEnum.NOT_MATCHED,
                platform_name=clean_input,
                all_candidates=candidates,
                reason="All candidates were rejected as advertisements or non-matching links",
            )

        logger.info(
            f"[PLATFORM_DISCOVERY] Selected candidate pos={chosen.position} score={chosen.score:.1f}: "
            f"'{chosen.title}' ({chosen.url})"
        )

        # Step 5: Open Candidate Website
        if engine and hasattr(engine, "navigate"):
            engine.navigate(chosen.url)

        landing_html, landing_url, landing_title = self._get_engine_content(engine)
        landing_obs = self.dom_analyzer.analyze_observation(
            landing_html,
            url=landing_url or chosen.url,
            title=landing_title or chosen.title,
        )

        # Step 6: Verify Destination
        v_status, conf, v_reason = self.verify_destination(landing_obs, clean_input, expected_candidate=chosen)
        logger.info(f"[PLATFORM_DISCOVERY] Verification status={v_status.value} conf={conf:.2f} reason='{v_reason}'")

        return PlatformDiscoveryResult(
            status=v_status,
            platform_name=clean_input,
            url=landing_obs.url,
            domain=self.extract_domain(landing_obs.url),
            title=landing_obs.title,
            confidence=conf,
            reason=v_reason,
            candidate_chosen=chosen,
            all_candidates=candidates,
        )

    def _get_engine_content(self, engine: Optional[Any]) -> Tuple[str, str, str]:
        """Helper to get live or mock page HTML, URL, and Title."""
        if engine and hasattr(engine, "inspect_page"):
            return engine.inspect_page()
        from capabilities.browser.generic_engine import get_generic_browser_engine
        default_engine = get_generic_browser_engine()
        return default_engine.inspect_page()


_discovery_instance: Optional[PlatformDiscovery] = None


def get_platform_discovery() -> PlatformDiscovery:
    global _discovery_instance
    if _discovery_instance is None:
        _discovery_instance = PlatformDiscovery()
    return _discovery_instance


__all__ = [
    "VerificationStatusEnum",
    "PlatformCandidate",
    "PlatformDiscoveryResult",
    "PlatformDiscovery",
    "get_platform_discovery",
]
