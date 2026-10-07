"""
Modular Decision Engine and Multi-Provider Substrate for Browser Automation.
capabilities/browser/decision_engine.py

Architecture:
BrowserDecisionEngine
    ├── DeterministicDecisionProvider (Deterministic-first reasoning)
    ├── LayaDecisionProvider (Local System-1 browser decision model)
    ├── SemanticDecisionProvider (Heuristic semantic matcher)
    └── LLMDecisionProvider (Large LLM escalation via AI Gateway)

Routing Cascade:
DETERMINISTIC
    ↓ if ambiguous / unhandled form state
LAYA (Local decision head: picks operation + target with calibrated confidence)
    ↓ if low confidence / unsupported state / Laya unavailable
LARGE LLM (Grounded schema-enforced prompt via LLMGateway)
    ↓
REQUEST_USER (Payment, OTP, CAPTCHA, ambiguous user choice)
"""

from __future__ import annotations

import os
import re
import time
import json
import urllib.parse
from abc import ABC, abstractmethod
from typing import Dict, List, Optional, Any, Tuple

from logs.logger import logger
from contracts.browser import (
    BrowserAction,
    BrowserActionType,
    BrowserDecision,
)
from capabilities.browser.context_builder import (
    BrowserDecisionContext,
    BrowserDecisionPromptBuilder,
)


class DecisionProvider(ABC):
    """Abstract interface for browser decision providers."""

    @property
    @abstractmethod
    def name(self) -> str:
        """Name of the decision provider."""
        pass

    @abstractmethod
    def decide(self, ctx: BrowserDecisionContext) -> Optional[BrowserDecision]:
        """
        Evaluates context and returns a structured BrowserDecision,
        or None if this provider cannot confidently make a decision.
        """
        pass

    def is_available(self) -> bool:
        """Returns True if this provider is ready to evaluate decisions."""
        return True


class DeterministicDecisionProvider(DecisionProvider):
    """
    Deterministic-First Decision Provider.
    Handles known forms, explicit button labels, URL transitions,
    and milestone-driven interaction without invoking any LLM.
    """

    @property
    def name(self) -> str:
        return "deterministic"

    def decide(self, ctx: BrowserDecisionContext) -> Optional[BrowserDecision]:
        milestone = (ctx.current_milestone or "").upper().strip()
        page_type = ctx.page_type

        # 1. Confirmation milestone / Confirmation page / Open Page
        if milestone in ("CONFIRMATION", "COMPLETE", "OPEN_PAGE") or page_type == "confirmation":
            return BrowserDecision(
                decision="COMPLETE",
                action_type=BrowserActionType.COMPLETE,
                reason="Confirmation or target page verified. Milestone complete.",
                confidence=1.0,
            )

        # 2. Payment milestone / Payment page -> Must request user action
        if milestone == "PAYMENT" or page_type == "payment":
            return BrowserDecision(
                decision="REQUEST_USER",
                action_type=BrowserActionType.REQUEST_USER,
                reason="User action required: Complete payment on browser screen.",
                confidence=1.0,
                parameters={"milestone": "PAYMENT", "url": ctx.current_url},
            )

        # 3. Initial navigation check
        if not ctx.current_url or ctx.current_url.startswith("about:blank") or ctx.current_url == "data:text/html," or (not ctx.candidate_elements and milestone in ("SEARCH", "START", "NAVIGATE", "")):
            initial_url = self._extract_initial_url(ctx.goal, ctx.relevant_variables)
            return BrowserDecision(
                decision="ACT",
                action_type=BrowserActionType.NAVIGATE,
                target_id=initial_url,
                value=initial_url,
                reason=f"Initial navigation to {initial_url}",
                confidence=1.0,
            )

        # 4. Review milestone
        if milestone == "REVIEW" or page_type == "review":
            pay_btn = self._find_button(
                ctx.candidate_elements,
                keywords=["pay", "proceed to pay", "proceed to payment", "continue to pay", "make payment", "book now"]
            )
            if pay_btn:
                return BrowserDecision(
                    decision="ACT",
                    action_type=BrowserActionType.CLICK,
                    target_id=pay_btn["id"],
                    reason="Proceed from review to payment gateway.",
                    confidence=0.98,
                )

        # 5. Details / Provide Details milestone
        if milestone in ("DETAILS", "PROVIDE_DETAILS") or page_type == "details_form":
            type_dec = self._match_detail_inputs(ctx.candidate_elements, ctx.relevant_variables)
            if type_dec:
                return type_dec

            continue_btn = self._find_button(
                ctx.candidate_elements,
                keywords=["continue", "proceed", "review", "next", "submit", "confirm passenger"]
            )
            if continue_btn:
                return BrowserDecision(
                    decision="ACT",
                    action_type=BrowserActionType.CLICK,
                    target_id=continue_btn["id"],
                    reason="Submit passenger details and proceed to review.",
                    confidence=0.95,
                )

        # 6. Select Option milestone
        if milestone in ("SELECT_OPTION", "SELECT") or page_type == "search_results":
            select_dec = self._select_candidate_option(ctx.candidate_elements, ctx.user_constraints, ctx.relevant_variables)
            if select_dec:
                return select_dec

        # 7. Search milestone
        if milestone in ("SEARCH", "SUBMIT_SEARCH", "BUS_SEARCH", "SEARCH_BUSES", "SET_ORIGIN", "SET_DESTINATION", "SET_DATE") or page_type == "search":
            type_dec = self._match_search_inputs(ctx.candidate_elements, ctx.relevant_variables)
            if type_dec:
                return type_dec

            search_btn = self._find_button(
                ctx.candidate_elements,
                keywords=["search", "find", "search buses", "search trains", "search flights", "submit"]
            )
            if search_btn:
                return BrowserDecision(
                    decision="ACT",
                    action_type=BrowserActionType.CLICK,
                    target_id=search_btn["id"],
                    reason="Execute search with filled criteria.",
                    confidence=0.95,
                )

        if page_type == "search_results":
            select_dec = self._select_candidate_option(ctx.candidate_elements, ctx.user_constraints, ctx.relevant_variables)
            if select_dec:
                return select_dec

        return None

    def _extract_initial_url(self, goal_or_ctx: Any, variables: Optional[Dict[str, Any]] = None) -> str:
        if hasattr(goal_or_ctx, "goal"):
            ctx = goal_or_ctx
            goal = ctx.goal
            vars_dict = dict(getattr(ctx, "variables", {}) or getattr(ctx, "relevant_variables", {}) or {})
            if getattr(ctx, "platform_discovery", None) and ctx.platform_discovery.get("verified_url"):
                return ctx.platform_discovery["verified_url"]
            if getattr(ctx, "current_url", None):
                return ctx.current_url
        else:
            goal = str(goal_or_ctx)
            vars_dict = dict(variables or {})

        if "url" in vars_dict and vars_dict["url"]:
            return vars_dict["url"]
        match = re.search(r"https?://[^\s]+", goal)
        if match:
            return match.group(0).rstrip(".,;")
        domain_match = re.search(r"\b(?:www\.)?[a-zA-Z0-9-]+\.(?:com|org|in|net|edu|gov|io|co|ai)\b", goal, re.IGNORECASE)
        if domain_match:
            return f"https://{domain_match.group(0)}"

        clean_goal = re.sub(r"^(?:search|find|look up|open|check|book)\s+", "", goal, flags=re.IGNORECASE).strip()
        if clean_goal:
            return f"https://www.google.com/search?q={urllib.parse.quote_plus(clean_goal)}"
        return "https://www.google.com"

    def _find_button(self, candidates: List[Dict[str, Any]], keywords: List[str]) -> Optional[Dict[str, Any]]:
        for el in candidates:
            role = (el.get("role") or "").lower()
            if role not in ("button", "link", "submit"):
                continue
            text = (el.get("text") or el.get("name") or el.get("label") or "").lower()
            for kw in keywords:
                if kw in text:
                    return el
        return None

    def _match_search_inputs(
        self,
        candidates: List[Dict[str, Any]],
        variables: Dict[str, Any],
    ) -> Optional[BrowserDecision]:
        mappings = {
            "query": ["search", "query", "q", "find", "ask", "search google"],
            "origin": ["from", "source", "origin", "src", "leaving"],
            "destination": ["to", "destination", "dest", "going"],
            "date": ["date", "depart", "journey", "when"],
        }
        var_values = {
            "origin": variables.get("origin") or variables.get("from") or variables.get("source"),
            "destination": variables.get("destination") or variables.get("to") or variables.get("dest"),
            "date": variables.get("date") or variables.get("travel_date") or variables.get("journey_date"),
            "query": variables.get("query") or variables.get("search_query") or variables.get("q"),
        }
        for var_key, aliases in mappings.items():
            val = var_values.get(var_key)
            if not val:
                continue
            val_str = str(val).strip()
            for el in candidates:
                role = (el.get("role") or "").lower()
                if role not in ("textbox", "combobox", "searchbox", "input"):
                    continue
                curr_val = str(el.get("value") or "").strip().lower()
                if curr_val == val_str.lower():
                    continue

                desc = (el.get("name") or el.get("label") or el.get("placeholder") or "").lower()
                for alias in aliases:
                    if alias in desc:
                        return BrowserDecision(
                            decision="ACT",
                            action_type=BrowserActionType.TYPE,
                            target_id=el["id"],
                            value=val_str,
                            reason=f"Populate search parameter '{var_key}' with '{val_str}'",
                            confidence=0.96,
                        )
        return None

    def _match_detail_inputs(
        self,
        candidates: List[Dict[str, Any]],
        variables: Dict[str, Any],
    ) -> Optional[BrowserDecision]:
        mappings = {
            "passenger_name": ["name", "full name", "passenger", "traveller", "first name"],
            "age": ["age"],
            "gender": ["gender"],
            "email": ["email"],
            "phone": ["mobile", "phone", "contact"],
        }
        for var_key, aliases in mappings.items():
            val = variables.get(var_key)
            if not val:
                continue
            val_str = str(val).strip()
            for el in candidates:
                role = (el.get("role") or "").lower()
                if role not in ("textbox", "combobox", "input", "select"):
                    continue
                curr_val = str(el.get("value") or "").strip().lower()
                if curr_val == val_str.lower():
                    continue

                desc = (el.get("name") or el.get("label") or el.get("placeholder") or "").lower()
                for alias in aliases:
                    if alias in desc:
                        return BrowserDecision(
                            decision="ACT",
                            action_type=BrowserActionType.TYPE,
                            target_id=el["id"],
                            value=val_str,
                            reason=f"Enter passenger detail '{var_key}' as '{val_str}'",
                            confidence=0.96,
                        )
        return None

    def _select_candidate_option(
        self,
        candidates: List[Dict[str, Any]],
        constraints: Dict[str, Any],
        variables: Dict[str, Any],
    ) -> Optional[BrowserDecision]:
        preferred_id = str(constraints.get("service_id") or constraints.get("train_id") or variables.get("service_id") or "").lower()
        preferred_time = str(constraints.get("time") or constraints.get("departure_time") or "").lower()

        book_buttons = [
            el for el in candidates
            if (el.get("role") in ("button", "link"))
            and any(w in (el.get("text") or el.get("name") or "").lower() for w in ("book", "select", "choose", "view seats"))
        ]

        if not book_buttons:
            cards = [el for el in candidates if "card" in (el.get("role") or "") or "card" in (el.get("semantic_target") or "").lower()]
            if cards:
                return BrowserDecision(
                    decision="ACT",
                    action_type=BrowserActionType.CLICK,
                    target_id=cards[0]["id"],
                    reason="Select candidate result card",
                    confidence=0.90,
                )
            return None

        if preferred_id:
            for btn in book_buttons:
                target_desc = (btn.get("semantic_target") or btn.get("name") or btn.get("text") or "").lower()
                if preferred_id in target_desc:
                    return BrowserDecision(
                        decision="ACT",
                        action_type=BrowserActionType.CLICK,
                        target_id=btn["id"],
                        reason=f"Select option matching preferred ID '{preferred_id}'",
                        confidence=0.98,
                    )

        if "evening" in preferred_time:
            for btn in book_buttons:
                target_desc = (btn.get("semantic_target") or btn.get("text") or "").lower()
                if any(w in target_desc for w in ("pm", "evening", "18:", "19:", "20:", "21:", "22:")):
                    return BrowserDecision(
                        decision="ACT",
                        action_type=BrowserActionType.CLICK,
                        target_id=btn["id"],
                        reason="Select evening option satisfying user constraint",
                        confidence=0.94,
                    )

        winning_btn = book_buttons[0]
        return BrowserDecision(
            decision="ACT",
            action_type=BrowserActionType.CLICK,
            target_id=winning_btn["id"],
            reason="Select best matching option from search results",
            confidence=0.92,
        )


class LayaDecisionProvider(DecisionProvider):
    """
    Local System-1 Browser Decision Model Provider.
    Powered by fine-tuned browser decision checkpoint (cklxx/laya-browser).
    
    Invariants:
    1. Local inference only (CPU or GPU).
    2. Zero text generation — outputs operation + target element selection.
    3. Exactly ONE action returned per decision.
    4. Calibrated confidence gating (falls back if below threshold).
    5. Safe failover without breaking task state.
    """

    def __init__(
        self,
        model_path: Optional[str] = None,
        min_confidence: float = 0.40,
        device: Optional[str] = None,
    ) -> None:
        self.model_path = model_path or os.environ.get(
            "LAYA_MODEL_PATH",
            os.path.join(os.getcwd(), "models", "cache", "laya", "laya-browser")
        )
        self.min_confidence = float(os.environ.get("LAYA_MIN_CONFIDENCE", str(min_confidence)))
        self.device = device or ("cuda" if self._is_cuda_available() else "cpu")
        self._model: Optional[Any] = None
        self._load_attempted: bool = False

    @property
    def name(self) -> str:
        return "laya"

    def is_available(self) -> bool:
        """Returns True if the Laya checkpoint is present or model is loaded."""
        if self._model is not None:
            return True
        if self.model_path and os.path.isdir(self.model_path) and os.path.exists(os.path.join(self.model_path, "config.json")):
            return True
        return self._ensure_loaded()

    @staticmethod
    def _is_cuda_available() -> bool:
        try:
            import torch
            return bool(torch.cuda.is_available())
        except Exception:
            return False

    def _ensure_loaded(self) -> bool:
        """Lazily loads the local Laya decision checkpoint once."""
        if self._model is not None:
            return True
        if self._load_attempted:
            return False

        self._load_attempted = True
        logger.info(f"[LAYA] LOAD_STARTED path='{self.model_path}' device='{self.device}'")
        t0 = time.time()

        try:
            import torch
            from transformers import AutoModel

            # Load model weights
            if os.path.isdir(self.model_path):
                load_target = self.model_path
            else:
                load_target = "cklxx/laya-browser"

            model = AutoModel.from_pretrained(load_target, trust_remote_code=True)
            if self.device != "cpu" and torch.cuda.is_available():
                model = model.to(self.device)
            model.eval()

            self._model = model
            duration_s = time.time() - t0
            logger.info(f"[LAYA] LOAD_COMPLETED checkpoint='{load_target}' duration={duration_s:.2f}s device='{self.device}'")
            return True
        except Exception as exc:
            logger.warning(f"[LAYA] LOAD_FAILED error='{exc}'. Laya decision provider unavailable.")
            return False

    def decide(self, ctx: Union[BrowserDecisionContext, Dict[str, Any]]) -> Optional[BrowserDecision]:
        """
        Runs local inference on bounded semantic DOM state and selects operation + target.
        """
        if isinstance(ctx, dict):
            ctx = BrowserDecisionContext(
                goal=ctx.get("goal", ""),
                current_milestone=ctx.get("current_milestone"),
                completed_milestones=ctx.get("completed_milestones", []),
                pending_milestones=ctx.get("pending_milestones", []),
                user_constraints=ctx.get("user_constraints", {}),
                relevant_variables=ctx.get("variables", {}),
                page_type=ctx.get("page_type", "generic"),
                current_url=ctx.get("url", ""),
                page_title=ctx.get("title", ""),
                candidate_elements=[
                    {"id": el.get("element_id") or el.get("id"), **el}
                    for el in ctx.get("interactive_elements", ctx.get("candidate_elements", []))
                ],
                forms=ctx.get("forms", []),
                selected_values=ctx.get("selected_values", {}),
                dialogs=ctx.get("dialogs", []),
                errors=ctx.get("errors", []),
                recent_actions=ctx.get("recent_actions", []),
            )

        if not self._ensure_loaded():
            logger.debug("[LAYA] FALLBACK reason='Model not loaded'")
            return None

        if not ctx.candidate_elements:
            logger.debug("[LAYA] FALLBACK reason='No candidate elements in observation'")
            return None

        logger.info(f"[LAYA] DECISION_STARTED goal='{ctx.goal}' elements={len(ctx.candidate_elements)}")
        t_start = time.time()

        try:
            import torch

            # Prepare structured page representation expected by cklxx/laya-browser
            actions_payload: List[Dict[str, Any]] = []
            for idx, el in enumerate(ctx.candidate_elements[:25]):
                role_str = (el.get("role") or "").lower()
                kind_str = "fill" if role_str in ("textbox", "combobox", "searchbox", "input") else "click"
                label_str = el.get("name") or el.get("label") or el.get("placeholder") or el.get("text") or el["id"]
                actions_payload.append({
                    "id": el["id"],
                    "kind": kind_str,
                    "node": idx + 1,
                    "label": str(label_str)[:80],
                    "role": role_str or "button",
                    "value": str(el.get("value") or "")[:40],
                })

            page = {
                "url": ctx.current_url or "https://example.com",
                "title": ctx.page_title or "Browser",
                "text": ctx.last_observation_summary or (ctx.page_title + " " + ctx.page_type),
                "actions": actions_payload,
            }

            history = []
            for a in ctx.recent_actions[-3:]:
                history.append({
                    "operation": a.get("action", "").upper(),
                    "target": str(a.get("target", "")),
                })

            with torch.inference_mode():
                result = self._model.decide(page, goal=ctx.goal, history=history)

            latency_ms = (time.time() - t_start) * 1000.0
            logger.info(f"[LAYA] DECISION_COMPLETED latency_ms={latency_ms:.1f}")

            if not isinstance(result, dict):
                logger.warning(f"[LAYA] FALLBACK reason='Unexpected result format {type(result)}'")
                return None

            operation = str(result.get("operation") or "").upper().strip()
            conf = float(result.get("confidence") or 0.0)
            target_obj = result.get("action") or {}
            target_id = str(target_obj.get("id") or "") if isinstance(target_obj, dict) else str(target_obj)

            logger.info(f"[LAYA] OPERATION_SELECTED {operation}")
            logger.info(f"[LAYA] TARGET_SELECTED {target_id}")
            logger.info(f"[LAYA] CONFIDENCE {conf:.4f}")

            # Confidence Gating
            if conf < self.min_confidence:
                logger.info(
                    f"[LAYA] FALLBACK reason='Confidence {conf:.2f} < threshold {self.min_confidence:.2f}'"
                )
                return None

            # Handle Operations
            if operation in ("DONE", "COMPLETE"):
                return BrowserDecision(
                    decision="COMPLETE",
                    action_type=BrowserActionType.COMPLETE,
                    confidence=conf,
                    reason=f"Laya determined goal is complete (confidence={conf:.2f})",
                )

            if operation == "BLOCKED":
                return BrowserDecision(
                    decision="BLOCKED",
                    action_type=BrowserActionType.WAIT,
                    confidence=conf,
                    reason=f"Laya detected blocked/unactionable state (confidence={conf:.2f})",
                )

            if operation in ("CLICK", "PRESS_ENTER"):
                if not target_id:
                    logger.debug("[LAYA] FALLBACK reason='Click operation without target'")
                    return None
                return BrowserDecision(
                    decision="ACT",
                    action_type=BrowserActionType.CLICK,
                    target_id=target_id,
                    confidence=conf,
                    reason=f"Laya selected click target '{target_id}' (conf={conf:.2f})",
                )

            if operation in ("TYPE_TEXT", "FILL"):
                if not target_id:
                    logger.debug("[LAYA] FALLBACK reason='Type operation without target'")
                    return None
                # Resolve value to type using variables and label
                target_label = target_obj.get("label", "") if isinstance(target_obj, dict) else ""
                val_to_type = self._resolve_type_value(target_label, ctx.relevant_variables, ctx.goal)
                if not val_to_type:
                    logger.info(f"[LAYA] FALLBACK reason='Could not resolve value to type for target {target_id}'")
                    return None

                return BrowserDecision(
                    decision="ACT",
                    action_type=BrowserActionType.TYPE,
                    target_id=target_id,
                    value=val_to_type,
                    confidence=conf,
                    reason=f"Laya selected input '{target_id}' with value '{val_to_type}' (conf={conf:.2f})",
                )

            if operation == "SELECT":
                if not target_id:
                    return None
                return BrowserDecision(
                    decision="ACT",
                    action_type=BrowserActionType.SELECT,
                    target_id=target_id,
                    confidence=conf,
                    reason=f"Laya selected dropdown option '{target_id}' (conf={conf:.2f})",
                )

            if operation == "WAIT":
                return BrowserDecision(
                    decision="WAIT",
                    action_type=BrowserActionType.WAIT,
                    confidence=conf,
                    reason=f"Laya requested wait (conf={conf:.2f})",
                )

            logger.debug(f"[LAYA] FALLBACK reason='Unhandled operation {operation}'")
            return None

        except Exception as exc:
            logger.warning(f"[LAYA] FALLBACK error='{exc}'")
            return None

    def _resolve_type_value(self, target_label: str, variables: Dict[str, Any], goal: str) -> str:
        """Resolves appropriate field value from variables or goal based on target label."""
        lbl = target_label.lower().strip()

        # Origin mappings
        if any(w in lbl for w in ("from", "source", "origin", "src", "leaving")):
            val = variables.get("origin") or variables.get("source") or variables.get("from")
            if val:
                return str(val).strip()
            m = re.search(r"from\s+([A-Za-z]+)", goal, re.IGNORECASE)
            if m:
                return m.group(1).strip()

        # Destination mappings
        if any(w in lbl for w in ("to", "destination", "dest", "going")):
            val = variables.get("destination") or variables.get("to")
            if val:
                return str(val).strip()
            m = re.search(r"to\s+([A-Za-z]+)", goal, re.IGNORECASE)
            if m:
                return m.group(1).strip()

        # Date mappings
        if any(w in lbl for w in ("date", "depart", "journey", "when")):
            val = variables.get("date") or variables.get("journey_date")
            if val:
                return str(val).strip()
            m = re.search(r"(?:on|for)\s+([A-Za-z0-9\s]+?)(?:$|\.|\?)", goal, re.IGNORECASE)
            if m:
                return m.group(1).strip()

        # General variable key match
        for k, v in variables.items():
            if k.lower() in lbl and v:
                return str(v).strip()

        return ""


class SemanticDecisionProvider(DecisionProvider):
    """
    Semantic Heuristic Decision Provider.
    Matches accessible labels, ARIA roles, and semantic DOM relationships.
    """

    @property
    def name(self) -> str:
        return "semantic"

    def decide(self, ctx: BrowserDecisionContext) -> Optional[BrowserDecision]:
        for el in ctx.candidate_elements:
            if not el.get("enabled", True):
                continue
            text = (el.get("text") or el.get("name") or el.get("label") or "").lower()
            role = (el.get("role") or "").lower()
            if role in ("button", "link") and any(w in text for w in ("submit", "continue", "next", "confirm")):
                return BrowserDecision(
                    decision="ACT",
                    action_type=BrowserActionType.CLICK,
                    target_id=el["id"],
                    reason=f"Semantic fallback clicked '{text}'",
                    confidence=0.85,
                )
        return None


class LLMDecisionProvider(DecisionProvider):
    """
    Large LLM Escalation Decision Provider.
    Receives bounded semantic context from BrowserDecisionPromptBuilder.
    Enforces strict JSON schema, single-action constraint, and rejects invented IDs.
    """

    def __init__(self, llm_client: Optional[Any] = None) -> None:
        self.llm_client = llm_client

    @property
    def name(self) -> str:
        return "large_llm"

    def decide(self, ctx: BrowserDecisionContext) -> Optional[BrowserDecision]:
        """
        Escalates to large LLM with bounded grounded prompt.
        Validates output against strict single-action BrowserDecision schema.
        """
        prompt = BrowserDecisionPromptBuilder.build_prompt(ctx)
        logger.info(f"[LLMDecisionProvider] Escalating decision for milestone '{ctx.current_milestone}'")

        try:
            # Query LLM via central AI Gateway or client
            raw_text = ""
            if self.llm_client and hasattr(self.llm_client, "generate_decision"):
                res = self.llm_client.generate_decision({"prompt": prompt, "context": ctx.to_dict()})
                if isinstance(res, dict):
                    return self._parse_structured_response(res, ctx)
                raw_text = str(res)
            else:
                from providers.llm.gateway import generate_response
                llm_res = generate_response(
                    prompt=prompt,
                    temperature=0.1,
                    source="BROWSER_DECISION",
                    reason="Browser decision escalation",
                )
                raw_text = llm_res.get("text") or llm_res.get("content") or ""

            if not raw_text:
                logger.warning("[LLMDecisionProvider] Empty response from LLM Gateway.")
                return None

            # Parse JSON block
            parsed = self._extract_json(raw_text)
            if not parsed:
                logger.warning(f"[LLMDecisionProvider] Failed to extract JSON from response: {raw_text[:200]}")
                return None

            return self._parse_structured_response(parsed, ctx)

        except Exception as exc:
            logger.warning(f"[LLMDecisionProvider] LLM inference failed: {exc}")
            return None

    def _extract_json(self, text: str) -> Optional[Dict[str, Any]]:
        m = re.search(r"```(?:json)?\s*([\s\S]*?)\s*```", text)
        if m:
            try:
                return json.loads(m.group(1))
            except Exception:
                pass
        try:
            return json.loads(text.strip())
        except Exception:
            pass
        return None

    def _parse_structured_response(self, data: Dict[str, Any], ctx: BrowserDecisionContext) -> Optional[BrowserDecision]:
        # Enforce ONE action constraint: reject multi-action scripts
        if "actions" in data and isinstance(data["actions"], list):
            logger.error("[LLMDecisionProvider] REJECTED: Model returned 'actions' list. Only ONE action is permitted.")
            return None

        dec_str = str(data.get("decision", "ACT")).upper().strip()
        action_data = data.get("action") or {}
        act_type_str = str(action_data.get("type") or data.get("action_type") or "click").lower().strip()
        target_id = action_data.get("element_id") or data.get("target_id") or action_data.get("target")

        # Handle complete / request_user / blocked
        if dec_str in ("COMPLETE", "DONE") or act_type_str == "complete":
            return BrowserDecision(
                decision="COMPLETE",
                action_type=BrowserActionType.COMPLETE,
                reason=data.get("reason", "Goal complete"),
                confidence=float(data.get("confidence", 0.9)),
            )

        if dec_str in ("REQUEST_USER", "ASK_USER") or act_type_str in ("request_user", "ask_user"):
            return BrowserDecision(
                decision="REQUEST_USER",
                action_type=BrowserActionType.REQUEST_USER,
                reason=data.get("reason", "User interaction required"),
                confidence=float(data.get("confidence", 1.0)),
            )

        if dec_str == "BLOCKED" or act_type_str == "blocked":
            return BrowserDecision(
                decision="BLOCKED",
                action_type=BrowserActionType.WAIT,
                reason=data.get("reason", "Task is blocked"),
                confidence=float(data.get("confidence", 0.9)),
            )

        # Grounding check: target_id must be in candidate elements
        valid_element_ids = {el["id"] for el in ctx.candidate_elements}
        if target_id and target_id not in valid_element_ids:
            logger.warning(
                f"[LLMDecisionProvider] REJECTED invented element ID '{target_id}'. "
                f"Valid candidates: {list(valid_element_ids)[:5]}"
            )
            return None

        try:
            act_type = BrowserActionType.from_str(act_type_str)
        except ValueError:
            logger.warning(f"[LLMDecisionProvider] Unknown action type '{act_type_str}'")
            return None

        val = action_data.get("value") or data.get("value")

        return BrowserDecision(
            decision="ACT",
            action_type=act_type,
            target_id=target_id,
            value=val,
            reason=data.get("reason", "LLM decided action"),
            confidence=float(data.get("confidence", 0.85)),
        )


class BrowserDecisionEngine:
    """
    Authoritative Multi-Provider Browser Decision Engine.
    Executes Deterministic -> Laya -> Semantic -> Large LLM cascade.
    Enforces strict ONE action per decision invariant.
    """

    def __init__(self, providers: Optional[List[DecisionProvider]] = None) -> None:
        self.providers = list(providers) if providers is not None else [
            DeterministicDecisionProvider(),
            LayaDecisionProvider(),
            SemanticDecisionProvider(),
            LLMDecisionProvider(),
        ]

    def register_provider(self, provider: DecisionProvider, priority: int = -1) -> None:
        """Registers a new decision provider at specified priority."""
        if priority >= 0:
            self.providers.insert(priority, provider)
        else:
            self.providers.append(provider)

    def decide(self, ctx: BrowserDecisionContext) -> BrowserDecision:
        """
        Evaluates providers in order and returns the first authoritative decision.
        Falls back to NO_MATCH if no provider can decide.
        Records structured telemetry for every decision.
        """
        t0 = time.time()
        for provider in self.providers:
            decision = provider.decide(ctx)
            if decision is not None:
                lat = time.time() - t0
                logger.info(
                    f"[BROWSER_DECISION] provider={provider.name} "
                    f"decision={decision.decision} action={decision.action_type.value} "
                    f"target={decision.target_id} confidence={decision.confidence:.2f}"
                )
                self._record_telemetry(ctx, provider.name, decision, lat)
                return decision

        lat = time.time() - t0
        logger.warning(f"[BROWSER_DECISION] All providers returned None for milestone={ctx.current_milestone}")
        no_match = BrowserDecision(
            decision="NO_MATCH",
            action_type=BrowserActionType.WAIT,
            reason="No decision provider found a matching action for current observation.",
            confidence=0.0,
        )
        self._record_telemetry(ctx, "none", no_match, lat)
        return no_match

    def _record_telemetry(self, ctx: BrowserDecisionContext, provider_name: str, decision: BrowserDecision, latency: float) -> None:
        try:
            from contracts.decision_routing import DecisionRecord, DecisionType, DecisionLevel, get_decision_telemetry_store
            p_low = provider_name.lower()
            if p_low == "deterministic":
                level = DecisionLevel.LEVEL_0.value
            elif p_low in ("laya", "semantic"):
                level = DecisionLevel.LEVEL_1.value
            else:
                level = DecisionLevel.LEVEL_2.value

            rec = DecisionRecord(
                task_id=getattr(ctx, "task_id", "") or "browser_task",
                current_state=getattr(ctx, "current_milestone", "") or "RUNNING",
                context_version=getattr(ctx, "context_version", 1),
                model=provider_name,
                decision_type=DecisionType.BROWSER_ACTION.value,
                confidence=decision.confidence,
                latency=latency,
                result=decision.to_dict(),
                level=level,
            )
            get_decision_telemetry_store().record(rec)
        except Exception as e:
            logger.debug(f"[BrowserDecisionEngine] Telemetry recording skipped: {e}")


__all__ = [
    "DecisionProvider",
    "DeterministicDecisionProvider",
    "LayaDecisionProvider",
    "SemanticDecisionProvider",
    "LLMDecisionProvider",
    "BrowserDecisionEngine",
]
