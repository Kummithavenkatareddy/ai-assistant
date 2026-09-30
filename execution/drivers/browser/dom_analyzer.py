"""
Semantic DOM Analyzer for Generic Browser Automation.

Transforms live Playwright/CDP pages or raw HTML into compact, structured SemanticDOM representations.
Extracts interactive elements with stable runtime identifiers (e1, e2, ...).
Enforces security redaction for sensitive fields (passwords, tokens, cards).
Performs generic structured extraction (tables, repeated cards, key-value blocks).
"""

from __future__ import annotations

import re
import html
import time
from typing import Dict, List, Optional, Any, Tuple
from bs4 import BeautifulSoup, Tag, NavigableString

from logs.logger import logger
from contracts.browser import (
    SemanticElement,
    SemanticDOM,
)

SENSITIVE_PATTERNS = re.compile(
    r"(password|passwd|pwd|token|secret|cvv|cvc|credit_card|card_num|auth_code)",
    re.IGNORECASE
)

INTERACTIVE_TAGS = {"input", "button", "select", "textarea", "a"}
INTERACTIVE_ROLES = {
    "button", "textbox", "searchbox", "combobox", "link", "checkbox",
    "radio", "menuitem", "tab", "switch", "option"
}


class DOMAnalyzer:
    """
    Parses live web content or HTML into a clean, compact SemanticDOM.
    Assigns sequential runtime IDs (e1, e2, ...) to interactive and salient elements.
    """

    def __init__(self) -> None:
        self._element_counter = 0

    def analyze(self, html_content: str, url: str = "", title: str = "") -> SemanticDOM:
        """
        Parses HTML and builds a compact SemanticDOM with redaction and element resolution.
        """
        if not html_content:
            return SemanticDOM(url=url, title=title, elements=[], raw_summary="Empty page")

        soup = BeautifulSoup(html_content, "html.parser")

        # Strip scripts, styles, iframes, and trackers that clutter DOM
        for tag in soup(["script", "style", "noscript", "svg", "path", "meta", "link"]):
            tag.decompose()

        page_title = title
        if not page_title and soup.title:
            page_title = soup.title.get_text(strip=True)

        semantic_elements: List[SemanticElement] = []
        counter = 1

        # Map labels to input IDs for fast label association
        label_map: Dict[str, str] = {}
        for lbl in soup.find_all("label"):
            for_attr = lbl.get("for")
            lbl_text = lbl.get_text(strip=True)
            if for_attr and lbl_text:
                label_map[for_attr] = lbl_text

        # Find all interactive elements and relevant containers
        for tag in soup.find_all(True):
            if not isinstance(tag, Tag):
                continue

            tag_name = tag.name.lower()
            role = tag.get("role", "").lower()
            is_heading = tag_name in ("h1", "h2", "h3", "h4", "h5", "h6") and bool(tag.get_text(strip=True))
            is_card = any("card" in c or "result" in c for c in tag.get("class", [])) and tag_name in ("div", "article", "section")

            is_interactive = (
                tag_name in INTERACTIVE_TAGS
                or role in INTERACTIVE_ROLES
                or is_card
                or tag.get("onclick") is not None
                or tag.get("tabindex") in ("0", 0)
                or (tag_name == "div" and "button" in tag.get("class", []))
            )

            if not is_interactive:
                continue

            # Determine element attributes
            el_id_attr = tag.get("id", "")
            name_attr = tag.get("name", "")
            input_type = tag.get("type", "").lower() if tag_name == "input" else ""
            placeholder = tag.get("placeholder", "").strip()
            aria_label = tag.get("aria-label", "").strip()
            text_content = tag.get_text(strip=True)

            # Determine associated label
            associated_label = ""
            if el_id_attr and el_id_attr in label_map:
                associated_label = label_map[el_id_attr]
            elif tag.find_parent("label"):
                parent_lbl = tag.find_parent("label")
                associated_label = parent_lbl.get_text(strip=True)

            # Accessible name resolution
            accessible_name = aria_label or associated_label or text_content or placeholder or name_attr

            # Truncate overly long text
            if len(text_content) > 100:
                text_content = text_content[:97] + "..."

            # Role resolution
            inferred_role = role
            if not inferred_role:
                if tag_name == "button" or (tag_name == "input" and input_type in ("button", "submit", "reset")):
                    inferred_role = "button"
                elif tag_name == "input":
                    if input_type in ("text", "search", "email", "url", "tel", "number", ""):
                        inferred_role = "textbox"
                    elif input_type in ("checkbox", "radio"):
                        inferred_role = input_type
                    elif input_type == "password":
                        inferred_role = "textbox"
                elif tag_name == "textarea":
                    inferred_role = "textbox"
                elif tag_name == "select":
                    inferred_role = "combobox"
                elif tag_name == "a":
                    inferred_role = "link"
                else:
                    inferred_role = "generic"

            # Check sensitivity
            is_sensitive = (
                input_type == "password"
                or bool(SENSITIVE_PATTERNS.search(el_id_attr))
                or bool(SENSITIVE_PATTERNS.search(name_attr))
                or bool(SENSITIVE_PATTERNS.search(placeholder))
                or bool(SENSITIVE_PATTERNS.search(associated_label))
            )

            # Extract value
            val = tag.get("value", "")
            if is_sensitive:
                val = "[REDACTED]"

            # Build unique selector
            selector = self._generate_selector(tag)

            # Enabled state
            disabled = tag.has_attr("disabled") or tag.get("aria-disabled") == "true"
            selected = tag.has_attr("checked") or tag.has_attr("selected") or tag.get("aria-selected") == "true"

            elem = SemanticElement(
                element_id=f"e{counter}",
                tag=tag_name,
                role=inferred_role,
                name=accessible_name,
                label=associated_label,
                placeholder=placeholder,
                text=text_content,
                input_type=input_type,
                value=val,
                enabled=not disabled,
                selected=selected,
                href=tag.get("href") if tag_name == "a" else None,
                selector=selector,
                attributes={
                    k: str(v) for k, v in tag.attrs.items()
                    if k in ("id", "name", "aria-label", "class", "placeholder", "title")
                },
                is_sensitive=is_sensitive,
            )

            semantic_elements.append(elem)
            counter += 1

        summary = f"Page with title '{page_title}' containing {len(semantic_elements)} interactive elements."

        return SemanticDOM(
            url=url,
            title=page_title,
            elements=semantic_elements,
            raw_summary=summary,
            timestamp=time.time(),
        )

    def extract_structured_data(self, html_content: str) -> Dict[str, Any]:
        """
        Generic structured data extractor.
        Identifies:
        1. HTML tables -> List[Dict[str, str]]
        2. Repeated card/list containers -> List[Dict[str, Any]]
        3. Key-value definition lists / summary stats
        """
        if not html_content:
            return {"tables": [], "records": [], "key_values": {}}

        soup = BeautifulSoup(html_content, "html.parser")
        for tag in soup(["script", "style", "noscript", "svg"]):
            tag.decompose()

        result: Dict[str, Any] = {
            "tables": [],
            "records": [],
            "key_values": {},
        }

        # 1. Extract HTML tables
        for table in soup.find_all("table"):
            headers = [th.get_text(strip=True) for th in table.find_all("th")]
            rows = []
            for tr in table.find_all("tr"):
                cells = [td.get_text(strip=True) for td in tr.find_all("td")]
                if cells:
                    if headers and len(cells) == len(headers):
                        rows.append(dict(zip(headers, cells)))
                    else:
                        rows.append({f"col_{i}": c for i, c in enumerate(cells)})
            if rows:
                result["tables"].append(rows)

        # 2. Extract repeated result cards / listings
        candidates: List[Tag] = []
        for parent in soup.find_all(["ul", "ol", "div", "section"]):
            children = [c for c in parent.find_all(recursive=False) if isinstance(c, Tag) and len(c.get_text(strip=True)) > 10]
            if len(children) >= 2 and all(c.name in ("li", "div", "article", "section") for c in children[:2]):
                candidates.append(parent)

        # Sort candidate containers by child count and class specificity
        candidates.sort(key=lambda t: (len(t.find_all(recursive=False)), len(list(t.parents))), reverse=True)

        records: List[Dict[str, Any]] = []

        # Helper to parse a card element
        def _parse_card(card_tag: Tag) -> Optional[Dict[str, Any]]:
            r: Dict[str, Any] = {}
            headings = [h.get_text(strip=True) for h in card_tag.find_all(["h1", "h2", "h3", "h4", "h5", "h6", "strong", "b"]) if h.get_text(strip=True)]
            if headings:
                r["title"] = headings[0]
                if len(headings) > 1:
                    r["subtitle"] = headings[1]
            else:
                lines = [ln.strip() for ln in card_tag.get_text("\n", strip=True).splitlines() if ln.strip()]
                if lines:
                    r["title"] = lines[0]

            full_text = card_tag.get_text(" ", strip=True)
            prices = re.findall(r"(?:₹|\$|€|£|INR|USD)\s*[\d,]+(?:\.\d+)?", full_text)
            if prices:
                r["price"] = prices[0]

            times = re.findall(r"\b\d{1,2}:\d{2}(?:\s*(?:AM|PM|am|pm))?\b", full_text)
            if times:
                r["times"] = times

            a_tag = card_tag.find("a", href=True)
            if a_tag:
                r["url"] = a_tag["href"]

            r["raw_text"] = full_text[:200]
            return r if ("title" in r or "price" in r or "times" in r) else None

        for container in candidates:
            container_records: List[Dict[str, Any]] = []
            for child in container.find_all(recursive=False):
                if isinstance(child, Tag):
                    parsed = _parse_card(child)
                    if parsed:
                        container_records.append(parsed)
            if container_records:
                records.extend(container_records)
                break

        # Fallback to direct elements with card/result-like classes if no container matched
        if not records:
            for el in soup.find_all(lambda t: isinstance(t, Tag) and any("card" in c or "result" in c for c in t.get("class", []))):
                parsed = _parse_card(el)
                if parsed:
                    records.append(parsed)

        if records:
            # Deduplicate by title/text
            seen = set()
            unique_records = []
            for r in records:
                key = r.get("title") or r.get("raw_text")
                if key not in seen:
                    seen.add(key)
                    unique_records.append(r)
            result["records"] = unique_records

        # 3. Extract definition lists / key-values
        for dl in soup.find_all("dl"):
            dts = [dt.get_text(strip=True) for dt in dl.find_all("dt")]
            dds = [dd.get_text(strip=True) for dd in dl.find_all("dd")]
            if len(dts) == len(dds):
                result["key_values"].update(dict(zip(dts, dds)))

        return result

    def _generate_selector(self, tag: Tag) -> str:
        """Generates a stable CSS selector for the given element."""
        if tag.get("id"):
            clean_id = tag["id"].strip().replace(":", "\\:").replace(".", "\\.")
            return f"#{clean_id}"

        parts = [tag.name]
        if tag.get("name"):
            parts.append(f"[name='{tag['name']}']")
        elif tag.get("type"):
            parts.append(f"[type='{tag['type']}']")

        classes = tag.get("class", [])
        if classes and isinstance(classes, list):
            valid_classes = [c for c in classes if not c.isdigit() and len(c) < 30]
            if valid_classes:
                parts.append("." + ".".join(valid_classes[:2]))

        return "".join(parts)


_analyzer_instance: Optional[DOMAnalyzer] = None


def get_dom_analyzer() -> DOMAnalyzer:
    global _analyzer_instance
    if _analyzer_instance is None:
        _analyzer_instance = DOMAnalyzer()
    return _analyzer_instance
