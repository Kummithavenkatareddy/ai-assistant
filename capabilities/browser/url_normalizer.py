"""
Centralized URL normalization for sam.

Normalizes URLs from raw LLM outputs, user speech, markdown syntax,
and shorthand aliases into canonical URLs.
"""

from __future__ import annotations

import re
import urllib.parse
from typing import Any, Dict, List, Optional, Tuple


KNOWN_WEBSITES: Dict[str, str] = {
    "wikipedia": "https://www.wikipedia.org",
    "youtube": "https://www.youtube.com",
    "github": "https://github.com",
    "google": "https://www.google.com",
    "gmail": "https://mail.google.com",
    "maps": "https://maps.google.com",
    "google maps": "https://maps.google.com",
    "reddit": "https://www.reddit.com",
    "linkedin": "https://www.linkedin.com",
    "twitter": "https://x.com",
    "x": "https://x.com",
    "stackoverflow": "https://stackoverflow.com",
    "stack overflow": "https://stackoverflow.com",
    "amazon": "https://www.amazon.com",
    "bing": "https://www.bing.com",
    "duckduckgo": "https://duckduckgo.com",
    "netflix": "https://www.netflix.com",
    "chatgpt": "https://chatgpt.com",
    "openai": "https://openai.com",
    "pypi": "https://pypi.org",
    "npmjs": "https://www.npmjs.com",
    "bbc": "https://www.bbc.com",
    "cnn": "https://www.cnn.com",
    "abhibus": "https://www.abhibus.com",
    "redbus": "https://www.redbus.in",
    "makemytrip": "https://www.makemytrip.com",
    "python documentation": "https://docs.python.org/3/",
    "official python documentation": "https://docs.python.org/3/",
    "python docs": "https://docs.python.org/3/",
    "docs.python.org": "https://docs.python.org/3/",
}

SEARCH_TEMPLATES: Dict[str, str] = {
    "google": "https://www.google.com/search?q={query}",
    "wikipedia": "https://en.wikipedia.org/wiki/Special:Search?search={query}",
    "youtube": "https://www.youtube.com/results?search_query={query}",
    "github": "https://github.com/search?q={query}",
    "bing": "https://www.bing.com/search?q={query}",
    "duckduckgo": "https://duckduckgo.com/?q={query}",
}

_BROWSER_QUALIFIER_RE = re.compile(
    r"^(?P<dest>.+?)\s+(?:in|on|via|using|with)\s+(?:the\s+)?(?P<browser>(?:google\s+)?chrome|web\s+browser|browser|microsoft\s+edge|edge|msedge)$",
    re.IGNORECASE,
)
_DOMAIN_LIKE_RE = re.compile(r"^(?:www\.)?[a-z0-9-]+(?:\.[a-z0-9-]+)+(?::\d+)?(?:/\S*)?$", re.IGNORECASE)
_URL_SCHEME_RE = re.compile(r"^(?:https?://|file://|about:|chrome://)", re.IGNORECASE)
_BROWSER_APP_ALIASES = {"chrome", "google chrome", "web browser", "browser", "microsoft edge", "edge", "msedge"}
_MONTH_NAMES = {
    "january", "february", "march", "april", "may", "june",
    "july", "august", "september", "october", "november", "december",
    "jan", "feb", "mar", "apr", "jun", "jul", "aug", "sep", "sept", "oct", "nov", "dec",
}


def extract_explicit_source_site(text: str) -> str:
    """Extracts an explicit website source (e.g., 'in Wikipedia', 'using redBus') distinct from topic aliases."""
    clean = " ".join((text or "").strip().split())
    if not clean:
        return ""
    low = clean.lower()
    known_non_browser = [k for k in KNOWN_WEBSITES.keys() if k not in _BROWSER_APP_ALIASES]
    alt = "|".join(sorted((re.escape(k) for k in known_non_browser), key=len, reverse=True))
    patterns = (
        rf"\b(?:opened\s+(?:in|on)|using|via|from|in|on)\s+(?:the\s+)?(?P<site>{alt}|[a-z0-9-]+(?:\.[a-z0-9-]+)+)\b",
        rf"\b(?:open|go\s+to|visit|navigate\s+to)\s+(?:the\s+)?(?P<site>{alt}|[a-z0-9-]+(?:\.[a-z0-9-]+)+)\b",
        rf"\bsearch\s+(?:the\s+)?(?P<site>{alt}|[a-z0-9-]+(?:\.[a-z0-9-]+)+)\s+for\b",
        rf"\b(?P<site>{alt})\s+(?:document|documentation|article|page|webpage|website|site|docs)\b",
    )
    for pat in patterns:
        for m in re.finditer(pat, low):
            cand = (m.group("site") or "").strip(" .,;:!?\"'")
            if not cand or cand in _BROWSER_APP_ALIASES or cand in _MONTH_NAMES:
                continue
            if cand in KNOWN_WEBSITES or _DOMAIN_LIKE_RE.match(cand):
                return cand
    return ""


def site_to_required_domain(site: str) -> str:
    """Converts a site alias or URL to its canonical root domain for source verification."""
    s = (site or "").strip().lower()
    if not s:
        return ""
    u = KNOWN_WEBSITES.get(s, s)
    if not u.startswith(("http://", "https://")) and "." in u:
        u = "https://" + u
    try:
        netloc = urllib.parse.urlparse(u).netloc.lower()
        if netloc.startswith("www."):
            netloc = netloc[4:]
        if netloc in ("en.wikipedia.org", "wikipedia.org"):
            return "wikipedia.org"
        return netloc
    except Exception:
        return ""


def is_open_page_reference(text: str) -> bool:
    """Detects references to an already-open browser page, article, or document in the current session."""
    low = " ".join((text or "").strip().lower().split())
    if not low:
        return False
    _noun_re = r"(?:article|page|webpage|website|site|link|documentation|docs|source|document|tab|entry)"
    return bool(
        re.search(
            rf"\b(?:from\s+|on\s+|in\s+)?(?:that\s+same|the\s+same|that|this|those|earlier|previous|prior|above)\s+(?:[\w.'-]+\s+){{0,4}}{_noun_re}\b",
            low,
        )
        or re.search(
            rf"\b(?:the|this|that)\s+(?:[\w.'-]+\s+){{0,4}}{_noun_re}\s+(?:that\s+(?:has|is|was)\s+(?:been\s+)?open(?:ed)?|that\s+opened|currently\s+open|already\s+open|opened\s+(?:just\s+)?now|opened\s+(?:in|on)\s+[\w.-]+|in\s+the\s+browser|(?:we|you|i)\s+(?:just\s+)?opened|earlier|before|above)\b",
            low,
        )
        or re.search(
            rf"\b(?:same\s+{_noun_re}|{_noun_re}\s+(?:from|we\s+were\s+on)\s+earlier)\b",
            low,
        )
        or re.search(
            rf"\bgo\s+through\s+(?:the\s+)?(?:[\w.'-]+\s+){{0,4}}{_noun_re}\b",
            low,
        )
        or re.search(
            r"\b(?:open(?:ed)?|already\s+open)\s+(?:in|on)\s+[a-z0-9.-]+\b",
            low,
        )
    )


def extract_website_and_browser(phrase: str) -> Tuple[str, str]:
    """Splits '<destination> in Chrome' into (destination, requested_browser)."""
    clean = " ".join((phrase or "").strip().strip("\"'").split()).rstrip(".!?").strip()
    m = _BROWSER_QUALIFIER_RE.match(clean)
    if m:
        return m.group("dest").strip().strip("\"'"), m.group("browser").strip().lower()
    return clean, ""


def is_browser_target_hint(phrase: str) -> bool:
    """Returns True when phrase clearly names a website, URL, domain, or browser-qualified target."""
    clean = " ".join((phrase or "").strip().split()).rstrip(".!?").strip()
    if not clean:
        return False
    dest, browser = extract_website_and_browser(clean)
    if browser:
        return True
    dest_low = dest.lower().strip()
    if dest_low in KNOWN_WEBSITES:
        return True
    if _URL_SCHEME_RE.match(dest) or _DOMAIN_LIKE_RE.match(dest):
        return True
    if dest_low.endswith((" website", " webpage", " web page", " site", " url")):
        return True
    if extract_explicit_source_site(clean):
        return True
    return False


def resolve_navigation_target(phrase: str) -> Optional[Dict[str, str]]:
    """Resolves a natural navigation target into canonical URL + browser metadata.

    Returns None when the target does not clearly specify a website/URL/browser.
    """
    raw = " ".join((phrase or "").strip().split()).rstrip(".!?").strip()
    if not raw:
        return None
    dest, browser = extract_website_and_browser(raw)
    dest_clean = re.sub(r"\s+(?:website|webpage|web\s+page|site)$", "", dest, flags=re.IGNORECASE).strip()
    dest_low = dest_clean.lower()

    if _URL_SCHEME_RE.match(dest_clean):
        return {"url": normalize_url(dest_clean), "destination": dest_clean, "browser": browser, "resolution_kind": "explicit_url"}
    if _DOMAIN_LIKE_RE.match(dest_clean):
        return {"url": normalize_url(dest_clean), "destination": dest_clean, "browser": browser, "resolution_kind": "domain"}
    if dest_low in KNOWN_WEBSITES:
        return {"url": KNOWN_WEBSITES[dest_low], "destination": dest_clean, "browser": browser, "resolution_kind": "known_website"}
    if browser or dest.lower() != dest_low:
        return {"url": normalize_url(dest_clean), "destination": dest_clean, "browser": browser, "resolution_kind": "search_fallback"}
    return None


_PROHIBITION_CLAUSE_RE = re.compile(
    r"\b(?:do\s+not|don'?t|never|without)\s+(?:book(?:ing)?|buy(?:ing)?|purchase|purchasing|order(?:ing)?|pay(?:ing)?|submit(?:ting)?|confirm(?:ing)?(?:\s+payment|\s+booking)?)(?:\s+(?:anything|it|tickets?))?",
    re.IGNORECASE,
)


def extract_prohibitions(goal: str) -> List[str]:
    """Extracts scoped action prohibitions embedded in a multi-step goal (e.g. 'Do not book anything')."""
    if not goal or not isinstance(goal, str):
        return []
    return [m.group(0).strip(" .") for m in _PROHIBITION_CLAUSE_RE.finditer(goal)]


def extract_required_fragments(goal: str) -> List[str]:
    """Extracts explicit URL #fragments or dotted API/documentation section symbols (e.g. 'asyncio.TaskGroup')."""
    if not goal or not isinstance(goal, str):
        return []
    found: List[str] = []
    for m in re.finditer(r"#([A-Za-z_][A-Za-z0-9_.-]*)", goal):
        frag = m.group(1).strip()
        if frag and frag not in found:
            found.append(frag)
    for m in re.finditer(r"\b([a-z_][a-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)+)\b", goal):
        sym = m.group(1).strip()
        if sym.lower().startswith(("http.", "www.", "docs.")) or sym.lower().endswith((".com", ".org", ".in", ".net", ".io", ".edu", ".gov")):
            continue
        if sym not in found:
            found.append(sym)
    return found


def browser_goal_requires_extraction(goal: str) -> bool:
    """True when a goal requires reading/extracting/filtering/answering beyond bare navigation."""
    low = " ".join((goal or "").strip().lower().split())
    if not low:
        return False
    return bool(
        re.search(
            r"\b(?:find\s+out|find\s+(?:the\s+)?(?:documentation|docs|section|article|buses|flights|trains|hotels|price|options|results|features)|(?:check|show|list|get)\s+(?:available\s+)?(?:buses|flights|trains|hotels|options|prices|results)|extract|compare|filter|cheapest|lowest|top\s+\d+|summarize|summarise|describe|outline|explain\s+(?!wikipedia\s*[?!.]*$|github\s*[?!.]*$|redbus\s*[?!.]*$)[a-z0-9_'\"]+|in\s+(?:three|two|four|five|\d+)\s+(?:points?|bullets?|steps?)|source\s+(?:page\s+)?link|documentation\s+link|provide\s+(?:the\s+)?(?:source|link)|give\s+me\s+(?:the\s+)?(?:documentation|source)\s+link)\b",
            low,
        )
        or re.search(r"\band\s+(?:tell\s+me|find|extract|compare|summarize|summarise|check|list|provide|get|show|explain)\b", low)
    )


def looks_like_autonomous_web_task(goal: str, variables: Optional[Dict[str, Any]] = None) -> bool:
    """Detects multi-step web research, documentation extraction, contextual follow-ups, or dynamic form workflows."""
    vars_d = dict(variables or {})
    if vars_d.get("resolved_url") or vars_d.get("contextual_browser_followup") or vars_d.get("reuse_open_page"):
        return True
    low = " ".join((goal or "").strip().lower().split())
    if not low:
        return False
    known_site_alt = "|".join(sorted((re.escape(k) for k in KNOWN_WEBSITES.keys()), key=len, reverse=True))
    explicit_source = extract_explicit_source_site(goal)
    has_site_cue = bool(
        explicit_source
        or re.search(rf"\b(?:using|on|via|from|in)\s+(?:the\s+|that\s+)?(?:same\s+)?(?:{known_site_alt}|https?://[^\s]+|[a-z0-9-]+\.(?:com|org|in|net|edu|gov|io))\b", low)
        or re.search(rf"\bopen\s+(?:the\s+)?(?:{known_site_alt}|https?://[^\s]+|[a-z0-9-]+\.(?:com|org|in|net|edu|gov|io)|documentation|website|site)\b", low)
        or is_browser_target_hint(low)
        or is_open_page_reference(low)
    )
    has_multi_step = browser_goal_requires_extraction(low) or is_open_page_reference(low) or bool(
        re.search(r"\b(?:who\s+created|who\s+began|when\s+was|go\s+through|tell\s+me\s+who|tell\s+me\s+what|source\s+page\s+link|first\s+released|departing\s+between)\b", low)
    )
    if has_site_cue and has_multi_step:
        return True
    if re.search(r"https?://\S+", low) and re.search(r"\b(?:from|on|find|extract|explain|summarize|describe|filter|cheapest|compare|section)\b", low):
        return True
    return False


def extract_browser_goal_metadata(goal: str) -> Dict[str, Any]:
    """Extracts structured requirements, deliverables, explicit source constraints, and scoped prohibitions."""
    clean = " ".join((goal or "").strip().split()).strip()
    low = clean.lower()
    args = extract_browser_search_args(clean)
    site = args.get("site", "")
    query = args.get("query", "")
    url = args.get("url", "")

    explicit_source = extract_explicit_source_site(clean)
    prefers_open_page = is_open_page_reference(clean)
    required_domains: List[str] = []

    m_http = re.search(r"https?://[^\s\"'<>]+", clean, re.IGNORECASE)
    if m_http:
        raw_u = m_http.group(0).rstrip(".,;:")
        while raw_u.endswith(")") and raw_u.count(")") > raw_u.count("("):
            raw_u = raw_u[:-1].rstrip(".,;:")
        url = raw_u
        if query and (query.strip().lower().startswith("open http") or raw_u.lower() in query.lower()):
            query = ""
        dom = site_to_required_domain(raw_u)
        if dom:
            required_domains.append(dom)
    elif explicit_source:
        site = explicit_source
        dom = site_to_required_domain(explicit_source)
        if dom:
            required_domains.append(dom)
        if not url:
            if explicit_source in KNOWN_WEBSITES:
                url = KNOWN_WEBSITES[explicit_source]
            elif _DOMAIN_LIKE_RE.match(explicit_source):
                url = f"https://{explicit_source}"
    elif not url:
        for alias in sorted(KNOWN_WEBSITES.keys(), key=len, reverse=True):
            if re.search(rf"\b{re.escape(alias)}\b", low):
                url = KNOWN_WEBSITES[alias]
                if not site or site == "google":
                    site = alias
                break
        if not url and site in KNOWN_WEBSITES:
            url = KNOWN_WEBSITES[site]

    prohibitions = extract_prohibitions(clean)
    req_frags = extract_required_fragments(clean)
    deliverables: List[str] = []
    if re.search(r"\b(?:source\s+(?:page\s+)?link|documentation\s+link|provide\s+(?:the\s+)?link|give\s+me\s+(?:the\s+)?(?:documentation|source)\s+link)\b", low):
        deliverables.append("source_link")
    if re.search(r"\b(?:explain|three\s+important\s+features|design\s+philosophy|how\s+it\s+handles|who\s+created|who\s+began|when\s+was|tell\s+me)\b", low):
        deliverables.append("grounded_answer")
    if re.search(r"\b(?:cheapest|options|filter|operator|departure\s+time|price|bus\s+type|available\s+buses|hotels?|stays?|rooms?|flights?|trains?|search\s+for\s+(?:hotels?|buses|flights|trains))\b", low):
        deliverables.append("filtered_options")

    m_route = re.search(
        r"\bfrom\s+([A-Za-z][A-Za-z ]{1,25}?)\s+to\s+([A-Za-z][A-Za-z ]{1,25}?)(?:\s+(?:on|for|departing|between|with|in|via)\b|$|[.,!?])",
        clean,
        re.IGNORECASE,
    )
    origin = m_route.group(1).strip().title() if m_route else ""
    destination = m_route.group(2).strip().title() if m_route else ""
    if origin.lower() in _MONTH_NAMES or destination.lower() in _MONTH_NAMES:
        origin = ""
        destination = ""
    if not destination:
        m_hotel_dest = re.search(
            r"\b(?:hotels?|stays?|rooms?|accommodations?)\s+in\s+([A-Za-z][A-Za-z ]{1,25}?)(?:\s+(?:on|for|from|check-?in|between|with)\b|$|[.,!?])",
            clean,
            re.IGNORECASE,
        )
        if m_hotel_dest:
            cand_hd = m_hotel_dest.group(1).strip().title()
            if cand_hd.lower() not in _MONTH_NAMES:
                destination = cand_hd

    # Preserve distinguishing entity qualifiers (e.g. 'Python programming' -> qualifiers=['programming'])
    entity_qualifiers: List[str] = []
    if query:
        q_toks = [t for t in re.findall(r"[a-z0-9_+#.-]+", query.lower()) if len(t) >= 3]
        entity_qualifiers = [t for t in q_toks if t not in {"wikipedia", "google", "github", "search", "using", "about", "find"}]
    for qual in re.findall(r"\b(?:programming|language|framework|library|compiler|software|os|database|protocol|algorithm|species|snake|film|movie|company|river|city|hotel|hotels)\b", low):
        if qual not in entity_qualifiers:
            entity_qualifiers.append(qual)

    m_time = re.search(r"\bbetween\s+(\d{1,2}(?::\d{2})?\s*(?:am|pm)?)\s+and\s+(\d{1,2}(?::\d{2})?\s*(?:am|pm)?|noon|midnight)\b", low)
    time_window = f"{m_time.group(1)} to {m_time.group(2)}" if m_time else ""
    m_top = re.search(r"\b(?:top|first|show\s+me(?:\s+the)?)\s+(one|two|three|four|five|\d+)\s+(?:cheapest|lowest|best|available)\b", low)
    word_nums = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5}
    top_k = (int(m_top.group(1)) if m_top.group(1).isdigit() else word_nums.get(m_top.group(1), 5)) if m_top else 0

    meta: Dict[str, Any] = {
        "site": site,
        "source_constraint": explicit_source or site,
        "required_domains": required_domains,
        "prefers_open_page": prefers_open_page,
        "url": url,
        "query": query,
        "entity_qualifiers": entity_qualifiers,
        "deliverables": deliverables,
        "prohibitions": prohibitions,
        "required_fragments": req_frags,
        "no_booking": bool(prohibitions),
    }
    if origin:
        meta["origin"] = origin
    if destination:
        meta["destination"] = destination
    if time_window:
        meta["time_window"] = time_window
    if top_k:
        meta["top_k"] = top_k
    return meta


def extract_browser_search_args(goal: str) -> Dict[str, str]:
    """Extracts structured {'site', 'query'} arguments from web research/search utterances."""
    clean = " ".join((goal or "").strip().split()).rstrip(".!?").strip()
    low = clean.lower()

    m_http = re.search(r"https?://[^\s)\"'>]+", clean, re.IGNORECASE)
    explicit_source = extract_explicit_source_site(clean)
    detected_site = explicit_source
    if not detected_site:
        for alias in sorted(KNOWN_WEBSITES.keys(), key=len, reverse=True):
            if re.search(rf"\b{re.escape(alias)}\b", low):
                detected_site = alias
                break

    # "Open/Explain <topic> [opened] in Wikipedia" -> topic query on explicit source (do NOT override with docs.python.org)
    m_open_in_src = re.match(
        r"^(?:open|explain|read|summarize|summarise|check)\s+(?:the\s+)?(?P<topic>.+?)\s+(?:opened\s+)?(?:in|on|via|using|from)\s+(?:the\s+)?(?P<src>[a-z0-9.-]+)$",
        clean,
        re.IGNORECASE,
    )
    if explicit_source and m_open_in_src:
        topic_raw = m_open_in_src.group("topic").strip()
        topic_clean = re.sub(r"\b(?:documentation|docs|article|document|page|webpage|website)\b", "", topic_raw, flags=re.IGNORECASE).strip(" ,.-")
        q_val = topic_clean or topic_raw
        out_open: Dict[str, str] = {"site": explicit_source, "query": q_val}
        if explicit_source in SEARCH_TEMPLATES and q_val:
            out_open["url"] = SEARCH_TEMPLATES[explicit_source].format(query=urllib.parse.quote_plus(q_val))
        elif explicit_source in KNOWN_WEBSITES:
            out_open["url"] = KNOWN_WEBSITES[explicit_source]
        return out_open

    # Pattern 1: "Using Wikipedia, search for X [and ...]" or "Using Wikipedia, find out ..."
    m_using = re.match(
        r"^(?:using|on|in|via)\s+([a-z0-9.-]+)\s*,\s*(?:please\s+)?(?:search|look\s+up|find(?:\s+out)?)\s+(?:for\s+)?(.+)$",
        clean,
        re.IGNORECASE,
    )
    if m_using:
        site = m_using.group(1).strip().lower()
        body = m_using.group(2).strip()
        tail = re.split(r"\s+and\s+(?:tell\s+me|provide|find|extract|summarize|explain)\b|\s*\.\s*(?:provide|explain|give)\b", body, maxsplit=1, flags=re.IGNORECASE)[0].strip()
        m_subj = re.search(
            r"\b(?:who\s+(?:created|invented|founded|wrote)|what\s+is|when\s+was|about)\s+([A-Z][A-Za-z0-9_+#.-]*(?:\s+(?:[A-Z][A-Za-z0-9_+#.-]*|programming|language|framework|library|compiler|software|os|database|protocol|algorithm|species|film|movie|company|river|city)){0,3})",
            tail,
        )
        if m_subj and site == "wikipedia":
            tail = m_subj.group(1).strip(" ,.")
        return {"site": site, "query": tail}

    # Pattern 1b: Documentation / symbol lookup ("... find the documentation for asyncio.TaskGroup ...")
    m_doc = re.search(
        r"\bfind\s+(?:the\s+)?(?:documentation|docs|reference|section)\s+(?:for|on|about)\s+([A-Za-z0-9_.-]+)",
        clean,
        re.IGNORECASE,
    )
    if m_doc:
        sym = m_doc.group(1).strip(" .,:;")
        return {"site": detected_site or "python documentation", "query": sym}

    # Pattern 2: "Search <site> for <query>" or "Search on <site> for <query>"
    m_site_for = re.match(
        r"^(?:search|look\s+up)\s+(?:on\s+|in\s+)?(google|wikipedia|youtube|github|bing|duckduckgo)\s+(?:for\s+)?(.+)$",
        clean,
        re.IGNORECASE,
    )
    if m_site_for:
        site = m_site_for.group(1).strip().lower()
        tail = re.split(r"\s+and\s+(?:tell\s+me|provide|find|extract|summarize)\b", m_site_for.group(2), maxsplit=1, flags=re.IGNORECASE)[0].strip()
        return {"site": site, "query": tail}

    # Pattern 3: Transit / Open <site> and find ...
    if detected_site and re.search(r"\bfrom\s+\w+\s+to\s+\w+", low):
        m_route = re.search(r"\bfrom\s+([A-Za-z ]+?)\s+to\s+([A-Za-z ]+?)(?:\s+(?:on|for|departing|between)\b|$)", clean, re.IGNORECASE)
        q_str = f"buses from {m_route.group(1).strip()} to {m_route.group(2).strip()}" if m_route else clean[:80]
        return {"site": detected_site, "query": q_str}

    # Pattern 4: Generic "Search the web for X" / "Google X"
    m_gen = re.match(
        r"^(?:search|google|look\s+up)\s+(?:(?:the\s+)?web\s+for\s+|for\s+)?(.+)$",
        clean,
        re.IGNORECASE,
    )
    query = (m_gen.group(1) if m_gen else clean).strip()
    out: Dict[str, str] = {"site": detected_site or "google", "query": query}
    if m_http:
        out["url"] = m_http.group(0).rstrip(".,;:")
    elif detected_site in KNOWN_WEBSITES:
        out["url"] = KNOWN_WEBSITES[detected_site]
    return out

def normalize_url(value: str) -> str:
    """
    Normalizes a given URL or web query string into a canonical URL.

    Supports:
    - Markdown links: `[https://example.com](https://example.com)` -> `https://example.com`
    - Markdown named links: `[Example](https://example.com)` -> `https://example.com`
    - Angle brackets: `<https://example.com>` -> `https://example.com`
    - Quoted URLs: `"https://example.com"` or `'https://example.com'` -> `https://example.com`
    - Bare domains: `example.com` or `www.example.com` -> `https://example.com`
    - Bare search terms or platform names: dynamically routed to search engine
    - Trailing safe punctuation and surrounding whitespace.

    Args:
        value: Raw URL or string.

    Returns:
        Canonical URL string.
    """
    if not value or not isinstance(value, str):
        return ""

    raw = value.strip()

    # 1. Extract from Markdown link syntax: [text](target_url)
    md_match = re.search(r'\[([^\]]*)\]\(([^)]+)\)', raw)
    if md_match:
        target_in_parens = md_match.group(2).strip()
        text_in_brackets = md_match.group(1).strip()
        # Prefer target in parens if it looks like a url or domain
        if re.search(r'^(?:https?://|[a-zA-Z0-9.-]+\.[a-zA-Z]{2,})', target_in_parens):
            raw = target_in_parens
        elif re.search(r'^(?:https?://|[a-zA-Z0-9.-]+\.[a-zA-Z]{2,})', text_in_brackets):
            raw = text_in_brackets
        else:
            raw = target_in_parens

    # 2. Extract from standalone bracket or parenthesis: <url> or [url] or (url)
    if raw.startswith("<") and raw.endswith(">"):
        raw = raw[1:-1].strip()
    elif raw.startswith("[") and raw.endswith("]"):
        raw = raw[1:-1].strip()
    elif raw.startswith("(") and raw.endswith(")"):
        raw = raw[1:-1].strip()

    # 3. Strip surrounding quotation marks (single, double, backticks)
    raw = raw.strip("\"'` ")

    # 4. Strip trailing punctuation that is not part of a valid URL path
    while raw and raw[-1] in ".,;:":
        raw = raw[:-1].strip()

    if raw.endswith(")") and "(" not in raw:
        raw = raw[:-1].strip()

    # 5. Prepend scheme if missing or route bare named platforms to search engine
    if not raw.startswith(("http://", "https://", "about:", "chrome://", "file://")):
        # If it looks like a domain (e.g. example.com, www.example.co.uk)
        if "." in raw and not raw.startswith("/"):
            raw = "https://" + raw
        else:
            # If no dot and no protocol, route to search engine query
            clean_term = urllib.parse.quote_plus(raw)
            return f"https://www.google.com/search?q={clean_term}"

    return raw

